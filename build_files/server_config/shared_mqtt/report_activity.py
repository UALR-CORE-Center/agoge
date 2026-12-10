"""Report broker-side delivery activity from a dedicated GCE broker VM."""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import urllib.request
from uuid import UUID


METADATA = "http://169.254.169.254/computeMetadata/v1/instance/guest-attributes/agoge-mqtt/status"
ACTIVITY_FILE = Path("/run/agoge-mqtt-activity/sample")
BOOT_ID_FILE = Path("/proc/sys/kernel/random/boot_id")
PROC_ROOT = Path("/proc")
MAX_SAMPLE_AGE_SECONDS = 30
CONTAINER_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("unexpected metadata redirect")


HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def active_mosquitto_pid():
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "--property=ActiveState,MainPID", "mosquitto.service"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True, timeout=3,
    )
    properties = dict(line.split("=", 1) for line in result.stdout.splitlines())
    return int(properties["MainPID"]) if properties["ActiveState"] == "active" else 0


def container_mosquitto_process(container):
    result = subprocess.run(
        ["/usr/bin/docker", "--host=unix:///var/run/docker.sock", "top", container, "-eo", "pid,comm"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True, timeout=3,
    )
    broker_pids = [int(pid) for pid, command in
                   (line.split(maxsplit=1) for line in result.stdout.splitlines()[1:])
                   if command == "mosquitto"]
    if len(broker_pids) != 1 or broker_pids[0] <= 0:
        return 0, 0
    # The broker plugin reports getpid() in the container's PID namespace.
    process = PROC_ROOT / str(broker_pids[0])
    status = (process / "status").read_text(encoding="ascii")
    for line in status.splitlines():
        if line.startswith("NSpid:"):
            # Container PID 1 is ordinarily reused when Docker restarts it.
            # Field 22 of procfs stat records when this exact process started.
            fields = (process / "stat").read_text(encoding="ascii").rpartition(")")[2].split()
            started = int(fields[19]) // os.sysconf("SC_CLK_TCK")
            return int(line.split()[-1]), started
    return 0, 0


def read_sample():
    # Reject a broker-process symlink or FIFO before the privileged reader opens it.
    fd = os.open(ACTIVITY_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("broker activity is not a regular file")
        sample = os.read(fd, 120).decode("ascii")
    finally:
        os.close(fd)
    pid, epoch, sampled, deliveries = sample.split()
    broker_epoch = UUID(epoch)
    if not sample.endswith("\n") or str(broker_epoch) != epoch or broker_epoch.int == 0:
        raise ValueError("invalid broker activity sample")
    return int(pid), epoch, int(sampled), int(deliveries)


def broker_status(container=None):
    boot_id = str(UUID(BOOT_ID_FILE.read_text(encoding="ascii").strip()))
    status = {
        "boot_id": boot_id,
        "broker_epoch": None,
        "broker_ready": False,
        "delivered_messages": None,
        "refreshed_at": int(time.time()),
    }
    try:
        pid, epoch, sampled, deliveries = read_sample()
        age = int(time.monotonic()) - sampled
        if pid <= 0 or not 0 <= age <= MAX_SAMPLE_AGE_SECONDS or not 0 <= deliveries < 2**63:
            return status
        active_pid, started = container_mosquitto_process(container) if container else (active_mosquitto_pid(), -1)
        if pid != active_pid or sampled <= started:
            return status
        status.update(broker_epoch=epoch, broker_ready=True, delivered_messages=deliveries,
                      refreshed_at=status["refreshed_at"] - age)
    except (IndexError, KeyError, OSError, ValueError, subprocess.SubprocessError):
        pass  # Missing/stale instrumentation is unknown activity, never zero.
    return status


def publish(status):
    request = urllib.request.Request(
        METADATA, method="PUT", data=json.dumps(status, separators=(",", ":")).encode("ascii"),
        headers={"Metadata-Flavor": "Google", "Content-Type": "application/json"},
    )
    with HTTP.open(request, timeout=5) as response:
        if response.status not in (200, 201, 204):
            raise ValueError("guest attribute update failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--docker-container")
    args = parser.parse_args()
    if args.docker_container and not CONTAINER_NAME.fullmatch(args.docker_container):
        parser.error("Provide the exact Docker container name.")
    try:
        publish(broker_status(args.docker_container))
    except (OSError, ValueError):
        sys.exit("Agoge MQTT activity report unavailable. Check broker and guest metadata status.")
