from fastapi import APIRouter, Depends, UploadFile, HTTPException, Request, Response, File, Path
from urllib.parse import unquote
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.concurrency import run_in_threadpool

from common.constants.build_constants import BuildConstants
from common.exceptions import (
    NotFound, BadRequest, AgogeValidationError, ContentTooLarge, Conflict, Forbidden,
    NotReady, RateLimitExceeded, ServiceUnavailable,
)
from common.models.assessment import AssessmentHttpCheck
from common.models.users import AgogeUser
from common.models.response import (
    AgogeResponse,
    AgogeIDResponse,
    LabSpecListResponse,
    StartupScriptListResponse, CatalogEditListResponse
)
from common.models.agoge import CatalogModel, CatalogEditModel
from common.utilities.gcp.cloud_logger import Logger, LoggerNames

from core.ai_settings import AiProjectSettings
from core.ai_usage import AiUsage
from core.specifications.lab_specs import LabSpecs
from core.specifications.lab_spec_edit import LabSpecsEdit
from dependencies import (
    teacher_required,
    admin_required,
    get_cloud_env,
)
from utilities.llm.ai_client import AiClient
from utilities.llm.assessment_generator import AssessmentGenerationRequest, AssessmentGenerator

lab_spec_router = APIRouter(prefix="/lab-specs")
logger = Logger(LoggerNames.API)


class NewLabSpecification(BaseModel):
    model_config = ConfigDict(extra='forbid')
    lab_type: BuildConstants.LabType = BuildConstants.LabType.SOLO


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


@lab_spec_router.post("/", description="Create an editable catalog draft for the selected lab type.")
def create(
    data: NewLabSpecification | None = None,
    env_dict: dict = Depends(get_cloud_env),
    user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[AgogeIDResponse]:
    try:
        logger.info(f'POST request for lab_specs.create from user {user.uid}', user=user.uid)
        lab_type = data.lab_type if data else BuildConstants.LabType.SOLO
        spec_id = LabSpecsEdit(env_dict).create(requester=user, lab_type=lab_type)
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


def _publication_error(error):
    for kind, code in ((Forbidden, 403), (NotFound, 404), (Conflict, 409)):
        if isinstance(error, kind):
            return HTTPException(status_code=code, detail=error.message)
    return HTTPException(status_code=400, detail=error.message)


@lab_spec_router.post('/edit/{edit_id}/assessment/generate/')
def generate_assessment(
    data: AssessmentGenerationRequest,
    response: Response,
    edit_id: str = Path(..., pattern=r'^[a-z]{10}$'),
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[AssessmentHttpCheck]:
    response.headers['Cache-Control'] = 'no-store'
    try:
        if not data.confirm_ai_generation:
            raise BadRequest('Confirm that generating an assessment uses your project\'s OpenAI API credits.')
        specifications = LabSpecsEdit(env_dict)
        target = specifications.assessment_target(edit_id, current_user, data.server, data.image)
        configuration = AiProjectSettings(env_dict, specifications.db).runtime()
        ai = AiClient(configuration, usage=AiUsage(specifications.db))
        check = AssessmentGenerator(ai).generate(data.objective, target)
        return AgogeResponse(data=check)
    except (BadRequest, Forbidden, NotFound, Conflict) as error:
        raise _publication_error(error) from None
    except RateLimitExceeded as error:
        raise HTTPException(status_code=429, detail=error.message) from None
    except (NotReady, ServiceUnavailable) as error:
        raise HTTPException(status_code=503, detail=error.message) from None


@lab_spec_router.post('/edit/{edit_id}/validate/')
def validate_editor_specification(
    edit_id: str,
    data: dict,
    response: Response,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[dict]:
    response.headers['Cache-Control'] = 'no-store'
    try:
        spec = data.get('spec')
        if not isinstance(spec, dict):
            raise BadRequest('Provide a specification to validate.')
        return AgogeResponse(data=LabSpecsEdit(env_dict).validate(edit_id, spec, current_user))
    except (BadRequest, AgogeValidationError, Forbidden, NotFound, Conflict) as error:
        raise _publication_error(error) from None


@lab_spec_router.post('/edit/{edit_id}/download/')
def download_editor_specification(
    edit_id: str,
    data: dict,
    response: Response,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[dict]:
    response.headers['Cache-Control'] = 'no-store'
    try:
        spec = data.get('spec')
        if not isinstance(spec, dict):
            raise BadRequest('Provide draft data to download.')
        return AgogeResponse(data=LabSpecsEdit(env_dict).download(edit_id, spec, current_user))
    except (BadRequest, Forbidden, NotFound) as error:
        raise _publication_error(error) from None


@lab_spec_router.post('/edit/{edit_id}/publish/')
def publish_editor_specification(
    edit_id: str,
    data: dict,
    env_dict: dict = Depends(get_cloud_env),
    current_user: AgogeUser = Depends(teacher_required),
) -> AgogeResponse[dict]:
    try:
        spec = data.get('spec')
        if not isinstance(spec, dict):
            raise BadRequest('Provide a specification to publish.')
        spec_id = LabSpecsEdit(env_dict).publish(edit_id, spec, current_user)
        return AgogeResponse(data={'id': spec_id})
    except (BadRequest, AgogeValidationError, Forbidden, NotFound, Conflict) as error:
        raise _publication_error(error) from None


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
