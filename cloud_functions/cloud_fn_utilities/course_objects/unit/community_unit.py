import math
import time
from datetime import datetime, timezone

from common.exceptions import BadRequest, NotFound
from common.constants.build_constants import BuildConstants
from common.constants.database import DbCollections
from common.constants.pub_sub import PubSub
from common.constants.states import ServerStates, WorkoutStates
from common.models.agoge import UnitModel, ServerModel
from common.services.wireguard_endpoint import WireGuardEndpointRegistry
from common.services.community_proxy_spec import community_proxy, ensure_community_proxy
from common.services.guacamole_tls_startup import strip_guacamole_proxy_identities
from common.utilities.wireguard_firewall import has_public_wireguard_ingress
from cloud_fn_utilities.build_execution import (
    build_message_attempt, ensure_current_build, unfinished_build_error, wait_for_pending_creates,
)

from ...gcp.vpc_manager import VpcManager
from ..compute.factory import ComputeManagerFactory
from ...gcp.firewall_rule_manager import FirewallManager
from ...server_specific.firewall_server import FirewallServer
from ...gcp.packet_mirroring.packet_mirror_factory import PacketMirrorFactory
from ..workout.factory_workout import WorkoutFactory
from .base_unit import BaseUnit


class CommunityUnit(BaseUnit):
    _IDLE_GATEWAY_WAIT_SECONDS = 300
    _IDLE_GATEWAY_POLL_SECONDS = 5

    def __init__(self, unit_model: UnitModel, workout_id=None, form_data=None, debug=False, force=False,
                 env_dict=None):
        super().__init__(unit_model=unit_model, workout_id=workout_id, form_data=form_data, debug=debug, force=force,
                         env_dict=env_dict)
        """
        Manages the lifecycle and operations of a community unit in a cyber training environment.

        This class extends BaseUnit to handle specific functionalities related to community units,
        including building, starting, stopping, deleting, and nuking units and their associated
        servers and network resources.

        Args:
            unit_entity (Entity): The datastore entity representing the unit.
            workout_id (str, optional): Identifier for a specific workout within the unit. Defaults to None.
            form_data (dict, optional): Data associated with web forms, including student and team information.
                                        Defaults to None.
            debug (bool, optional): If True, enables debug mode which may change operational behaviors like
                                    avoiding PubSub messages and synchronous builds. Defaults to False.
            force (bool, optional): Unused parameter, reserved for future use. Defaults to False.
            env_dict (dict, optional): Dictionary of environment variables and configurations. Defaults to None.

        Attributes:
            vpc_manager (VpcManager): Manager for handling VPC operations.
            firewall_manager (FirewallManager): Manager for handling firewall rules.
            promiscuous_mode (Bool): Enables/Disables packet mirroring for environment
            packet_mirroring (PacketMirrorFactory): Factory class for managing packet mirroring resources

        Note:
            The class interacts with multiple GCP services and custom managers for specific operations.
            It is designed to be used within a larger system that manages cyber training environments.
        """
        self.vpc_manager = VpcManager(build_id=self.unit_id, env_dict=self.env_dict)
        self.firewall_manager = FirewallManager(env_dict=self.env_dict)
        self.promiscuous_mode = False
        self.packet_mirroring = (
            PacketMirrorFactory.create_packet_mirror_object(
                build_id=self.unit_id,
                build_type=BuildConstants.UnitType.COMMUNITY.value,
                build=self.unit_model.model_dump(),
                env_dict=self.env_dict,
                debug=self.debug
            )
        )
        self.compute_manager = ComputeManagerFactory.create_manager_object(env_dict=self.env_dict)
        self.__get_workouts()

    def _build_unit(self):
        """
        Initiates the building process of the unit.

        This method manages the state transition of the unit and triggers the building of networks,
        servers, and firewall rules associated with the unit. It handles each stage of the building
        process and transitions the unit's state accordingly.
        """
        self.logger.info(f"{self.class_name}:{self.unit_id} - Beginning a community unit build for unit ID")
        current_state = self.state_manager.get_state()
        if current_state == self.s.BROKEN.value:
            self._resume_broken_initial_build()
            current_state = self.state_manager.get_state()
        # Build deliveries are at-least-once. A delayed delivery must not rewind a
        # Unit that has already entered its runtime or teardown lifecycle.
        if current_state >= self.s.RUNNING.value:
            return

        self._prepare_shared_display_proxy()

        # Re-run an incomplete phase. The GCP managers treat already-created
        # networks/firewall rules as success, which makes a phase safe to resume
        # after a process crash between resource creation and its COMPLETED state.
        if current_state < self.s.COMPLETED_NETWORKS.value:
            if current_state != self.s.BUILDING_NETWORKS.value:
                self.state_manager.state_transition(self.s.BUILDING_NETWORKS)
            for network in self.unit_model.networks:
                self.__set_promiscuous_mode(network=network)
                self.vpc_manager.build(network=network)
            self.state_manager.state_transition(self.s.COMPLETED_NETWORKS)

        # Servers are built asynchronously and kicked off through pubsub messages.
        current_state = self.state_manager.get_state()
        if current_state < self.s.COMPLETED_SERVERS.value:
            if current_state != self.s.BUILDING_SERVERS.value:
                self.state_manager.state_transition(self.s.BUILDING_SERVERS)
            servers = [server for server in self.unit_model.servers or [] if server.community_server]
            self.state_manager.expected_build_servers = {f'{self.unit_id}-{server.name}' for server in servers}
            for server in servers:
                ensure_current_build()
                self.__send_server_build_msg(server)
            if not self.state_manager.are_server_builds_finished():
                # Leave the Unit in BUILDING_SERVERS. The build handler resumes
                # a build whose servers are still being created, and the next
                # delivery reuses server records.
                raise unfinished_build_error(
                    f"Timed out waiting for community servers for Unit {self.unit_id}",
                    self.state_manager,
                )
            self.state_manager.state_transition(self.s.COMPLETED_SERVERS)

        current_state = self.state_manager.get_state()
        if current_state < self.s.COMPLETED_FIREWALL_RULES.value:
            if current_state != self.s.BUILDING_FIREWALL_RULES.value:
                self.state_manager.state_transition(self.s.BUILDING_FIREWALL_RULES)
            if self.unit_model.firewall_rules:
                self.firewall_manager.build(self.unit_id, self.unit_model.firewall_rules)
            self.state_manager.state_transition(self.s.COMPLETED_FIREWALL_RULES)

        # A retry may begin after the network phase, so reconstruct this derived
        # flag from the Unit model before deciding whether to create mirroring.
        self.__set_promiscuous_mode()
        # If needed, build packet mirror resource using previously created firewall rules
        if self.promiscuous_mode:
            self.packet_mirroring.create()

        # Building an idle managed gateway verifies its GCP create operation,
        # then parks it until the first student starts a Workout. Other shared
        # servers retain their existing build behavior.
        self._activate_wireguard_endpoint()
        self._stop_idle_managed_wireguard()
        self.state_manager.state_transition(self.s.READY)
        self.logger.info(f"Finished community unit build for {self.unit_id}!")

    def _stop_idle_managed_wireguard(self):
        gateways = [f'{self.unit_id}-{server.name}' for server in self.unit_model.servers or []
                    if getattr(server, 'community_server', False)
                    and (getattr(server, 'community_proxy', False)
                         or (getattr(server, 'wireguard_gateway', False)
                             and getattr(server, 'wireguard_managed', False)))]
        if not gateways:
            return False
        workouts = self.db_queries.get_children(
            parent_id=self.unit_id, child_collection=DbCollections.WORKOUT)
        if any(workout.get('state') in (WorkoutStates.RUNNING.value, WorkoutStates.STARTING.value)
               for workout in workouts):
            return False
        for name in gateways:
            if self.debug:
                self.compute_manager.load(server_name=name)
                self.compute_manager.stop()
            else:
                self.pubsub_manager.msg(
                    handler=str(PubSub.Handlers.CONTROL.value),
                    action=str(PubSub.Actions.STOP.value), build_id=name,
                    course_object=str(PubSub.CourseObjects.LAB_SERVER.value))
        deadline = time.monotonic() + self._IDLE_GATEWAY_WAIT_SECONDS
        while True:
            records = [self.db.get(collection_name=DbCollections.SERVER, doc_id=name) or {}
                       for name in gateways]
            if all(record.get('state') == ServerStates.STOPPED.value for record in records):
                self.logger.info(f'Parked idle community gateway and display services for Unit {self.unit_id}')
                return True
            if any(record.get('state') in (ServerStates.BROKEN.value, ServerStates.DELETED.value)
                   for record in records) or time.monotonic() >= deadline:
                raise TimeoutError(f'Could not confirm idle WireGuard gateway stopped for Unit {self.unit_id}')
            time.sleep(self._IDLE_GATEWAY_POLL_SECONDS)

    def _prepare_shared_display_proxy(self):
        if not any(not getattr(server, 'community_server', False)
                   and any(getattr(item, 'display', False) for item in getattr(server, 'human_interaction', None) or [])
                   for server in getattr(self.unit_model, 'servers', None) or []):
            return
        proxy = ensure_community_proxy(self.unit_model, self.env.parent_dns_suffix, self.env_dict['project'])
        if proxy is None:
            return
        from cloud_fn_utilities.server_specific.guacamole.community_proxy_bootstrap import prepare_community_proxy

        # Record ownership before allocating cloud identities or signing material.
        # A crash or failed later write must still leave a discoverable cleanup task.
        self.unit_model.community_proxy_cleanup_pending = True
        self.db.update(collection_name=DbCollections.UNIT, doc_id=self.unit_id, data={
            'servers': [server.model_dump() for server in self.unit_model.servers or []],
            'networks': [network.model_dump() for network in self.unit_model.networks or []],
            'firewall_rules': [rule.model_dump() for rule in self.unit_model.firewall_rules or []],
            'community_proxy_cleanup_pending': True,
        })
        bootstrap = prepare_community_proxy(self.unit_id, self.env_dict,
            secret_version_name=proxy.guacamole_secret_version_name)
        proxy.image = bootstrap.get('image', proxy.image)
        proxy.guacamole_secret_version_name = bootstrap['guacamole_secret_version_name']
        proxy.metadata = bootstrap['metadata']
        proxy.service_accounts = bootstrap.get('service_accounts') or bootstrap.get('serviceAccounts')
        proxy.no_service_account = False
        proxy.guacamole_startup_script = None
        self.db.update(collection_name=DbCollections.UNIT, doc_id=self.unit_id, data={
            'servers': [server.model_dump() for server in self.unit_model.servers or []],
            'networks': [network.model_dump() for network in self.unit_model.networks or []],
            'firewall_rules': [rule.model_dump() for rule in self.unit_model.firewall_rules or []],
        })

    def _resume_broken_initial_build(self):
        """Resume an explicit local managed-gateway build, never a stale event.

        BROKEN is numerically after every build checkpoint. Legacy records do
        not retain the failed checkpoint, so infer only the completed network
        phase from live resources, then retry the ordinary shared-server path.
        """
        if not self.debug:
            raise BadRequest('A BROKEN community lab requires an explicit local debug build to resume')
        gateways = [server for server in self.unit_model.servers or []
                    if server.community_server and server.wireguard_gateway and server.wireguard_managed]
        if not gateways or self.unit_model.wireguard_endpoint is None:
            raise BadRequest('Cannot safely infer the initial build checkpoint for this BROKEN community lab')
        endpoint_id = self.unit_model.wireguard_endpoint.id

        def validate(unit, lease, endpoint):
            now = time.time()
            if unit.get('state') != self.s.BROKEN.value:
                raise BadRequest('Lab state changed before recovery; the build was not resumed')
            expires = (unit.get('workspace_settings') or {}).get('expires')
            if (type(expires) not in (int, float) or not math.isfinite(expires) or expires <= now
                    or type(lease.get('expires')) not in (int, float)
                    or not math.isfinite(lease['expires']) or lease['expires'] <= now):
                raise BadRequest('The retained lab or WireGuard lease has expired; delete it and create a new lab')
            if (lease.get('unit_id') != self.unit_id or lease.get('status') != 'reserved'
                    or lease.get('endpoint_id') != endpoint_id):
                raise BadRequest('The WireGuard reservation is missing, released, or belongs to another lab')
            if (endpoint.get('unit_id') != self.unit_id
                    or endpoint.get('status') not in {'reserved', 'error'}):
                raise BadRequest('The WireGuard endpoint is active, retired, or no longer belongs to this lab')

        validate(self.db.get(DbCollections.UNIT, self.unit_id) or {},
                 self.db.get(DbCollections.WIREGUARD_LEASE, self.unit_id) or {},
                 self.db.get(DbCollections.WIREGUARD_ENDPOINT, endpoint_id) or {})
        workouts = self.db_queries.get_children(parent_id=self.unit_id, child_collection=DbCollections.WORKOUT)
        if any(workout.get('state') not in {WorkoutStates.NOT_BUILT.value, WorkoutStates.START.value}
               for workout in workouts):
            raise BadRequest('This BROKEN lab already entered a student workout lifecycle; initial build recovery is blocked')
        blocked = {ServerStates.STOPPING.value, ServerStates.STOPPED.value,
                   ServerStates.EXPIRED.value, ServerStates.MISFIT.value,
                   ServerStates.DELETING.value, ServerStates.DELETED.value}
        for record in self.db_queries.get_servers(parent_id=self.unit_id):
            if record.get('state') in blocked:
                raise BadRequest('A lab server was stopped or retired; initial build recovery is blocked')

        # Completed networks must still exist. Do not recreate a network that
        # could have been removed by a concurrent or earlier teardown.
        try:
            for network in self.unit_model.networks or []:
                name = self.vpc_manager._network_name(self.unit_id, network)
                self.vpc_manager.networks_client.get(resource=name)
                for subnet in network.subnets or []:
                    self.vpc_manager.subnetworks_client.get(
                        resource=self.vpc_manager._subnet_name(name, subnet))
        except NotFound:
            raise BadRequest('A retained lab network is missing; delete the failed lab and create a new one') from None

        unit_ref = self.db.db.collection(DbCollections.UNIT.value).document(self.unit_id)
        lease_ref = self.db.db.collection(DbCollections.WIREGUARD_LEASE.value).document(self.unit_id)
        endpoint_ref = self.db.db.collection(DbCollections.WIREGUARD_ENDPOINT.value).document(endpoint_id)

        def recover(transaction):
            unit_snapshot = unit_ref.get(transaction=transaction)
            lease_snapshot = lease_ref.get(transaction=transaction)
            endpoint_snapshot = endpoint_ref.get(transaction=transaction)
            validate(unit_snapshot.to_dict() if unit_snapshot.exists else {},
                     lease_snapshot.to_dict() if lease_snapshot.exists else {},
                     endpoint_snapshot.to_dict() if endpoint_snapshot.exists else {})
            transaction.set(unit_ref, {
                'state': self.s.COMPLETED_NETWORKS.value,
                'state_timestamp': datetime.now(timezone.utc).isoformat(),
            }, merge=True)

        self.db.transaction(recover)
        self.state_manager.set_build_record(self.unit_id)
        self.logger.info(f'Resuming local managed gateway build for {self.unit_id} after completed networks')

    def start(self):
        """
        Starts the unit by initiating its servers.

        This method transitions the unit's state to START and sends messages to start all associated
        servers. It checks the state of the servers and logs the status.
        """
        self.logger.info(f"{self.class_name}:{self.unit_id} - Beginning to start servers for a community unit")
        self.state_manager.state_transition(self.s.START)
        servers_to_start = self.__get_servers()

        # Start any packet mirror resources
        self.__set_promiscuous_mode()
        if self.promiscuous_mode:
            self.packet_mirroring.start()

        # Start remaining servers
        for server in servers_to_start:
            if self.debug:
                self.compute_manager.load(server_name=server)
                self.compute_manager.start()
            else:
                self.pubsub_manager.msg(
                    handler=str(PubSub.Handlers.CONTROL.value),
                    action=str(PubSub.Actions.START.value),
                    build_id=server,
                    course_object=str(PubSub.CourseObjects.LAB_SERVER.value)
                )

        if not self.state_manager.are_servers_started():
            self.state_manager.state_transition(self.s.BROKEN)
            self.logger.error(f"{self.class_name}:{self.unit_id} - Unit timed out waiting for "
                              f"server builds to complete!")
        else:
            self.state_manager.state_transition(self.s.RUNNING)
            self.logger.info(f"{self.class_name}:{self.unit_id} - Finished starting the Unit")
        self.logger.info(f"{self.class_name}:{self.unit_id} - Finished starting servers for community unit")

    def stop(self):
        """
        Stops the unit by shutting down its servers.

        This method transitions the unit's state to STOPPING and sends messages to stop all associated
        servers. It checks the state of the servers and logs the status.
        """
        self.logger.info(f"{self.class_name}:{self.unit_id} - Beginning to stop servers for a community unit")
        self.state_manager.state_transition(self.s.STOPPING)
        servers_to_stop = self.__get_servers()

        # Stop any packet mirror resources
        self.__set_promiscuous_mode()
        if self.promiscuous_mode:
            self.packet_mirroring.stop()

        # Stop remaining servers
        for server in servers_to_stop:
            if self.debug:
                self.compute_manager.load(server_name=server)
                self.compute_manager.stop()
            else:
                self.pubsub_manager.msg(
                    handler=str(PubSub.Handlers.CONTROL.value),
                    action=str(PubSub.Actions.STOP.value),
                    build_id=server,
                    course_object=str(PubSub.CourseObjects.LAB_SERVER.value)
                )

        if not self.state_manager.are_servers_stopped():
            self.state_manager.state_transition(self.s.BROKEN)
            self.logger.error(f"{self.class_name}:{self.unit_id} - Unit timed out waiting for server "
                              f"builds to complete!")
        else:
            self.state_manager.state_transition(self.s.READY)
            self.logger.info(f"{self.class_name}:{self.unit_id} - Finished stopping servers for the unit!")

    def delete(self):
        """
        Deletes the unit by deleting all servers, including workout servers, and then deleting the network objects
        """
        managed_cleanup_pending = self._managed_wireguard_cleanup_pending()
        if self.state_manager.get_state() == self.s.DELETED.value and not managed_cleanup_pending:
            return
        self.logger.info(f"{self.class_name}:{self.unit_id} - Beginning to delete community unit")
        self.state_manager.state_transition(self.s.DELETING_SERVERS)
        if db := getattr(self, 'db', None):
            wait_for_pending_creates(db, DbCollections.UNIT, self.unit_id)

        # Workouts own student-specific servers and DHCP reservations. Let each
        # workout clean those up and mark itself deleted before tearing down the
        # shared network.
        workouts = self.db_queries.get_children(
            parent_id=self.unit_id,
            child_collection=DbCollections.WORKOUT
        )
        for workout_record in workouts:
            workout_id = str(workout_record['id'])
            if self.debug:
                workout = WorkoutFactory.create_workout_object(
                    workout_id=workout_id,
                    debug=self.debug,
                    env_dict=self.env_dict
                )
                workout.delete()
            else:
                self.pubsub_manager.msg(
                    handler=str(PubSub.Handlers.CONTROL.value),
                    action=str(PubSub.Actions.DELETE.value),
                    build_id=workout_id,
                    course_object=str(PubSub.CourseObjects.WORKOUT.value)
                )

        all_servers_to_wait_for = self.__get_servers()
        servers_to_delete = self.__get_community_servers()

        # Delete any packet mirror resources
        self.__set_promiscuous_mode()
        if self.promiscuous_mode:
            self.packet_mirroring.delete()

        # Check if we need to delete any firewall servers.
        firewall_names = []
        if self.unit_model.firewalls:
            firewalls = self.unit_model.firewalls
            firewall_names = [f'{self.unit_id}-{fw.name}' for fw in firewalls]
            FirewallServer(
                initial_build_id=self.unit_id,
                full_build_model=self.unit_model,
                env_dict=self.env_dict,
                debug=self.debug
            ).delete()
            all_servers_to_wait_for.extend(firewall_names)

        # Delete remaining servers
        for server_name in servers_to_delete:
            if server_name not in firewall_names:
                recovered = self._recover_shared_proxy_delete_record(server_name)
                if recovered is None:
                    recovered = self._recover_gateway_delete_record(
                        server_name, retry_deleted=managed_cleanup_pending)
                if self.debug:
                    try:
                        self.compute_manager.load(
                            server_name=server_name,
                            **({'server_spec': recovered} if recovered else {}),
                        )
                        if self.compute_manager.delete() is False:
                            raise ConnectionError(f'Server deletion was not confirmed for {server_name}')
                    except LookupError:
                        self.logger.warning(f'{self.class_name}:{self.unit_id} - Could not find server {server_name}')
                else:
                    self.pubsub_manager.msg(
                        handler=str(PubSub.Handlers.CONTROL.value),
                        action=str(PubSub.Actions.DELETE.value),
                        build_id=server_name,
                        course_object=str(PubSub.CourseObjects.LAB_SERVER.value)
                    )

        workouts_deleted = self.state_manager.are_workouts_deleted()
        servers_deleted = self.__are_servers_deleted(all_servers_to_wait_for)
        if workouts_deleted and servers_deleted:
            self._cleanup_shared_display_proxy()
            # Firewall rules must be removed before their VPC networks.
            if not self.firewall_manager.delete(self.unit_id):
                raise ConnectionError(
                    f'Firewall deletion was not confirmed for community Unit {self.unit_id}'
                )
            for network in self.unit_model.networks:
                if not self.vpc_manager.delete(network=network):
                    raise ConnectionError(
                        f'VPC deletion was not confirmed for community Unit {self.unit_id}'
                    )
            self.state_manager.state_transition(self.s.DELETED)
            self.logger.info(f"{self.class_name}:{self.unit_id} - Finished deleting the community unit")
        else:
            self.logger.error(
                f"{self.class_name}:{self.unit_id} - Timed out waiting for workout or shared-server "
                f"deletions to complete for community unit"
            )

    def _recover_shared_proxy_delete_record(self, server_name):
        proxy = next((server for server in self.unit_model.servers or []
                      if getattr(server, 'community_proxy', False)
                      and f'{self.unit_id}-{server.name}' == server_name), None)
        if proxy is None:
            return None
        existing = self.db.get(collection_name=DbCollections.SERVER, doc_id=server_name) or {}
        if existing and existing.get('state') != ServerStates.DELETED.value:
            return None
        # A missing/tombstoned document is not evidence that its VM vanished.
        # Restore only deletion metadata and let the normal GCP delete verify it.
        record = proxy.model_dump(exclude_none=True)
        record.update(parent_id=self.unit_id, parent_build_type=self.unit_model.build_type,
                      state=ServerStates.DELETING.value)
        self.db.update(collection_name=DbCollections.SERVER, doc_id=server_name, data=record)
        return record

    def _cleanup_shared_display_proxy(self):
        if (community_proxy(self.unit_model) is None
                and not getattr(self.unit_model, 'community_proxy_cleanup_pending', False)):
            return
        # Called only after every named shared VM's ordinary delete completed.
        from cloud_fn_utilities.server_specific.guacamole.community_proxy_bootstrap import delete_community_proxy
        delete_community_proxy(self.unit_id, self.env_dict)
        self.db.update(collection_name=DbCollections.UNIT, doc_id=self.unit_id,
                       data={'community_proxy_cleanup_pending': False})
        self.unit_model.community_proxy_cleanup_pending = False

    def _managed_wireguard_cleanup_pending(self):
        """Retry cloud resources left behind by a partial parent teardown."""
        if getattr(self.unit_model, 'community_proxy_cleanup_pending', False):
            return True
        if not any(getattr(server, 'wireguard_gateway', False)
                   and getattr(server, 'wireguard_managed', False)
                   for server in getattr(self.unit_model, 'servers', None) or []):
            return False
        lease = self.db.get(collection_name=DbCollections.WIREGUARD_LEASE, doc_id=self.unit_id) or {}
        return bool(lease and lease.get('status') != 'released')

    def _recover_gateway_delete_record(self, server_name, *, retry_deleted=False):
        """Restore only metadata needed by the ordinary managed gateway delete.

        Peer reservation precedes the gateway server record. A process stopped
        between those steps must still confirm VM absence and clean DNS/routes,
        its identity, secret, and endpoint before the parent reports deletion.
        This method never builds a VM or directly releases a reservation.
        """
        gateway = next((server for server in getattr(self.unit_model, 'servers', None) or []
                        if getattr(server, 'community_server', False)
                        and getattr(server, 'wireguard_gateway', False)
                        and getattr(server, 'wireguard_managed', False)
                        and f'{self.unit_id}-{server.name}' == server_name), None)
        if gateway is None:
            return None
        existing = self.db.get(collection_name=DbCollections.SERVER, doc_id=server_name) or {}
        if existing and not (retry_deleted and existing.get('state') == ServerStates.DELETED.value):
            return None
        endpoint = getattr(self.unit_model, 'wireguard_endpoint', None)
        if endpoint is None or endpoint.server_name != server_name:
            raise ValueError(f'Cannot recover gateway cleanup for {server_name}: endpoint ownership is missing')
        server = gateway.model_copy(deep=True)
        server.parent_id = self.unit_id
        server.parent_build_type = self.unit_model.build_type
        server.wireguard_endpoint_id = endpoint.id
        server.hostname = endpoint.hostname
        public_nic = next((nic for nic in server.nics or [] if nic.external_nat), None)
        if public_nic is None:
            raise ValueError(f'Cannot recover gateway cleanup for {server_name}: public interface is missing')
        if endpoint.external_ip_name:
            public_nic.external_ip_name = endpoint.external_ip_name
        unit_routes = [route.model_copy(deep=True) for route in getattr(self.unit_model, 'routes', None) or []
                       if route.next_hop_instance in {server.name, server_name}]
        server.routes = list({route.name: route for route in [*(server.routes or []), *unit_routes]}.values())
        record = server.model_dump(exclude_none=True)
        # A previous DELETED server tombstone must not bypass the ordinary
        # delete's resource checks when its managed lease is still reserved.
        record['state'] = ServerStates.DELETING.value
        self.db.update(collection_name=DbCollections.SERVER, doc_id=server_name, data=record)
        self.logger.info(f'Recovered managed gateway metadata for cleanup: {server_name}')
        return record

    def nuke(self):
        """
        Nukes the unit
        """
        self.logger.error(f"{self.class_name}:{self.unit_id} - Error nuking community unit. Nuking is not "
                          f"implemented yet for community units!")
        pass

    def _activate_wireguard_endpoint(self) -> None:
        """Publish the locator only after the Unit's firewall phase succeeds."""
        endpoint = getattr(self.unit_model, 'wireguard_endpoint', None)
        if not endpoint:
            return
        if not has_public_wireguard_ingress(self.unit_model, endpoint.port):
            raise ValueError(
                f'Refusing to activate WireGuard endpoint {endpoint.id}: the Unit '
                f'does not allow public UDP/{endpoint.port} ingress to its gateway.'
            )
        if any(getattr(server, 'wireguard_managed', False) for server in self.unit_model.servers or []):
            from common.services.wireguard_provisioning import WireGuardProvisioningService

            lease = WireGuardProvisioningService(self.env_dict, db=self.db).get_lease(self.unit_id)
            if (lease.status != 'reserved' or not math.isfinite(lease.expires) or lease.expires <= time.time()
                    or lease.unit_id != self.unit_id or lease.endpoint_id != endpoint.id):
                raise ValueError('The WireGuard lab lease is expired, released, or no longer owns this endpoint')
        WireGuardEndpointRegistry(
            env_dict=self.env_dict,
            db=self.db,
        ).activate(endpoint.id, unit_id=self.unit_id)

    def __send_server_build_msg(self, server: ServerModel):
        """
        Sends a build message for a specified server.

        Args:
            server (ServerModel): The server configuration.

        This private method is responsible for configuring and sending a build message for a given server.
        It sets the server's parent information and internal IP, then either builds the server directly
        or sends a build message through PubSub.
        """
        # Each build receives its own copy. Mutating the UnitModel template can leak
        # generated hostnames and addresses into later student workouts.
        server = server.model_copy(deep=True)
        server_name = f"{self.unit_id}-{server.name}"
        server.parent_id = self.unit_id
        server.parent_build_type = self.unit_model.build_type

        if server.wireguard_gateway:
            endpoint = self.unit_model.wireguard_endpoint
            if endpoint is None:
                raise ValueError(
                    f"WireGuard gateway {server_name} does not have an allocated endpoint."
                )
            if endpoint.server_name != server_name:
                raise ValueError(
                    f"WireGuard endpoint {endpoint.id} belongs to {endpoint.server_name}, not {server_name}."
                )
            server.hostname = endpoint.hostname
            server.wireguard_endpoint_id = endpoint.id
            public_nic = next(
                (nic for nic in server.nics or [] if nic.external_nat),
                None
            )
            if public_nic is None:
                raise ValueError(f"WireGuard gateway {server_name} requires an external NAT interface.")
            if endpoint.external_ip_name:
                public_nic.external_ip_name = endpoint.external_ip_name


        # Static routes are created by the next-hop server's build after that VM
        # exists. This applies to every shared router, not only WireGuard gateways.
        if server.community_server:
            unit_routes = [
                route.model_copy(deep=True)
                for route in getattr(self.unit_model, 'routes', None) or []
                if route.next_hop_instance in {server.name, server_name}
            ]
            routes_by_name = {
                route.name: route
                for route in [*(server.routes or []), *unit_routes]
            }
            server.routes = list(routes_by_name.values())

        if any(bool(nic.direct_connect) for nic in server.nics or []):
            if not server.hostname:
                server.hostname = f"{server_name}{self.env.parent_dns_suffix}"
            server.tags = list(server.tags or [])
            direct_connect_tag = f'{self.unit_id}-direct-connect'
            if direct_connect_tag not in server.tags:
                server.tags.append(direct_connect_tag)

        existing_server = self.db.get(
            collection_name=DbCollections.SERVER,
            doc_id=server_name,
        )
        if existing_server.get('state') == ServerStates.RUNNING.value:
            # A redelivery after the asynchronous build finished is already
            # satisfied; do not overwrite its runtime state or publish again.
            return

        # Omit template nulls so a retry cannot erase state written by the
        # asynchronous LabServer build. Firestore update() merges these fields.
        allowed_email = None
        if server.name == 'display-guacamole-server' and server.community_proxy and server.community_server:
            project = self.env_dict['project']
            if (server.guacamole_secret_version_name or '').startswith(
                f'projects/{project}/secrets/agoge-guac-{self.unit_id}/versions/'
            ):
                allowed_email = f'agoge-guac-{self.unit_id}@{project}.iam.gserviceaccount.com'
        server_data = strip_guacamole_proxy_identities(
            server.model_dump(exclude_none=True), allowed_email=allowed_email,
        )
        if getattr(server, 'community_proxy', False) and server.service_accounts is not None:
            server_data['serviceAccounts'] = server_data['service_accounts']
        for runtime_field in ('state', 'state_timestamp', 'shutoff_timestamp'):
            if runtime_field in existing_server:
                server_data[runtime_field] = existing_server[runtime_field]
        if self.validator(ServerModel, log_location=self.log_name).load(data=server_data):
            self.db.update(collection_name=DbCollections.SERVER, doc_id=server_name, data=server_data)
        if self.debug:
            self.compute_manager.load(server_name=server_name)
            self.compute_manager.build()
        else:
            self.pubsub_manager.msg(
                handler=str(PubSub.Handlers.BUILD.value),
                action=str(PubSub.Actions.BUILD.value),
                server_name=str(server_name),
                course_object=str(PubSub.CourseObjects.LAB_SERVER.value),
                **build_message_attempt(),
            )

    def __get_servers(self):
        """
        Retrieves a list of servers associated with the unit.

        Returns:
            List[str]: A list of server names associated with the unit.

        This private method compiles a list of server names based on the unit's configuration and
        the current workout IDs. It includes both community and individual workout servers.
        """
        self.workout_ids = self.__get_workouts()
        servers = []
        for server in self.unit_model.servers or []:
            if server.community_server:
                server_name = f"{self.unit_id}-{server.name}"
                servers.append(server_name)
            else:
                for workout_id in self.workout_ids:
                    server_name = f"{workout_id}-{server.name}"
                    servers.append(server_name)
        return servers

    def __get_community_servers(self):
        return [
            f"{self.unit_id}-{server.name}"
            for server in self.unit_model.servers or []
            if server.community_server
        ]

    def __are_servers_deleted(self, server_names):
        """Wait for every named server, including workout-owned servers, to be deleted."""
        wait_time = 0
        deleted_states = {
            self.state_manager.server_states.DELETED.value,
        }

        while wait_time < self.state_manager.MAX_WAIT_TIME:
            all_deleted = True
            for server_name in server_names:
                server = self.db.get(collection_name=DbCollections.SERVER, doc_id=server_name)
                if server and server.get('state') not in deleted_states:
                    all_deleted = False
                    break
            if all_deleted:
                return True
            time.sleep(self.state_manager.SLEEP_TIME)
            wait_time += self.state_manager.SLEEP_TIME
        return False

    def __get_workouts(self):
        workouts = self.db_queries.get_children(parent_id=self.unit_id, child_collection=DbCollections.WORKOUT)
        workout_ids = []
        for workout in workouts:
            if workout.get('state') != WorkoutStates.DELETED.value:
                workout_ids.append(workout['id'])
        return workout_ids

    def __set_promiscuous_mode(self, network=None):
        """Checks if promiscuous mode is enabled in network"""
        if network:
            if not self.promiscuous_mode:
                self.promiscuous_mode = any(subnet.promiscuous_mode for subnet in network.subnets)
        else:
            if networks := self.unit_model.networks or []:
                for network in networks:
                    if not self.promiscuous_mode:
                        self.promiscuous_mode = any(
                            subnet.promiscuous_mode
                            for subnet in network.subnets
                        )

    def _wait_until_unit_is_ready_for_servers(self):
        wait_time = 5
        max_iterations = 20
        for _ in range(max_iterations):
            ensure_current_build()
            unit = self.db.get(DbCollections.UNIT, self.unit_id) or {}
            state = unit.get('state')
            if state is not None and self.s.COMPLETED_NETWORKS.value <= state <= self.s.READY.value:
                return
            if state is not None and state > self.s.READY.value:
                raise BadRequest(f'Community lab {self.unit_id} is unavailable for new workouts')
            time.sleep(wait_time)
        raise TimeoutError(f'Timed out waiting for community lab {self.unit_id} networks')
