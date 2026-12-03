import os
from hmac import compare_digest

from fastapi import APIRouter, Depends, HTTPException, Path, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth

from common.exceptions import BadRequest, Conflict, NotFound, NotReady, Unauthorized
from common.models.response import AgogeResponse
from core.digital_twin import (
    SESSION_ID_PATTERN,
    DigitalTwinCreate,
    DigitalTwinCredentials,
    DigitalTwinHeadsetReport,
    DigitalTwinJoin,
    DigitalTwinMonitor,
    DigitalTwinSession,
    DigitalTwinViewerCredentials,
    DigitalTwins,
)
from dependencies import get_cloud_env, security, teacher_required


digital_twin_router = APIRouter(prefix='/digital-twins', tags=['digital-twins'])
cleanup_bearer = HTTPBearer(auto_error=False)
PRIVATE_HEADERS = {'Cache-Control': 'no-store'}
ERROR_CODES = {
    BadRequest: 400,
    Unauthorized: 403,
    NotFound: 404,
    Conflict: 409,
    NotReady: 503,
}


def _request(response, operation):
    response.headers.update(PRIVATE_HEADERS)
    try:
        return AgogeResponse(data=operation())
    except tuple(ERROR_CODES) as error:
        status_code = next(code for kind, code in ERROR_CODES.items() if isinstance(error, kind))
        raise HTTPException(status_code=status_code, detail=str(error), headers=PRIVATE_HEADERS) from error


def _viewer_email(credentials: HTTPAuthorizationCredentials = Security(security)):
    try:
        claims = auth.verify_id_token(credentials.credentials)
    except (ValueError, auth.InvalidIdTokenError, auth.ExpiredIdTokenError):
        raise HTTPException(status_code=401, detail='A valid Firebase ID token is required', headers=PRIVATE_HEADERS)
    if claims.get('email_verified') is not True or not claims.get('email'):
        raise HTTPException(status_code=403, detail='A verified email address is required', headers=PRIVATE_HEADERS)
    return claims['email']


def _cleanup_authorized(credentials: HTTPAuthorizationCredentials | None = Security(cleanup_bearer)):
    expected = os.environ.get('AGOGE_MQTT_CLEANUP_TOKEN')
    if not expected:
        raise HTTPException(status_code=404, detail='Digital twin cleanup is unavailable', headers=PRIVATE_HEADERS)
    if not credentials or not compare_digest(credentials.credentials.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail='Cleanup credentials are required', headers=PRIVATE_HEADERS)


@digital_twin_router.get('/config/', dependencies=[Depends(teacher_required)])
def digital_twin_config(response: Response, env_dict: dict = Depends(get_cloud_env)):
    def configuration():
        try:
            DigitalTwins(env_dict)
        except NotReady:
            return {'enabled': False}
        return {'enabled': True}

    return _request(response, configuration)


@digital_twin_router.get('/')
def list_digital_twins(response: Response, env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required)):
    def list_sessions():
        try:
            service = DigitalTwins(env_dict)
        except NotReady:
            return {'sessions': [], 'enabled': False}
        return {'sessions': service.list(requester), 'enabled': True}

    return _request(response, list_sessions)


@digital_twin_router.post('/', status_code=201, response_model=AgogeResponse[DigitalTwinSession])
def create_digital_twin(
    data: DigitalTwinCreate, response: Response,
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    return _request(response, lambda: DigitalTwins(env_dict).create(data, requester))


@digital_twin_router.post(
    '/join/', response_model=AgogeResponse[DigitalTwinViewerCredentials], response_model_exclude_none=True,
)
def join_digital_twin(
    data: DigitalTwinJoin, response: Response,
    env_dict: dict = Depends(get_cloud_env), email: str = Depends(_viewer_email),
):
    return _request(response, lambda: DigitalTwins(env_dict).join(data.connection_id, email, data.device_id))


@digital_twin_router.post('/cleanup/', dependencies=[Depends(_cleanup_authorized)])
def cleanup_digital_twins(response: Response, env_dict: dict = Depends(get_cloud_env)):
    def cleanup():
        result = DigitalTwins(env_dict).cleanup()
        if result['failed']:
            response.status_code = 503
        return result

    return _request(response, cleanup)


@digital_twin_router.post('/{session_id}/retry/', response_model=AgogeResponse[DigitalTwinSession])
def retry_digital_twin(
    response: Response, session_id: str = Path(pattern=SESSION_ID_PATTERN),
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    return _request(response, lambda: DigitalTwins(env_dict).retry(session_id, requester))


@digital_twin_router.post('/{session_id}/publisher/', response_model=AgogeResponse[DigitalTwinCredentials])
def digital_twin_publisher(
    response: Response, session_id: str = Path(pattern=SESSION_ID_PATTERN),
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    return _request(response, lambda: DigitalTwins(env_dict).publisher(session_id, requester))


@digital_twin_router.get('/{session_id}/monitor/', response_model=AgogeResponse[DigitalTwinMonitor])
def monitor_digital_twin(
    response: Response, session_id: str = Path(pattern=SESSION_ID_PATTERN),
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    return _request(response, lambda: DigitalTwins(env_dict).monitor(session_id, requester))


@digital_twin_router.post('/{session_id}/receipt/')
def report_digital_twin_headset(
    data: DigitalTwinHeadsetReport, response: Response, session_id: str = Path(pattern=SESSION_ID_PATTERN),
    env_dict: dict = Depends(get_cloud_env), email: str = Depends(_viewer_email),
):
    return _request(response, lambda: DigitalTwins(env_dict).report_headset(session_id, email, data))


@digital_twin_router.delete('/{session_id}/')
def end_digital_twin(
    response: Response, session_id: str = Path(pattern=SESSION_ID_PATTERN),
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    def end_session():
        DigitalTwins(env_dict).end(session_id, requester)
        return {'id': session_id}

    return _request(response, end_session)
