"""Publish shared image templates and lab catalog entries to a registered tenant."""

from copy import deepcopy
import re

from google.api_core.exceptions import Aborted, AlreadyExists, Forbidden, NotFound
from google.cloud import firestore

DATABASE = "agoge-v1"
SELECTION_LIMIT = 100
PROJECT_ID = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
DOCUMENT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
COMPUTE_NAME = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
IMAGE_REF = re.compile(
    r"(?:https://(?:www\.googleapis\.com|compute\.googleapis\.com)/compute/v1/)?"
    r"(projects/[a-z0-9][a-z0-9.:-]*/global/images/(?:family/)?[a-z0-9][a-z0-9-]*)"
)
IMAGE_RUNTIME_FIELDS = {
    "can_edit_shared", "can_recheck_image", "dns_record", "image_operation",
    "in_use_by", "is_shared", "nested_build", "source_project", "state_timestamp", "zone",
}


class DistributionError(ValueError):
    """A distribution error whose message can safely be displayed to an administrator."""


def _db(project):
    return firestore.Client(project=project, database=DATABASE)


def _valid_doc_id(value):
    return isinstance(value, str) and DOCUMENT_ID.fullmatch(value) is not None


def _image_ref(value):
    match = IMAGE_REF.fullmatch(value.strip()) if isinstance(value, str) else None
    return match.group(1) if match else None


def _published_source(record, project):
    """Resolve concrete checked-in images, including legacy boot disk records."""
    if (type(record.get("status")) not in (int, str) or record["status"] not in (0, "0")
            or not _valid_doc_id(record.get("name"))):
        return None
    operation = record.get("image_operation") or {}
    if operation.get("action") in ("check_in", "delete") and operation.get("phase") != "failed":
        return None
    if record.get("state") in (12, 13):
        return None
    if record.get("nested") and (record.get("nested_build") or {}).get("phase") != "finalized":
        return None
    name = record.get("image")
    boot_refs = (
        (disk.get("initializeParams") or {}).get("sourceImage")
        for disk in record.get("disks") or []
        if isinstance(disk, dict) and disk.get("boot")
    )
    for value in (record.get("self_link"), record.get("image"), *boot_refs):
        if source := _image_ref(value):
            if "/images/family/" in source:
                return None
            basename = source.rsplit("/", 1)[-1]
            if record.get("image_exists") is False and basename not in {
                name if isinstance(name, str) else "",
                f"image-{record['name']}",
            }:
                return None
            return source
    if record.get("image_exists") is True and isinstance(name, str) and COMPUTE_NAME.fullmatch(name):
        return f"projects/{project}/global/images/{name}"
    return None


def _published_image(record, source):
    # Never copy checkout ownership or state from the source site.
    data = {key: value for key, value in record.items() if key not in IMAGE_RUNTIME_FIELDS}
    data.update(self_link=f"https://www.googleapis.com/compute/v1/{source}",
                image=source.rsplit("/", 1)[-1], status=0, state=0,
                dns_record=None, in_use_by=None)
    if data.get("nested"):
        data["nested_build"] = {"phase": "finalized", "guests": record["nested_build"].get("guests", {})}
    return data


class CatalogDistribution:
    def __init__(self, project, *, allowed_sites=()):
        self.project = project
        self.allowed_sites = frozenset(allowed_sites)

    def options(self):
        try:
            source = _db(self.project)
            sites = [
                {"id": snapshot.id, "name": record.get("tenant_name") or snapshot.id}
                for snapshot in source.collection("project-info").select(["project_name", "tenant_name"]).stream()
                if (record := snapshot.to_dict()).get("project_name") == snapshot.id
                and PROJECT_ID.fullmatch(snapshot.id) and snapshot.id != self.project
                and snapshot.id in self.allowed_sites
            ]
            images = [
                {"id": snapshot.id, "name": record["name"]}
                for snapshot in source.collection("image").select(
                    ["name", "status", "image", "image_exists", "self_link", "disks", "state",
                     "nested_build.phase", "nested.parent_os", "image_operation.action", "image_operation.phase"]
                ).stream()
                if _valid_doc_id(snapshot.id) and _published_source(record := snapshot.to_dict(), self.project)
            ]
            labs = [
                {"id": snapshot.id, "name": (snapshot.to_dict().get("summary") or {}).get("name") or snapshot.id}
                for snapshot in source.collection("catalog").select(["summary.name"]).stream()
                if _valid_doc_id(snapshot.id)
            ]
        except (Forbidden, NotFound):
            raise DistributionError("Shared registry and catalog access is unavailable. "
                                    "Check the hub’s Firestore permissions.") from None
        return {
            collection: sorted(entries, key=lambda entry: (str(entry["name"]).casefold(), entry["id"]))
            for collection, entries in (("sites", sites), ("images", images), ("labs", labs))
        }

    def copy(self, site_id, *, image_ids, lab_ids):
        if (not isinstance(site_id, str) or not PROJECT_ID.fullmatch(site_id)
                or site_id == self.project or site_id not in self.allowed_sites):
            raise DistributionError("Choose a registered child site with catalog distribution enabled.")
        image_ids, lab_ids = list(image_ids), list(lab_ids)
        selection = image_ids + lab_ids
        if not selection or len(selection) > SELECTION_LIMIT or not all(map(_valid_doc_id, selection)):
            raise DistributionError(f"Choose between 1 and {SELECTION_LIMIT} shared images or lab templates.")

        try:
            source = _db(self.project)
            tenant = source.collection("project-info").document(site_id).get()
            if not tenant.exists or tenant.to_dict().get("project_name") != site_id:
                raise DistributionError("Choose a registered child site.")
            records = self._prepare(source, image_ids, lab_ids)
        except (Forbidden, NotFound):
            raise DistributionError("Shared registry and catalog access is unavailable. "
                                    "Check the hub’s Firestore permissions.") from None
        if len(records) > SELECTION_LIMIT:
            raise DistributionError(f"Choose fewer items. A copy can include at most {SELECTION_LIMIT} "
                                    "documents including required images.")
        try:
            destination = _db(site_id)
            # Keep the SDK's transaction retry state local to each request.
            publish = firestore.transactional(self._publish)
            return publish(destination.transaction(), destination, records)
        except (Forbidden, NotFound):
            raise DistributionError(f"Catalog writes are unavailable for {site_id}. "
                                    "Check the site’s Firestore database and the hub’s permissions.") from None
        except AlreadyExists:
            raise DistributionError("The child catalog changed during the copy. Refresh and try again.") from None
        except ValueError as error:
            if not isinstance(error.__cause__, Aborted):
                raise
            raise DistributionError("The child catalog changed during the copy. Refresh and try again.") from None

    def _prepare(self, source, image_ids, lab_ids):
        records = {}
        looked_up = {}

        def get_image(doc_id):
            if doc_id not in looked_up:
                looked_up[doc_id] = source.collection("image").document(doc_id).get().to_dict()
            return looked_up[doc_id]

        def include_image(doc_id, image):
            if not image or not (reference := _published_source(image, self.project)):
                raise DistributionError(f"Shared image {doc_id} needs a checked-in Compute image before it can be copied.")
            target = ("image", image["name"])
            data = _published_image(image, reference)
            if target in records and records[target] != data:
                raise DistributionError(f"Multiple source images use the template name {image['name']}.")
            records[target] = data
            return reference

        def add_server_image(image):
            explicit_ref = _image_ref(image)
            if explicit_ref and "/images/family/" in explicit_ref:
                return image
            name = explicit_ref.rsplit("/", 1)[-1] if explicit_ref else image
            if not _valid_doc_id(name):
                return image
            # Server specs may use the Firestore ID or the "image-" Compute name.
            alias = name.removeprefix("image-") if name.startswith("image-") else f"image-{name}"
            ids = [candidate for candidate in (name, alias) if _valid_doc_id(candidate)]
            for candidate in ids:
                if (record := get_image(candidate)) and (
                    explicit_ref is None or _published_source(record, self.project) == explicit_ref
                ):
                    return include_image(candidate, record)
            if explicit_ref is None and name.startswith("image-"):
                raise DistributionError(f"Lab template needs shared image {name}, which is missing from the hub catalog.")
            return image

        for doc_id in dict.fromkeys(image_ids):
            include_image(doc_id, get_image(doc_id))
        for doc_id in dict.fromkeys(lab_ids):
            record = source.collection("catalog").document(doc_id).get().to_dict()
            if record is None:
                raise DistributionError(f"Shared lab template {doc_id} is no longer available.")
            spec = deepcopy(record)
            spec["id"] = doc_id
            # Firebase user IDs are local to their source project. The child’s
            # administrators can edit the distributed template.
            spec.pop("catalog_owner_uid", None)
            spec["instructor_id"] = []
            for server in spec.get("servers") or []:
                if isinstance(server, dict) and isinstance(server.get("image"), str):
                    server["image"] = add_server_image(server["image"])
            if student := spec.get("student_image"):
                if not _valid_doc_id(student):
                    raise DistributionError(f"Shared lab template {doc_id} has an invalid student image.")
                image = get_image(student)
                include_image(student, image)
                spec["student_image"] = image["name"]
            records["catalog", doc_id] = spec
        return records

    @staticmethod
    def _publish(transaction, destination, records):
        result = {"images": 0, "labs": 0, "unchanged": 0}
        creates = []
        for (collection, doc_id), record in records.items():
            ref = destination.collection(collection).document(doc_id)
            current = ref.get(transaction=transaction)
            if current.exists:
                if current.to_dict() != record:
                    raise DistributionError(f"The child site already has a different {collection} entry "
                                            f"named {doc_id}. Resolve the conflict before copying.")
                result["unchanged"] += 1
                continue
            creates.append((ref, record))
            result["images" if collection == "image" else "labs"] += 1
        # Firestore transactions require all reads to precede every write.
        for ref, record in creates:
            transaction.create(ref, record)
        return result
