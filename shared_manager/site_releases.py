"""Read only the deployment summary published to the shared management database."""

from datetime import datetime, timezone
import re


FIELDS = ('tenant_name', 'project_name', 'deployed_version', 'release_source', 'git_commit',
          'git_committed_at', 'git_merge_commit', 'deployed_at', 'hidden')
SOURCES = {
    'source': 'Release line', 'tag': 'Exact Git tag', 'legacy': 'Legacy deployment record',
    'commit': 'Git commit',
}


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


def release_details(item):
    version = _text(item.get('deployed_version'))
    source = _text(item.get('release_source')) or 'legacy'
    commit = _text(item.get('git_commit'))
    if not re.fullmatch(r'[a-fA-F0-9]{7,40}|[a-fA-F0-9]{64}', commit):
        commit = ''
    # With a matching SHA, an old untagged record is a usable source revision.
    # Generic placeholders and mismatched SHA labels carry no release name.
    if source == 'commit':
        if not commit or version not in (commit[:12], f'{commit[:12]}-dirty'):
            version = ''
    elif (source not in SOURCES or version.lower() in ('v2025.07', 'unknown')
          or re.fullmatch(r'[0-9a-fA-F]{7,64}(?:-dirty)?', version)):
        version = ''
    git_time = _deployment_time(item.get('git_committed_at')) if commit else None
    git_date = git_time.astimezone(timezone.utc).date() if git_time else None
    git_label = 'Merged' if item.get('git_merge_commit') is True else 'Committed'
    if version.endswith('-dirty') and source == 'commit':
        git_label = f'Base revision {git_label.lower()}'
    return {
        'release': version,
        'source': SOURCES[source] if version else '',
        'deployed_at': _deployment_time(item.get('deployed_at')),
        'commit': commit,
        'git_date': git_date,
        'git_date_label': git_label,
    }


def site_releases(client, hub_project):
    # Use a narrow projection even if the collection acquires more fields in
    # the future. Never read contact details or access tenant databases.
    records = client.collection('site-releases').select(FIELDS).stream(timeout=5, retry=None)
    rows = []
    for snapshot in records:
        item = snapshot.to_dict() or {}
        if snapshot.id == hub_project or item.get('hidden') or item.get('project_name', snapshot.id) != snapshot.id:
            continue
        rows.append({
            'site': _text(item.get('tenant_name')) or snapshot.id,
            'project': snapshot.id,
            **release_details(item),
        })
    return sorted(rows, key=lambda row: (row['site'].casefold(), row['project']))
