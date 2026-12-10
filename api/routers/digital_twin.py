import os
import re
from hmac import compare_digest

from fastapi import APIRouter, Depends, HTTPException, Path, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from common.exceptions import BadRequest, Conflict, NotFound, NotReady, RateLimitExceeded, Unauthorized
from common.models.response import AgogeResponse
from common.services.wireguard_hub import DigitalTwinPhysicalLab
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
from core.mqtt_hub import MqttBrokerStatus, MqttPowerStatus
from dependencies import get_cloud_env, teacher_required


digital_twin_router = APIRouter(prefix='/digital-twins', tags=['digital-twins'])
bearer = HTTPBearer(auto_error=False)
PRIVATE_HEADERS = {'Cache-Control': 'no-store'}
ERROR_CODES = {
    BadRequest: 400,
    Unauthorized: 403,
    NotFound: 404,
    Conflict: 409,
    NotReady: 503,
    RateLimitExceeded: 429,
}


def _request(response, operation):
    response.headers.update(PRIVATE_HEADERS)
    try:
        return AgogeResponse(data=operation())
    except tuple(ERROR_CODES) as error:
        status_code = next(code for kind, code in ERROR_CODES.items() if isinstance(error, kind))
        headers = {**PRIVATE_HEADERS, 'Retry-After': '60'} if status_code == 429 else PRIVATE_HEADERS
        raise HTTPException(status_code=status_code, detail=str(error), headers=headers) from error


def _receipt_token(credentials: HTTPAuthorizationCredentials | None = Security(bearer)):
    if not credentials:
        raise HTTPException(status_code=401, detail='Headset receipt token required', headers=PRIVATE_HEADERS)
    if not re.fullmatch(r'[0-9a-f]{64}', credentials.credentials):
        raise HTTPException(status_code=403, detail='Invalid headset receipt token', headers=PRIVATE_HEADERS)
    return credentials.credentials


def _cleanup_authorized(credentials: HTTPAuthorizationCredentials | None = Security(bearer)):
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


@digital_twin_router.get('/physical-labs/', response_model=AgogeResponse[list[DigitalTwinPhysicalLab]])
def list_physical_labs(
    response: Response, env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    return _request(response, lambda: DigitalTwins(env_dict, defer_broker=True).physical_labs())


@digital_twin_router.get('/broker/', response_model=AgogeResponse[MqttBrokerStatus])
def digital_twin_broker_status(
    response: Response, env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    return _request(response, lambda: MqttBrokerStatus(power=DigitalTwins(env_dict, defer_broker=True).mqtt_hub.status()))


@digital_twin_router.post('/broker/start/', response_model=AgogeResponse[MqttPowerStatus])
def start_digital_twin_broker(
    response: Response, env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    return _request(response, lambda: DigitalTwins(env_dict, defer_broker=True).start_broker())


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
    env_dict: dict = Depends(get_cloud_env),
):
    return _request(response, lambda: DigitalTwins(env_dict, defer_broker=True).join(data.connection_id, data.device_id))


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
    env_dict: dict = Depends(get_cloud_env), receipt_token: str = Depends(_receipt_token),
):
    return _request(response, lambda: DigitalTwins(env_dict, defer_broker=True).report_headset(session_id, receipt_token, data))


@digital_twin_router.delete('/{session_id}/')
def end_digital_twin(
    response: Response, session_id: str = Path(pattern=SESSION_ID_PATTERN),
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
):
    def end_session():
        DigitalTwins(env_dict).end(session_id, requester)
        return {'id': session_id}

    return _request(response, end_session)
