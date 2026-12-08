"""Route only the shared app host root to the manager entry point."""

from copy import deepcopy

from googleapiclient import discovery

from .shared_load_balancer import SharedLoadBalancer
from .shared_routing import _matcher_for_host


MANAGER_SERVICE = 'agoge-shared-manager'


class SharedRootRouting(SharedLoadBalancer):
    def __init__(self, project, host, manager_host, url_map=None):
        # A shared deployment has no tenant environment, Cloud Function, or API host.
        self.project = self.parent = project
        self.manager_host = manager_host
        self.host = host
        self.url_map = url_map
        self.compute = discovery.build('compute', 'v1', cache_discovery=False)

    def select_map(self):
        maps = self.compute.urlMaps()
        if not self.url_map:
            names = []
            request = maps.list(project=self.project)
            while request is not None:
                page = request.execute()
                names.extend(item['name'] for item in page.get('items', [])
                             if self._has_host(item))
                request = maps.list_next(request, page)
            if len(names) != 1:
                raise ValueError(f'Found {len(names)} URL maps for {self.host} in {self.project}. '
                                 'Supply --url-map with the existing shared HTTPS URL map.')
            self.url_map = names[0]
        current = maps.get(project=self.project, urlMap=self.url_map).execute()
        if not self._has_host(current):
            raise ValueError(f'The selected URL map does not serve the exact host {self.host}.')
        return current

    def _has_host(self, current):
        return any(self.host == host.lower() for rule in current.get('hostRules', [])
                   for host in rule.get('hosts', []))

    def _merge_routes(self, current, targets):
        result = deepcopy(current)
        if not self._has_host(result):
            raise ValueError(f'The shared host {self.host} was removed during setup.')
        matcher = _matcher_for_host(result, self.host)
        if matcher.get('routeRules'):
            raise ValueError('This app matcher uses advanced routeRules. Configure the manager root '
                             'redirect manually without changing the tenant routes.')
        redirect = {'hostRedirect': targets[self.host], 'pathRedirect': '/',
                    'redirectResponseCode': 'FOUND', 'stripQuery': True}
        existing = False
        for rule in matcher.setdefault('pathRules', []):
            if '/' not in rule.get('paths', []):
                continue
            # Some API representations include the default boolean explicitly.
            action = dict(rule.get('urlRedirect') or {})
            if action.get('httpsRedirect') is False:
                del action['httpsRedirect']
            if (existing or rule['paths'] != ['/'] or action != redirect
                    or set(rule) - {'urlRedirect', 'paths', 'description'}):
                raise ValueError(f'An existing route owns / on {self.host}. '
                                 'Review the conflict before assigning the manager.')
            existing = True
        if not existing:
            matcher['pathRules'].append({'paths': ['/'], 'urlRedirect': redirect})
        return result

    def _validate(self, candidate, targets):
        self._validate_probes(candidate, [{
            'description': 'Agoge shared manager root redirect',
            'host': self.host, 'path': '/',
            'expectedOutputUrl': f'https://{targets[self.host]}/',
            'expectedRedirectResponseCode': 302,
        }])

    def preflight(self):
        self._merge_routes(self.select_map(), {self.host: self.manager_host})

    def publish(self):
        self._publish(self.select_map(), {self.host: self.manager_host})
