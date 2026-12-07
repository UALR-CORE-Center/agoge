from datetime import datetime, timedelta, timezone

from common.constants.states import ImageStatus, ServerStates
from common.exceptions import Conflict

# A cleanup worker has a maximum 540-second invocation. After this window a
# delayed message must never remove the VM from a new edit session.
IMAGE_CLEANUP_WINDOW = timedelta(minutes=10)


def current_image_cleanup(operation: dict) -> bool:
    if operation.get('action') != 'check_in' or operation.get('phase') != 'cleaning_up':
        return False
    try:
        updated_at = datetime.fromisoformat(operation['updated_at'])
        return datetime.now(timezone.utc) - updated_at < IMAGE_CLEANUP_WINDOW
    except (KeyError, TypeError, ValueError):
        return False


LEGACY_IMAGE_FAILURE_MESSAGES = (
    'Agoge could not create the replacement image. Try checking in again.',
    'Agoge could not verify the replacement image. Try checking in again.',
)


def can_recheck_image(image: dict) -> bool:
    operation = image.get('image_operation') or {}
    if (image.get('status') != ImageStatus.CHECKED_OUT.value or image.get('state') != ServerStates.STOPPED.value
            or operation.get('action') != 'check_in'):
        return False
    phase = operation.get('phase')
    if phase == 'waiting_for_image':
        return True
    if phase == 'failed':
        return bool(operation.get('snapshot_id') or operation.get('legacy_attempt_at')
                    or operation.get('message') in LEGACY_IMAGE_FAILURE_MESSAGES)
    if phase not in ('imaging', 'verifying'):
        return False
    return stale_image_operation(operation)


def stale_image_operation(operation: dict) -> bool:
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(operation['updated_at']) >= IMAGE_CLEANUP_WINDOW
    except (KeyError, TypeError, ValueError):
        return False


def require_image_check_in_idle(image: dict) -> None:
    operation = image.get('image_operation') or {}
    if operation.get('action') == 'check_in' and operation.get('phase') in (
            'imaging', 'verifying', 'waiting_for_image'):
        raise Conflict('Agoge is checking in this server image. Wait for check-in or recheck its status.')
