from typing import List, Union, Any
from collections.abc import Mapping

from abc import abstractmethod

from google.api_core.exceptions import GoogleAPICallError, AlreadyExists
from google.api_core.exceptions import Conflict as GoogleConflict
from google.api_core.exceptions import NotFound as GoogleNotFound
from google.api_core.exceptions import BadRequest as GoogleBadRequest
from google.api_core.exceptions import PreconditionFailed as GooglePreconditionFailed
from googleapiclient.discovery import Resource
from requests.exceptions import ConnectionError as RequestsConnectionError

from common.constants.google import ResourceType, OperationType
from common.constants.build_constants import BuildConstants
from common.exceptions import Conflict, BaseAgogeException, NotFound, BadRequest, PreconditionFailed
from .compute_operations import ComputeOperationsAPI
from .quota_failure import ComputeQuotaFailure, classify_compute_api_error
from ..cloud_logger import LoggerNames, Logger


class BaseComputeAPI:
    """Base class for interacting with Google Compute Engine resources.

    This class provides common functionality for creating, deleting, updating,
    and retrieving Compute Engine resources. Subclasses should provide concrete
    implementations for resource-specific operations.
    """

    ALLOWED_GOOGLE_MACHINE_TYPES = ["n1", "n2", "e2"]
    GOOGLE_MACHINE_TYPES = BuildConstants.GoogleMachineTypes.ALL.value
    # Idempotent actions that _send may resend after a dropped connection
    READ_ACTIONS = frozenset({'get', 'list', 'get guest attributes'})
    READ_RETRY_ATTEMPTS = 3
    SOURCE_IMAGE_PROJECT = "ualr-cybersecurity"
    INITIAL_TIMESTAMP = '2000-01-01T00:00:00.000'
    DEFAULT_MAX_SNAPSHOTS = 5
    DEFAULT_MAX_AUTO = 3
    MAX_RETRY_COUNT = 5
    MAX_TIMEOUT_ITERATIONS = 5
    MAX_IMAGE_BUILD_RETRY = 10
    SERVICE_ACCOUNT_CONFIG = [{
        'email': 'default',
        'scopes': [
            'https://www.googleapis.com/auth/devstorage.read_write',
            'https://www.googleapis.com/auth/logging.write'
        ]
    }]

    def __init__(
        self,
        project: str,
        region: str,
        zone: str,
        log_name: str = LoggerNames.CLOUD_FN
    ) -> None:
        """Initializes the ComputeAPI base class.

        Args:
            log_name (str, optional): The name of the logger to use. Defaults to
                LoggerNames.CLOUD_FN.
        """
        self.class_name = self.__class__.__name__
        self.log_name = log_name
        self.operation_types = OperationType
        self.resource_type = ResourceType.INSTANCE
        self.project = project
        self.region = region
        self.zone = zone
        self.cloud_ops_mgr = ComputeOperationsAPI(self.project, self.region, self.zone, log_name=self.log_name)
        self.logger = Logger(log_name=self.log_name, class_name=self.class_name)

        self.disk_client = None
        self.family_views_client = None
        self.instance_client = None
        self.images_client = None
        self.snapshot_client = None
        self.machine_type_client = None
        self.firewalls_client = None
        self.networks_client = None
        self.subnetworks_client = None
        self.routes_client = None
        self.addresses_client = None
        self.operations_client = None

    def set_zone(self, zone: str) -> None:
        """Point zonal requests and operation polling at `zone`.

        A template server may live outside the deployment zone after a zone fallback. Methods that read
        `self.zone` and the operation waits must both follow it, or a wait polls the wrong zone.
        """
        self.zone = zone
        self.cloud_ops_mgr.zone = zone

    def _region_zones(self, client_request: Any, request: Any, items_attr: str) -> List[str]:
        """Zones of this region whose aggregatedList scope holds at least one item, sorted."""
        pager = self._make_request(
            client_request=client_request, action='list', resource=None, wait=False, request=request,
        )
        zones = []
        for scope, scoped_list in pager:
            zone = scope.removeprefix('zones/')
            if scope.startswith('zones/') and zone.startswith(f'{self.region}-') and getattr(scoped_list, items_attr):
                zones.append(zone)
        return sorted(zones)

    @abstractmethod
    def client(self, **kwargs) -> Union[Resource, Any]:
        raise NotImplemented

    @abstractmethod
    def get(
        self,
        resource: str,
        project: str = None,
        **kwargs,
    ) -> dict:
        """Abstract method to retrieve a GCE resource.

        Subclasses must implement this method to provide the actual retrieval
        logic using the Google Compute client.

        Args:
            resource (str): The name of the resource to retrieve.
            project (str, optional): The project ID from which to retrieve
                the resource. If None, uses the default from the environment.
            **kwargs: Additional parameters that subclasses may require.

        Returns:
            dict: The resource data.
        """
        raise NotImplemented

    @abstractmethod
    def create(
        self,
        resource_name: str,
        wait: bool = True,
        **kwargs
    ) -> bool:
        """Abstract method to create a GCE resource.

        Subclasses must implement this method to provide the actual creation
        logic using the Google Compute client.

        Args:
            resource_name (str): The name of the resource to create.
            body (dict): A dictionary containing the resource configuration.
            wait (bool, optional): Whether to wait for the operation to complete.

        Returns:
            bool: True if the resource creation was successful, False otherwise.
        """
        raise NotImplemented

    @abstractmethod
    def delete(
        self,
        resource_name: str,
        wait: bool = True,
        **kwargs
    ) -> bool:
        """Abstract method to delete a GCE resource.

        Subclasses must implement this method to provide the actual deletion
        logic using the Google Compute client.

        Args:
            resource_name (str): The name of the resource to delete.
            wait (bool, optional): Whether to wait for the operation to
                complete. Defaults to True.
            **kwargs: Additional parameters that subclasses may require.

        Returns:
            bool: True if deletion was successful, False otherwise.
        """
        raise NotImplemented

    @abstractmethod
    def update(
        self,
        resource_name: str,
        wait: bool = True,
        **kwargs,
    ) -> bool:
        """Updates a GCE resource.

        This is a public wrapper around the abstract `_update` method, adding
        logging and pre-processing where needed.

        Args:
            resource_name (str): The name of the resource to update.
            wait (bool, optional): Whether to wait for the update operation
                to complete. Defaults to True.

        Returns:
            bool: True if the update operation succeeded (and optionally
            finished), False otherwise.
        """
        raise NotImplemented

    def _make_request(
        self,
        client_request: Any,
        action: str,
        resource: str = None,
        wait: bool = True,
        operation_type: OperationType = OperationType.ZONE,
        wait_seconds: int | None = None,
        **kwargs
    ) -> Any:
        resource_type = self.resource_type.name
        request = kwargs.get('request')
        request_field = request.get if isinstance(request, Mapping) else lambda name: getattr(request, name, None)
        request_project = request_field('project') or kwargs.get('project') or self.project
        request_location = request_field('zone') or request_field('region')
        log_args = {
            'resource': str(resource),
            'project': request_project,
            'operation_type': operation_type.name,
            'action': action,
            'resource_type': resource_type
        }

        self.logger.info(
            f'{self.class_name}:{resource} - action ({action}) called for {resource_type} {resource}',
            **log_args
        )
        try:
            operation = self._send(client_request, action, resource, log_args, **kwargs)
            if wait:
                wait_options = {'project': request_project, 'location': request_location, 'action': action}
                if wait_seconds is not None:
                    wait_options['wait_seconds'] = wait_seconds
                return self.wait_for_operation(operation.name, operation_type, **wait_options)
            return operation
        except ComputeQuotaFailure as failure:
            failure.add_context(**log_args)
            raise
        except GoogleAPICallError as error:
            if failure := classify_compute_api_error(error, **log_args):
                self.logger.error(str(failure), **failure.as_dict())
                raise failure from error
            if isinstance(error, (AlreadyExists, GoogleConflict)) or error.code == 409:
                self.logger.error(f'Error {action} for {resource_type} {resource}', **log_args)
                raise Conflict(
                    f"Attempt to {action} {resource_type} failed. {resource_type}, {resource}, already exists!"
                ) from error
            if isinstance(error, GoogleNotFound):
                if resource:
                    self.logger.error(
                        f'Error {action} for {resource_type}, {resource}, in project {request_project}.',
                        **log_args,
                    )
                    raise NotFound(message=f"The requested resource or endpoint, {resource}, "
                                           f"was not found in project {request_project}.") from error
                self.logger.error(f'Error {action} for {resource_type}', **log_args)
                raise NotFound(message="The requested resource/s not found.") from error
            if isinstance(error, GoogleBadRequest):
                self.logger.error(
                    f"{self.class_name}:{resource} - {resource_type} is still building or request is malformed. "
                    f"Details: {error}",
                    **log_args
                )
                raise BadRequest from error
            if isinstance(error, GooglePreconditionFailed):
                # A fingerprint-guarded write lost a race. Callers may re-read and retry.
                self.logger.warning(f'{self.class_name}:{resource} - stale fingerprint on {action}', **log_args)
                raise PreconditionFailed(str(error)) from error
            self.logger.error(f"Error {action}: {error}", **log_args)
            raise BaseAgogeException(str(error)) from error

    def _send(self, client_request: Any, action: str, resource: str, log_args: dict, **kwargs) -> Any:
        """Send the request, resending a read whose connection dropped.

        The REST transport pools HTTPS connections, and Google closes one left idle for a long wait (an image
        insert can take half an hour), so the next call fails with SSLEOFError. urllib3 discards the broken
        connection, so a resend opens a fresh one. Writes are never resent: the first may have been applied.
        """
        attempts = self.READ_RETRY_ATTEMPTS if action in self.READ_ACTIONS else 1
        for attempt in range(1, attempts + 1):
            try:
                return client_request(**kwargs)
            except RequestsConnectionError as e:
                if attempt == attempts:
                    raise
                self.logger.warning(
                    f'{self.class_name}:{resource} - connection dropped on {action}; resending '
                    f'(attempt {attempt + 1} of {attempts})',
                    details=str(e), **log_args
                )

    def wait_for_operation(
        self,
        operation_id,
        operation_type: OperationType = OperationType.ZONE,
        wait_seconds: int = 150,
        *,
        project: str = None,
        location: str = None,
        action: str = None,
    ) -> bool:
        """Waits for a long-running operation to complete.

        Uses the CloudOperationsManager to poll for completion of the specified
        Compute Engine operation.

        Args:
            operation_id: The ID of the operation to wait on.
            operation_type (OperationType, optional): The scope of the
                operation (e.g., ZONE, REGION, GLOBAL). Defaults to OperationType.ZONE.
            wait_seconds (int, optional): Maximum time in seconds to wait for
                completion. Defaults to 150.
            project (str, optional): Project used for the Compute request.
            location (str, optional): Region or zone used for the Compute request.
            action (str, optional): Action submitted before waiting.

        Returns:
            bool: True if the operation completed successfully within the
            specified time, False otherwise.
        """
        return self.cloud_ops_mgr.wait(
            operation_id, type_=operation_type, wait_seconds=wait_seconds,
            project=project, location=location, action=action,
        )
