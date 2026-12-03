"""Instructor API for explicit checks on an approved test Workout."""

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from common.exceptions import BadRequest, Conflict, Forbidden, NotFound, NotReady, Unauthorized
from common.models.assessment import AssessmentHttpCheck
from common.models.response import AgogeResponse
from core.assessment_http_test import AssessmentHttpTest
from dependencies import get_cloud_env, teacher_required


assessment_http_test_router = APIRouter(
    prefix='/lab-specs/edit/{edit_id}/assessment-checks',
    tags=['assessment-checks'],
)
_PRIVATE_HEADERS = {'Cache-Control': 'no-store'}
_ERRORS = {BadRequest: 400, Forbidden: 403, Unauthorized: 403, NotFound: 404, Conflict: 409, NotReady: 503}


class AssessmentHttpTestRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    workout_id: str = Field(pattern=r'^[a-z]{10}$')
    check: AssessmentHttpCheck


def _response(response: Response, action):
    response.headers.update(_PRIVATE_HEADERS)
    try:
        return AgogeResponse(data=action())
    except tuple(_ERRORS) as error:
        status = next(code for model, code in _ERRORS.items() if isinstance(error, model))
        raise HTTPException(status_code=status, detail=str(error), headers=_PRIVATE_HEADERS) from None


@assessment_http_test_router.get('/test-workouts/')
def eligible_test_workouts(
    edit_id: str, response: Response,
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
) -> AgogeResponse[dict]:
    return _response(response, lambda: {'items': AssessmentHttpTest(env_dict).list_workouts(edit_id, requester)})


@assessment_http_test_router.post('/test/')
def run_assessment_http_test(
    edit_id: str, data: AssessmentHttpTestRequest, response: Response,
    env_dict: dict = Depends(get_cloud_env), requester=Depends(teacher_required),
) -> AgogeResponse[dict]:
    return _response(response, lambda: AssessmentHttpTest(env_dict).run(
        edit_id, data.workout_id, data.check, requester,
    ))
