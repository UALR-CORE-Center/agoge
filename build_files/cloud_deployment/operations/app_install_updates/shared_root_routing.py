"""Route only the shared app host root to the manager entry point."""

from copy import deepcopy
import socket
import ssl

from googleapiclient import discovery

from .shared_load_balancer import SharedLoadBalancer
from .shared_routing import _backend_reference, _matcher_for_host, _new_matcher_name


MANAGER_SERVICE = 'agoge-shared-manager'


class SharedRootRouting(SharedLoadBalancer):
    def __init__(self, project, host, manager_host, url_map=None, *, region=None, alias_host=None):
        # A shared deployment has no tenant environment, Cloud Function, or API host.
        self.project = self.parent = project
        self.manager_host = manager_host
        self.alias_host = alias_host
        self.region = region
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
        legacy_redirect = {**redirect, 'hostRedirect': self.manager_host}
        existing = False
        for rule in matcher.setdefault('pathRules', []):
            if '/' not in rule.get('paths', []):
                continue
            # Some API representations include the default boolean explicitly.
            action = dict(rule.get('urlRedirect') or {})
            if action.get('httpsRedirect') is False:
                del action['httpsRedirect']
            if (existing or rule['paths'] != ['/'] or action not in (redirect, legacy_redirect)
                    or set(rule) - {'urlRedirect', 'paths', 'description'}):
                raise ValueError(f'An existing route owns / on {self.host}. '
                                 'Review the conflict before assigning the manager.')
            existing = True
            if action != redirect:
                rule['urlRedirect'] = redirect
        if not existing:
            matcher['pathRules'].append({'paths': ['/'], 'urlRedirect': redirect})
        if self.alias_host:
            self._merge_alias(result, targets[self.alias_host])
        return result

    def _merge_alias(self, result, backend):
        matchers = result['pathMatchers']
        host_rules = result['hostRules']
        if any(self.alias_host == host.lower() for rule in host_rules for host in rule.get('hosts', [])):
            matcher = _matcher_for_host(result, self.alias_host)
            unexpected = set(matcher) - {'name', 'defaultService', 'pathRules', 'routeRules', 'description'}
            if (unexpected or matcher.get('pathRules') or matcher.get('routeRules')
                    or _backend_reference(matcher.get('defaultService')) != backend):
                raise ValueError(f'An existing route owns {self.alias_host}. Use a dedicated manager hostname.')
            return
        name = _new_matcher_name(self.alias_host, matchers)
        matchers.append({'name': name, 'defaultService': backend})
        host_rules.append({'hosts': [self.alias_host], 'pathMatcher': name})

    def _validate(self, candidate, targets):
        probes = [{
            'description': 'Agoge shared manager root redirect',
            'host': self.host, 'path': '/',
            # URL-map validation uses an HTTP request. The redirect preserves
            # the incoming scheme, so the live HTTPS proxy redirects to HTTPS.
            'expectedOutputUrl': f'http://{targets[self.host]}/',
            'expectedRedirectResponseCode': 302,
        }]
        if self.alias_host:
            probes.extend({
                'description': 'Agoge dedicated manager host',
                'host': self.alias_host, 'path': path, 'service': targets[self.alias_host],
            } for path in ('/', '/_shared/servers'))
        self._validate_probes(candidate, probes)

    def _check_alias_tls(self):
        """Verify the admin hostname is already covered by the shared HTTPS frontend."""
        def addresses(host):
            return {address[4][0] for address in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}

        try:
            alias_addresses = addresses(self.alias_host)
            if not alias_addresses or not alias_addresses.issubset(addresses(self.host)):
                raise ValueError(f'{self.alias_host} must resolve to the shared HTTPS frontend for {self.host}.')
            context = ssl.create_default_context()
            for ip in sorted(alias_addresses):
                with socket.create_connection((ip, 443), timeout=8) as connection:
                    with context.wrap_socket(connection, server_hostname=self.alias_host):
                        pass
        except OSError as exc:
            raise ValueError(f'Configure public DNS and a trusted HTTPS certificate for {self.alias_host} '
                             f'on the shared load balancer before deploying the alias: {exc}') from exc

    def _targets(self):
        if not self.alias_host:
            return {self.host: self.manager_host}
        return {
            self.host: self.alias_host,
            self.alias_host: f'projects/{self.project}/global/backendServices/{MANAGER_SERVICE}',
        }

    def preflight(self):
        self._merge_routes(self.select_map(), self._targets())
        if self.alias_host:
            self._check_alias_tls()
            backend = self._get_or_none(self.compute.backendServices().get(
                project=self.project, backendService=MANAGER_SERVICE,
            ))
            if backend and (backend.get('enableCDN') or backend.get('iap', {}).get('enabled')):
                raise ValueError('Disable CDN and backend-service IAP on the manager backend. '
                                 'IAP is enforced by the Cloud Run service.')
            self._plan_backend(MANAGER_SERVICE, MANAGER_SERVICE)

    def publish(self):
        if self.alias_host:
            self._ensure_backend(self._plan_backend(MANAGER_SERVICE, MANAGER_SERVICE))
        self._publish(self.select_map(), self._targets())
