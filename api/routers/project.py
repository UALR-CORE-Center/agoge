from datetime import date
from math import isfinite
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from google.cloud import compute_v1

from common.exceptions import BadRequest, AgogeValidationError, Conflict, NotReady
from common.models.response import AgogeResponse
from common.models.users import AgogeUser
from common.utilities.build_incidents import BuildIncidents
from common.utilities.build_log import BuildLog
from common.utilities.gcp.cloud_logger import Logger, LoggerNames

from core.ai_usage import AiUsage
from core.lab_files_status import shared_lab_files_status
from core.project import Project, ProjectSettings
from core.cloud_quotas import read_cloud_quotas
from dependencies import (
    admin_required,
    get_cloud_env,
    teacher_required,
)

project_router = APIRouter(prefix="/project")
logger = Logger(LoggerNames.API)
SETTINGS_HEADERS = {'Cache-Control': 'no-store'}


def _build_availability(hold: dict | None, env: dict) -> dict:
    data = {'hold': BuildIncidents.hold_projection(hold)}
    contact = env.get('admin_email')
    if isinstance(contact, str) and contact.strip() and Project._validate_email(contact.strip()):
        data['support_contact'] = contact.strip()
    return data


@project_router.get("/build-availability/")
def get_build_availability(
    response: Response,
    _: AgogeUser = Depends(teacher_required),
    env: dict = Depends(get_cloud_env),
) -> AgogeResponse[dict]:
    try:
        project = Project(env)
        hold = BuildIncidents(project.db, project.env.project).active_hold()
    except Exception as error:
        logger.error('Could not read build availability.', error_type=type(error).__name__)
        raise HTTPException(status_code=503, detail="Build availability could not be checked.") from error
    response.headers["Cache-Control"] = "no-store"
    return AgogeResponse(data=_build_availability(hold, env))


@project_router.post("/build-availability/recheck/")
def recheck_build_availability(
    response: Response,
    current_user: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env),
) -> AgogeResponse[dict]:
    try:
        project = Project(env)
        incidents = BuildIncidents(project.db, project.env.project)
        previous = incidents.active_hold()
        result = compute_v1.ProjectsClient().get(project=project.env.project, retry=None, timeout=10)
        quota = next((entry for entry in result.quotas if entry.metric == 'NETWORKS'), None)
        # These are optional protobuf fields. A missing field reads as 0.0,
        # which would incorrectly free capacity when the usage field is absent.
        if quota is None or 'usage' not in quota or 'limit' not in quota:
            raise ValueError('Incomplete Compute Engine NETWORKS quota reading')
        usage, limit = quota.usage, quota.limit
        if not (isfinite(usage) and isfinite(limit) and usage >= 0 and limit >= 0):
            raise ValueError('Invalid Compute Engine NETWORKS quota reading')
        hold = incidents.update_verified_quota(previous, usage=usage, limit=limit, verified_by=current_user.uid)
    except Exception as error:
        logger.error('Could not verify the Google Cloud network quota.', error_type=type(error).__name__)
        raise HTTPException(status_code=503, detail="Google Cloud quota could not be verified.") from error
    response.headers["Cache-Control"] = "no-store"
    return AgogeResponse(data={**_build_availability(hold, env), 'quota': {'usage': usage, 'limit': limit}})


@project_router.get("/build-incidents/")
def list_build_incidents(
    response: Response,
    cursor: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$"),
    page_size: int = Query(default=50, ge=1, le=100),
    include_resolved: bool = False,
    _: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env),
) -> AgogeResponse[dict]:
    project = Project(env)
    incidents = BuildIncidents(project.db, project.env.project)
    try:
        data = incidents.list_recent(cursor=cursor, page_size=page_size, include_resolved=include_resolved)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid incident cursor.") from error
    response.headers["Cache-Control"] = "no-store"
    return AgogeResponse(data=data)


@project_router.get("/build-events/")
def list_build_events(
    response: Response,
    cursor: str | None = Query(default=None, max_length=80),
    kind: str | None = Query(default=None, max_length=30),
    date_from: date | None = None,
    date_to: date | None = None,
    search: str | None = Query(default=None, max_length=160),
    sort: Literal['asc', 'desc'] = 'desc',
    _: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env),
) -> AgogeResponse[dict]:
    if kind and kind not in BuildLog.KINDS:
        raise HTTPException(status_code=400, detail="Unknown build event type.")
    project = Project(env)
    try:
        data = BuildLog(project.db, project.env.project).list_events(
            cursor=cursor, kind=kind, date_from=date_from, date_to=date_to, search=search, sort=sort,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    return AgogeResponse(data=data)


@project_router.get("/cloud-quotas/")
def list_cloud_quotas(
    response: Response,
    _: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env),
) -> AgogeResponse[dict]:
    project = Project(env)
    data = read_cloud_quotas(project.env.project, project.env.region)
    response.headers["Cache-Control"] = "no-store"
    return AgogeResponse(data=data)


@project_router.get('/ai-usage/')
def get_ai_usage(
    response: Response,
    days: int = Query(default=30, ge=1, le=90),
    _: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env),
) -> AgogeResponse[dict]:
    response.headers.update(SETTINGS_HEADERS)
    try:
        project = Project(env)
        data = AiUsage(project.db).summary(days)
    except Exception as error:
        logger.warning('Could not load AI usage.', error_type=type(error).__name__)
        raise HTTPException(status_code=503, detail='AI usage is temporarily unavailable.', headers=SETTINGS_HEADERS) from None
    return AgogeResponse(data=data)


@project_router.get("/")
def get_project_settings(
    response: Response,
    _: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env)
) -> AgogeResponse[ProjectSettings]:
    cleaned_env = Project(env).get()
    response.headers.update(SETTINGS_HEADERS)
    return AgogeResponse(data=cleaned_env)


@project_router.get('/lab-files/')
def check_shared_lab_files(
    request: Request,
    response: Response,
    _: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env),
) -> AgogeResponse[dict]:
    response.headers.update(SETTINGS_HEADERS)
    return AgogeResponse(data=shared_lab_files_status(env, request.app.state.cloud_env.main_app_url))


async def _project_settings_body(request: Request):
    try:
        return await request.json()
    except ValueError:
        raise HTTPException(
            status_code=400, detail='Project settings must be valid JSON.', headers=SETTINGS_HEADERS,
        ) from None


@project_router.patch("/")
def update_project_settings(
    current_user: AgogeUser = Depends(admin_required),
    env: dict = Depends(get_cloud_env),
    data=Depends(_project_settings_body),
) -> Response:
    try:
        Project(env_dict=env).update(current_user, data=data)
        return Response(status_code=200, headers=SETTINGS_HEADERS)
    except (BadRequest, AgogeValidationError) as error:
        raise HTTPException(status_code=400, detail=error.message, headers=SETTINGS_HEADERS) from None
    except Conflict as error:
        raise HTTPException(status_code=409, detail=error.message, headers=SETTINGS_HEADERS) from None
    except NotReady as error:
        raise HTTPException(status_code=503, detail=error.message, headers=SETTINGS_HEADERS) from None
