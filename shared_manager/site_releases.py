"""Read only the deployment summary published to the shared management database."""

from datetime import datetime, timezone
import re


FIELDS = ('tenant_name', 'project_name', 'deployed_version', 'release_source', 'git_commit', 'deployed_at', 'hidden')
SOURCES = {'source': 'Release line', 'tag': 'Exact Git tag', 'legacy': 'Legacy deployment record'}


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _deployment_time(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def site_releases(client, hub_project):
    # Use a narrow projection even if the collection acquires more fields in
    # the future. Never read contact details or access tenant databases.
    records = client.collection('site-releases').select(FIELDS).stream(timeout=5, retry=None)
    rows = []
    for snapshot in records:
        item = snapshot.to_dict() or {}
        if snapshot.id == hub_project or item.get('hidden') or item.get('project_name', snapshot.id) != snapshot.id:
            continue
        version = _text(item.get('deployed_version'))
        source = _text(item.get('release_source')) or 'legacy'
        # Older installations always recorded the same hard-coded value.
        # A commit alone cannot establish which release was deployed either.
        if (source not in SOURCES or version.lower() in ('v2025.07', 'unknown')
                or re.fullmatch(r'[0-9a-fA-F]{7,64}', version)):
            version = ''
        commit = _text(item.get('git_commit'))
        rows.append({
            'site': _text(item.get('tenant_name')) or snapshot.id,
            'project': snapshot.id,
            'release': version,
            'source': SOURCES[source] if version else '',
            'deployed_at': _deployment_time(item.get('deployed_at')),
            'commit': commit if re.fullmatch(r'[a-fA-F0-9]{7,40}|[a-fA-F0-9]{64}', commit) else '',
        })
    return sorted(rows, key=lambda row: (row['site'].casefold(), row['project']))
