import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from shared_manager import hub_status


REPORT_TIME = 1500
BOOT_ID = '2df06bc5-fd13-4bdc-b0cc-1f962835afa3'
HANDSHAKES = {'port': 52001, 'cloud_handshake': 1400, 'physical_handshake': 1410}
ACTIVITY = {'cloud_received_bytes': 32, 'physical_received_bytes': 64}


def read_report(monkeypatch, **report_fields):
    monkeypatch.setattr(hub_status.time, 'time', lambda: REPORT_TIME)
    report = {
        'public_key': 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAE=',
        'revision': 'a' * 64,
        'refreshed_at': REPORT_TIME,
        **report_fields,
    }
    api = Mock()
    api.instances().getGuestAttributes().execute.return_value = {'queryValue': {'items': [
        {'key': 'status', 'namespace': 'agoge-hub', 'value': json.dumps(report)},
    ]}}
    target = SimpleNamespace(project='project', zone='region-a', instance='hub')
    return hub_status.read_status(target, api), report


def test_activity_and_legacy_reports_are_both_supported(monkeypatch):
    received, report = read_report(monkeypatch, boot_id=BOOT_ID, links=[HANDSHAKES | ACTIVITY])
    assert received == report
    received, report = read_report(monkeypatch, links=[HANDSHAKES])
    assert received == report


@pytest.mark.parametrize('boot_id, activity', [
    ('invalid', ACTIVITY),
    (BOOT_ID, {}),
    (BOOT_ID, ACTIVITY | {'cloud_received_bytes': -1}),
    (BOOT_ID, ACTIVITY | {'cloud_received_bytes': True}),
    (BOOT_ID, ACTIVITY | {'physical_received_bytes': 2**63}),
])
def test_malformed_activity_reports_are_unavailable(monkeypatch, boot_id, activity):
    received, _ = read_report(monkeypatch, boot_id=boot_id, links=[HANDSHAKES | activity])
    assert received == {}
