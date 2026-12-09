from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from google.api_core.exceptions import Forbidden

from shared_manager.tenant_dashboard import (
    TenantDashboard, _cloud_run_status, _estimate_cost, _incident, _runtime_by_unit, _site_path,
)


def timestamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def test_estimate_clips_open_and_closed_runs_and_reports_priced_coverage():
    first = timestamp('2026-12-01T00:00')
    now = timestamp('2026-12-01T04:00')
    runtime = _runtime_by_unit([
        {'kind': 'run', 'unit_id': 'priced', 'started_at': '2026-11-30T22:30Z', 'ended_at': '2026-12-01T01:30Z'},
        {'kind': 'live', 'unit_id': 'priced', 'started_at': '2026-12-01T02:00Z'},
        {'kind': 'run', 'unit_id': 'unknown', 'started_at': '2026-12-01T02:00Z', 'ended_at': '2026-12-01T03:00Z'},
        {'kind': 'live', 'unit_id': 'future', 'started_at': '2026-12-01T05:00Z'},
        {'kind': 'build', 'unit_id': 'web-only', 'started_at': '2026-12-01T03:00Z'},
    ], first, now)

    assert _estimate_cost(runtime, {'priced': 0.8}) == {
        'runtime_hours': 4.5, 'priced_runtime_hours': 3.5, 'estimated_cost_usd': pytest.approx(2.8),
    }
    assert _estimate_cost(runtime, {})['estimated_cost_usd'] is None
    assert _estimate_cost({}, {})['estimated_cost_usd'] == 0.0


def test_quota_error_exposes_a_fixed_category_without_build_resources():
    at = timestamp('2026-12-01T02:00')
    assert _incident({
        'kind': 'build_failure', 'occurred_at': at.isoformat(), 'status': 'open',
        'reason': 'QUOTA_EXCEEDED', 'resource': 'private-resource', 'operation_id': 'private-operation',
    }) == {'category': 'Quota', 'occurred_at': at, 'status': 'Open'}
    assert _incident({'kind': 'build_completed', 'occurred_at': at}) is None


def test_cloud_run_readiness_requires_latest_revision_to_serve_traffic():
    service = {
        'terminalCondition': {'state': 'CONDITION_SUCCEEDED'}, 'generation': '2', 'observedGeneration': '2',
        'latestReadyRevision': 'service-2', 'latestCreatedRevision': 'service-2',
        'trafficStatuses': [{'type': 'TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST', 'percent': 100}],
    }
    assert _cloud_run_status(service) == 'Ready'
    service['trafficStatuses'][0]['revision'] = 'service-1'
    assert _cloud_run_status(service) == 'Degraded'
    service['reconciling'] = True
    assert _cloud_run_status(service) == 'Updating'


def test_registry_lists_all_tenants_excludes_hub_and_isolates_read_denials(monkeypatch):
    def snapshot(project, **fields):
        return SimpleNamespace(id=project, to_dict=lambda: {'project_name': project, **fields})

    registry = MagicMock()
    registry.collection.return_value.select.return_value.stream.return_value = [
        snapshot('shared-project', tenant_name='Hub'),
        snapshot('child-second', setup_menu_name='Site B'),
        snapshot('child-first', tenant_name='Site A', setup_menu_hidden=True, deployed_version='v1'),
    ]
    child = MagicMock()
    child.collection.return_value.where.return_value.count.return_value.get.return_value = [
        [SimpleNamespace(value=3)],
    ]
    database = Mock(side_effect=lambda project: registry if project == 'shared-project' else child)
    dashboard = TenantDashboard('shared-project', 'https://app.example.com', database=database)
    monkeypatch.setattr(dashboard, '_admin', lambda _: {'admin_email': 'admin@example.com', 'project_path': '/class-a/'})
    monkeypatch.setattr(dashboard, '_status', lambda project, _: 'Ready' if project == 'child-first' else 'Degraded')
    monkeypatch.setattr(dashboard, '_monthly_usage', Mock(side_effect=Forbidden('private cloud error')))
    monkeypatch.setattr(dashboard, '_incidents', lambda _: {'active_incidents': 0})
    sites = dashboard.list_sites()

    assert [site['project'] for site in sites] == ['child-first', 'child-second']
    assert sites[0]['version'] == 'v1'
    assert sites[0]['url'] == 'https://app.example.com/class-a/'
    assert sites[0]['status'] == 'Ready'
    assert sites[0]['admin_email'] == 'admin@example.com'
    assert sites[0]['deployed_labs'] == 3
    assert sites[0]['estimated_cost_usd'] is None
    assert sites[0]['unavailable'] == ['Runtime and cost']
    assert _site_path('//bad.example.com/evil') is None
def test_deployment_version_displays_actual_source_and_partial_versions():
    from shared_manager.tenant_dashboard import _versions

    commit = "a" * 40
    legacy = {"deployed_version": "v2025.07", "git_commit": commit}
    assert _versions(legacy) == (commit[:12], {})
    mixed = {**legacy, "component_versions": {"api": {"version": "v2027.01"}}}
    assert _versions(mixed) == ("Mixed versions", {
        "Frontend": commit[:12], "API": "v2027.01", "Cloud Function": commit[:12],
    })
