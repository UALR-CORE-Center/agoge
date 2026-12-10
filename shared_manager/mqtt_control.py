"""Private power control for the shared MQTT broker."""

from datetime import datetime
import json
import math
import re
import time
from uuid import UUID, uuid4

from google.auth.exceptions import GoogleAuthError
from googleapiclient.errors import HttpError
from httplib2 import HttpLib2Error

from .hub_control import Busy, Conflict, Unavailable
from .physical_labs import validate_tenants


IDLE_SECONDS = 30 * 60
LOCK_SECONDS = 180
TRANSITION_SECONDS = 135
REPORT_MAX_AGE = 60
SESSION_ID = re.compile(r'[0-9a-f]{32}')


def _canonical_id(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _valid_report(row, started, now):
    age = row['refreshed_at']
    total = row['delivered_messages']
    return (
        row['broker_ready'] is True and type(age) is int and -10 <= now - age <= REPORT_MAX_AGE
        and type(total) is int and 0 <= total < 2**63
        and _canonical_id(row['boot_id']) and _canonical_id(row['broker_epoch'])
        and (started is None or age >= started)
    )


def _sample(previous, report, now):
    """Advance the idle clock only with fresh, correlated delivery telemetry."""
    sampled = min(report['refreshed_at'], now)
    total = report['delivered_messages']
    broker = {key: report[key] for key in ('boot_id', 'broker_epoch')}
    same_broker = all(previous.get(key) == value for key, value in broker.items())
    if same_broker and sampled <= previous['sampled_at']:
        return None
    activity = sampled
    if same_broker and previous['delivered_messages'] == total:
        activity = previous['last_activity_at']
    return dict(broker, sampled_at=sampled, delivered_messages=total, last_activity_at=activity)


class BrokerMachine:
    """Operate only the exact broker VM approved by the application hub installer."""

    def __init__(self, target, instance_id, compute, clock=time.time, sleep=time.sleep):
        if not target.configured or not re.fullmatch(r'[1-9][0-9]{0,19}', instance_id):
            raise ValueError('Configure the broker instance, zone and numeric VM ID.')
        self.instances = compute.instances()
        self.scope = dict(project=target.project, zone=target.zone, instance=target.instance)
        self.instance_id, self.clock, self.sleep = instance_id, clock, sleep

    def observe(self):
        vm = self.instances.get(**self.scope, fields='id,status,lastStartTimestamp').execute()
        if str(vm.get('id')) != self.instance_id:
            raise Unavailable('The shared MQTT VM was replaced. Register the new VM in setup.')
        status = vm['status']
        return status, self._report(vm) if status == 'RUNNING' else {}

    def _report(self, vm):
        try:
            started = vm.get('lastStartTimestamp')
            if started:
                timestamp = datetime.fromisoformat(started)
                if timestamp.tzinfo is None:
                    return {}
                started = int(timestamp.timestamp())
            result = self.instances.getGuestAttributes(**self.scope, queryPath='agoge-mqtt/status').execute()
            for item in result.get('queryValue', {}).get('items', []):
                if item.get('namespace') == 'agoge-mqtt' and item.get('key') == 'status':
                    report = json.loads(item['value'])
                    return report if _valid_report(report, started, self.clock()) else {}
        except (AttributeError, GoogleAuthError, HttpError, HttpLib2Error, KeyError, OSError,
                OverflowError, TypeError, ValueError):
            pass  # Missing and invalid telemetry never authorize a shutdown.
        return {}

    def start(self, deadline):
        requested = False
        while self.clock() < deadline:
            status, report = self.observe()
            if status == 'RUNNING' and report:
                return report
            if status == 'TERMINATED' and not requested and self.clock() < deadline:
                self.instances.start(**self.scope).execute()
                requested = True
            self.sleep(4)
        raise Unavailable('The MQTT broker did not become ready before the deadline.')

    def stop_if_idle(self, sample, deadline):
        status, report = self.observe()
        # Check again just before stopping. A delivery or broker restart
        # between the scheduler's first reading and this one cancels the stop.
        if status != 'RUNNING' or not report or any(
            report[key] != sample[key] for key in ('boot_id', 'broker_epoch', 'delivered_messages')
        ) or self.clock() >= deadline:
            return
        self.instances.stop(**self.scope).execute()
        while self.clock() < deadline:
            status, _ = self.observe()
            if status == 'TERMINATED':
                return
            self.sleep(4)
        raise Unavailable('The MQTT broker did not stop before the deadline.')


class BrokerController:
    def __init__(self, tenants, registry, machine, clock=time.time):
        self.tenants = validate_tenants(tenants)
        self.registry, self.machine, self.clock = registry, machine, clock

    def _authorize(self, email, data):
        project = data.get('project')
        if not isinstance(project, str) or not email or email != self.tenants.get(project):
            raise PermissionError()
        if 'session_id' in data and (
                not isinstance(data['session_id'], str) or not SESSION_ID.fullmatch(data['session_id'])):
            raise ValueError('Invalid MQTT session ID.')

    def status(self, email, data):
        self._authorize(email, data)
        status, report = self.machine.observe()
        return {'vm_status': status, 'broker_ready': bool(report)}

    def acquire(self, email, data):
        self._authorize(email, data)
        now = self.clock()
        expires = data['expires_at']
        if type(expires) not in (int, float) or not math.isfinite(expires) or not now < expires <= now + 86460:
            raise ValueError('Invalid MQTT session expiry.')
        self._coordinate(start=True)
        return {'vm_status': 'RUNNING', 'broker_ready': True}

    def reconcile(self):
        self._coordinate(start=False)

    def _coordinate(self, *, start):
        token = uuid4().hex
        previous = {}

        def claim(state):
            nonlocal previous
            now = self.clock()
            if state.get('owner_sub'):
                if start:
                    raise Conflict('The shared MQTT broker is checked out for maintenance.')
                return None
            if (state.get('mqtt_busy_until') or 0) > now:
                raise Busy()
            previous = state.get('mqtt_idle', {})
            return {'mqtt_busy': token, 'mqtt_busy_until': now + LOCK_SECONDS}

        if not self.registry.change(claim):
            return
        deadline = self.clock() + TRANSITION_SECONDS
        sample = None
        try:
            if start:
                report = self.machine.start(deadline)
                now = self.clock()
                sample = _sample({}, report, now)
                # Give a newly requested lab time to establish its publisher
                # and subscriber, even when the VM was already running.
                sample['last_activity_at'] = now
            else:
                _, report = self.machine.observe()
                if report:
                    now = self.clock()
                    sample = _sample(previous, report, now)
                    if sample and sample['sampled_at'] - sample['last_activity_at'] >= IDLE_SECONDS:
                        self.machine.stop_if_idle(sample, deadline)
        finally:
            def finish(state):
                if state.get('mqtt_busy') != token:
                    raise Busy()
                patch = {'mqtt_busy': None, 'mqtt_busy_until': 0}
                if sample is not None:
                    patch['mqtt_idle'] = sample
                return patch

            self.registry.change(finish)
