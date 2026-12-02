from pydantic import BaseModel, Extra, Field
from typing import Generic, List, Literal, Optional, TypeVar

from .users import SafeAgogeUser
from .agoge import (
    UnitModel,
    AgogeImageModel,
    WorkoutModel,
    CatalogModel,
    NicModel,
    HumanInteractionModel,
    AgogeInstructionsModel,
    AgogeInstructionMinimal,
    CatalogEditModel, SnapshotModel,
    ArmStatus, LocationType, NESTED_GUEST_NAME_PATTERN, NestedMediaModel, NestedOsCatalogModel, PlantStatus,
)
from .google import ComputeImageModel, MachineTypeModel
T = TypeVar('T')


class AgogeResponse(BaseModel, Generic[T]):
    redirect: Optional[str] = None
    data: Optional[T] = None


class AgogeIDResponse(BaseModel):
    build_id: str
    exists: Optional[bool] = True


class AgogeInstructionsResponse(BaseModel):
    items: List[AgogeInstructionsModel]

class AgogeInstructionsMinimalResponse(BaseModel):
    items: List[AgogeInstructionMinimal]


class AgogeInstructionsImageResponse(BaseModel):
    image_url: str


class ServerResponse(BaseModel):
    build_id: Optional[str] = None
    parent_id: Optional[str] = None
    build_type: Optional[str] = None
    parent_build_type: Optional[str] = None
    name: str
    nics: List[NicModel]
    hostname: Optional[str] = None
    dns_hostname: Optional[str] = None
    human_interaction: Optional[List[HumanInteractionModel]] = None

    class Config:
        extra = Extra.ignore


class SnapshotResponse(BaseModel):
    server_id: str
    name: Optional[str] = None
    parent_build_id: Optional[str] = None
    expiration_date: Optional[int] = None
    snapshots: Optional[List[SnapshotModel]] = []


class SnapshotListResponse(BaseModel):
    items: List[SnapshotResponse]


class ComputeImageListResponse(BaseModel):
    custom: List[AgogeImageModel]
    project: List[ComputeImageModel]


class GoogleImageListResponse(BaseModel):
    items: List[ComputeImageModel]


class ImageListResponse(BaseModel):
    items: List[AgogeImageModel]


class MachineTypeListResponse(BaseModel):
    items: List[MachineTypeModel]


class NestedOsCatalogListResponse(BaseModel):
    items: List[NestedOsCatalogModel]


class NestedMediaListResponse(BaseModel):
    items: List[NestedMediaModel]


class CatalogEditListResponse(BaseModel):
    items: List[CatalogEditModel]


class CatalogListItem(CatalogModel):
    can_edit: bool = Field(default=False, description="Whether the requester may edit this catalog lab")
    can_replace: bool = Field(default=False, description="Whether the requester may replace this catalog file")


class LabSpecListResponse(BaseModel):
    items: List[CatalogListItem]


class StartupScriptListResponse(BaseModel):
    items: List[str]


class WorkoutTopologyConnection(BaseModel):
    protocol: Literal["ssh", "rdp", "vnc"]
    index: int
    label: str | None = None


class WorkoutTopologyNode(BaseModel):
    id: str
    label: str
    kind: Literal["server", "gateway", "subnet"]
    group: Literal["cloud", "physical"] = "cloud"
    scope: Literal["workout", "shared"] = "workout"
    addresses: list[str] = Field(default_factory=list)
    cidr: str | None = None
    server_name: str | None = None
    state: str | None = None
    connections: list[WorkoutTopologyConnection] = Field(default_factory=list)


class WorkoutTopologyEdge(BaseModel):
    source: str
    target: str
    kind: Literal["network", "wireguard"]


class WorkoutTopologyResponse(BaseModel):
    nodes: list[WorkoutTopologyNode] = Field(default_factory=list)
    edges: list[WorkoutTopologyEdge] = Field(default_factory=list)


class WorkoutFullResponse(BaseModel):
    workout: WorkoutModel
    servers: Optional[List[ServerResponse]]
    topology: WorkoutTopologyResponse = Field(default_factory=WorkoutTopologyResponse)


class WorkoutListResponse(BaseModel):
    items: List[WorkoutModel]


class WorkoutStateResponse(BaseModel):
    build_id: str
    state: str | int


class ActiveExpiredUnitListResponse(BaseModel):
    active: List[UnitModel]
    expired: List[UnitModel]


class UnitListResponse(BaseModel):
    items: List[UnitModel]
    total: int


class BuildIncidentResponse(BaseModel):
    id: str
    unit_id: str | None = None
    workout_id: str | None = None
    project: str
    kind: Literal['build_failure', 'build_blocked', 'cleanup_failed']
    status: Literal['open', 'resolved']
    stage: str
    reason: str
    metric: str | None = None
    limit_name: str | None = None
    limit: int | float | None = None
    scope: str | None = None
    occurred_at: str


class UnitFullResponse(BaseModel):
    unit: UnitModel
    workouts: List[WorkoutModel]
    roster: int
    rubric_support: bool
    build_incidents: list[BuildIncidentResponse] = Field(default_factory=list)


class UsersListResponse(BaseModel):
    items: List[SafeAgogeUser]


class EscapeRoomStateResponse(BaseModel):
    id: str
    state: str | int


class EscapeRoomUnitStateResponse(BaseModel):
    items: List[EscapeRoomStateResponse]


class EscapeRoomUnitResponse(BaseModel):
    items: List[EscapeRoomStateResponse]


class EscapeRoomUnitTeamsResponse(BaseModel):
    id: str
    name: str


class EscapeRoomUnitTeamsListResponse(BaseModel):
    items: List[EscapeRoomUnitTeamsResponse]


class EscapeRoomQuestionResponse(BaseModel):
    question_id: Optional[str] = None
    correct: bool
    escape_room: UnitModel


class EscapeRoomQuestionListResponse(BaseModel):
    items: List[EscapeRoomQuestionResponse]


class CtfConfigResponse(BaseModel):
    ctf_enabled: bool


class CtfEventSummary(BaseModel):          # GET /ctf/ items
    id: str
    name: str
    unit_id: str
    state: int
    state_name: str
    board_count: int
    creation_timestamp: float
    starts_at: Optional[float]
    ends_at: Optional[float]


class CtfBoardStatus(BaseModel):
    workout_id: str
    team_name: str
    arm_status: ArmStatus
    arm_error: Optional[str]
    plant_failed_count: int
    plant_stale_count: int


class CtfStateResponse(BaseModel):         # GET /ctf/{id}/state/
    id: str
    state: int
    state_name: str
    state_timestamp: str
    starts_at: Optional[float]
    ends_at: Optional[float]
    paused_at: Optional[float]
    accumulated_pause_seconds: float
    scoreboard_frozen_at: Optional[float]
    public_scoreboard_enabled: bool
    budget_exceeded: bool
    boards: List[CtfBoardStatus]


class CtfFlagBoardStatus(BaseModel):
    workout_id: str
    team_name: str
    plant_status: PlantStatus
    planted_at: Optional[float]
    plant_error: Optional[str]
    solved: bool


class CtfFlagRow(BaseModel):               # GET /ctf/{id}/flags/ items
    flag_id: str
    server: str
    guest: Optional[str] = None             # the nested guest holding the flag; None for the server itself
    slot: int
    category: Optional[str]
    location_type: LocationType
    points: int
    decoy: bool
    boards: List[CtfFlagBoardStatus]


class CtfFlagRevealResponse(BaseModel):
    flag_id: str
    workout_id: str
    value: str


class CtfTeamRow(BaseModel):               # GET /ctf/{id}/teams/ items
    workout_id: str
    team_name: str
    members: List[str]
    workout_state: Optional[int]           # None while the workout record is missing
    workout_state_name: Optional[str]
    arm_status: ArmStatus


class CtfTemplateServer(BaseModel):
    name: str
    os: Optional[str]
    machine_type: Optional[str]


class CtfTemplateRow(BaseModel):           # GET /ctf/templates/ items
    id: str
    name: str
    description: Optional[str]
    ctf_name: str
    flag_count: int                        # Decoys excluded: what teams can score
    servers: List[CtfTemplateServer]


class CtfHostRow(BaseModel):               # GET /ctf/{id}/hosts/ items
    workout_id: str
    team_name: str
    server: str
    server_state: Optional[int]
    server_state_name: Optional[str]
    flag_count: int
    rebuild_allowed: bool                  # False when the server has a wireguard_endpoint_id
    guest: Optional[str] = Field(default=None, pattern=NESTED_GUEST_NAME_PATTERN)  # None = the server itself


class CtfScoreboardRow(BaseModel):         # instructor
    rank: int
    workout_id: str
    team_name: str
    score: int
    solve_count: int
    decoy_count: int
    last_solve_at: Optional[float]


class CtfPublicScoreboardRow(BaseModel):   # student
    rank: int
    team_label: str                        # "Team <n>", n by board order
    score: int
    solve_count: int
    is_you: bool


class CtfChallenge(BaseModel):
    flag_id: str
    category: Optional[str]
    points: int
    solved: bool
    solved_at: Optional[float]
    hint_available: bool
    hint_cost: int
    hint: Optional[str]                    # only once taken


class CtfStudentBoardResponse(BaseModel):  # GET /ctf-board/{wid}/
    enrolled: bool
    ctf_id: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    rules_url: Optional[str] = None
    state_name: Optional[str] = None
    remaining_seconds: Optional[int] = None
    flag_format: Optional[str] = None      # e.g. "agoge{<challenge>_<20 hex characters>}"
    score: Optional[int] = None
    challenges: List[CtfChallenge] = []
    public_scoreboard_enabled: bool = False


class CtfSubmitResponse(BaseModel):
    # cross_submission is answered as 'incorrect'; rate_limited/closed become 429/409, never a verdict here.
    verdict: Literal['correct', 'incorrect', 'duplicate', 'decoy']
    correct: bool
    points_awarded: int                    # 0 for a decoy unless reveal_decoy_penalty
    message: str


class CtfHintResponse(BaseModel):
    flag_id: str
    hint: str
    hint_cost: int
    score: int
