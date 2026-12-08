"""Render the self-contained Ubuntu startup script for the shared WireGuard VM."""
import base64
from pathlib import Path

HERE = Path(__file__).parent


def render_hub_startup(listen_port: int = 51820, first_start_script: str | None = None) -> str:
    if type(listen_port) is not int or not 1 <= listen_port <= 65535:
        raise ValueError("WireGuard listen port must be an integer between 1 and 65535")
    if first_start_script is not None and not isinstance(first_start_script, str):
        raise ValueError("The first-start hook must be Bash script text")
    encoded_hook = base64.b64encode((first_start_script or "").encode("utf-8")).decode("ascii")
    script = (HERE / "startup.sh").read_text(encoding="utf-8")
    return script.replace("@LISTEN_PORT@", str(listen_port)).replace("@FIRST_START_HOOK@", encoded_hook).replace(
        "@HUB_AGENT@", (HERE / "hub_agent.py").read_text(encoding="utf-8").rstrip()
    )
