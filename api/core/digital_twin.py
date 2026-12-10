import hashlib
import hmac
import math
import re
import time
from datetime import datetime, timezone
from functools import cached_property
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from common.constants.database import DATABASE_NAME, DatabaseTypes, DbCollections, DbOperators
from common.constants.states import UnitStates
from common.exceptions import BadRequest, Conflict, NotFound, NotReady, Unauthorized
from common.services.lab_connection_number import (
    LAB_CONNECTION_NUMBER_PATTERN,
    MAX_LAB_CONNECTION_NUMBER,
    MIN_LAB_CONNECTION_NUMBER,
    LabConnectionNumberPool,
)
from common.services.wireguard_hub import HubClient
from common.utilities.gcp.cloud_logger import LoggerNames
from core.digital_twin_broker import DigitalTwinBroker
from core.digital_twin_join import lookup_connection
from core.mqtt_hub import MqttHub
from core.mqtt_project_settings import MqttProjectSettings
from core.unit_access import UnitAccess


SESSION_ID_PATTERN = r'^[a-f0-9]{32}$'
BROKER_OPERATION_SECONDS = 225
NUMBER_SCAN_SIZE = 50
CLEANUP_BATCH_SIZE = 20
HEADSET_REPORT_INTERVAL_SECONDS = 10
HEADSET_REPORT_FRESHNESS_SECONDS = 45
MAX_MONITORED_HEADSETS = 128
SESSION_STATES = Literal['provisioning', 'active', 'ending']
MQTT_ROLE = Literal['publisher', 'subscriber']
UNAVAILABLE_UNIT_STATES = {
    UnitStates.EXPIRED.value,
    UnitStates.MISFIT.value,
    UnitStates.BROKEN.value,
    UnitStates.DELETING_SERVERS.value,
    UnitStates.COMPLETED_DELETING_SERVERS.value,
    UnitStates.DELETED.value,
}


class DigitalTwinCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    unit_id: str | None = Field(default=None, pattern=r'^[a-z]{10}$')
    physical_lab_id: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9-]{0,39}$')
    duration_hours: int = Field(default=2, ge=1, le=24, strict=True)
    # Accepted from older instructor clients. Viewers now join with a code.
    viewer_emails: list[EmailStr] = Field(default_factory=list, max_length=100, deprecated=True)
    request_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)


class DigitalTwinJoin(BaseModel):
    model_config = ConfigDict(extra='forbid')
    connection_id: str = Field(pattern=LAB_CONNECTION_NUMBER_PATTERN)
    device_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)


class DigitalTwinHeadsetReport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    device_id: str = Field(pattern=SESSION_ID_PATTERN)
    state: Literal['connected', 'received', 'disconnected'] = 'received'


class DigitalTwinSession(BaseModel):
    id: str
    name: str
    connection_id: str
    unit_id: str | None
    physical_lab_id: str | None = None
    physical_lab_name: str | None = None
    expires_at: datetime
    broker_url: str
    topic_root: str
    status: SESSION_STATES
    viewer_emails: list[str]


class DigitalTwinCredentials(BaseModel):
    broker_url: str
    topic_root: str
    username: str
    password: str = Field(repr=False)
    expires_at: datetime


class DigitalTwinViewerCredentials(DigitalTwinCredentials):
    session_id: str | None = None
    client_id: str | None = None
    receipt_token: str | None = Field(default=None, repr=False)


class DigitalTwinHeadsetStatus(BaseModel):
    client_id: str
    status: Literal['connected', 'disconnected', 'receiving', 'quiet']
    last_reported_at: datetime
    last_received_at: datetime | None


class DigitalTwinMonitor(BaseModel):
    broker_status: Literal['reachable', 'unavailable']
    telemetry_status: Literal['available', 'unavailable']
    checked_at: datetime
    publisher_connected: bool | None
    headset_count: int | None
    last_published_at: datetime | None
    last_received_at: datetime | None
    headsets: list[DigitalTwinHeadsetStatus]


class DigitalTwins:
    """Manage MQTT sessions separately from the WireGuard and cloud-build lifecycles."""

    def __init__(self, env_dict, broker=None, db=None, clock=time.time, *, defer_broker=False):
        self.project = env_dict.get('project', '')
        if not isinstance(self.project, str) or not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', self.project):
            raise NotReady('Digital twin requires a configured GCP project')
        if db is None:
            from common.document_database.factory import DocumentDatabaseFactory
            db = DocumentDatabaseFactory.create_db_object(
                DatabaseTypes.firestore, project_id=self.project,
                database_name=DATABASE_NAME, log_name=LoggerNames.API,
            )
        self.db = db
        self.settings = MqttProjectSettings(self.project, db) if broker is None else None
        if broker is not None:
            self.broker = broker
        elif not defer_broker:
            self.broker = DigitalTwinBroker.from_project(self.settings)
        self.clock = clock
        self.numbers = LabConnectionNumberPool(self.db.db)
        self.hub = HubClient(env_dict)
        self.mqtt_hub = MqttHub(self.project, db)

    @cached_property
    def broker(self):
        # Public lookups load broker secrets only after finding an active session.
        return DigitalTwinBroker.from_project(self.settings)

    def list(self, requester):
        filters = [('open', DbOperators.EQUAL, True)]
        if not requester.is_admin:
            filters.append(('owner_id', DbOperators.EQUAL, requester.uid))
        records = self.db.query(DbCollections.DIGITAL_TWIN_SESSION, filters=filters)
        records.sort(key=lambda record: record['created_at'], reverse=True)
        return [self._view(record) for record in records]

    def physical_labs(self):
        return self.hub.list_digital_twin_labs()

    def create(self, data: DigitalTwinCreate, requester):
        # A client retry can reuse its own request ID without reusing an ended topic.
        session_id = (
            hashlib.sha256(f'{self.project}:{requester.uid}:{data.request_id}'.encode()).hexdigest()[:32]
            if data.request_id else uuid4().hex
        )
        session = self._session_document(session_id)
        parameters = {
            'name': data.name,
            'unit_id': data.unit_id,
            'duration_hours': data.duration_hours,
            'physical_lab_id': data.physical_lab_id,
        }
        physical_lab = None
        if data.physical_lab_id:
            physical_lab = next((lab for lab in self.physical_labs() if lab.id == data.physical_lab_id), None)
            if physical_lab is None:
                raise NotFound('This physical lab is unavailable for digital twin sessions on this site')
        now = self.clock()

        def reserve(transaction, scan_start, scan_limit):
            if self.settings and self.settings.read(transaction).get('revision') != self.broker.settings_revision:
                raise Conflict('Digital twin settings changed. Start the session again.')
            existing = self._read(session, transaction)
            if existing:
                self._require_owner(existing, requester)
                if not existing['open'] or any(existing.get(key) != value for key, value in parameters.items()):
                    raise Conflict('The request ID has already been used for a digital twin session')
                return existing

            expires_at = now + data.duration_hours * 3600
            unit_connection_id = None
            unit_claim = None
            if data.unit_id:
                unit_connection_id, unit_expiry = self._hybrid_connection(data.unit_id, requester, now, transaction)
                expires_at = min(expires_at, unit_expiry)
                unit_claim = self.numbers.twin_claim(f'unit-{data.unit_id}')
                prior_session = self._read(unit_claim, transaction).get('session_id')
                if (self._read(self.numbers.twin_claim(unit_connection_id), transaction)
                        or (prior_session and self._read(self._session_document(prior_session), transaction).get('open'))):
                    raise Conflict('This connected lab already has a digital twin session')

            if physical_lab:
                connection_id = physical_lab.mqtt_topic_id
                if self._read(self.numbers.twin_claim(connection_id), transaction):
                    raise Conflict('The MQTT topic ID is already in use. End the existing digital twin session first.')
                endpoint = self._document(DbCollections.WIREGUARD_ENDPOINT, connection_id)
                if self._read(endpoint, transaction):
                    raise Conflict('The MQTT topic ID is still assigned to an existing WireGuard endpoint.')
                topic_root = f'agoge/twin/physical/{connection_id}'
            else:
                connection_id = unit_connection_id or self.numbers.scan_from(transaction, scan_start, scan_limit)
                if not connection_id:
                    return None
                topic_root = f'agoge/twin/{self.project}/{session_id}'

            record = {
                **parameters,
                'id': session_id,
                'connection_id': connection_id,
                'owner_id': requester.uid,
                'owner_email': requester.email.lower(),
                'viewer_emails': [],  # Older instructor clients expect this response field.
                'created_at': now,
                'expires_at': expires_at,
                'broker_url': self.broker.broker_url,
                'topic_root': topic_root,
                'open': True,
                'status': 'provisioning',
                'broker_provisioning_attempted': False,
            }
            if physical_lab:
                record['physical_lab_name'] = physical_lab.name
            if unit_claim is not None:
                record['unit_connection_id'] = unit_connection_id
                transaction.set(unit_claim, {'session_id': session_id})
            transaction.set(session, record)
            transaction.set(self.numbers.twin_claim(connection_id), {'session_id': session_id})
            return record

        remaining = MAX_LAB_CONNECTION_NUMBER - MIN_LAB_CONNECTION_NUMBER + 1
        if physical_lab or data.unit_id:
            self.db.transaction(reserve, None, 0)
            return self.retry(session_id, requester)
        scan_start = self.numbers.random_start()
        while remaining:
            scan_limit = min(remaining, NUMBER_SCAN_SIZE)
            if self.db.transaction(reserve, scan_start, scan_limit) is not None:
                return self.retry(session_id, requester)
            remaining -= scan_limit
            scan_start = self.numbers.wrap(scan_start + scan_limit)
        raise Conflict('Every Lab Connection ID is in use')

    def retry(self, session_id, requester):
        token, record = self._start_operation(session_id, requester, ending=False)
        if token is None:
            return self._view(record)
        try:
            self._require_matching_broker(record)
            self.mqtt_hub.acquire(session_id, record['expires_at'])
            self._mark_broker_attempt(session_id, token)
            self.broker.provision(session_id, record['topic_root'])
        except Exception:
            self._finish_operation(session_id, token, complete=False, ending=False)
            raise
        return self._view(self._finish_operation(session_id, token, complete=True, ending=False))

    def end(self, session_id, requester=None, *, wake_broker=None):
        token, record = self._start_operation(session_id, requester, ending=True)
        if token is None:
            return
        try:
            # Sessions created before the marker may have provisioned accounts.
            if record.get('broker_provisioning_attempted', True):
                self._require_matching_broker(record)
                if wake_broker is None:
                    self._acquire_for_site_action(f'end:{session_id}')
                else:
                    wake_broker()
                if record.get('physical_lab_id'):
                    self.broker.revoke(session_id, viewers_only=True)
                else:
                    self.broker.revoke(session_id)
        except Exception:
            self._finish_operation(session_id, token, complete=False, ending=True)
            raise
        self._finish_operation(session_id, token, complete=True, ending=True)

    def publisher(self, session_id, requester):
        record = self._session(session_id)
        self._require_owner(record, requester)
        if record.get('physical_lab_id'):
            raise BadRequest('This physical lab uses a permanent publisher configured by the lab operator')
        return self._credentials(record, 'publisher')

    def join(self, connection_id, device_id=None):
        alias = lookup_connection(self.db, self.numbers, connection_id, self.clock())
        if not alias:
            raise NotFound('Digital twin session is unavailable')
        record = self._session(alias['session_id'])
        credentials = self._credentials(record, 'subscriber')
        if device_id is None:
            return credentials
        return DigitalTwinViewerCredentials(
            **credentials.model_dump(),
            session_id=record['id'],
            client_id=self._headset_client_id(record['id'], device_id),
            receipt_token=self.broker.receipt_token(self.project, record['id'], device_id),
        )

    def report_headset(self, session_id, receipt_token, data: DigitalTwinHeadsetReport):
        session = self._session_document(session_id)
        client_id = self._headset_client_id(session_id, data.device_id)

        def report(transaction):
            record = self._read(session, transaction)
            now = self.clock()
            self._require_active(record, now, transaction)
            expected = self.broker.receipt_token(self.project, session_id, data.device_id)
            if not hmac.compare_digest(receipt_token.encode(), expected.encode()):
                raise Unauthorized('Invalid headset receipt token')
            self._require_matching_broker(record)
            reports = dict(record.get('headset_reports', {}))
            previous = reports.get(client_id, {})
            if not previous:
                self._admit_headset(reports, now)

            connected = data.state != 'disconnected'
            last_received = previous.get('received_at')
            if data.state == 'received' and (
                last_received is None or now - last_received >= HEADSET_REPORT_INTERVAL_SECONDS
            ):
                last_received = now
            if (
                connected == previous.get('connected') and last_received == previous.get('received_at')
                and now - previous['reported_at'] < HEADSET_REPORT_INTERVAL_SECONDS
            ):
                return
            reports[client_id] = {
                'connected': connected, 'reported_at': now, 'received_at': last_received,
            }
            updates = {'headset_reports': reports}
            if last_received is not None and last_received > record.get('headsets_received_at', 0):
                updates['headsets_received_at'] = last_received
            transaction.set(session, updates, merge=list(updates))

        self.db.transaction(report)
        return {'reported': True}

    @staticmethod
    def _admit_headset(reports, now):
        if len(reports) < MAX_MONITORED_HEADSETS:
            return
        # Reclaim stale or disconnected devices before rejecting a new one.
        oldest = min(reports, key=lambda key: (reports[key]['connected'], reports[key]['reported_at']))
        entry = reports[oldest]
        if entry['connected'] and entry['reported_at'] > now - HEADSET_REPORT_FRESHNESS_SECONDS:
            raise Conflict('The headset reporting limit was reached for this session')
        del reports[oldest]

    def monitor(self, session_id, requester):
        record = self._session(session_id)
        self._require_owner(record, requester)
        self._require_active(record, self.clock())
        self._require_matching_broker(record)
        broker_status = 'reachable'
        telemetry_status = 'unavailable'
        publisher_count = headset_count = None
        try:
            physical_topic_id = record['connection_id'] if record.get('physical_lab_id') else None
            publisher_count, headset_count = self.broker.connection_counts(
                session_id, physical_topic_id=physical_topic_id,
            )
        except NotReady:
            broker_status = 'unavailable'
        else:
            try:
                if not record.get('observer_ready'):
                    self._prepare_observer(session_id, requester)
                observed = self.broker.sample_telemetry(session_id, record['topic_root'])
            except (Conflict, NotReady):
                pass
            else:
                telemetry_status = 'available'
                if observed:
                    self._note_observation(session_id)

        record = self._session(session_id)
        now = self.clock()
        self._require_active(record, now)
        reports = record.get('headset_reports', {})
        headsets = [
            self._headset_status(client_id, entry, now)
            for client_id, entry in sorted(reports.items())
        ]
        return DigitalTwinMonitor(
            broker_status=broker_status, telemetry_status=telemetry_status,
            checked_at=datetime.fromtimestamp(now, timezone.utc),
            publisher_connected=bool(publisher_count) if publisher_count is not None else None,
            headset_count=headset_count,
            last_published_at=self._monitor_timestamp(record.get('telemetry_observed_at')),
            last_received_at=self._monitor_timestamp(record.get('headsets_received_at')),
            headsets=headsets,
        )

    def start_broker(self):
        status = self.mqtt_hub.status()
        if status is None:
            raise NotReady('This site does not use managed MQTT power. Contact your Agoge administrator.')
        if status.broker_ready:
            return status
        return self._acquire_for_site_action('instructor-start')

    def _acquire_for_site_action(self, action):
        reference = hashlib.sha256(f'{self.project}:mqtt:{action}'.encode()).hexdigest()[:32]
        return self.mqtt_hub.acquire(reference, self.clock() + 3600)

    def _prepare_observer(self, session_id, requester):
        token, record = self._start_operation(session_id, requester, ending=False, prepare_observer=True)
        if token is None:
            return
        try:
            self._require_matching_broker(record)
            self.broker.provision_observer(session_id)
        except Exception:
            self._finish_operation(session_id, token, complete=False, ending=False)
            raise
        self._finish_operation(session_id, token, complete=True, ending=False)

    def _note_observation(self, session_id):
        session = self._session_document(session_id)
        observed_at = self.clock()

        def note(transaction):
            record = self._read(session, transaction)
            self._require_active(record, observed_at, transaction)
            if observed_at > record.get('telemetry_observed_at', 0):
                transaction.set(session, {'telemetry_observed_at': observed_at}, merge=True)

        self.db.transaction(note)

    @classmethod
    def _headset_status(cls, client_id, entry, now):
        reported, received = entry['reported_at'], entry['received_at']
        stale_before = now - HEADSET_REPORT_FRESHNESS_SECONDS
        if not entry['connected']:
            status = 'disconnected'
        elif reported < stale_before:
            status = 'quiet'
        elif received is not None and received >= stale_before:
            status = 'receiving'
        else:
            status = 'connected'
        return DigitalTwinHeadsetStatus(
            client_id=client_id, status=status, last_reported_at=datetime.fromtimestamp(reported, timezone.utc),
            last_received_at=cls._monitor_timestamp(received),
        )

    @staticmethod
    def _headset_client_id(session_id, device_id):
        return 'agoge-vr-' + hashlib.sha256(f'{session_id}:{device_id}'.encode()).hexdigest()[:24]

    @staticmethod
    def _monitor_timestamp(value):
        return datetime.fromtimestamp(value, timezone.utc) if value is not None else None

    def cleanup(self):
        records = self.db.query(DbCollections.DIGITAL_TWIN_SESSION, filters=[('open', DbOperators.EQUAL, True)])
        now = self.clock()
        candidates = [
            record for record in records
            if record['status'] == 'ending' or record['expires_at'] <= now
            or not self._cloud_connection_available(record, now)
        ]
        candidates.sort(key=lambda record: record['expires_at'])
        revoked = 0
        failed = 0
        wake_attempted = False
        wake_error = None

        def wake_broker():
            nonlocal wake_attempted, wake_error
            if not wake_attempted:
                wake_attempted = True
                try:
                    self._acquire_for_site_action('cleanup')
                except NotReady as error:
                    wake_error = error
            if wake_error:
                raise wake_error

        for record in candidates[:CLEANUP_BATCH_SIZE]:
            try:
                self.end(record['id'], wake_broker=wake_broker)
                revoked += 1
            except (Conflict, NotReady):
                failed += 1
        return {'revoked': revoked, 'pending': len(candidates) - revoked, 'failed': failed}

    def _hybrid_connection(self, unit_id, requester, now, transaction):
        unit = self._read(self._document(DbCollections.UNIT, unit_id), transaction)
        if not unit:
            raise NotFound('Lab not found')
        UnitAccess.require_instructor(unit, requester)
        expires = (unit.get('workspace_settings') or {}).get('expires')
        connection_id = (unit.get('wireguard_endpoint') or {}).get('id')
        if not self._live_unit(unit, now):
            raise Conflict('The cloud lab has expired or is being deleted')
        if not isinstance(connection_id, str) or not re.fullmatch(LAB_CONNECTION_NUMBER_PATTERN, connection_id):
            raise BadRequest('Select a cloud lab that has a WireGuard connection')
        endpoint = self._read(self._document(DbCollections.WIREGUARD_ENDPOINT, connection_id), transaction)
        if not self._live_endpoint(endpoint, unit_id):
            raise Conflict('The WireGuard connection is unavailable')
        return connection_id, expires

    @staticmethod
    def _live_endpoint(endpoint, unit_id):
        return (endpoint.get('unit_id') == unit_id and
                endpoint.get('status') in {'reserved', 'active', 'error'})

    @staticmethod
    def _live_unit(unit, now):
        expires = (unit.get('workspace_settings') or {}).get('expires')
        return (
            type(expires) in (int, float) and math.isfinite(expires) and expires > now
            and unit.get('state') not in UNAVAILABLE_UNIT_STATES
        )

    def _cloud_connection_available(self, record, now, transaction=None):
        unit_id = record.get('unit_id')
        if not unit_id:
            return True
        unit = self._read(self._document(DbCollections.UNIT, unit_id), transaction)
        if not self._live_unit(unit, now):
            return False
        endpoint_id = record.get('unit_connection_id', record['connection_id'])
        endpoint = self._read(self._document(DbCollections.WIREGUARD_ENDPOINT, endpoint_id), transaction)
        return self._live_endpoint(endpoint, unit_id)

    def _start_operation(self, session_id, requester, *, ending, prepare_observer=False):
        session = self._session_document(session_id)
        token = uuid4().hex

        def acquire(transaction):
            record = self._read(session, transaction)
            if not record:
                raise NotFound('Digital twin session is unavailable')
            if requester is not None:
                self._require_owner(record, requester)
            if ending and not record['open']:
                return None, record

            now = self.clock()
            if record.get('operation_until', 0) > now:
                raise Conflict('A digital twin operation is in progress. Try again shortly.')
            if not ending:
                if not self._usable(record, now, transaction):
                    raise Conflict('The digital twin session has ended or expired')
                if record['status'] == 'active' and (not prepare_observer or record.get('observer_ready')):
                    return None, record
            updates = {'operation_token': token, 'operation_until': now + BROKER_OPERATION_SECONDS}
            if ending:
                updates['status'] = 'ending'
            transaction.set(session, updates, merge=True)
            return token, {**record, **updates}

        return self.db.transaction(acquire)

    def _finish_operation(self, session_id, token, *, complete, ending):
        session = self._session_document(session_id)

        def finalize(transaction):
            record = self._read(session, transaction)
            if record.get('operation_token') != token:
                raise Conflict('The digital twin operation expired or was replaced')
            updates = {'operation_token': None, 'operation_until': 0}
            if complete and ending:
                alias = self.numbers.twin_claim(record['connection_id'])
                claims = [alias]
                if record.get('unit_id'):
                    claims.append(self.numbers.twin_claim(f"unit-{record['unit_id']}"))
                owned = [claim for claim in claims if self._read(claim, transaction).get('session_id') == session_id]
                for claim in owned:
                    transaction.delete(claim)
                # Preserve the request ID for retries and never recycle broker accounts.
                tombstone = {
                    'id': session_id, 'owner_id': record['owner_id'],
                    'status': 'ended', 'open': False, 'ended_at': self.clock(),
                }
                transaction.set(session, tombstone)
                return tombstone
            if complete:
                updates['status'] = 'active' if self._usable(record, self.clock(), transaction) else 'ending'
                updates['observer_ready'] = True
            transaction.set(session, updates, merge=True)
            return {**record, **updates}

        record = self.db.transaction(finalize)
        if complete and not ending and record['status'] != 'active':
            raise Conflict('The digital twin expired while connecting to the broker')
        return record

    def _mark_broker_attempt(self, session_id, token):
        session = self._session_document(session_id)

        def mark(transaction):
            record = self._read(session, transaction)
            if record.get('operation_token') != token:
                raise Conflict('The digital twin operation expired or was replaced')
            if not self._usable(record, self.clock(), transaction):
                raise Conflict('The digital twin expired while connecting to the broker')
            # A partial DynSec reply can still leave accounts on the broker.
            if record.get('broker_provisioning_attempted') is False:
                transaction.set(session, {'broker_provisioning_attempted': True}, merge=True)

        self.db.transaction(mark)

    def _usable(self, record, now, transaction=None):
        return (
            record['open'] and record['status'] != 'ending'
            and record['expires_at'] > now
            and self._cloud_connection_available(record, now, transaction)
        )

    def _credentials(self, record, role: MQTT_ROLE):
        self._require_active(record, self.clock())
        self._require_matching_broker(record)
        if role == 'publisher':
            if self.mqtt_hub.acquire(record['id'], record['expires_at']) is not None:
                self._require_active(self._session(record['id']), self.clock())
        else:
            status = self.mqtt_hub.status(record['id'])
            if status is not None:
                if not status.broker_ready:
                    raise NotReady('The shared MQTT broker is unavailable. Ask your instructor to check Connected Labs.')
                self._require_active(self._session(record['id']), self.clock())
        credential = self.broker.credentials(record['id'], role)
        return DigitalTwinCredentials(
            broker_url=self.broker.subscriber_url if role == 'subscriber' else self.broker.broker_url,
            topic_root=record['topic_root'],
            username=credential.username,
            password=credential.password,
            expires_at=datetime.fromtimestamp(record['expires_at'], timezone.utc),
        )

    def _require_active(self, record, now, transaction=None):
        if not record or record['status'] != 'active' or not self._usable(record, now, transaction):
            raise NotFound('Digital twin session is unavailable')

    def _require_matching_broker(self, record):
        if record['broker_url'] != self.broker.broker_url:
            raise NotReady('The digital twin broker configuration changed during the session')

    def _session(self, session_id):
        record = self._read(self._session_document(session_id))
        if not record or not record['open']:
            raise NotFound('Digital twin session is unavailable')
        return record

    def _session_document(self, session_id):
        return self._document(DbCollections.DIGITAL_TWIN_SESSION, session_id)

    def _document(self, collection, doc_id):
        return self.db.db.collection(collection.value).document(doc_id)

    @staticmethod
    def _read(document, transaction=None):
        snapshot = document.get(transaction=transaction)
        return snapshot.to_dict() if snapshot.exists else {}

    @staticmethod
    def _require_owner(record, requester):
        if not requester.is_admin and record['owner_id'] != requester.uid:
            raise Unauthorized('Only the session instructor or an administrator can access this digital twin')

    @staticmethod
    def _view(record):
        return DigitalTwinSession(
            **{key: record[key] for key in DigitalTwinSession.model_fields if key != 'expires_at' and key in record},
            expires_at=datetime.fromtimestamp(record['expires_at'], timezone.utc),
        )
