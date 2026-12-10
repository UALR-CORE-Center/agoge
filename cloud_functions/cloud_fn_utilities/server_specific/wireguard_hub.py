"""Connect a managed community gateway to its shared hub for one boot.

The tenant gateway's existing first-in and last-out claims serialize student
transitions. Persist a session before the remote call so a lost response can
be undone by a retry, even after stopping has revoked the guest boot nonce.
"""

import time

from common.constants.database import DbCollections, DbOperators
from common.constants.states import ServerStates
from common.exceptions import BadRequest
from common.services.wireguard_hub import HubClient


# Do not pass a Firestore record wholesale to another project. In particular,
# never send the health token digest, Secret Manager references or key history.
_FIELDS = (
    'unit_id', 'kit_id', 'device_id', 'endpoint_id', 'gateway_public_key', 'peer_public_key',
    'equipment_subnet', 'student_subnets', 'hub_public_key', 'hub_port', 'hub_session', 'expires',
)


def _public_link(record):
    return {key: record[key] for key in _FIELDS}


def current_link(db, unit_id):
    record = db.get(collection_name=DbCollections.WIREGUARD_LEASE, doc_id=unit_id) or {}
    if not record.get('hub_session'):
        return None
    if record.get('unit_id') != unit_id or not record.get('hub_port'):
        raise BadRequest('Invalid shared WireGuard session ownership')
    return _public_link(record)


def reserve_link(db, lease, server_name):
    """Atomically bind the hub request to the current validated gateway boot."""
    reference = db.db.collection(DbCollections.WIREGUARD_LEASE.value).document(lease.unit_id)
    server = db.db.collection(DbCollections.SERVER.value).document(server_name)

    def reserve(transaction):
        reservation = reference.get(transaction=transaction)
        machine = server.get(transaction=transaction)
        record = reservation.to_dict() if reservation.exists else {}
        gateway = machine.to_dict() if machine.exists else {}
        if (not lease.boot_id or record.get('unit_id') != lease.unit_id
                or record.get('endpoint_id') != lease.endpoint_id
                or record.get('boot_id') != lease.boot_id
                or record.get('hub_session') not in (None, lease.boot_id)
                or record.get('hub_port') != lease.hub_port
                or record.get('status') != 'reserved' or not record.get('expires', 0) > time.time()
                or gateway.get('parent_id') != lease.unit_id
                or gateway.get('state') not in (ServerStates.STARTING.value, ServerStates.RUNNING.value)):
            raise BadRequest('The shared WireGuard connection changed before startup. Retry after shutdown.')
        patch = {'hub_session': lease.boot_id, 'hub_server_name': server_name}
        transaction.set(reference, patch, merge=True)
        return _public_link({**record, **patch})

    return db.transaction(reserve)


def release_link(db, env_dict, link):
    """A delayed stop must never remove a later boot's registration."""
    HubClient(env_dict).release(link)
    reference = db.db.collection(DbCollections.WIREGUARD_LEASE.value).document(link['unit_id'])

    def clear(transaction):
        snapshot = reference.get(transaction=transaction)
        if snapshot.exists and snapshot.to_dict().get('hub_session') == link['hub_session']:
            transaction.set(reference, {'hub_session': None, 'hub_server_name': None}, merge=True)

    db.transaction(clear)


def acquire_link(db, env_dict, link):
    HubClient(env_dict).acquire(link)
    # A manual stop/delete can supersede a queued request while Cloud Run
    # powers on the shared VM. Compensate only this generation in that case.
    current = db.get(collection_name=DbCollections.WIREGUARD_LEASE, doc_id=link['unit_id']) or {}
    if current.get('hub_session') != link['hub_session']:
        # Teardown already finished while acquire was in flight.
        release_link(db, env_dict, link)
        raise BadRequest('The WireGuard gateway was stopped during hub startup')
    if current.get('boot_id') != link['hub_session'] or current.get('status') != 'reserved':
        # A stop has revoked this boot but still owns cleanup. It must confirm
        # that GCE is down before dropping a link the gateway may be using.
        raise BadRequest('The WireGuard gateway is stopping')


def refresh_links(db, env_dict, logger, manager_factory):
    """Refresh running labs and retry teardown without acquiring any new link."""
    sessions = db.query(collection_name=DbCollections.WIREGUARD_LEASE,
                        filters=[('hub_session', DbOperators.GREATER_THAN, '')])
    for record in sessions:
        try:
            server = db.get(collection_name=DbCollections.SERVER, doc_id=record['hub_server_name']) or {}
            if server.get('parent_id') != record['unit_id']:
                continue
            if server.get('state') == ServerStates.STOPPED.value:
                # A lost controller response must not pin the hub until expiry.
                # The normal claim path also finishes DNS and unblocks starters.
                manager = manager_factory(env_dict=env_dict)
                manager.load(server_name=record['hub_server_name'])
                claim = server.get('community_stop_claim') or {}
                if claim.get('token') and claim.get('completed') is not True:
                    manager.stop(community_stop_claim=claim['token'])
                elif manager._get_instance_status() == 'TERMINATED':
                    release_link(db, env_dict, _public_link(record))
            elif (server.get('state') == ServerStates.RUNNING.value
                    and record.get('status') == 'reserved' and record.get('expires', 0) > time.time()
                    and record.get('boot_id') == record['hub_session']):
                HubClient(env_dict).refresh(_public_link(record))
        except Exception as exc:
            logger.error(f'Unable to reconcile WireGuard hub session for {record.get("unit_id")} ({type(exc).__name__})')
