"""Resolve a checked-in Agoge image for the managed cloud connection topology."""
import re

from common.constants.database import DbCollections
from common.exceptions import BadRequest
from common.services.student_image_profile import student_image_profile
from common.utilities.gcp.compute.compute_image import ComputeImageAPI
from common.utilities.gcp.compute.image_ownership import image_source


def student_image_boot_source(env_dict: dict, db, image_name: str | None) -> tuple[str, list[dict]]:
    """Check display eligibility and return the ready AMD64 boot source."""
    if not isinstance(image_name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", image_name):
        raise BadRequest("Choose a registered student server image")
    image = db.get(collection_name=DbCollections.IMAGE, doc_id=image_name)
    if not image:
        raise BadRequest(f"Student image '{image_name}' is unavailable. Register a Windows or Linux student image in Server Manager first.")
    connections, reasons = student_image_profile({**image, 'name': image_name}, env_dict['project'])
    if reasons:
        raise BadRequest('Student image is not eligible: ' + '; '.join(reasons))
    try:
        reference = image_source(image)
        explicit = re.search(r'(?:^|/)projects/([^/]+)/global/images/([^/]+)$', reference)
        resource = explicit.group(2) if explicit else image.get('image') or image_name
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,62}', resource):
            raise ValueError('The registered image has no concrete boot source')
        source = ComputeImageAPI(project=env_dict['project'], region=env_dict['region'],
                                 zone=env_dict['zone']).get(
            resource=resource, project=explicit.group(1) if explicit else env_dict['project'],
            fallback_to_shared=True)
    except Exception:
        raise BadRequest('The student boot image cannot be read in GCP; check its image name and runtime access') from None
    if str(source.status).upper() != 'READY' or str(source.architecture).upper() != 'X86_64':
        raise BadRequest('The student image must be a ready AMD64 image for the E2 workstations')
    return source.self_link, connections
