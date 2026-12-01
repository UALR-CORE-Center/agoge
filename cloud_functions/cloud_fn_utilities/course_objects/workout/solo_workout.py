from common.constants.build_constants import BuildConstants
from common.constants.database import DbCollections
from common.constants.pub_sub import PubSub
from common.constants.states import ServerStates
from common.utilities.timestamps import Timestamps
from common.models.agoge import ServerModel, UnitModel, WorkoutModel
from common.services.guacamole_tls_startup import strip_guacamole_proxy_identities

from cloud_fn_utilities.server_specific.guacamole.display_proxy import DisplayProxy
from cloud_fn_utilities.build_execution import (
    build_message_attempt, current_build_execution, ensure_current_build, unfinished_build_error,
    wait_for_pending_creates,
)
from ...server_specific.firewall_server import FirewallServer
from .base_workout import BaseWorkout
from ...gcp.packet_mirroring.packet_mirror_factory import PacketMirrorFactory


class SoloWorkout(BaseWorkout):
    def __init__(
        self,
        workout_id: str,
        workout_model: WorkoutModel,
        unit_model: UnitModel,
        duration_hours: int = 2,
        debug: bool = False,
        env_dict: dict = None
    ) -> None:
        super().__init__(
            workout_id=workout_id,
            workout_model=workout_model,
            unit_model=unit_model,
            duration_hours=duration_hours,
            debug=debug,
            env_dict=env_dict
        )
        self.class_name = self.__class__.__name__
        self.packet_mirroring = (
            PacketMirrorFactory.create_packet_mirror_object(
                build_id=self.workout_id,
                build=self.workout.model_dump(),
                env_dict=self.env_dict,
                debug=self.debug
            )
        )

    def build(self):
        self._reset_expiration()
        if not self.workout.networks:
            if self.workout.web_applications is not None:
                self.state_manager.state_transition(self.s.RUNNING)
                self.logger.info(f"{self.class_name}:{self.workout_id} - No compute assets required for workout.")
                self.logger.info(f"{self.class_name}:{self.workout_id} - Finished building workout.")
            else:
                self.logger.info(f"{self.class_name}:{self.workout_id} - No compute assets to build for workout.")
            return

        if not (state := self.state_manager.get_state()):
            self.state_manager.state_transition(self.s.START)
        elif state == self.s.DELETED.value:
            now = Timestamps.get_current_timestamp_utc()
            if now < self.unit_model.workspace_settings.expires:
                self.state_manager.state_transition(self.s.START)
            else:
                self.logger.error(f"{self.class_name}:{self.workout_id} - Attempt to rebuild workout failed: "
                                  f"Unit is already expired!")
                return

        if self.state_manager.get_state() < self.s.COMPLETED_NETWORKS.value:
            if self.state_manager.get_state() != self.s.BUILDING_NETWORKS.value:
                self.state_manager.state_transition(self.s.BUILDING_NETWORKS)
            networks = self.workout.networks or []
            for network in networks:
                self.__set_promiscuous_mode(network=network)
                self.vpc_manager.build(network=network)
            self.state_manager.state_transition(self.s.COMPLETED_NETWORKS)

        servers = self.workout.servers or []
        firewalls = self.workout.firewalls or []
        self.state_manager.expected_build_servers = {
            f'{self.workout_id}-{server.name}' for server in [*servers, *firewalls]
        } | {f'{self.workout_id}-display-guacamole-server'}
        if any(fw.type == BuildConstants.Firewalls.FirewallTypes.FORTINET for fw in firewalls):
            self.state_manager.expected_build_servers.add(f'{self.workout_id}-fortimanager')

        # Reissue idempotent child requests if a delivery ended mid-publish.
        if self.state_manager.get_state() < self.s.BUILDING_FIREWALL_RULES.value:
            if self.state_manager.get_state() != self.s.BUILDING_SERVERS.value:
                self.state_manager.state_transition(self.s.BUILDING_SERVERS)
            # Build the Guacamole Proxy first, so it will be ready when the students hit the landing page.
            if self.debug:
                DisplayProxy(
                    build_id=self.workout_id,
                    build_spec=self.workout,
                    collection=DbCollections.WORKOUT,
                    env_dict=self.env_dict
                ).build()
            else:
                self.pubsub_manager.msg(
                    handler=str(PubSub.Handlers.BUILD.value),
                    action=str(PubSub.Actions.BUILD.value),
                    key_type=str(DbCollections.WORKOUT.value),
                    build_id=str(self.workout_id),
                    course_object=str(PubSub.CourseObjects.DISPLAY_PROXY.value),
                    **build_message_attempt(),
                )

            for server in servers:
                ensure_current_build()
                server_name = f"{self.workout_id}-{server.name}"
                existing = self.db.get(DbCollections.SERVER, server_name) or {}
                if existing.get('state') == ServerStates.RUNNING.value:
                    continue
                server.parent_id = self.workout_id
                server.parent_build_type = self.workout.build_type
                server.firewall_rules = self.workout.firewall_rules or []

                # Persist generated runtime connection settings for the web UI.
                if self._configure_direct_connect_server(server, server_name):
                    self.update_record(doc_id=self.workout_id, data=self.workout, update_keys=['servers'])

                server_data = strip_guacamole_proxy_identities(server.model_dump(exclude_none=True))
                if execution := current_build_execution():
                    execution.update(DbCollections.SERVER, server_name, server_data)
                else:
                    self.db.update(DbCollections.SERVER, server_name, server_data)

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

            # Check if we need to build a firewall server on network
            if self.workout.firewalls:
                FirewallServer(
                    initial_build_id=self.workout_id,
                    full_build_model=self.workout,
                    env_dict=self.env_dict,
                    debug=self.debug
                ).build()

        if self.state_manager.get_state() < self.s.COMPLETED_FIREWALL_RULES.value:
            if self.state_manager.get_state() != self.s.BUILDING_FIREWALL_RULES.value:
                self.state_manager.state_transition(self.s.BUILDING_FIREWALL_RULES)
            if (firewall_rules := self.workout.firewall_rules) is not None:
                self.firewall_manager.build(self.workout_id, firewall_rules)
            self.state_manager.state_transition(self.s.COMPLETED_FIREWALL_RULES)

        if self.promiscuous_mode:
            self.packet_mirroring.create()

        if (execution := current_build_execution()) and execution.resume:
            self._resume_server_builds()
        if not self.state_manager.are_server_builds_finished():
            raise unfinished_build_error(
                f'Workout {self.workout_id} is still waiting for server builds',
                self.state_manager,
            )
        else:
            self.state_manager.state_transition(self.s.RUNNING)
            self.logger.info(f"{self.class_name}:{self.workout_id} - Finished building Workout!")

    def _resume_server_builds(self):
        """Send each server still BUILDING a worker that rejoins its recorded Compute create.

        A resumed delivery is past the stage that issues the child builds. The server records are
        reused as written: preparing them again would rotate the display proxy's credentials.
        """
        prefix = f'{self.workout_id}-'
        for server in self.db_queries.get_servers(parent_id=self.workout_id):
            name = server.get('name')
            if not name or server.get('state') != ServerStates.BUILDING.value:
                continue
            ensure_current_build()
            self.pubsub_manager.msg(
                handler=str(PubSub.Handlers.BUILD.value),
                action=str(PubSub.Actions.BUILD.value),
                server_name=name if name.startswith(prefix) else f'{prefix}{name}',
                course_object=str(PubSub.CourseObjects.LAB_SERVER.value),
                **build_message_attempt(),
            )

    def start(self):
        self._add_build_action(PubSub.Actions.START.value, True)
        self.state_manager.state_transition(self.s.STARTING)
        servers_to_start = self.db_queries.get_servers(self.workout_id)

        # Packet mirroring resources are managed separately from normal compute instances
        self.__set_promiscuous_mode()
        if self.promiscuous_mode:
            self.packet_mirroring.start()

        # Start remaining servers
        for server in servers_to_start:
            server_name = f'{server["parent_id"]}-{server["name"]}'
            if self.debug:
                self.compute_manager.load(server_name=server_name)
                self.compute_manager.start()
            else:
                self.pubsub_manager.msg(
                    handler=str(PubSub.Handlers.CONTROL.value),
                    action=str(PubSub.Actions.START.value),
                    build_id=server_name,
                    course_object=str(PubSub.CourseObjects.LAB_SERVER.value)
                )

        if not self.state_manager.are_servers_started():
            self.state_manager.state_transition(self.s.BROKEN)
            self.logger.error(f"{self.class_name}:{self.workout_id} - Workout timed out waiting for server builds "
                              f"to complete!")
        else:
            self.state_manager.state_transition(self.s.RUNNING)
            self.logger.info(f"{self.class_name}:{self.workout_id} - Finished starting the Workout!")

        self.workout = self.get_record()
        self.workout.shutoff_timestamp = Timestamps.get_current_timestamp_utc(
            add_seconds=self.duration_seconds
        )
        self.update_record(doc_id=self.workout_id, data=self.workout, update_keys=['shutoff_timestamp'])

    def stop(self):
        self._add_build_action(PubSub.Actions.STOP.value, True)
        servers_to_stop = self.db_queries.get_servers(parent_id=self.workout_id)

        if servers_to_stop:
            self.state_manager.state_transition(self.s.STOPPING)

            # Packet mirroring resources are handled separately from normal compute instances
            self.__set_promiscuous_mode()
            if self.promiscuous_mode:
                self.packet_mirroring.stop()

            # Stop remaining servers
            for server in servers_to_stop:
                server_name = f'{server["parent_id"]}-{server["name"]}'
                if self.debug:
                    self.compute_manager.load(server_name=server_name)
                    self.compute_manager.stop()
                else:
                    self.pubsub_manager.msg(
                        handler=str(PubSub.Handlers.CONTROL.value),
                        action=str(PubSub.Actions.STOP.value),
                        build_id=server_name,
                        course_object=str(PubSub.CourseObjects.LAB_SERVER.value)
                    )

            if not self.state_manager.are_servers_stopped():
                self.state_manager.state_transition(self.s.BROKEN)
                self.logger.error(f"{self.class_name}:{self.workout_id} - Workout timed out waiting for server "
                                  f"builds to stop!")
            else:
                self.state_manager.state_transition(self.s.READY)
                self.logger.info(f"{self.class_name}:{self.workout_id} - Finished Stopping the Workout!")
                self.workout = self.get_record()
                self.workout.shutoff_timestamp = None
                self.update_record(doc_id=self.workout_id, data=self.workout, update_keys=['shutoff_timestamp'])
        else:
            self.logger.info(f'{self.class_name}:{self.workout_id} - No compute resources found for workout. '
                             f'Ignoring stop request...')

    def delete(self):
        if self.state_manager.get_state() == self.s.DELETED.value:
            return
        self._add_build_action(PubSub.Actions.DELETE.value, True)
        self.state_manager.state_transition(self.s.DELETING_SERVERS)
        if db := getattr(self, 'db', None):
            wait_for_pending_creates(db, DbCollections.WORKOUT, self.workout_id)
        servers_to_delete = self.db_queries.get_servers(parent_id=self.workout_id)

        # First we need to delete any packet mirroring resources
        self.__set_promiscuous_mode()
        if self.promiscuous_mode:
            self.packet_mirroring.delete()

        # Check if we need to delete any firewall servers
        firewall_names = []
        if self.workout.firewalls is not None:
            firewalls = self.workout.firewalls
            firewall_names = [f'{self.workout_id}-{fw.name}' for fw in firewalls]
            FirewallServer(
                initial_build_id=self.workout_id,
                full_build_model=self.workout,
                env_dict=self.env_dict,
                debug=self.debug,
            ).delete()

        # Delete remaining servers
        for server in servers_to_delete:
            server_name = f'{server["parent_id"]}-{server["name"]}'
            if server_name not in firewall_names:
                if self.debug:
                    try:
                        self.compute_manager.load(server_name=server_name)
                        self.compute_manager.delete()
                    except LookupError:
                        self.logger.error(f"{self.class_name}:{self.workout_id} - Could not find server record "
                                          f"for {server_name}. Marking Workout record as broken.")
                else:
                    self.pubsub_manager.msg(
                        handler=str(PubSub.Handlers.CONTROL.value),
                        action=str(PubSub.Actions.DELETE.value),
                        build_id=server_name,
                        course_object=str(PubSub.CourseObjects.LAB_SERVER.value)
                    )

        if self.state_manager.are_servers_deleted():
            if not self.firewall_manager.delete(self.workout_id):
                raise ConnectionError(f'Firewall deletion was not confirmed for workout {self.workout_id}')
            if self.workout.networks is not None:
                for network in self.workout.networks:
                    self.vpc_manager.delete(network=network)
            self.state_manager.state_transition(self.s.DELETED)
            self.logger.info(f"{self.class_name}:{self.workout_id} - Finished deleting the Workout!")
        else:
            self.logger.error(f"{self.class_name}:{self.workout_id} - Workout timed out waiting for server deletions "
                              f"to complete!")

    def nuke(self) -> bool:
        """Deletes all existing servers for current workout and rebuilds
        using the specification already stored in the Datastore object
        :return:
        """
        return self._nuke_servers()

    def _prepare_rebuild_infrastructure(self) -> None:
        """Idempotently restore Solo network prerequisites before VM rebuilds.

        A partially provisioned Workout can have its specification and server
        records without the corresponding VPC or subnet. ``VpcManager.build``
        treats existing resources as conflicts and continues, so it can safely
        repair only the missing pieces before the replacement VM is created.
        """
        networks = self.workout.networks or []
        for network in networks:
            self.vpc_manager.build(network=network)

        firewall_rules = self.workout.firewall_rules or []
        if firewall_rules:
            self.firewall_manager.build(self.workout_id, firewall_rules)

    def _recover_auxiliary_server_records(
        self,
        server_records: list[dict],
    ) -> list[dict]:
        """Restore a missing Guacamole child record from the Workout spec."""
        server_records = self._synchronize_direct_connect_servers(server_records)
        if not self.workout.networks:
            return server_records

        display_server_name = f"{self.workout_id}-display-guacamole-server"
        existing_server_names = {
            f'{server["parent_id"]}-{server["name"]}'
            for server in server_records
        }
        if display_server_name in existing_server_names:
            return server_records

        self.logger.warning(
            f"{self.class_name}:{self.workout_id} - Guacamole server record "
            "is missing; recovering it from the Workout specification."
        )
        display_proxy = DisplayProxy(
            build_id=self.workout_id,
            build_spec=self.workout,
            collection=DbCollections.WORKOUT,
            env_dict=self.env_dict,
        )
        display_server_record = display_proxy.prepare_server_record()
        return [*server_records, display_server_record]

    def _synchronize_direct_connect_servers(
        self,
        server_records: list[dict],
    ) -> list[dict]:
        """Keep runtime hostnames consistent in child and embedded records."""
        records_by_name = {
            str(record.get("name")): record
            for record in server_records
            if record.get("name")
        }
        workout_updated = False

        for embedded_server in self.workout.servers or []:
            server_name = f"{self.workout_id}-{embedded_server.name}"
            if not any(
                bool(nic.direct_connect) for nic in embedded_server.nics or []
            ):
                continue

            if self._configure_direct_connect_server(
                embedded_server,
                server_name,
            ):
                workout_updated = True

            child_record = records_by_name.get(embedded_server.name)
            if child_record is None:
                continue

            child_tags = list(child_record.get("tags") or [])
            direct_connect_tag = f"{self.workout_id}-direct-connect"
            child_updated = child_record.get("hostname") != embedded_server.hostname
            if direct_connect_tag not in child_tags:
                child_tags.append(direct_connect_tag)
                child_updated = True

            if child_updated:
                child_record["hostname"] = embedded_server.hostname
                child_record["tags"] = child_tags
                self.db.update(
                    collection_name=DbCollections.SERVER,
                    doc_id=server_name,
                    data={
                        "hostname": embedded_server.hostname,
                        "tags": child_tags,
                    },
                )

        if workout_updated:
            self.update_record(
                doc_id=self.workout_id,
                data=self.workout,
                update_keys=["servers"],
            )
        return server_records

    def _configure_direct_connect_server(
        self,
        server: ServerModel,
        server_name: str,
    ) -> bool:
        """Set runtime metadata required by a direct-connect server."""
        if not any(bool(nic.direct_connect) for nic in server.nics or []):
            return False

        updated = False
        if server.parent_id != self.workout_id:
            server.parent_id = self.workout_id
            updated = True
        if server.parent_build_type != self.workout.build_type:
            server.parent_build_type = self.workout.build_type
            updated = True

        hostname = f"{server_name}{self.env.parent_dns_suffix}"
        if server.hostname != hostname:
            server.hostname = hostname
            updated = True

        direct_connect_tag = f"{self.workout_id}-direct-connect"
        tags = list(server.tags or [])
        if direct_connect_tag not in tags:
            tags.append(direct_connect_tag)
            server.tags = tags
            updated = True
        return updated

    def _recover_server_records(self) -> list[dict]:
        """Recreate missing child records from the stored Solo Workout spec.

        A failed or legacy provision can leave the VM specification embedded in
        the Workout while its ``agoge-server`` child document is absent. Direct
        rebuilds need that child document both to delete an existing VM and to
        build its replacement.
        """
        recovered_records = []
        for stored_server in self.workout.servers or []:
            if stored_server.community_server:
                continue

            server: ServerModel = stored_server.model_copy(deep=True)
            server_name = f"{self.workout_id}-{server.name}"
            server.parent_id = self.workout_id
            server.parent_build_type = self.workout.build_type
            server.firewall_rules = self.workout.firewall_rules or []

            self._configure_direct_connect_server(server, server_name)

            server_record = strip_guacamole_proxy_identities(server.model_dump())
            self.db.update(
                collection_name=DbCollections.SERVER,
                doc_id=server_name,
                data=server_record,
            )
            recovered_records.append(server_record)

        if recovered_records:
            self.logger.warning(
                f"{self.class_name}:{self.workout_id} - Recovered "
                f"{len(recovered_records)} missing server record(s) from the "
                "stored Workout specification."
            )
        return recovered_records

    def __set_promiscuous_mode(self, network=None):
        """Checks if promiscuous mode is enabled in network"""
        if network is not None:
            if not self.promiscuous_mode:
                subnets = network.subnets or []
                self.promiscuous_mode = any(subnet.promiscuous_mode for subnet in subnets)
        else:
            networks = self.workout.networks or []
            for network in networks:
                if not self.promiscuous_mode:
                    subnets = network.subnets or []
                    self.promiscuous_mode = any(subnet.promiscuous_mode for subnet in subnets)
