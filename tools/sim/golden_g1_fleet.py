#!/usr/bin/env python3
"""golden_g1 child: the real `fleet.cli console` in the simulation profile (TRIP and ARM transfer routes open).

Arguments pass to fleet.cli unchanged. With G1_ARM_READY (the virtual arm's ready file) the virtual cell owner becomes
the installed ARM transfer participant: its installation, the observer token from G1_OBSERVER_TOKEN and the intake
supply place S3 are injected the way tools/sim/fleet_trips.py replaces create_app. Without it Fleet runs armless.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys


def main(argv=None) -> int:
    import fleet.server.app as app_module
    from fleet.arm_transfer_config import fleet_installation
    from fleet.cli import main as fleet_main
    from fleet.server.physical_transfer_observer import PhysicalTransferObserver
    original, ready_file = app_module.create_app, os.environ.get("G1_ARM_READY")

    def create_app(console, **kwargs):
        kwargs["deployment_profile"] = "simulation"  # cli reads ROSY_DEPLOYMENT_PROFILE, which has no such value
        if ready_file:
            ready = json.loads(Path(ready_file).read_text(encoding="utf-8"))
            written = json.loads(Path(ready["installation"]).read_text(encoding="utf-8"))
            installation = fleet_installation(written, ready["socket_root"])
            kwargs.update(
                arm_transfer_installation=installation, omx_socket_root=ready["socket_root"],
                arm_transfer_observer=PhysicalTransferObserver(
                    producer_id=installation.policy.producer_id, token=os.environ["G1_OBSERVER_TOKEN"],
                    valid_until=datetime.now(timezone.utc) + timedelta(days=1)),
                intake_supply={"supply_place": "S3", "instance_id": ready["instance_id"],
                               "intake_point": ready["intake_point"]})
        return original(console, **kwargs)

    app_module.create_app = create_app
    return fleet_main(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
