from copy import deepcopy
from unittest.mock import MagicMock, Mock

import pytest
from google.api_core.exceptions import Forbidden

from shared_manager import distribution

HUB = "shared-project"
CHILD = "child-project"
SOURCE = f"projects/{HUB}/global/images/image-workstation"
GATEWAY = "projects/ubuntu-os-cloud/global/images/family/ubuntu-2404-lts-amd64"


def snapshot(doc_id, record):
    return Mock(id=doc_id, exists=record is not None, to_dict=Mock(return_value=deepcopy(record)))


def database(records):
    db = Mock()

    def collection(name):
        ref = Mock()
        values = records.setdefault(name, {})
        ref.document.side_effect = lambda doc_id: Mock(
            path=(name, doc_id), get=Mock(side_effect=lambda **kwargs: snapshot(doc_id, values.get(doc_id))),
        )
        ref.select.return_value.stream.side_effect = lambda: [
            snapshot(doc_id, value) for doc_id, value in values.items()
        ]
        return ref

    db.collection.side_effect = collection
    return db


@pytest.fixture
def catalogs(monkeypatch):
    source = {
        "project-info": {
            CHILD: {"project_name": CHILD, "tenant_name": "Child site"},
            HUB: {"project_name": HUB, "tenant_name": "Hub"},
            "unapproved-site": {"project_name": "unapproved-site"},
        },
        "image": {
            "workstation": {
                "name": "workstation", "status": 0, "image": "image-workstation",
                "self_link": SOURCE, "in_use_by": "source-operator", "zone": "us-central1-c",
                "human_interaction": [{"password": "never-display-this-value"}],
            },
            "draft": {
                "name": "draft", "status": 0, "image": "image-draft", "self_link": GATEWAY,
                "image_exists": False,
            },
        },
        "catalog": {
            "sample": {
                "id": "sample", "summary": {"name": "Sample"}, "instructor_id": ["source-user-id"],
                "catalog_owner_uid": "source-user-id", "student_image": "workstation",
                "servers": [{"image": GATEWAY}, {"image": "image-workstation"}],
            },
        },
    }
    destination = {}
    hub_db, child_db = database(source), database(destination)
    connect = Mock(side_effect={HUB: hub_db, CHILD: child_db}.__getitem__)
    monkeypatch.setattr(distribution, "_db", connect)

    def transactional(function):
        def call(transaction, db, records):
            transaction.create = MagicMock()
            result = function(transaction, db, records)
            for write in transaction.create.call_args_list:
                reference, data = write.args
                collection, doc_id = reference.path
                destination[collection][doc_id] = data
            return result
        return call

    monkeypatch.setattr(distribution.firestore, "transactional", transactional)
    return distribution.CatalogDistribution(HUB, allowed_sites={CHILD}), source, destination, connect


def test_options_only_show_metadata_and_allowed_sites(catalogs):
    manager, _, _, _ = catalogs
    assert manager.options() == {
        "sites": [{"id": CHILD, "name": "Child site"}],
        "images": [{"id": "workstation", "name": "workstation"}],
        "labs": [{"id": "sample", "name": "Sample"}],
    }


def test_copy_lab_with_images_is_repeatable_and_resolves_shared_boot_reference(catalogs):
    manager, source, destination, _ = catalogs
    assert manager.copy(CHILD, image_ids=["workstation"], lab_ids=["sample"]) == {
        "images": 1, "labs": 1, "unchanged": 0,
    }
    image = destination["image"]["workstation"]
    assert image["self_link"] == f"https://www.googleapis.com/compute/v1/{SOURCE}"
    assert image["in_use_by"] is None and "zone" not in image
    assert image["human_interaction"] == source["image"]["workstation"]["human_interaction"]
    lab = destination["catalog"]["sample"]
    assert lab["servers"] == [{"image": GATEWAY}, {"image": SOURCE}]
    assert lab["instructor_id"] == [] and "catalog_owner_uid" not in lab
    assert source["catalog"]["sample"]["servers"][1]["image"] == "image-workstation"
    assert manager.copy(CHILD, image_ids=[], lab_ids=["sample"]) == {
        "images": 0, "labs": 0, "unchanged": 2,
    }


def test_conflict_prevents_image_and_lab_writes(catalogs):
    manager, _, destination, _ = catalogs
    destination["catalog"] = {"sample": {"id": "local-version"}}
    with pytest.raises(distribution.DistributionError, match="different catalog entry"):
        manager.copy(CHILD, image_ids=[], lab_ids=["sample"])
    assert destination["catalog"] == {"sample": {"id": "local-version"}}
    assert not destination["image"]


def test_old_source_document_id_resolves_to_child_template_name(catalogs):
    manager, source, destination, _ = catalogs
    source["image"]["image-workstation"] = source["image"].pop("workstation")
    source["catalog"]["sample"]["student_image"] = "image-workstation"
    manager.copy(CHILD, image_ids=[], lab_ids=["sample"])
    assert "workstation" in destination["image"]
    assert destination["catalog"]["sample"]["student_image"] == "workstation"


def test_missing_lab_image_aborts_before_reading_child_site(catalogs):
    manager, source, _, connect = catalogs
    source["image"].clear()
    with pytest.raises(distribution.DistributionError, match="missing from the hub catalog"):
        manager.copy(CHILD, image_ids=[], lab_ids=["sample"])
    connect.assert_called_once_with(HUB)


@pytest.mark.parametrize("site", [HUB, "unapproved-site", "other-site", "invalid/site"])
def test_copy_denies_unapproved_projects_before_access(catalogs, site):
    manager, _, _, connect = catalogs
    with pytest.raises(distribution.DistributionError, match="registered child site"):
        manager.copy(site, image_ids=["workstation"], lab_ids=[])
    connect.assert_not_called()


def test_permission_failure_does_not_expose_sdk_error(catalogs):
    manager, _, _, connect = catalogs
    client = Mock()
    client.collection.side_effect = Forbidden("private dependency payload")
    connect.side_effect = None
    connect.return_value = client
    with pytest.raises(distribution.DistributionError, match="Firestore permissions") as error:
        manager.options()
    assert "private dependency payload" not in str(error.value)
