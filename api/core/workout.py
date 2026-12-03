import json
from enum import Enum
from json import JSONDecodeError
from uuid import uuid4
from fastapi import Request
from google.api_core.exceptions import GoogleAPIError
from google.cloud.compute_v1 import NetworksClient
from pydantic import ValidationError
from typing import Callable, List, Union

from common.constants.build_constants import BuildConstants
from common.constants.database import (
    DATABASE_NAME,
    DatabaseTypes,
    DbCollections,
    DbOperationTypes,
    DbOperators
)
from common.constants.pub_sub import PubSub
from common.constants.states import WorkoutStates
from common.document_database.factory import DocumentDatabaseFactory
from common.exceptions import BadRequest, NotFound, NotOnRoster, Forbidden, Unauthorized
from common.models.agoge import WorkoutModel
from common.models.model_validators.model_validator import ModelValidator
from common.models.response import ServerResponse
from common.models.users import AgogeUser, AnonymousAppUser
from common.utilities.build_incidents import BuildIncidents, BuildQuotaHold, LabBuildUnavailable
from common.utilities.gcp.cloud_env import CloudEnv
from common.utilities.gcp.cloud_logger import Logger, LoggerNames
from common.utilities.gcp.pubsub_manager import PubSubManager
from common.utilities.id_generator import IdGenerator
from common.utilities.timestamps import Timestamps

from core.unit import Unit
from core.workout_topology import build_workout_topology, hidden_server_names, visible_shared_servers
from utilities.lms.lms_canvas import LMSCanvas


class Workout:
    INSTRUCTOR_ACTIONS = (
        PubSub.Actions.NUKE.value,
        PubSub.Actions.DELETE.value,
        PubSub.Actions.BUILD.value,
    )

    def __init__(
        self,
        env_dict: dict = None,
        *,
        debug_dispatch: Callable[[dict], None] | None = None,
    ) -> None:
        self.class_name = self.__class__.__name__
        # Local runners explicitly inject the dispatcher. An HTTP request's
        # debug flag alone must not enable in-process worker execution.
        self.debug_dispatch = debug_dispatch
        self.log_name = LoggerNames.API
        self.collection = DbCollections.WORKOUT
        self.env = CloudEnv(log_name=self.log_name, env_dict=env_dict)
        self.env_dict = self.env.get_env()
        self.db = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME,
            log_name=self.log_name
        )
        self.pubsub_manager = PubSubManager(
            topic=PubSub.Topics.AGOGE,
            log_name=self.log_name,
            env_dict=self.env.get_env()
        )
        self.handler = PubSub.Handlers
        self.pubsub_keys = PubSub.EventAttributes
        self.workout: dict = {}
        self.logger = Logger(self.log_name, class_name=self.class_name)
        self.workout_validator = ModelValidator(model=WorkoutModel)

    def get(
        self,
        build_id: str,
        as_dict: bool = False
    ) -> Union[WorkoutModel, dict]:
        if workout := self.db.get(collection_name=self.collection, doc_id=build_id):
            if as_dict:
                return workout
            return self._student_workout(workout)
        raise NotFound

    def _student_workout(self, document: dict) -> WorkoutModel:
        try:
            return self.workout_validator.load(self._clean_object(document))
        except ValidationError:
            raise BadRequest

    def get_all_data(
        self,
        build_id: str
    ) -> dict:
        document = self.get(build_id, as_dict=True)
        exclusions = hidden_server_names(document.get('servers') or [], build_id)
        workout = self._student_workout(document)
        if workout.id != build_id:
            raise NotFound
        unit = self.db.get(collection_name=DbCollections.UNIT, doc_id=workout.parent_id) or {}
        if unit.get('id') != workout.parent_id:
            unit = {}
        exclusions.update(hidden_server_names(unit.get('servers') or [], workout.parent_id))
        records = [server for server in self._get_server_records(build_id) if server.get('parent_id') == build_id]
        exclusions.update(hidden_server_names(records, build_id))
        excluded_names = exclusions | {f'{build_id}-{name}' for name in exclusions}
        if workout.servers:
            workout.servers = [server for server in workout.servers if server.name not in excluded_names]
        if workout.proxy_connections:
            workout.proxy_connections = [
                connection for connection in workout.proxy_connections if connection.server not in excluded_names
            ]

        servers = [
            ServerResponse(**server) for server in records
            if not server.get('hidden', False) and server.get('human_interaction')
            and server.get('name') not in excluded_names
        ]
        shared_records = [
            record for name in visible_shared_servers(unit)
            if (record := self.db.get(
                collection_name=DbCollections.SERVER, doc_id=f'{workout.parent_id}-{name}',
            ))
        ]
        remote_lease = (
            self.db.get(collection_name=DbCollections.WIREGUARD_LEASE, doc_id=workout.parent_id) or {}
            if unit.get('wireguard_lease') else {}
        )
        topology = build_workout_topology(workout, records, unit, shared_records, remote_lease, exclusions)
        return {'workout': workout, 'servers': servers, 'topology': topology}

    def list(
        self,
        requester: AgogeUser | AnonymousAppUser,
        active: bool,
        days: int,
        student: bool
    ) -> List[WorkoutModel]:
        if requester.is_admin:
            workouts = []
            if not active and not days and not student:
                raise BadRequest(message="Workout list called but no filter given")

            if student:
                filters = [('student_email', DbOperators.EQUAL, requester.email)]
                workouts = self.db.query(collection_name=self.collection, filters=filters)
            elif active:
                current_t = Timestamps.get_current_timestamp_utc()
                query = self.db.query(collection_name=self.collection)
                for workout in query:
                    if (
                        int(workout.get('expires', 0)) > current_t
                        and workout.get('state') not in [WorkoutStates.DELETED.value]
                    ):
                        workouts.append(workout)
            elif days:
                days_ago = Timestamps.get_historic_utc_timestamp(days)
                query = self.db.query(collection_name=self.collection)
                for workout in query:
                    if int(workout.get('creation_timestamp')) > days_ago:
                        workouts.append(workout)

            if workouts:
                if student:
                    workouts = self._clean_object(workouts)
                return self.workout_validator.load(workouts, halt_on_error=False)
            else:
                raise NotFound(message="No builds found for given filter")
        else:
            if requester.is_authorized:
                filters = [('student_email', DbOperators.EQUAL, requester.email)]
                if workouts := self.db.query(
                        collection_name=self.collection, filters=filters):
                    cleaned = self._clean_object(workouts)
                    return self.workout_validator.load(cleaned, halt_on_error=False)
                raise NotFound(message="No builds found for given filter")
            raise BadRequest(message="Workout list request called but no filter given")

    def get_state(
        self,
        build_id: str
    ) -> dict:
        if workout := self.db.get(collection_name=self.collection, doc_id=build_id):
            return {"build_id": build_id, "state": workout.get('state')}
        raise NotFound

    def build(
        self,
        data: dict
    ) -> tuple[str, bool]:
        email = data.get('input_email')
        join_code = data.get('join_code')
        accessibility_features = data.get('accessibility_features', False)
        debug_mode = data.get('debug', False)

        if join_code and email:
            email = "".join(email.split()).lower()
            join_code = "".join(join_code.split())
            filters = [('join_code', DbOperators.EQUAL, join_code)]
            unit_results = self.db.query(collection_name=DbCollections.UNIT, filters=filters)
            if not unit_results:
                raise NotFound(f"Invalid join code, {join_code}. No Unit found")
            else:
                unit = unit_results[0]

            workout_id, exists = self._find_existing_workout(unit, email, accessibility_features, debug_mode)
            if workout_id:
                return workout_id, exists
            else:
                self.logger.unit_id = unit['id']
                self.logger.error(f"Exceeded max allowed builds for unit with join code {join_code}",
                                  join_code=join_code, student=email)
                raise Forbidden(message=f"Already exceeded max allowed builds for "
                                        f"Unit lab with join_code, {join_code}.")
        else:
            raise BadRequest(message=f"Missing data for required fields, email and join_code. "
                                     f"Received {join_code}, {email}")

    def delete(
        self,
        requester: AgogeUser,
        build_id: str
    ) -> None:
        is_admin = requester.is_admin
        if self.db.get(collection_name=self.collection, doc_id=build_id):
            if is_admin:
                self.pubsub_manager.msg(
                    handler=str(self.handler.CONTROL.value),
                    build_id=str(build_id),
                    action=str(PubSub.Actions.DELETE.value),
                    course_object=str(PubSub.CourseObjects.WORKOUT.value)
                )
                return
            raise Unauthorized(message="Requesting user is not authorized to make this request")
        raise NotFound(message=f"Requested Workout was not found")

    async def process_action(
        self,
        build_id: str,
        request: Request,
        requester: AgogeUser | AnonymousAppUser,
    ) -> dict:
        valid_actions = [
            PubSub.Actions.START.value,
            PubSub.Actions.STOP.value,
            PubSub.Actions.NUKE.value,
            PubSub.Actions.EXTEND_RUNTIME.value,
            PubSub.Actions.BUILD.value,
            PubSub.Actions.DELETE.value
        ]
        json_data = await request.json()
        action = json_data.get('action')
        debug_mode = json_data.get('debug', False)

        # For logging
        log_args = {
            'action': action,
            'origin': request.client.host,
            'workout_id': build_id
        }

        # Validate and cast action
        if int(action) not in valid_actions:
            raise BadRequest(message=f"Invalid action given: {action}")
        action = int(action)

        workout = self.get(build_id, as_dict=True)
        if not workout:
            raise NotFound(message=f"Requested workout with id {build_id} not found")

        # The workout ID alone authorizes START/STOP/EXTEND for students; destructive
        # actions need the unit's instructor so a leaked ID cannot destroy the lab.
        if action in self.INSTRUCTOR_ACTIONS:
            self._require_unit_instructor(workout, requester)

        # Make sure the action is safe to do
        if not self._safe_to_perform_action(action, workout):
            raise BadRequest(f"Not safe to perform action: {action}")

        if action == PubSub.Actions.START.value:
            if workout.get('build_failure_id'):
                raise LabBuildUnavailable('This workout failed to build. Contact your instructor.')
            parent_id = workout.get('parent_id')
            unit = (self.db.get(collection_name=DbCollections.UNIT, doc_id=parent_id) or {}) if parent_id else {}
            if unit.get('build_failure_id'):
                raise LabBuildUnavailable('This lab failed to build. Contact your instructor.')
        elif action == PubSub.Actions.NUKE.value and workout.get('networks'):
            self._require_rebuild_capacity(workout)

        # Build a base message attributes dictionary
        message_attrs = {
            self.pubsub_keys.HANDLER: None,
            self.pubsub_keys.ACTION: str(action),
            self.pubsub_keys.BUILD_ID: str(build_id),
            self.pubsub_keys.COURSE_OBJECT: str(PubSub.CourseObjects.WORKOUT.value),
        }

        # Action-specific logic & logging
        if action in [PubSub.Actions.START.value, PubSub.Actions.EXTEND_RUNTIME.value]:
            # Compute duration
            duration_hours = 1
            if action == PubSub.Actions.START.value:
                duration_hours = json_data.get('duration', 2)
                try:
                    duration_hours = min(int(duration_hours), 10)
                except (TypeError, ValueError):
                    duration_hours = 2

            self.logger.info(
                f'received request to {PubSub.Actions(action).name} workout with id {build_id}',
                duration_hours=duration_hours,
                **log_args
            )
            # Fill message attributes
            message_attrs[self.pubsub_keys.HANDLER] = str(PubSub.Handlers.CONTROL.value)
            message_attrs[self.pubsub_keys.DURATION] = str(duration_hours)

        elif action in [
            PubSub.Actions.STOP.value,
            PubSub.Actions.NUKE.value,
            PubSub.Actions.DELETE.value
        ]:
            self.logger.info(
                f'received request to {PubSub.Actions(action).name} workout with id {build_id}',
                **log_args
            )
            message_attrs[self.pubsub_keys.HANDLER] = str(PubSub.Handlers.CONTROL.value)

        elif action == PubSub.Actions.BUILD.value:
            unit = self.db.get(collection_name=DbCollections.UNIT, doc_id=workout.get('parent_id')) or {}
            incidents = self._build_incidents()
            incidents.require_lab_build(unit, needs_network=self._needs_network(unit, workout))
            attempt = incidents.begin_attempt(self.collection, build_id, retry=True)
            if not attempt:
                return {"build_id": build_id, "state": workout.get('state')}
            self.logger.info(
                f'received request to {PubSub.Actions.BUILD.name} workout with id {build_id}',
                **log_args
            )
            # For BUILD, we might need a different handler or extra attributes
            message_attrs[self.pubsub_keys.HANDLER] = str(PubSub.Handlers.BUILD.value)
            message_attrs[self.pubsub_keys.KEY_TYPE] = str(DbCollections.WORKOUT.value)
            message_attrs[self.pubsub_keys.BUILD_ATTEMPT_ID] = attempt

        # After building the message_attrs, call a single function that decides
        # whether to invoke directly or via Pub/Sub.
        self._send_or_debug(message_attrs, debug_mode)

        return {"build_id": build_id, "state": workout.get('state')}

    async def process_question_response(
        self,
        build_id: str,
        question_key: [str, int],
        request: Request
    ) -> dict | None:
        self.workout = self.get(build_id, as_dict=True)
        log_args = {
            'workout_id': build_id,
            'question_key': question_key,
            'origin': request.client.host
        }

        if self.workout and self.workout.get('lms_integration') is not None:
            unit = self.db.get(collection_name=DbCollections.UNIT, doc_id=self.workout['parent_id'])
            workout = self._submit_lms_question(unit, self.workout, str(question_key))
            self._validate(workout, DbOperationTypes.UPDATE)
            self.db.update(collection_name=self.collection, doc_id=build_id, data=workout)
        elif self.workout and self.workout.get('assessment') is not None:
            try:
                json_data = await request.json()
                check_auto = json_data.get('check_auto', False)
                response = json_data.get('response', None)
                correct, update = self._evaluate_question(question_key, check_auto, response)
                if correct and update:
                    self.db.update(collection_name=self.collection, doc_id=build_id, data=self.workout)
            except (JSONDecodeError, AttributeError):
                self.logger.warning(
                    f'{self.class_name}:{build_id} - '
                    f'Attempted to validate question {question_key} but request did '
                    f'not contain a valid JSON object. Ignoring ...',
                    **log_args
                )
            return self._student_assessment(self.workout['assessment'])
        else:
            self.logger.error(
                f"{self.class_name}:{build_id} - Auto assessment error for workout. "
                f"Either the workout is invalid or the workout has no associated assessment",
                **log_args
            )
            raise NotFound(message="Either the workout is invalid or the workout has no associated assessment")

    async def update(
        self,
        build_id: str,
        request: Request,
        requester: AgogeUser
    ) -> None:
        """
        Args:
            requester (AgogeUser): User initiating request
            build_id (str): ID of unit to update
            request (Request): Request

        Raises:
            BadRequest: Missing or Invalid Data
            NotFound: Invalid or missing build_id
            Unauthorized: User is not an admin
        """
        if not requester.is_admin:
            raise Unauthorized(message="User is not authorized to make this request")

        json_data = await request.json()
        if not json_data:
            raise BadRequest(message="PATCH request made but no data was found")

        student_email = json_data.get('student_email')
        if not student_email:
            raise BadRequest(message="Unsupported item for PATCH request")

        workout = self.get(build_id, as_dict=True)
        student_email = student_email.lower()
        self._validate({**workout, 'student_email': student_email}, DbOperationTypes.UPDATE)
        self.logger.info(f'update workout with id {build_id} from user with id {requester.uid}',
                         workout_id=build_id, user=requester.uid)
        patch = {'student_email': student_email}
        if workout.get('student_email') != student_email:
            patch['runtime_student_name'] = None
        self.db.update(collection_name=self.collection, doc_id=build_id, data=patch)

    def _build_incidents(self):
        return BuildIncidents(self.db, self.env.project)

    def _require_rebuild_capacity(self, workout):
        unit = self.db.get(collection_name=DbCollections.UNIT, doc_id=workout['parent_id']) or {}
        if not self._needs_network(unit, workout):
            return
        if hold := self._build_incidents().active_hold():
            networks = NetworksClient()
            try:
                for network in workout['networks']:
                    networks.get(
                        project=self.env.project, network=f"{workout['id']}-{network['name']}",
                        retry=None, timeout=5,
                    )
            except GoogleAPIError as error:
                raise BuildQuotaHold(hold) from error

    @staticmethod
    def _needs_network(unit, workout=None):
        return (unit.get('unit_type') != BuildConstants.UnitType.COMMUNITY
                and bool((workout or {}).get('networks') or unit.get('networks')))

    def _claim_workout(self, workout: dict, debug_mode: bool, *, unit: dict | None = None) -> str:
        """Returns the workout id, first publishing its BUILD if it has not been built yet."""
        workout_id = workout['id']
        if workout.get('state', WorkoutStates.NOT_BUILT.value) == WorkoutStates.NOT_BUILT.value:
            if unit is None:
                unit = self.db.get(collection_name=DbCollections.UNIT, doc_id=workout.get('parent_id')) or {}
            incidents = self._build_incidents()
            incidents.require_lab_build(unit, needs_network=self._needs_network(unit, workout), public=True)
            attempt = incidents.begin_attempt(self.collection, workout_id)
            if not attempt:
                return workout_id
            message_attrs = {
                self.pubsub_keys.HANDLER: str(PubSub.Handlers.BUILD.value),
                self.pubsub_keys.ACTION: str(PubSub.Actions.BUILD.value),
                self.pubsub_keys.COURSE_OBJECT: str(PubSub.CourseObjects.WORKOUT.value),
                self.pubsub_keys.KEY_TYPE: str(DbCollections.WORKOUT.value),
                self.pubsub_keys.BUILD_ID: str(workout_id),
                self.pubsub_keys.BUILD_ATTEMPT_ID: attempt,
            }
            self._send_or_debug(message_attrs, debug_mode=debug_mode)
        return workout_id

    def _ctf_team_workout_id(self, ctf_event_id: str, student_email: str) -> str | None:
        """The workout of the active CTF board whose roster lists the email, else None."""
        # One array filter only: combining it with an equality filter can need a composite index.
        boards = self.db.query(
            collection_name=DbCollections.CTF_BOARD,
            filters=[('members', DbOperators.ARRAY_CONTAINS, student_email)],
        ) or []
        return next((
            board.get('workout_id') for board in boards
            if board.get('ctf_id') == ctf_event_id and board.get('active', True)
        ), None)

    def _find_existing_workout(
        self,
        unit: dict,
        student_email: str,
        accessibility_features: bool,
        debug_mode: bool = False
    ) -> tuple[str, bool] | tuple[None, None]:
        """
        Looks for an existing workout in the unit with the given student email address.
        If the workout has not been built, then build at this time
        Args:
            unit (Datastore): The datastore record of the unit
            student_email (str): email address to look for
            accessibility_features (bool): Enables VM accessibility features
            debug_mode (bool): Whether to call the functions directly. If false, the build command is sent to PubSub

        Returns: workout_id:str or None, Bool (True iff record doesn't need to be created)
        """
        filters = [('parent_id', DbOperators.EQUAL, unit['id'])]
        workout_list = self.db.query(collection_name=self.collection, filters=filters)
        if ctf_event_id := unit.get('ctf_event_id'):
            # Roster-only: an email resolves to its team's workout, shared by every teammate.
            team_workout_id = self._ctf_team_workout_id(ctf_event_id, student_email)
            for workout in workout_list:
                if team_workout_id and workout.get('id') == team_workout_id:
                    return self._claim_workout(workout, debug_mode, unit=unit), True
            raise NotOnRoster(message=f"{student_email} is not on the roster of CTF event {ctf_event_id}")

        for workout in workout_list:
            if workout.get('student_email', '').lower() == student_email:
                return self._claim_workout(workout, debug_mode, unit=unit), True

        # No workout found. Determine if a new one should be built. If not, return None.
        max_builds = min(int(self.env.max_workspaces), int(unit['workspace_settings'].get('count', 10000)))
        lms_build = bool(unit.get("lms_integration"))
        if len(workout_list) < max_builds and not lms_build:
            self._build_incidents().require_lab_build(
                unit, needs_network=self._needs_network(unit), public=True,
            )
            claimed_by = json.dumps({
                'student_email': student_email.lower(),
                'accessibility_features': accessibility_features
            })
            workout_id = IdGenerator.build_id()
            message_attrs = {
                self.pubsub_keys.HANDLER: str(PubSub.Handlers.BUILD.value),
                self.pubsub_keys.ACTION: str(PubSub.Actions.BUILD.value),
                self.pubsub_keys.COURSE_OBJECT: str(PubSub.CourseObjects.UNIT.value),
                self.pubsub_keys.BUILD_ID: str(unit['id']),
                self.pubsub_keys.CHILD_ID: workout_id,
                self.pubsub_keys.CLAIMED_BY: claimed_by,
                self.pubsub_keys.CHILD_BUILD_ATTEMPT_ID: uuid4().hex,
            }
            if parent_attempt := unit.get('build_attempt_id'):
                message_attrs[self.pubsub_keys.BUILD_ATTEMPT_ID] = parent_attempt
            self._send_or_debug(message_attrs, debug_mode=debug_mode)
            return workout_id, False
        else:
            return None, None

    def _get_server_records(
        self,
        parent_id: str,
    ) -> List[dict]:
        return self.db.query(
            collection_name=DbCollections.SERVER,
            filters=[('parent_id', DbOperators.EQUAL, parent_id)]
        ) or []

    def _evaluate_question(
        self,
        question_key: int,
        check_auto: bool,
        response: str = None,
    ) -> tuple[bool, bool]:
        """
        Loop through the class questions object for the correct question and
        determine if the response is correct.
        Args:
            question_key (int):
            response (str):

        Returns: Correct (bool), Update Obj(bool)
        """
        for question in self.workout['assessment'].get('questions') or []:
            if question['id'] != question_key:
                continue

            if question['type'] == 'auto':
                if check_auto:
                    return question['complete'], False
                question['complete'] = True
                return True, True

            if response and not question['complete']:
                question.setdefault('responses', []).append(response)
                if question['answer'] == response:
                    question['complete'] = True
                    return True, True
        return False, True

    def _submit_lms_question(
        self,
        unit: dict,
        workout: dict,
        question_key: str
    ) -> dict:
        """
        Auto assess a question for the LMS based on the unit and question passed in.
        The workout is an object variable.

        Args:
            unit (Any): Datastore entity
            question_key (str): A unique identifier of the question being auto assessed
        Returns: None
        """
        course_code = unit['lms_integration']['lms_connection']['course_code']
        student_email = self.workout.get('student_email')
        if not student_email:
            raise BadRequest("Missing or invalid student email")

        log_args = {
            'student': student_email,
            'workout_id': workout['id']
        }

        lms_type = unit['lms_integration']['lms_connection']['lms_type']
        if lms_type == BuildConstants.LMS.CANVAS:
            url = unit['lms_integration']['lms_connection'].get('url')
            api_key = unit['lms_integration']['lms_connection'].get('api_key')
            lms = LMSCanvas(url=url, api_key=api_key, course_code=course_code)
        else:
            self.logger.error(
                f"{self.class_name}:{workout['id']} - Unsupported LMS found for workout  "
                f"when attempting to auto grade for {student_email}",
                lms_type=lms_type,
                **log_args
            )
            raise ValueError("Unsupported LMS unit")

        quiz_key = workout['lms_integration'].get('quiz_key', None)
        questions = workout['lms_integration'].get('questions', None)
        answered = False
        for question in questions:
            if str(question['question_key']) == question_key and not question.get('complete', False):
                added_points = question['points_possible']
                question['complete'] = True
                self.logger.info(
                    f"{self.class_name}:{unit['id']} - Automated assessment submitted "
                    f"for\nUnit\n Question {question['question_text']}\n"
                    f"Student: {student_email}",
                    **log_args
                )
                lms.mark_question_correct(
                    quiz_id=quiz_key,
                    student_email=student_email,
                    added_points=added_points
                )
                answered = True
                break
            elif question['question_key'] == question_key and question.get('complete', False):
                answered = True
                break

        if not answered:
            self.logger.warning(
                f"{self.class_name}:{unit['id']} - Auto assessment submitted for quiz: "
                f"{quiz_key} and student {student_email}, but "
                f"the question id {question_key} could not be found in the quiz!",
                **log_args
            )
        return workout

    def _clean_object(
        self,
        workouts: dict | List
    ) -> dict | List:
        """Remove any assessment keys and answers, and any hidden servers, from student response object"""
        if isinstance(workouts, list):
            return [self._clean_object(i) for i in workouts]
        else:
            # The workout's copy of the spec lists hidden servers too, with their connections
            if servers := workouts.get('servers'):
                workouts['servers'] = [server for server in servers if not server.get('hidden', False)]
            if assessment := workouts.get('assessment'):
                assessment = self._student_assessment(assessment)
                workouts['assessment'] = assessment
                if questions := assessment.get('questions', []):
                    for question in questions:
                        question['answer'] = ''
            elif lms := workouts.get('lms_integration'):
                if questions := lms.get('questions', []):
                    for question in questions:
                        question['answers']['answer_text'] = ""
        return workouts

    @staticmethod
    def _student_assessment(assessment: dict) -> dict:
        # Typed checks are instructor test definitions, not student questions.
        return {key: value for key, value in assessment.items() if key != 'checks'}

    def _validate(
        self,
        workout: dict,
        action: Enum
    ) -> None:
        try:
            WorkoutModel(**workout)
        except ValidationError as e:
            msg = f"{self.collection.name} {action.value} failed with validation errors: {e}"
            self.logger.error(msg, action=action.value, workout_id=workout['id'])
            raise BadRequest(msg)

    def _send_or_debug(
        self,
        message_attrs: dict,
        debug_mode: bool
    ) -> None:
        """
        Either publish to Pub/Sub or directly invoke the Cloud Function,
        depending on debug_mode.
        """
        if debug_mode:
            self.logger.info(
                f"Debug mode active. Invoking Cloud Function locally with attributes: {message_attrs}"
            )
            self._invoke_cloud_function_debug(message_attrs)
        else:
            self.pubsub_manager.msg(**message_attrs)

    def _invoke_cloud_function_debug(
        self,
        message_attrs: dict
    ) -> None:
        """Run a local worker only when configured by the calling process."""
        dispatcher = getattr(self, 'debug_dispatch', None)
        if dispatcher is None:
            raise BadRequest('Local debug execution requires a configured local dispatcher')
        dispatcher(message_attrs)

    def _require_unit_instructor(
        self,
        workout: dict,
        requester: AgogeUser | AnonymousAppUser
    ) -> None:
        """Raise Unauthorized unless the requester is an admin or an instructor of the workout's unit."""
        if not requester.is_authorized:
            raise Unauthorized(message="Instructor access is required for this workout action")
        if requester.is_admin:
            return
        unit = self.db.get(collection_name=DbCollections.UNIT, doc_id=workout.get('parent_id'))
        if not unit:
            raise Unauthorized(message="Instructor access is required for this workout action")
        Unit._require_instructor_access(unit, requester)

    @staticmethod
    def _safe_to_perform_action(
        action: int,
        workout: dict
    ) -> bool:
        """Validate the incoming PubSub action is safe to perform"""
        s = WorkoutStates
        state = workout.get('state')
        if action == PubSub.Actions.NUKE.value:
            return state in [s.READY.value, s.RUNNING.value, s.BROKEN.value]
        elif action == PubSub.Actions.DELETE.value:
            return state in (
                s.READY.value, s.NOT_BUILT.value, s.BROKEN.value, s.RUNNING.value,
                s.DELETING_SERVERS.value, s.COMPLETED_DELETING_SERVERS.value,
            )
        elif action == PubSub.Actions.STOP.value:
            return state in [s.RUNNING.value, s.BROKEN.value]
        elif action == PubSub.Actions.START.value:
            return state in [s.READY.value, s.BROKEN.value]
        return True
