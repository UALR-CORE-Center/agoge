from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud_fn_utilities.course_objects.compute.lab_server_manager import LabServerManager
from common.constants.database import DbCollections
from common.services.assessment_http_runner import ASSESSMENT_HTTP_TEST_MARKER


@pytest.fixture
def server():
    manager = object.__new__(LabServerManager)
    manager.parent_build_type = 'workout'
    manager.parent_build_id = 'abcdefghij'
    manager.server_name = 'abcdefghij-web'
    manager.server_spec = SimpleNamespace(os=None, image='image-linux-test', nics=[])
    manager.db = Mock()
    manager.db.get.return_value = {'os': 'Linux'}
    manager.assessment = SimpleNamespace(
        unit={'test': True, 'assessment_test_catalog_id': 'example#1234',
              'unit_type': 'solo', 'instructor_id': 'Teacher@example.edu'},
        workout={'student_email': 'teacher@example.edu', 'servers': [{'name': 'web'}]},
    )
    return manager


def test_installs_only_fixed_runner_with_existing_metadata_preserved(server):
    items = [{'key': 'startup-script', 'value': '#!/bin/bash\necho lab ready'},
             {'key': 'custom-key', 'value': 'untouched'}]
    server._add_assessment_http_test_runner(items)
    metadata = {item['key']: item['value'] for item in items}
    assert metadata['custom-key'] == 'untouched'
    assert metadata[ASSESSMENT_HTTP_TEST_MARKER] == '1'
    assert metadata['enable-guest-attributes'] == 'TRUE'
    assert metadata['startup-script'].startswith('#!/bin/bash\necho lab ready')
    assert 'DynamicUser=yes' in metadata['startup-script']
    assert 'IPAddressDeny=any' in metadata['startup-script']
    server.db.get.assert_called_once_with(DbCollections.IMAGE, doc_id='linux-test')


@pytest.mark.parametrize('mode', ['unmarked', 'regular', 'other_student', 'shared', 'nested', 'windows', 'community'])
def test_does_not_install_runner_outside_instructor_solo_linux_test_workout(server, mode):
    if mode == 'unmarked':
        server.assessment.unit.pop('assessment_test_catalog_id')
    elif mode == 'regular':
        server.assessment.unit['test'] = False
    elif mode == 'other_student':
        server.assessment.workout['student_email'] = 'student@example.edu'
    elif mode == 'shared':
        server.assessment.workout['servers'][0]['community_server'] = True
    elif mode == 'nested':
        server.nested_host = True
    elif mode == 'windows':
        server.server_spec.os = 'Windows'
    else:
        server.assessment.unit['unit_type'] = 'community'

    items = []
    server._add_assessment_http_test_runner(items)
    assert not items
