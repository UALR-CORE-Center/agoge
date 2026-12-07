from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.routing import APIRoute
from google.api_core.exceptions import GoogleAPICallError
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from common.exceptions.agoge import (
    AgogeValidationError,
    BadRequest,
    Conflict,
    Forbidden,
    NotFound,
    NotReady,
    ServiceUnavailable,
)
from common.models.response import AgogeResponse
from common.models.users import AgogeUser
from common.utilities.gcp.cloud_logger import Logger, LoggerNames
from core.lab_files import LabFiles
from dependencies import get_cloud_env, teacher_required


logger = Logger(LoggerNames.API, class_name='LabFilesRoutes')
NO_STORE = {'Cache-Control': 'no-store'}
Source = Literal['site', 'shared']
ERROR_STATUS = {
    AgogeValidationError: 400,
    BadRequest: 400,
    Forbidden: 403,
    NotFound: 404,
    Conflict: 409,
    NotReady: 409,
    ServiceUnavailable: 503,
}


class LabFilesRoute(APIRoute):
    def get_route_handler(self):
        handle_request = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handle_request(request)
            except tuple(ERROR_STATUS) as error:
                status_code = next(status for error_type, status in ERROR_STATUS.items() if isinstance(error, error_type))
                raise HTTPException(status_code, str(error), headers=NO_STORE) from None
            except GoogleAPICallError as error:
                # Provider errors can contain a resumable session URL or storage credentials.
                logger.error('Lab file service request failed', error_type=type(error).__name__)
                raise HTTPException(503, 'Lab files are temporarily unavailable.', headers=NO_STORE) from None
            response.headers.update(NO_STORE)
            return response

        return handle


class FileRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class NamedLabFile(FileRequest):
    name: str = Field(min_length=1, max_length=100)


class CopyLabFile(NamedLabFile):
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    source: Source = 'shared'


class CreateLabFile(NamedLabFile):
    description: str = Field(default='', max_length=1000)
    kind: Literal['raspberry_pi_image', 'configuration', 'other']
    board_model: str | None = Field(default=None, max_length=80)
    architecture: str | None = Field(default=None, max_length=80)

    @model_validator(mode='after')
    def require_pi_details(self):
        if self.kind == 'raspberry_pi_image' and not (self.board_model and self.architecture):
            raise ValueError('Enter the board model and architecture for a Raspberry Pi image.')
        return self


class StartLabFileUpload(FileRequest):
    filename: str = Field(min_length=1, max_length=255)
    size: StrictInt = Field(gt=0, le=5 * 1024**4)
    crc32c: str = Field(pattern=r'^[A-Za-z0-9+/]{5}[AQgw]==$')
    change_note: str = Field(default='', max_length=500)

    @field_validator('filename')
    @classmethod
    def validate_filename(cls, filename: str) -> str:
        if filename in {'.', '..'} or any(char in '/\\' or ord(char) < 32 or ord(char) == 127 for char in filename):
            raise ValueError('Enter a filename without path separators or control characters.')
        return filename


def get_lab_files(env: Annotated[dict, Depends(get_cloud_env)]) -> LabFiles:
    return LabFiles(env)


Teacher = Annotated[AgogeUser, Depends(teacher_required)]
Files = Annotated[LabFiles, Depends(get_lab_files)]
FileId = Annotated[str, Path(pattern=r'^[a-f0-9]{32}$')]
lab_files_router = APIRouter(prefix='/lab-files', tags=['Lab Files'], route_class=LabFilesRoute)


@lab_files_router.get('/')
def list_lab_files(user: Teacher, files: Files) -> AgogeResponse:
    return AgogeResponse(data={'items': files.list_files(user)})


@lab_files_router.post('/')
def create_lab_file(body: CreateLabFile, user: Teacher, files: Files) -> AgogeResponse:
    return AgogeResponse(data=files.create(user, body.model_dump(exclude_none=True)))


@lab_files_router.post('/{file_id}/checkout/')
def check_out_lab_file(file_id: FileId, user: Teacher, files: Files) -> AgogeResponse:
    return AgogeResponse(data=files.checkout(file_id, user))


@lab_files_router.post('/{file_id}/cancel/')
def cancel_lab_file_checkout(file_id: FileId, user: Teacher, files: Files) -> AgogeResponse:
    return AgogeResponse(data=files.cancel(file_id, user))


@lab_files_router.post('/{file_id}/uploads/')
def begin_lab_file_upload(
    file_id: FileId, body: StartLabFileUpload, request: Request, user: Teacher, files: Files,
) -> AgogeResponse:
    origin = request.headers.get('Origin')
    return AgogeResponse(data=files.begin_upload(file_id, user, body.model_dump(), origin))


@lab_files_router.post('/{file_id}/uploads/{upload_id}/complete/')
def complete_lab_file_upload(file_id: FileId, upload_id: FileId, user: Teacher, files: Files) -> AgogeResponse:
    try:
        item = files.finish_upload(file_id, upload_id, user)
    except NotReady as error:
        # The browser can resume this same transfer when the object is still missing.
        # Other conflicts, such as a replaced checkout, cannot safely resume.
        raise HTTPException(409, detail={'code': 'lab_file_upload_incomplete', 'message': str(error)},
                            headers=NO_STORE) from None
    return AgogeResponse(data=item)


@lab_files_router.get('/{file_id}/versions/')
def list_lab_file_versions(file_id: FileId, user: Teacher, files: Files, source: Source = 'site') -> AgogeResponse:
    return AgogeResponse(data={'items': files.versions(file_id, user, source)})


@lab_files_router.get('/{file_id}/versions/{version_id}/download/')
def download_lab_file_version(
    file_id: FileId, version_id: FileId, user: Teacher, files: Files, source: Source = 'site',
) -> AgogeResponse:
    return AgogeResponse(data=files.download(file_id, version_id, user, source))


@lab_files_router.post('/{file_id}/versions/{version_id}/restore/')
def restore_lab_file_version(file_id: FileId, version_id: FileId, user: Teacher, files: Files) -> AgogeResponse:
    return AgogeResponse(data=files.restore(file_id, version_id, user))


@lab_files_router.post('/{file_id}/copy/')
def copy_lab_file(file_id: FileId, body: CopyLabFile, user: Teacher, files: Files) -> AgogeResponse:
    return AgogeResponse(data=files.copy(file_id, body.name, user, body.request_id, source=body.source))
