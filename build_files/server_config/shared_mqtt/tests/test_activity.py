import json
from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from build_files.server_config.shared_mqtt import report_activity as reporter


BOOT = "2df06bc5-fd13-4bdc-b0cc-1f962835afa3"
EPOCH = "4ed506f7-693c-458b-928a-adafefe950bd"


@pytest.fixture
def sample(tmp_path, monkeypatch):
    boot = tmp_path / "boot-id"
    boot.write_text(BOOT + "\n")
    activity = tmp_path / "sample"
    activity.write_text(f"1000 {EPOCH} 495 70\n")
    monkeypatch.setattr(reporter, "BOOT_ID_FILE", boot)
    monkeypatch.setattr(reporter, "ACTIVITY_FILE", activity)
    monkeypatch.setattr(reporter.time, "monotonic", lambda: 500)
    monkeypatch.setattr(reporter.time, "time", lambda: 2000)
    monkeypatch.setattr(reporter, "active_mosquitto_pid", lambda: 1000)
    return activity


def test_current_broker_sample_publishes_only_numeric_activity_and_scoped_epochs(sample, monkeypatch):
    status = reporter.broker_status()
    assert status == {
        "boot_id": BOOT, "broker_epoch": EPOCH, "delivered_messages": 70,
        "broker_ready": True, "refreshed_at": 1995,
    }
    mock_open = Mock(return_value=nullcontext(Mock(status=200)))
    monkeypatch.setattr(reporter.HTTP, "open", mock_open)
    reporter.publish(status)
    request = mock_open.call_args.args[0]
    assert request.full_url.endswith("/guest-attributes/agoge-mqtt/status")
    assert request.get_method() == "PUT"
    assert json.loads(request.data) == status
    assert request.get_header("Metadata-flavor") == "Google"
    assert mock_open.call_args.kwargs["timeout"] == 5


@pytest.mark.parametrize("raw", [
    f"10 {EPOCH} 495 70\n",
    f"1000 {EPOCH} 400 70\n",
    f"1000 {EPOCH} 600 70\n",
    f"1000 {EPOCH} 495 -5\n",
    f"1000 {EPOCH} 495 {2**63}\n",
    "1000 malformed 495 70\n",
    "",
])
def test_unavailable_broker_does_not_report_zero_delivery(sample, raw):
    sample.write_text(raw)
    assert reporter.broker_status() == {
        "boot_id": BOOT, "broker_epoch": None, "delivered_messages": None,
        "broker_ready": False, "refreshed_at": 2000,
    }


def test_sample_must_not_follow_symlinks(sample):
    replacement = sample.with_name("untrusted")
    sample.rename(replacement)
    sample.symlink_to(replacement)
    assert reporter.broker_status()["delivered_messages"] is None


def test_docker_broker_requires_sample_from_current_namespace_process(sample, monkeypatch):
    sample.write_text(f"1 {EPOCH} 495 70\n")
    broker = Mock(return_value=(1, 490))
    monkeypatch.setattr(reporter, "container_mosquitto_process", broker)

    assert reporter.broker_status("cci-broker")["delivered_messages"] == 70
    broker.assert_called_once_with("cci-broker")
    broker.return_value = (1, 495)
    assert reporter.broker_status("cci-broker")["broker_ready"] is False


def test_docker_process_discovery_handles_entrypoint_wrapper(tmp_path, monkeypatch):
    proc = tmp_path / "1240"
    proc.mkdir()
    (proc / "status").write_text("Name:\tmosquitto\nNSpid:\t1240\t12\n")
    (proc / "stat").write_text("1240 (mosquitto) " + " ".join(["S"] + ["0"] * 18 + ["4900"]))
    monkeypatch.setattr(reporter, "PROC_ROOT", tmp_path)
    monkeypatch.setattr(reporter.os, "sysconf", lambda _: 100)
    docker = Mock(return_value=Mock(stdout="PID COMMAND\n1239 entrypoint\n1240 mosquitto\n"))
    monkeypatch.setattr(reporter.subprocess, "run", docker)

    assert reporter.container_mosquitto_process("cci-broker") == (12, 49)
    assert docker.call_args.args[0][-4:] == ["top", "cci-broker", "-eo", "pid,comm"]


def test_delivery_observer_excludes_broker_control_and_non_viewer_traffic(tmp_path):
    compiler = shutil.which("cc")
    if not compiler:
        pytest.skip("C compiler required to exercise the native delivery filter.")
    source = tmp_path / "filter_test.c"
    program = tmp_path / "filter-test"
    source.write_text("""
#include <assert.h>
#include "delivery_filter.h"

int main(void)
{
    const char *viewer = "agoge-twin-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-subscriber";
    const char *observer = "agoge-twin-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-observer";
    const char *publisher = "agoge-twin-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-publisher";
    const char *session = "agoge/twin/test-dev/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/state";
    const char *physical = "agoge/twin/physical/90001/state";

    assert(agoge_application_delivery(viewer, session, false));
    assert(agoge_application_delivery(viewer, physical, false));
    assert(agoge_application_delivery(viewer, "agoge/twin/physical/99999", false));
    assert(!agoge_application_delivery(viewer, physical, true));
    assert(!agoge_application_delivery(observer, session, false));
    assert(!agoge_application_delivery(publisher, physical, false));
    assert(!agoge_application_delivery("agoge-admin", physical, false));
    assert(!agoge_application_delivery(viewer, "$SYS/broker/bytes/sent", false));
    assert(!agoge_application_delivery(viewer, "$CONTROL/dynamic-security/v1/response", false));
    assert(!agoge_application_delivery(viewer, "agoge/twin/test-dev/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/state", false));
    assert(!agoge_application_delivery(viewer, "agoge/twin/physical/190001/state", false));
    assert(!agoge_application_delivery(viewer, "agoge/twin/physical/90001x/state", false));
    assert(!agoge_application_delivery(viewer, "agoge/twin/test-/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/state", false));
    assert(!agoge_application_delivery(viewer, "agoge/twin/physical/900010/state", false));
    assert(!agoge_application_delivery(NULL, physical, false));
    return 0;
}
""")
    subprocess.run([
        compiler, "-std=c11", "-Wall", "-Wextra", "-Werror",
        "-I", str(Path(__file__).resolve().parents[1]), str(source), "-o", str(program),
    ], check=True)
    subprocess.run([str(program)], check=True)
