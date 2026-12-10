"""Read public handshake evidence from the guest, never use it to authorize a link."""
import json
import time
from uuid import UUID

from googleapiclient.errors import HttpError
from httplib2 import HttpLib2Error
from google.auth.exceptions import GoogleAuthError

from .hub_config import public_key


def read_status(target, client):
    try:
        response = client.instances().getGuestAttributes(
            project=target.project, zone=target.zone, instance=target.instance,
            queryPath='agoge-hub/status').execute()
        for item in response.get('queryValue', {}).get('items', []):
            if item.get('key') != 'status' or item.get('namespace') != 'agoge-hub':
                continue
            status = json.loads(item['value'])
            now = time.time()
            if (type(status['refreshed_at']) not in (int, float)
                    or not -10 <= now - status['refreshed_at'] <= 60
                    or not isinstance(status['revision'], str) or not isinstance(status['links'], list)):
                return {}
            public_key(status['public_key'])
            boot_id = status.get('boot_id')
            if boot_id is not None and (not isinstance(boot_id, str) or str(UUID(boot_id)) != boot_id):
                return {}
            for link in status['links']:
                if not all(type(link[key]) is int for key in ('port', 'cloud_handshake', 'physical_handshake')):
                    return {}
                if boot_id is not None and not all(
                    type(link[key]) is int and 0 <= link[key] < 2**63
                    for key in ('cloud_received_bytes', 'physical_received_bytes')
                ):
                    return {}
            return status
    except (HttpError, HttpLib2Error, GoogleAuthError, OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # Optional evidence. A controller waiting for a revision retries within its deadline.
    return {}
