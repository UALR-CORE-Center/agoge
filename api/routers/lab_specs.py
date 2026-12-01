from fastapi import APIRouter, Depends, UploadFile, HTTPException, Request, Response, File
from urllib.parse import unquote
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from common.exceptions import NotFound, BadRequest, AgogeValidationError, ContentTooLarge, Conflict, Forbidden
from common.models.users import AgogeUser
from common.models.response import (
    AgogeResponse,
    AgogeIDResponse,
    LabSpecListResponse,
    StartupScriptListResponse, CatalogEditListResponse
)
from common.models.agoge import CatalogModel, CatalogEditModel
from common.utilities.gcp.cloud_logger import Logger, LoggerNames

from core.specifications.lab_specs import LabSpecs
from core.specifications.lab_spec_edit import LabSpecsEdit
from dependencies import (
    teacher_required,
    admin_required,
    get_cloud_env,
)

lab_spec_router = APIRouter(prefix="/lab-specs")
logger = Logger(LoggerNames.API)


# Base LabSpec routes
@lab_spec_router.get("/")
async def list_specs(
        env_dict: dict = Depends(get_cloud_env),
        current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse[LabSpecListResponse]:
    try:
        specs = LabSpecs(env_dict).list(requester=current_user)
        return AgogeResponse(data={'items': specs})
    except NotFound:
        raise HTTPException(status_code=404)


@lab_spec_router.post("/", description="Creates a blank Catalog specification object editing.")
async def create(
    env_dict: dict = Depends(get_cloud_env),
    user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[AgogeIDResponse]:
    """
    Processes action on specification based on `spec_action` in submitted JSON object

    Returns: `{'build_id': edit_id}`
    """
    try:
        logger.info(f'POST request for lab_specs.create from user {user.uid}', user=user.uid)
        spec_id = LabSpecsEdit(env_dict).create(requester=user)
        return AgogeResponse(data=spec_id)
    except BadRequest as e:
        logger.error(e.message, user=user.uid)
        raise HTTPException(status_code=400, detail=e.message)
    except NotFound as e:
        logger.error(e.message, user=user.uid)
        raise HTTPException(status_code=404, detail=e.message)


@lab_spec_router.get('/startup-scripts/')
async def list_startup_scripts(
    env_dict: dict = Depends(get_cloud_env),
    _: AgogeUser = Depends(teacher_required)
) -> AgogeResponse[StartupScriptListResponse]:
    try:
        scripts = LabSpecs(env_dict).list_startup_scripts()
        return AgogeResponse(data={'items': scripts})
    except NotFound as e:
        raise HTTPException(status_code=404)


@lab_spec_router.post('/startup-scripts/')
async def upload_startup_script(
    request: Request,
    file: UploadFile,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse:
    log_args = {
        'user': current_user.uid,
        'origin': request.client.host
    }

    form_data = await request.form()
    try:
        logger.info(f'POST request to upload_startup_script from user {current_user.uid}', **log_args)
        uploaded_file_name = await LabSpecs(env_dict).upload_script(file, form_data)
        return AgogeResponse(data=uploaded_file_name)
    except (BadRequest, AgogeValidationError, ValidationError) as e:
        if isinstance(e, ValidationError):
            msg = str(e)
        else:
            msg = e.message
        logger.error(msg, **log_args)
        raise HTTPException(status_code=400, detail=msg)


@lab_spec_router.get("/template/", description="Download a JSON starting point for a catalog lab.")
def download_template(_: AgogeUser = Depends(teacher_required)) -> AgogeResponse[dict]:
    return AgogeResponse(data=LabSpecs.template())


@lab_spec_router.post("/validate/", description="Check an uploaded catalog file without saving it.")
async def validate_spec_file(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[dict]:
    response.headers['Cache-Control'] = 'no-store'
    try:
        specs = await run_in_threadpool(LabSpecs, env_dict)
        report = await specs.validate_file(file, await request.form(), current_user)
        return AgogeResponse(data=report)
    except BadRequest as error:
        raise HTTPException(status_code=400, detail=error.message) from None
    except Forbidden as error:
        raise HTTPException(status_code=403, detail=error.message) from None
    except NotFound as error:
        raise HTTPException(status_code=404, detail=error.message) from None
    except Conflict as error:
        raise HTTPException(status_code=409, detail=error.message) from None
    except ContentTooLarge as error:
        raise HTTPException(status_code=413, detail=error.message) from None


@lab_spec_router.post("/upload/", description="Validate and save a catalog specification from a JSON file.")
async def upload(
    request: Request,
    file: UploadFile = File(...),
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse[dict]:
    """
    Create a new catalog lab or replace an explicitly selected revision.
    """
    log_args = {
        'user': current_user.uid,
        'origin': request.client.host
    }
    form_data = await request.form()

    try:
        logger.info(f'POST request to upload specification from user {current_user.uid}', **log_args)
        specs = await run_in_threadpool(LabSpecs, env_dict)
        spec_id = await specs.upload_file(file, form_data, current_user)
        return AgogeResponse(data={'id': spec_id})
    except (BadRequest, AgogeValidationError, ValidationError) as e:
        if isinstance(e, ValidationError):
            msg = '\n'.join(
                f'{".".join(map(str, item["loc"]))}: {item["msg"]}'
                for item in e.errors(include_input=False, include_context=False, include_url=False)
            )
        else:
            msg = e.message
        raise HTTPException(status_code=400, detail=msg) from None
    except Forbidden as e:
        raise HTTPException(status_code=403, detail=e.message) from None
    except NotFound as e:
        raise HTTPException(status_code=404, detail=e.message) from None
    except Conflict as e:
        raise HTTPException(status_code=409, detail=e.message) from None
    except ContentTooLarge as e:
        logger.error(e.message, **log_args)
        raise HTTPException(status_code=413, detail=e.message)


@lab_spec_router.get("/edit/")
async def list_edits_specs(
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse[CatalogEditListResponse]:
    try:
        specs = LabSpecsEdit(env_dict).list(requester=current_user)
        return AgogeResponse(data={'items': specs})
    except NotFound:
        raise HTTPException(status_code=404)


@lab_spec_router.get('/edit/{edit_id}/')
async def get_specification_edit(
    edit_id: str,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse[CatalogEditModel]:
    try:
        spec = LabSpecsEdit(env_dict).get(edit_id, requester=current_user)
        return AgogeResponse(data=spec)
    except Forbidden as e:
        raise HTTPException(status_code=403, detail=e.message) from None
    except NotFound as e:
        logger.error(e.message, edit_id=edit_id, user=current_user.uid)
        raise HTTPException(status_code=400, detail=e.message)


@lab_spec_router.post('/edit/{edit_id}/')
async def edit_specification(
    request: Request,
    edit_id: str,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse:
    log_args = {
        'user': current_user.uid,
        'edit_id': edit_id,
        'origin': request.client.host
    }

    json_data = await request.json()
    try:
        logger.info(f'POST request to edit_specification from user {current_user.uid}', **log_args)
        spec = LabSpecsEdit(env_dict).edit(edit_id, json_data, requester=current_user)
        return AgogeResponse(data=spec)
    except Forbidden as e:
        raise HTTPException(status_code=403, detail=e.message) from None
    except ValueError as e:
        logger.error(str(e), **log_args)
        raise HTTPException(status_code=500, detail="Server could not process request")
    except (AgogeValidationError, ValidationError) as e:
        if isinstance(e, ValidationError):
            msg = str(e)
        else:
            msg = e.message
        logger.error(msg, **log_args)
        raise HTTPException(status_code=400, detail=msg)
    except NotFound as e:
        logger.error(e.message, **log_args)
        raise HTTPException(status_code=404, detail=e.message)


@lab_spec_router.delete('/edit/{edit_id}/')
async def delete_edit(
    edit_id: str,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> Response:
    log_args = {
        'edit_id': edit_id,
        'user': current_user.uid
    }

    try:
        logger.info(
            f'DELETE request for specification edit with id {edit_id} from user {current_user.uid}',
            **log_args
        )
        LabSpecsEdit(env_dict).delete_edit(edit_id, requester=current_user)
        return Response(status_code=200)
    except Forbidden as e:
        raise HTTPException(status_code=403, detail=e.message) from None
    except BadRequest as e:
        logger.error(e.message, **log_args)
        raise HTTPException(status_code=400, detail=e.message)
    except NotFound as e:
        logger.error(e.message, **log_args)
        raise HTTPException(status_code=404, detail=e.message)


@lab_spec_router.get("/{spec_id}/download/", description="Download the editable JSON file for a catalog lab.")
def download_spec_file(
    spec_id: str,
    response: Response,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[dict]:
    response.headers['Cache-Control'] = 'no-store'
    try:
        return AgogeResponse(data=LabSpecs(env_dict).download(spec_id, current_user))
    except BadRequest as error:
        raise HTTPException(status_code=400, detail=error.message) from None
    except NotFound as error:
        raise HTTPException(status_code=404, detail=error.message) from None


@lab_spec_router.get("/{spec_id}/")
async def get_spec(
    spec_id: str,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse[CatalogModel]:
    decoded_id = unquote(spec_id)
    try:
        spec = LabSpecs(env_dict).get(decoded_id)
        return AgogeResponse(data=spec)
    except NotFound as e:
        logger.error(e.message, spec_id=str(decoded_id), user=current_user.uid)
        raise HTTPException(status_code=404, detail=e.message)


@lab_spec_router.post(
    "/{spec_id}/",
    description="Create a copy or edit object for an existing Catalog specification"
)
async def process_action(
    request: Request,
    spec_id: str,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required)
) -> AgogeResponse[AgogeIDResponse]:
    """
    Processes action on specification based on `spec_action` in submitted JSON object

    Returns: `{'build_id': edit_id}`
    """
    decoded_id = unquote(spec_id)
    json_data = await request.json()
    log_args = {
        'user': current_user.uid,
        'spec_id': decoded_id,
        'origin': request.client.host,
    }
    try:
        logger.info(
            f'POST request received to copy or edit specification with id {spec_id} from user {current_user.uid}',
            **log_args
        )
        spec_id = (
            LabSpecsEdit(env_dict=env_dict)
            .process_action(decoded_id, json_data, requester=current_user)
        )
        return AgogeResponse(data=spec_id)
    except Forbidden as e:
        raise HTTPException(status_code=403, detail=e.message) from None
    except BadRequest as e:
        logger.error(e.message, **log_args)
        raise HTTPException(status_code=400, detail=e.message)
    except ValueError as e:
        logger.error(str(e), **log_args)
        raise HTTPException(status_code=400, detail=str(e))
    except NotFound as e:
        logger.error(e.message, **log_args)
        raise HTTPException(status_code=404, detail=e.message)


@lab_spec_router.delete("/{spec_id}/")
async def delete(
    spec_id: str,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(admin_required)
) -> Response:
    decoded_id = unquote(spec_id)
    log_args = {
        'spec_id': decoded_id,
        'user': current_user.uid
    }
    try:
        logger.info(
            f'DELETE request for specification with id {decoded_id} from user {current_user.uid}',
            **log_args
        )
        LabSpecs(env_dict).delete(decoded_id)
        return Response(status_code=200)
    except NotFound as e:
        logger.error(e.message, **log_args)
        raise HTTPException(status_code=404, detail=e.message)
