from datetime import datetime, timezone

from common.constants.build_constants import BuildConstants
from common.constants.database import DbCollections, DatabaseTypes, DATABASE_NAME
from common.constants.pub_sub import PubSub
from common.constants.states import UnitStates, WorkoutStates
from common.document_database import DocumentDatabaseFactory
from common.utilities.build_incidents import BuildIncidents, BuildQuotaHold
from common.utilities.gcp.cloud_env import CloudEnv
from common.utilities.gcp.cloud_logger import Logger, LoggerNames
from common.utilities.gcp.compute.quota_failure import ComputeQuotaFailure

from common.utilities.gcp.pubsub_manager import PubSubManager

from cloud_fn_utilities.build_execution import (
    BuildExecution, BuildPending, BuildSuperseded, build_execution, record_build_event, server_owner,
)
from cloud_fn_utilities.course_objects.compute.factory import ComputeManagerFactory
from cloud_fn_utilities.server_specific.guacamole.display_proxy import DisplayProxy
from cloud_fn_utilities.course_objects.unit.factory_unit import UnitFactory
from cloud_fn_utilities.course_objects.workout.factory_workout import WorkoutFactory


class BuildHandler:
    RESUME_PUBLISH_TIMEOUT_SECONDS = 30

    def __init__(
        self,
        event_attributes,
        env_dict: dict = None,
        debug_mode: bool = False
    ) -> None:
        self.class_name = self.__class__.__name__
        self.log_name = LoggerNames.CLOUD_FN
        self.env = CloudEnv(env_dict=env_dict) if env_dict else CloudEnv()
        self.env_dict = self.env.get_env()
        self.debug_mode = debug_mode
        self.logger = Logger(self.log_name, class_name=self.class_name)
        self.event_attr_keys = PubSub.EventAttributes
        self.event_attributes = event_attributes
        self.event_id = None
        self.db = DocumentDatabaseFactory.create_db_object(
            db_type=DatabaseTypes.firestore,
            database_name=DATABASE_NAME
        )

    def route(self) -> None:
        try:
            execution, stage = self._execution()
        except BuildSuperseded:
            self.logger.info('Skipped a lab server build with no current owner')
            return
        if execution is None:
            self._dispatch()
            return

        incidents = BuildIncidents(self.db, self.env.project)
        workout_id = execution.target_id if execution.collection == DbCollections.WORKOUT else None
        location = {
            'unit_id': execution.unit_id,
            'workout_id': workout_id,
            'attempt_id': execution.attempt_id,
        }
        joins_workout = self.event_attributes.get(self.event_attr_keys.CHILD_ID)
        resolves_owner = not execution.server_id and not joins_workout
        log_owner = False
        log_failure = False
        ready_states = (UnitStates.READY.value, UnitStates.RUNNING.value)
        with build_execution(execution):
            try:
                owner = execution.check()
                # Solo Units launch independent Workouts and have no shared resources to build.
                log_owner = resolves_owner and (
                    workout_id is not None or owner.get('unit_type') == BuildConstants.UnitType.COMMUNITY.value
                )
                if owner.get('state') not in ready_states or joins_workout:
                    if log_owner and not execution.resume:
                        self._record_event('build_started', location)
                    log_failure = log_owner or execution.server_id is not None
                    self._dispatch()
                    log_failure = False
                    owner = execution.check()
            except BuildSuperseded:
                self.logger.info('Skipped an obsolete lab build', **location)
            except BuildPending as pending:
                self._resume(execution, location, pending)
            except (ComputeQuotaFailure, BuildQuotaHold) as error:
                if getattr(error, '_lab_incident_recorded', False):
                    raise
                if isinstance(error, ComputeQuotaFailure) and (
                    error.category != 'allocation'
                    and not (error.category == 'rate' and error.action in ('create', 'insert'))
                ):
                    if log_failure:
                        self._record_event('build_error', location, stage=self._failure_stage(error, stage),
                                           reason=type(error).__name__, resource=execution.server_id)
                    raise
                details = {
                    **location,
                    'stage': self._failure_stage(error, stage),
                    'event_id': self.event_id,
                    'target_patch': {
                        'state': WorkoutStates.BROKEN.value,
                        'state_timestamp': datetime.now(timezone.utc).isoformat(),
                        **({'active': False} if workout_id else {}),
                    },
                }
                record = incidents.record_blocked if isinstance(error, BuildQuotaHold) else incidents.record_quota
                record(error, **details)
                if self.debug_mode:
                    error._lab_incident_recorded = True
                    raise
            except Exception as error:
                if log_failure:
                    self._record_event('build_error', location, stage=stage, reason=type(error).__name__,
                                       resource=execution.server_id)
                raise
            else:
                if resolves_owner and owner.get('state') in ready_states:
                    if log_owner:
                        self._record_event('build_completed', location)
                    incidents.resolve_target(**location, resolution='build_succeeded')

    def _resume(self, execution, location, pending):
        """Keep a build alive whose Compute creates outlasted this delivery."""
        if execution.server_id:
            # The server stays BUILDING. Its parent is still waiting and resends
            # this build when it resumes, which rejoins the recorded operation.
            self.logger.info(f'{pending} The parent build will resume it.', **location)
            return
        resume = execution.resume + 1
        self.logger.warning(f'{pending} Resuming the build (resume {resume}).', **location)
        PubSubManager(PubSub.Topics.AGOGE, env_dict=self.env_dict).msg(**{
            **self.event_attributes,
            self.event_attr_keys.BUILD_RESUME: resume,
        }).result(timeout=self.RESUME_PUBLISH_TIMEOUT_SECONDS)

    def _record_event(self, kind, location, **details):
        record_build_event(self.db, self.env.project, self.logger, kind, event_id=self.event_id, **location, **details)

    def _execution(self):
        course_object = self.event_attributes.get(self.event_attr_keys.COURSE_OBJECT)
        build_id = self.event_attributes.get(self.event_attr_keys.BUILD_ID)
        server_id = None
        if course_object == str(PubSub.CourseObjects.UNIT.value) and build_id:
            collection, stage = DbCollections.UNIT, 'shared_lab'
        elif course_object == str(PubSub.CourseObjects.WORKOUT.value) and build_id:
            collection, stage = DbCollections.WORKOUT, 'workout'
        elif course_object == str(PubSub.CourseObjects.DISPLAY_PROXY.value) and build_id:
            if self.event_attributes.get(self.event_attr_keys.KEY_TYPE) != DbCollections.WORKOUT.value:
                return None, None
            collection, stage = DbCollections.WORKOUT, 'display_proxy'
            server_id = f'{build_id}-display-guacamole-server'
        elif course_object == str(PubSub.CourseObjects.LAB_SERVER.value):
            server_id = self.event_attributes.get(self.event_attr_keys.SERVER_NAME)
            if not server_id:
                return None, None
            collection, build_id = server_owner(self.db, server_id)
            stage = 'server'
            if not collection:
                # A child whose owner was removed cannot safely provision.
                raise BuildSuperseded()
        else:
            return None, None

        unit_id = build_id
        if collection == DbCollections.WORKOUT:
            workout = self.db.get(collection, build_id) or {}
            unit_id = workout.get('parent_id') or build_id
        attempt_id = self.event_attributes.get(self.event_attr_keys.BUILD_ATTEMPT_ID)
        # A local debug run builds in-process and has no topic to resume through.
        resume = None if self.debug_mode else self._resume_count()
        return BuildExecution(self.db, collection, build_id, unit_id, attempt_id, server_id,
                              resume=resume, local_debug=self.debug_mode), stage

    def _resume_count(self):
        try:
            return max(int(self.event_attributes.get(self.event_attr_keys.BUILD_RESUME) or 0), 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _failure_stage(error, stage):
        if isinstance(error, BuildQuotaHold):
            return 'network'
        resource = (error.resource_type or '').lower()
        return {
            'networks': 'network',
            'subnetworks': 'subnetwork',
            'firewalls': 'firewall',
            'instance': 'display_proxy' if stage == 'display_proxy' else 'server',
            'routes': 'route',
            'addresses': 'address',
            'disk': 'disk',
        }.get(resource, stage)

    def _dispatch(self) -> None:
        action = self.event_attributes.get(self.event_attr_keys.ACTION, None)
        course_object = self.event_attributes.get(self.event_attr_keys.COURSE_OBJECT, None)
        if not course_object:
            self.logger.error(
                f"{self.class_name} - No course object provided in cloud function build handler",
                course_object=course_object,
                action=action
            )
            raise ValueError
        elif course_object == str(PubSub.CourseObjects.UNIT.value):
            build_id = self.event_attributes.get(self.event_attr_keys.BUILD_ID, None)
            self.logger.info(
                f"{self.class_name}:{course_object} - Build action called for build_id {build_id}",
                course_object=course_object,
                action=action
            )
            child_id = self.event_attributes.get(self.event_attr_keys.CHILD_ID, None)
            form_data = self.event_attributes.get(self.event_attr_keys.CLAIMED_BY, None)
            unit = UnitFactory.create_unit_object(
                unit_id=build_id,
                workout_id=child_id,
                form_data=form_data,
                env_dict=self.env_dict,
                debug=self.debug_mode
            )
            unit.child_build_attempt_id = self.event_attributes.get(self.event_attr_keys.CHILD_BUILD_ATTEMPT_ID)
            unit.build()
        elif course_object == str(PubSub.CourseObjects.WORKOUT.value):
            build_id = self.event_attributes.get(self.event_attr_keys.BUILD_ID, None)
            if not build_id:
                self.logger.error(
                    f"{self.class_name}:{course_object} - No build id provided for build handler action",
                    course_object=course_object,
                    action=action
                )
                raise ValueError
            workout = WorkoutFactory.create_workout_object(
                workout_id=build_id,
                env_dict=self.env_dict,
                debug=self.debug_mode
            )
            workout.build()
        elif course_object == str(PubSub.CourseObjects.LAB_SERVER.value):
            network_prefix = self.event_attributes.get(self.event_attr_keys.NETWORK_PREFIX, None)
            server_name = self.event_attributes.get(self.event_attr_keys.SERVER_NAME, None)
            if not server_name:
                self.logger.error(
                    f"{self.class_name}:{course_object} - No server_name variable provided "
                    f"for the build handler action",
                    course_object=course_object,
                    action=action
                )
                raise ValueError

            lab_server_mgr = ComputeManagerFactory.create_manager_object(env_dict=self.env_dict, log_name=self.log_name)
            lab_server_mgr.load(server_name=server_name, network_prefix=network_prefix)
            lab_server_mgr.build()
        elif course_object == str(PubSub.CourseObjects.DISPLAY_PROXY.value):
            collection = self.event_attributes.get(self.event_attr_keys.KEY_TYPE, None)
            build_id = self.event_attributes.get(self.event_attr_keys.BUILD_ID, None)

            if not collection:
                self.logger.error(
                    f"{self.class_name}:{course_object} - No key_type provided for the build action!",
                    course_object=course_object,
                    action=action
                )
                raise ValueError
            if not build_id:
                self.logger.error(
                    f"{self.class_name}:{course_object} - No build_id provided for the build action.",
                    course_object=course_object,
                    action=action
                )
                raise ValueError

            try:
                collection_enum = DbCollections(collection)  # Convert string to enum
            except ValueError:
                self.logger.error(
                    f"{self.class_name}:{course_object} - Unsupported collection {collection} supplied to build action",
                    course_object=course_object,
                    action=action
                )
                raise ValueError

            if collection_enum in [DbCollections.WORKOUT]:
                build_spec = self.db.get(collection_name=collection_enum, doc_id=build_id)
            else:
                self.logger.error(
                    f"{self.class_name}:{course_object} - Unsupported collection "
                    f"{collection_enum} supplied to build action",
                    course_object=course_object,
                    action=action
                )
                raise ValueError
            display_proxy = DisplayProxy(
                build_id=build_id,
                build_spec=build_spec,
                collection=collection_enum,
                env_dict=self.env_dict
            )
            display_proxy.build()
        else:
            self.logger.error(
                f"{self.class_name}:{course_object} - Unsupported course_object supplied to build handler",
                course_object=course_object,
                action=action
            )
            raise ValueError

