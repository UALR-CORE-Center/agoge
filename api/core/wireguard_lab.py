"""Built-in instructor flow without requiring a hand-authored catalog spec."""
from datetime import datetime, timezone

from common.exceptions import BadRequest
from common.services.wireguard_lab_spec import DEFAULT_STUDENT_IMAGE, default_wireguard_spec
from common.services.wireguard_provisioning import WireGuardProvisioningService, resolve_remote_peer_id
from core.unit import Unit
from core.wireguard_student_image import student_image_boot_source


class WireGuardLab:
    def __init__(self, env_dict: dict):
        self.env_dict = env_dict

    def build(self, requester, data: dict) -> str:
        if not requester.is_authorized:
            raise BadRequest("An instructor account is required")
        kit_id = resolve_remote_peer_id(data)
        WireGuardProvisioningService(self.env_dict).get_authorized_kit(kit_id, requester)
        count = data.get("build_count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 100:
            raise BadRequest("Choose between 1 and 100 student workstations")
        try:
            expiry = datetime.fromisoformat(str(data.get("expires", "")).replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if expiry <= datetime.now(timezone.utc):
                raise ValueError
        except ValueError:
            raise BadRequest("Choose a future expiration date") from None
        image_name = data.get("student_image") or DEFAULT_STUDENT_IMAGE
        manager = Unit(self.env_dict)
        source, connections = student_image_boot_source(self.env_dict, manager.db, image_name)
        build_data = {**data, "build_file": "builtin-wireguard-factory",
                      "expires": expiry.isoformat(), "build_count": count}
        return manager.build(requester=requester, data=build_data,
            catalog_override=default_wireguard_spec(source, connections))
