"""Linux subprocess contract for the G1 virtual arm owner."""

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(
    not all(hasattr(socket, name) for name in ("AF_UNIX", "SO_PEERCRED")),
    reason="the real owner socket needs AF_UNIX and SO_PEERCRED",
)
@pytest.mark.parametrize("stop_signal", ["SIGTERM", "SIGINT"])
def test_golden_g1_arm_ready_owner_and_shutdown(tmp_path, stop_signal):
    import signal

    from fleet.server.local_action_transport import UnixLocalActionTransport

    ready_file = tmp_path / "ready.json"
    log_file = tmp_path / "arm.log"
    env = {**os.environ, "G1_TEST_OBSERVER_TOKEN": secrets.token_urlsafe(32)}
    env.pop("ROSY_FLEET_FENCE_TOKEN", None)
    with tempfile.TemporaryDirectory(prefix="g1arm-", dir="/tmp") as socket_root, log_file.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "tools/sim/golden_g1_arm.py"),
             "--work", str(tmp_path), "--socket-root", socket_root,
             "--fleet", "http://127.0.0.1:1", "--observer-token-env", "G1_TEST_OBSERVER_TOKEN",
             "--ready-file", str(ready_file)],
            cwd=tmp_path, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 20
            while not ready_file.is_file() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert ready_file.is_file(), log_file.read_text(encoding="utf-8", errors="replace")
            ready = json.loads(ready_file.read_text(encoding="utf-8"))
            assert set(ready) == {"instance_id", "workcell_id", "installation", "intake_point", "socket_root"}
            assert Path(ready["installation"]) == tmp_path / "installation.json"
            assert Path(ready["socket_root"]) == Path(socket_root)
            installation = json.loads(Path(ready["installation"]).read_text(encoding="utf-8"))
            assert installation["schema"] == "rosy.sim-transfer-installation-written/1"
            assert isinstance(ready["intake_point"], str) and ready["intake_point"]
            socket_path = Path(socket_root) / ready["instance_id"] / "control.sock"
            assert len(os.fsencode(socket_path)) <= 107
            client = UnixLocalActionTransport(socket_root, timeout_s=1)
            identity = client.owner_identity(ready["instance_id"])
            assert identity["simulation"] is True
            assert identity["instance_id"] == ready["instance_id"]
            assert identity["workcell_id"] == ready["workcell_id"]
            capability = client.transfer_capability(ready["instance_id"], workcell_id=ready["workcell_id"])
            assert capability.resource_policy_digest == installation["policy_digest"]

            process.send_signal(getattr(signal, stop_signal))
            assert process.wait(timeout=5) == 0, log_file.read_text(encoding="utf-8", errors="replace")
            assert not socket_path.exists()
            assert not ready_file.exists()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
