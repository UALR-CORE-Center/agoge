from datetime import datetime, timedelta, timezone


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
