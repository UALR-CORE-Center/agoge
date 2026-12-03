"""Portable definitions for instructor-authored, bounded assessment checks."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from common.services.assessment_http_runner import is_http_target


AssessmentServerName = Annotated[
    str, StringConstraints(pattern=r'^[a-z](?:[a-z0-9-]{0,50}[a-z0-9])?$'),
]
AssessmentImageName = Annotated[
    str, StringConstraints(pattern=r'^[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$'),
]


class AssessmentHttpCheck(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    id: str = Field(pattern=r'^[a-z0-9][a-z0-9_-]{0,63}$')
    kind: Literal['http_response'] = 'http_response'
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    instructions: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
    server: AssessmentServerName
    port: int
    path: str
    expected_status: int = Field(ge=200, le=599)

    @model_validator(mode='after')
    def validate_http_target(self):
        if not is_http_target(self.port, self.path):
            raise ValueError('Use an allowed HTTP port and an unencoded local path with no query or fragment.')
        return self
