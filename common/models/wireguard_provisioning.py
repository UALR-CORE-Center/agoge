"""Validated, credential-free remote peer contracts with legacy kit compatibility."""
import base64
import ipaddress
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StrictBool, computed_field, field_validator, model_validator


HUB_HOSTNAME = 'wg.agoge-labs.com'


def _validated_public_key(value):
    try:
        decoded = base64.b64decode(value, validate=True)
    except (TypeError, ValueError) as error:
        raise ValueError('Expected a WireGuard public key') from error
    if len(decoded) != 32 or not any(decoded):
        raise ValueError('Expected a nonzero 32-byte WireGuard public key')
    return base64.b64encode(decoded).decode('ascii')


class WireGuardHubBinding(BaseModel):
    """The administrator assigns a physical lab its own port on the fixed hub."""
    hub_port: int | None = Field(default=None, strict=True, ge=52000, le=52999)
    hub_public_key: str | None = None

    @field_validator('hub_public_key')
    @classmethod
    def hub_key(cls, value):
        return _validated_public_key(value) if value is not None else None

    @model_validator(mode='after')
    def validate_hub(self):
        if (self.hub_port is None) != (self.hub_public_key is None):
            raise ValueError('Supply the hub port and public key together')
        if self.hub_public_key and self.hub_public_key in (
                getattr(self, 'peer_public_key', None), getattr(self, 'gateway_public_key', None)):
            raise ValueError('The hub needs its own public key')
        return self


class WireGuardKitCreate(WireGuardHubBinding):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-z][a-z0-9-]{0,39}$')
    device_id: str = Field(min_length=1, max_length=128)
    equipment_subnet: str
    peer_public_key: str
    authorized_instructors: list[str] = Field(max_length=100)
    name: str = Field(default='', max_length=128)
    description: str = Field(default='', max_length=2048)

    @field_validator('name', 'description')
    @classmethod
    def readable_text(cls, value):
        if any(ord(char) < 32 and char not in '\n\t' for char in value):
            raise ValueError('Use printable text')
        return value.strip()

    @field_validator('device_id')
    @classmethod
    def clean_device_id(cls, value):
        if value != value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError('device_id must be a nonempty printable identifier')
        return value

    @field_validator('equipment_subnet')
    @classmethod
    def subnet(cls, value):
        network = ipaddress.ip_network(value, strict=True)
        private_ranges = [ipaddress.ip_network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]
        if network.version != 4 or not any(network.subnet_of(private) for private in private_ranges):
            raise ValueError('equipment_subnet must be an RFC1918 private IPv4 network')
        return str(network)

    @field_validator('peer_public_key')
    @classmethod
    def public_key(cls, value):
        return _validated_public_key(value)

    @field_validator('authorized_instructors')
    @classmethod
    def instructors(cls, values):
        normalized = sorted({v.strip().lower() for v in values})
        if any(not v or '@' not in v or len(v) > 254 for v in normalized):
            raise ValueError('authorized_instructors must contain email addresses')
        return normalized

    @model_validator(mode='after')
    def require_instructors(self):
        if not self.authorized_instructors and not getattr(self, 'managed_by_hub', False):
            raise ValueError('Provide at least one authorized instructor')
        return self


class WireGuardKitModel(WireGuardKitCreate):
    enabled: bool = True
    assigned_unit_id: str | None = None
    managed_by_hub: bool = False
    hub_available: bool | None = None


class WireGuardRemotePeerCreate(WireGuardKitCreate):
    """Canonical API language; legacy equipment_subnet remains the storage key."""
    equipment_subnet: str = Field(
        validation_alias=AliasChoices('remote_network_cidr', 'equipment_subnet'),
        serialization_alias='remote_network_cidr',
        description='Private IPv4 LAN reachable through the remote WireGuard peer',
    )

    @model_validator(mode='before')
    @classmethod
    def reject_conflicting_network_aliases(cls, values):
        if not isinstance(values, dict) or 'remote_network_cidr' not in values or 'equipment_subnet' not in values:
            return values
        if values['remote_network_cidr'] != values['equipment_subnet']:
            raise ValueError('remote_network_cidr conflicts with legacy equipment_subnet')
        return {key: value for key, value in values.items() if key != 'equipment_subnet'}

    @property
    def remote_network_cidr(self) -> str:
        return self.equipment_subnet


class WireGuardRemotePeerModel(WireGuardRemotePeerCreate):
    enabled: bool = True
    assigned_unit_id: str | None = None
    managed_by_hub: bool = False
    hub_available: bool | None = None


class WireGuardHubLab(BaseModel):
    """A lab returned to an authorized tenant by the private controller."""
    kit_id: str = Field(pattern=r'^[a-z][a-z0-9-]{0,39}$')
    name: str = Field(default='', max_length=128)
    description: str = Field(default='', max_length=2048)
    port: int = Field(strict=True, ge=52000, le=52999)
    equipment_subnet: str
    physical_key: str
    hub_public_key: str
    available: StrictBool

    @field_validator('equipment_subnet')
    @classmethod
    def private_subnet(cls, value):
        return WireGuardKitCreate.subnet(value)

    @field_validator('name', 'description')
    @classmethod
    def display_text(cls, value):
        return WireGuardKitCreate.readable_text(value)

    @field_validator('physical_key', 'hub_public_key')
    @classmethod
    def public_keys(cls, value):
        return _validated_public_key(value)

    @model_validator(mode='after')
    def validate_public_keys(self):
        if self.physical_key == self.hub_public_key:
            raise ValueError('The hub and physical lab require different public keys')
        return self

    def peer(self, assigned_unit_id=None) -> WireGuardKitModel:
        return WireGuardKitModel(
            id=self.kit_id, device_id=self.kit_id, name=self.name, description=self.description,
            hub_port=self.port, equipment_subnet=self.equipment_subnet,
            peer_public_key=self.physical_key, hub_public_key=self.hub_public_key,
            authorized_instructors=[], managed_by_hub=True, hub_available=self.available,
            assigned_unit_id=assigned_unit_id,
        )


class WireGuardRemotePeerUpdate(WireGuardHubBinding):
    """Administrator edits keep enrollment identity and token unchanged."""
    model_config = ConfigDict(extra='forbid')
    name: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=2048)
    remote_network_cidr: str | None = None
    peer_public_key: str | None = None
    authorized_instructors: list[str] | None = Field(default=None, min_length=1, max_length=100)
    enabled: StrictBool | None = None

    @model_validator(mode='after')
    def no_null_settings(self):
        # Only an explicit pair of nulls can switch an unassigned peer back to direct mode.
        binding = {'hub_port', 'hub_public_key'}
        if self.model_fields_set & binding and not binding <= self.model_fields_set:
            raise ValueError('Update the hub port and public key together')
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set - binding):
            raise ValueError('Supply a non-null setting or clear both hub settings')
        return self


class WireGuardLabSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    remote_peer_id: str = Field(pattern=r'^[a-z][a-z0-9-]{0,39}$')
    remote_network_cidr: str

    @field_validator('remote_network_cidr')
    @classmethod
    def subnet(cls, value):
        return WireGuardKitCreate.subnet(value)


class WireGuardLeaseModel(WireGuardHubBinding):
    """Only public keys and non-secret runtime information may enter Unit records."""
    model_config = ConfigDict(extra='ignore')
    unit_id: str
    kit_id: str
    device_id: str
    endpoint_id: str
    equipment_subnet: str
    student_subnets: list[str]
    gateway_public_key: str
    peer_public_key: str
    gateway_address: str = '10.254.254.1/30'
    peer_address: str = '10.254.254.2/32'
    secret_version_name: str
    expires: float
    status: Literal['reserved', 'released'] = 'reserved'
    # Boot/session nonces live on the authoritative lease, outside the Unit response.
    hub_session: str | None = Field(default=None, exclude=True)
    boot_id: str | None = Field(default=None, exclude=True)
    service_ready: bool = False
    tunnel_ready: bool = False
    health_timestamp: float | None = None
    latest_handshake: int = 0
    health_error: str | None = None
    configuration_revision: str | None = None
    configuration_pending: bool = False
    previous_secret_version_name: str | None = None
    secret_history: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def remote_peer_id(self) -> str:
        return self.kit_id

    @computed_field
    @property
    def remote_network_cidr(self) -> str:
        return self.equipment_subnet

    def is_ready(self, now: float, max_age: int = 120) -> bool:
        return bool(self.status != 'released' and self.service_ready and self.health_timestamp
                    and 0 <= now - self.health_timestamp <= max_age and self.expires > now)


class WireGuardHealthReport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    boot_id: str = Field(min_length=16, max_length=128)
    service_ready: bool
    tunnel_ready: bool = False
    latest_handshake: int = Field(default=0, ge=0)
    # Errors are codes, never arbitrary shell output/configuration/credentials.
    error: str | None = Field(default=None, max_length=80, pattern=r'^[a-zA-Z0-9_. -]*$')


class WireGuardHubRoute(BaseModel):
    """Diagnostic evidence from one current hub link."""
    model_config = ConfigDict(extra='forbid')
    status: Literal['idle', 'awaiting_assignment', 'starting', 'maintenance', 'offline',
                    'unavailable', 'awaiting_report', 'observed']
    reported_at: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    cloud_handshake: int = Field(default=0, strict=True, ge=0)
    physical_handshake: int = Field(default=0, strict=True, ge=0)
