import hashlib
import math
import re
import time
from datetime import datetime, timezone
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
from common.utilities.gcp.cloud_logger import LoggerNames
from core.digital_twin_broker import DigitalTwinBroker
from core.unit_access import UnitAccess


SESSION_ID_PATTERN = r'^[a-f0-9]{32}$'
BROKER_OPERATION_SECONDS = 180
NUMBER_SCAN_SIZE = 50
CLEANUP_BATCH_SIZE = 20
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
    duration_hours: int = Field(default=2, ge=1, le=24, strict=True)
    viewer_emails: list[EmailStr] = Field(default_factory=list, max_length=100)
    request_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)


class DigitalTwinJoin(BaseModel):
    model_config = ConfigDict(extra='forbid')
    connection_id: str = Field(pattern=LAB_CONNECTION_NUMBER_PATTERN)


class DigitalTwinSession(BaseModel):
    id: str
    name: str
    connection_id: str
    unit_id: str | None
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


class DigitalTwins:
    """Manage MQTT sessions separately from the WireGuard and cloud-build lifecycles."""

    def __init__(self, env_dict, broker=None, db=None, clock=time.time):
        self.project = env_dict.get('project', '')
        if not isinstance(self.project, str) or not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', self.project):
            raise NotReady('Digital twin requires a configured GCP project')
        self.broker = broker if broker is not None else DigitalTwinBroker.from_environment()
        if db is None:
            from common.document_database.factory import DocumentDatabaseFactory
            db = DocumentDatabaseFactory.create_db_object(
                DatabaseTypes.firestore, project_id=self.project,
                database_name=DATABASE_NAME, log_name=LoggerNames.API,
            )
        self.db = db
        self.clock = clock
        self.numbers = LabConnectionNumberPool(self.db.db)

    def list(self, requester):
        filters = [('open', DbOperators.EQUAL, True)]
        if not requester.is_admin:
            filters.append(('owner_id', DbOperators.EQUAL, requester.uid))
        records = self.db.query(DbCollections.DIGITAL_TWIN_SESSION, filters=filters)
        records.sort(key=lambda record: record['created_at'], reverse=True)
        return [self._view(record) for record in records]

    def create(self, data: DigitalTwinCreate, requester):
        # A client retry can reuse its own request ID without reusing an ended topic.
        session_id = (
            hashlib.sha256(f'{self.project}:{requester.uid}:{data.request_id}'.encode()).hexdigest()[:32]
            if data.request_id else uuid4().hex
        )
        session = self._session_document(session_id)
        viewers = sorted({str(email).lower() for email in data.viewer_emails})
        parameters = {
            'name': data.name,
            'unit_id': data.unit_id,
            'duration_hours': data.duration_hours,
            'viewer_emails': viewers,
        }
        now = self.clock()

        def reserve(transaction, scan_limit):
            existing = self._read(session, transaction)
            if existing:
                self._require_owner(existing, requester)
                if not existing['open'] or any(existing.get(key) != value for key, value in parameters.items()):
                    raise Conflict('The request ID has already been used for a digital twin session')
                return existing

            expires_at = now + data.duration_hours * 3600
            if data.unit_id:
                connection_id, unit_expiry = self._hybrid_connection(data.unit_id, requester, now, transaction)
                expires_at = min(expires_at, unit_expiry)
                if self._read(self.numbers.twin_claim(connection_id), transaction):
                    raise Conflict('This connected lab already has a digital twin session')
            else:
                connection_id = self.numbers.scan(transaction, scan_limit)
                if not connection_id:
                    return None

            record = {
                **parameters,
                'id': session_id,
                'connection_id': connection_id,
                'owner_id': requester.uid,
                'owner_email': requester.email.lower(),
                'created_at': now,
                'expires_at': expires_at,
                'broker_url': self.broker.broker_url,
                'topic_root': f'agoge/twin/{self.project}/{session_id}',
                'open': True,
                'status': 'provisioning',
            }
            transaction.set(session, record)
            transaction.set(self.numbers.twin_claim(connection_id), {'session_id': session_id})
            return record

        remaining = MAX_LAB_CONNECTION_NUMBER - MIN_LAB_CONNECTION_NUMBER + 1
        while remaining:
            scan_limit = min(remaining, NUMBER_SCAN_SIZE)
            if self.db.transaction(reserve, scan_limit) is not None:
                return self.retry(session_id, requester)
            remaining -= scan_limit
        raise Conflict('Every Lab Connection ID is in use')

    def retry(self, session_id, requester):
        token, record = self._start_operation(session_id, requester, ending=False)
        if token is None:
            return self._view(record)
        try:
            self._require_matching_broker(record)
            self.broker.provision(session_id, record['topic_root'])
        except Exception:
            self._finish_operation(session_id, token, complete=False, ending=False)
            raise
        return self._view(self._finish_operation(session_id, token, complete=True, ending=False))

    def end(self, session_id, requester=None):
        token, record = self._start_operation(session_id, requester, ending=True)
        if token is None:
            return
        try:
            self._require_matching_broker(record)
            self.broker.revoke(session_id)
        except Exception:
            self._finish_operation(session_id, token, complete=False, ending=True)
            raise
        self._finish_operation(session_id, token, complete=True, ending=True)

    def publisher(self, session_id, requester):
        record = self._session(session_id)
        self._require_owner(record, requester)
        return self._credentials(record, 'publisher')

    def join(self, connection_id, email):
        alias = self._read(self.numbers.twin_claim(connection_id))
        if not alias:
            raise NotFound('Digital twin session is unavailable')
        record = self._session(alias['session_id'])
        if email.lower() not in {record.get('owner_email'), *record.get('viewer_emails', [])}:
            # A numerically guessed ID must not disclose whether another session exists.
            raise NotFound('Digital twin session is unavailable')
        return self._credentials(record, 'subscriber')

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
        for record in candidates[:CLEANUP_BATCH_SIZE]:
            try:
                self.end(record['id'])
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
        endpoint = self._read(self._document(DbCollections.WIREGUARD_ENDPOINT, record['connection_id']), transaction)
        return self._live_endpoint(endpoint, unit_id)

    def _start_operation(self, session_id, requester, *, ending):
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
                if record['status'] == 'active':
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
                alias_owner = self._read(alias, transaction)
                if alias_owner.get('session_id') == session_id:
                    transaction.delete(alias)
                # Keep an identifier tombstone for idempotent retries and prevent
                # a stale publisher from ever targeting a recycled MQTT topic.
                tombstone = {
                    'id': session_id, 'owner_id': record['owner_id'],
                    'status': 'ended', 'open': False, 'ended_at': self.clock(),
                }
                transaction.set(session, tombstone)
                return tombstone
            if complete:
                updates['status'] = 'active' if self._usable(record, self.clock(), transaction) else 'ending'
            transaction.set(session, updates, merge=True)
            return {**record, **updates}

        record = self.db.transaction(finalize)
        if complete and not ending and record['status'] != 'active':
            raise Conflict('The digital twin expired while connecting to the broker')
        return record

    def _usable(self, record, now, transaction=None):
        return (
            record['open'] and record['status'] != 'ending'
            and record['expires_at'] > now
            and self._cloud_connection_available(record, now, transaction)
        )

    def _credentials(self, record, role: MQTT_ROLE):
        if record['status'] != 'active' or not self._usable(record, self.clock()):
            raise NotFound('Digital twin session is unavailable')
        self._require_matching_broker(record)
        credential = self.broker.credentials(record['id'], role)
        return DigitalTwinCredentials(
            broker_url=self.broker.subscriber_url if role == 'subscriber' else self.broker.broker_url,
            topic_root=record['topic_root'],
            username=credential.username,
            password=credential.password,
            expires_at=datetime.fromtimestamp(record['expires_at'], timezone.utc),
        )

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
            **{key: record[key] for key in DigitalTwinSession.model_fields if key != 'expires_at'},
            expires_at=datetime.fromtimestamp(record['expires_at'], timezone.utc),
        )
