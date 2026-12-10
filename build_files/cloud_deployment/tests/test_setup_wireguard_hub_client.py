from unittest.mock import Mock

import pytest

from cloud_deployment.operations.app_install_updates import wireguard_hub_client as setup
from common.exceptions import AgogeValidationError


URL = 'https://agoge-hub-controller-123456789.us-central1.run.app'
ARGUMENTS = ['--project', 'school-tenant', '--controller-url', URL]


@pytest.fixture
def settings(monkeypatch):
    auth = Mock()
    auth.load_configurations.return_value = {'School': {'project_id': 'school-tenant'}}
    ref = Mock()
    monkeypatch.setattr(setup, 'GcloudEnvironmentManager', Mock(return_value=auth))
    monkeypatch.setattr(setup, 'settings_ref', ref)
    return ref


def test_registers_the_selected_tenant_and_is_idempotent(settings):
    document = settings.return_value
    document.get.return_value.to_dict.side_effect = [None, {'controller_url': URL}]
    setup.cli(ARGUMENTS)
    setup.cli(ARGUMENTS)
    settings.assert_called_with('school-tenant')
    document.set.assert_called_once_with({'controller_url': URL}, merge=True)


def test_refuses_to_replace_a_live_tenant_controller(settings):
    settings.return_value.get.return_value.to_dict.return_value = {'controller_url': URL.replace('123', '234')}
    with pytest.raises(AgogeValidationError, match='Drain hub labs'):
        setup.cli(ARGUMENTS)
    settings.return_value.set.assert_not_called()


def test_unregistered_tenant_never_gets_a_controller(settings):
    with pytest.raises(AgogeValidationError, match='registered'):
        setup.cli(['--project', 'unknown', '--controller-url', URL])
    settings.assert_not_called()
