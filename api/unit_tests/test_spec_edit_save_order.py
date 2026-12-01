from unittest.mock import MagicMock, call, patch

import pytest

from common.constants.states import SpecificationStates
from common.constants.build_constants import BuildConstants
from common.constants.database import DbCollections
from common.exceptions import AgogeValidationError
from common.models.users import AgogeUser
from core.specifications.utilities.edit_manager import SpecEditManager


@pytest.fixture
def db():
    # LabSpecBase.__init__ builds CloudEnv, Firestore, and Pub/Sub clients; none may touch GCP here.
    with patch("core.specifications.utilities.lab_spec_base.CloudEnv") as cloud_env, \
            patch("core.specifications.utilities.lab_spec_base.DocumentDatabaseFactory") as db_factory, \
            patch("core.specifications.utilities.lab_spec_base.PubSubManager"), \
            patch("core.specifications.utilities.lab_spec_base.Logger"):
        cloud_env.return_value.get_env.return_value = {}
        database = MagicMock()
        db_factory.create_db_object.return_value = database
        yield database


def _manager(spec: dict, catalog: bool) -> SpecEditManager:
    manager = SpecEditManager(env_dict={})
    manager.spec = spec
    manager.catalog = catalog
    return manager


def _invalid_spec() -> dict:
    # A missing build_type is the cheapest real AgogeValidationError _validate_spec raises.
    return {"edit_id": "abcdefghij", "id": "lab-abcde", "summary": {"name": "Lab"}}


def _valid_spec() -> dict:
    # A build_type outside unit/escape-room skips the component validators, so the spec is valid with no stubs.
    return {"build_type": "not-a-unit", "edit_id": "abcdefghij", "id": "lab-abcde", "summary": {"name": "Lab"}}


@pytest.mark.parametrize("catalog", [False, True], ids=["edit-save", "catalog-publish"])
def test_invalid_spec_is_not_written(db, catalog):
    manager = _manager(_invalid_spec(), catalog=catalog)

    with pytest.raises(AgogeValidationError):
        manager.save()

    db.update.assert_not_called()
    db.delete.assert_not_called()


def test_valid_edit_save_writes_edit(db):
    manager = _manager(_valid_spec(), catalog=False)

    manager.save()

    db.update.assert_called_once_with(collection_name=manager.edit_collection, doc_id="abcdefghij", data=manager.spec)
    db.delete.assert_not_called()


def test_valid_catalog_publish_writes_catalog_then_deletes_edit(db):
    manager = _manager(_valid_spec(), catalog=True)

    manager.save()

    assert db.method_calls == [
        call.update(collection_name=manager.catalog_collection, doc_id="lab-abcde", data=manager.spec),
        call.delete(collection_name=manager.edit_collection, doc_id="abcdefghij"),
    ]
    # clean() strips edit-only keys before the catalog write.
    assert "edit_id" not in manager.spec


@pytest.mark.parametrize("copy_spec", [False, True], ids=["create", "copy"])
def test_new_catalog_draft_and_published_spec_belong_to_author(db, copy_spec):
    author = AgogeUser(uid="author", email="author@example.com", name="Author")
    manager = SpecEditManager(env_dict={})
    source = {
        **_valid_spec(),
        "catalog_owner_uid": "original",
        "instructor_id": ["original@example.com"],
    }

    if copy_spec:
        manager.create_spec_copy(source, SpecificationStates.COPY, author)
    else:
        manager.create_base_spec(author)

    draft = db.update.call_args.kwargs["data"]
    assert draft["catalog_owner_uid"] == author.uid
    assert draft["instructor_id"] == [author.email]
    assert source["catalog_owner_uid"] == "original"
    assert source["instructor_id"] == ["original@example.com"]

    manager.validated = True
    manager.catalog = True
    manager.save()

    published = db.update.call_args.kwargs["data"]
    assert published["catalog_owner_uid"] == author.uid
    assert published["instructor_id"] == [author.email]


def test_editing_existing_spec_preserves_owner_and_instructors(db):
    editor = AgogeUser(uid="admin", email="admin@example.com", name="Admin")
    source = {
        **_valid_spec(),
        "catalog_owner_uid": "original",
        "instructor_id": ["original@example.com", "coauthor@example.com"],
    }
    manager = SpecEditManager(env_dict={})
    manager.create_spec_copy(source, SpecificationStates.EDIT, editor)
    db.update.assert_called_once()
    draft = db.update.call_args.kwargs['data']
    assert db.update.call_args.kwargs['collection_name'] == DbCollections.SPECIFICATION_EDITS
    assert draft['draft_owner_uid'] == editor.uid and 'catalog_revision' in draft
    assert 'status' not in source

    manager.catalog = True
    manager.save()

    published = db.update.call_args.kwargs["data"]
    assert published["catalog_owner_uid"] == "original"
    assert published["instructor_id"] == ["original@example.com", "coauthor@example.com"]


@pytest.mark.parametrize('lab_type, unit_type, build_type, managed, topology', [
    ('solo', 'solo', 'unit', False, True),
    ('community', 'community', 'unit', False, True),
    ('connected_cloud', 'community', 'unit', True, False),
    ('digital_twin', 'solo', 'digital_twin', False, False),
    ('connected_cloud_digital_twin', 'community', 'unit', True, False),
])
def test_typed_draft_only_includes_its_relevant_configuration(db, lab_type, unit_type, build_type, managed, topology):
    author = AgogeUser(uid='author', email='author@example.com', name='Author')
    manager = SpecEditManager(env_dict={})
    manager.create_base_spec(author, BuildConstants.LabType(lab_type))
    draft = db.update.call_args.kwargs['data']
    assert (draft['lab_type'], draft['unit_type'], draft['build_type']) == (lab_type, unit_type, build_type)
    assert draft.get('managed_cloud_connection', False) == managed
    assert ('networks' in draft) == topology
    assert ('servers' in draft) == topology


def test_other_instructors_cannot_open_or_modify_owned_drafts(db):
    from common.constants.database import DbCollections
    from common.exceptions import Forbidden
    from core.specifications.lab_spec_edit import LabSpecsEdit

    draft = LabSpecsEdit.__new__(LabSpecsEdit)
    draft.db = db
    draft.collection = DbCollections.SPECIFICATION_EDITS
    db.get.return_value = {"catalog_owner_uid": "owner"}
    other = AgogeUser(uid="other", email="other@example.com")

    with pytest.raises(Forbidden):
        draft.get("abcdefghij", other)
    with pytest.raises(Forbidden):
        draft.edit("abcdefghij", {}, other)
    with pytest.raises(Forbidden):
        draft.delete_edit("abcdefghij", other)
    db.update.assert_not_called()
    db.delete.assert_not_called()


def test_catalog_owner_can_edit_in_place_and_other_instructors_can_copy(db):
    from common.constants.database import DbCollections
    from common.exceptions import Forbidden
    from core.specifications.lab_spec_edit import LabSpecsEdit

    service = LabSpecsEdit.__new__(LabSpecsEdit)
    service.db = db
    service.collection = DbCollections.SPECIFICATION_EDITS
    service.env_dict = {}
    service.logger = MagicMock()
    db.get.return_value = {**_valid_spec(), "catalog_owner_uid": "owner", "instructor_id": ["owner@example.com"]}
    owner = AgogeUser(uid="owner", email="owner@example.com", name="Owner")
    other = AgogeUser(uid="other", email="other@example.com", name="Other")

    with pytest.raises(Forbidden):
        service.process_action("lab-abcde", {"spec_action": SpecificationStates.EDIT}, other)
    db.update.assert_not_called()

    assert service.process_action("lab-abcde", {"spec_action": SpecificationStates.COPY}, other)["build_id"]
    assert service.process_action("lab-abcde", {"spec_action": SpecificationStates.EDIT}, owner)["build_id"]
