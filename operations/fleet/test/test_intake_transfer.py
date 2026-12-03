"""D-996 5: an arrived trip with an object_ref becomes one supply-arm ARM_TRANSFER proposal, never an admission."""
import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_arm_transfer_job_api as arm_api
from fastapi.testclient import TestClient

from contextlib import closing

from fleet.server.console import FleetConsole
from fleet.server.intake_transfer import (INTAKE_PRINCIPAL, declared_object_ref, propose_arrived, release_vehicles,
                                          validate_intake)
from fleet.server.mission_service import MissionService
from fleet.server.mission_store import MissionStore
from fleet.server.missions.policy_admission_audit import PolicyAdmissionAuditLog
from fleet.server.port_event_store import PortEventStore
from fleet.server.proposal_store import ProposalStore
from fleet.server.task_service import FleetTaskService
from fleet.server.task_store import FleetTaskStore
from test_arm_transfer_policy_admission import arm_core
from test_physical_transfer_store import admit, installation, rig  # noqa: F401 - pytest fixtures
from test_physical_transfer_evidence import geometry, policy  # noqa: F401 - pytest fixtures

arm_http_rig = arm_api.rig


def test_fleet_lifespan_starts_and_cancels_intake(request, monkeypatch):
    installed = request.getfixturevalue("installation")
    create_app = arm_api.create_app
    intake = {"supply_place": "SUPPLY", "instance_id": installed.policy.primary[1], "intake_point": "intake-A"}

    def create_intake_app(*args, **kwargs):
        return create_app(*args, **kwargs, intake_supply=intake)

    monkeypatch.setattr(arm_api, "create_app", create_intake_app)
    client, *_ = request.getfixturevalue("arm_http_rig")
    with client:
        task = client.app.state.intake_task
        assert isinstance(task, asyncio.Task) and not task.done()
    assert task.cancelled()


@pytest.mark.parametrize("missing", [None, "core", "audit_log", "mission_storage", "arm_installation"])
def test_fleet_lifespan_starts_and_cancels_policy_loops(tmp_path, installation, missing):
    db = tmp_path / "fleet.sqlite3"
    core = None if missing == "core" else arm_core(enabled=False)
    if core is not None and missing != "audit_log":
        core.audit_log = PolicyAdmissionAuditLog(str(db))
    mission_storage = missing != "mission_storage"
    arm_installed = mission_storage and missing != "arm_installation"
    app = arm_api.create_app(FleetConsole([], []),
        task_service=FleetTaskService(FleetTaskStore(db), robot_ids=()),
        mission_service=MissionService(MissionStore(db)) if mission_storage else None,
        proposal_store=ProposalStore(db) if mission_storage else None,
        policy_admission_core=core, deployment_profile="simulation",
        arm_transfer_installation=installation if arm_installed else None,
        omx_action_transport=arm_api.CapabilityPort(installation, db))

    with TestClient(app):
        tasks = []
        for name, configured in (("policy_admission", mission_storage), ("arm_transfer_policy", arm_installed)):
            task = getattr(app.state, f"{name}_task", None)
            if configured and missing not in ("core", "audit_log"):
                assert isinstance(task, asyncio.Task) and not task.done(), name
                tasks.append(task)
            else:
                assert not hasattr(app.state, f"{name}_start")
                assert task is None
    assert all(task.cancelled() for task in tasks)


def test_fleet_server_has_no_new_on_event_hooks():
    server = Path(__file__).resolve().parents[1] / "fleet" / "server"
    registered = {path.relative_to(server).as_posix() for path in server.rglob("*.py")
                  if any(s in path.read_text(encoding="utf-8") for s in (".on_event(", "add_event_handler("))}
    assert not registered, sorted(registered)


def _trips(tmp_path, rows):
    """The two columns of each table the intake reads, as a trip proposal store would hold them."""
    path = tmp_path / "trips.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE fleet_trip_proposals (mission_id TEXT, object_ref TEXT, body_json TEXT, "
                           "status TEXT)")
        connection.execute("CREATE TABLE fleet_cell_jobs (mission_id TEXT, status TEXT, updated_at TEXT, "
                           "instance_id TEXT DEFAULT 'rosy_01')")
        for index, (mission, ref, place, proposal, job) in enumerate(rows):
            body = {"candidates": ["rosy_01"], "steps": [{"to": "A", "via": []}, {"to": place, "via": []}]}
            connection.execute("INSERT INTO fleet_trip_proposals VALUES (?, ?, ?, ?)",
                               (mission, ref, json.dumps(body), proposal))
            connection.execute("INSERT INTO fleet_cell_jobs (mission_id, status, updated_at) VALUES (?, ?, ?)",
                               (mission, job, f"t{index}"))

    def connect():
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection
    return SimpleNamespace(store=SimpleNamespace(_connect=connect))


def test_only_admitted_arrived_trips_with_an_object_ref_at_the_supply_place_are_proposed(tmp_path, rig):
    _, _, control, store = rig
    trips = _trips(tmp_path, [("trip-1", "CNTR-1", "SUPPLY", "ADMITTED", "GOAL_CONFIRMED"),
                              ("trip-2", None, "SUPPLY", "ADMITTED", "GOAL_CONFIRMED"),
                              ("trip-3", "CNTR-3", "ELSEWHERE", "ADMITTED", "GOAL_CONFIRMED"),
                              ("trip-4", "CNTR-4", "SUPPLY", "ADMITTED", "RUNNING")])
    instance = store.installation.policy.primary[1]
    made = propose_arrived(trips, store, supply_place="SUPPLY", instance_id=instance)
    assert len(made) == 1
    job = store.get(made[0], principal=INTAKE_PRINCIPAL)
    assert job["status"] == "PROPOSED" and job["proposal_principal_id"] == "fleet-intake"
    assert job["request"]["object_ref"] == store.installation.policy.object_ref  # the owner's object profile
    assert declared_object_ref(store, made[0]) == "CNTR-1"  # the app's code rides beside the job
    # a rerun (or a restart) returns the same proposal, never a second one
    assert propose_arrived(trips, store, supply_place="SUPPLY", instance_id=instance) == made
    # the proposer is not a named operator: it cannot approve its own job
    with pytest.raises(PermissionError):
        admit(store, job, control, principal=INTAKE_PRINCIPAL)


def test_intake_names_an_installed_participant_and_its_intake_point(rig):
    store = rig[3]
    good = {"supply_place": "SUPPLY", "instance_id": store.installation.policy.primary[1], "intake_point": "intake-A",
            "container_tags": {"100": "CNTR-1"}, "container_epcs": {"432D3100": "CNTR-1"}}
    validate_intake(good, store)
    for bad in ({**good, "instance_id": "nobody"}, {k: v for k, v in good.items() if k != "intake_point"},
                {**good, "supply_place": ""}, {**good, "container_tags": {"x": "CNTR-1"}},
                {**good, "container_epcs": {"aabb": "CNTR-1"}}, {**good, "extra": "1"}):
        with pytest.raises(ValueError):
            validate_intake(bad, store)
    with pytest.raises(ValueError):
        validate_intake(good, None)


def _trips_again(tmp_path):
    (tmp_path / "trips.sqlite3").unlink()
    return _trips(tmp_path, [("trip-1", "CNTR-1", "SUPPLY", "ADMITTED", "GOAL_CONFIRMED")])


def test_a_second_trip_cannot_rebind_a_proposal_to_another_object_ref(tmp_path, rig):
    store = rig[3]
    instance = store.installation.policy.primary[1]
    propose_arrived(_trips(tmp_path, [("trip-1", "CNTR-1", "SUPPLY", "ADMITTED", "GOAL_CONFIRMED")]), store,
                    supply_place="SUPPLY", instance_id=instance)
    (tmp_path / "trips.sqlite3").unlink()
    changed = _trips(tmp_path, [("trip-1", "CNTR-9", "SUPPLY", "ADMITTED", "GOAL_CONFIRMED")])
    assert propose_arrived(changed, store, supply_place="SUPPLY", instance_id=instance) == []  # held, not rebound
    [(mission, ref)] = [(m, declared_object_ref(store, m)) for m in propose_arrived(
        _trips_again(tmp_path), store, supply_place="SUPPLY", instance_id=instance)]
    assert ref == "CNTR-1"


def test_a_supply_job_that_confirmed_its_goal_releases_the_trips_vehicle_once(tmp_path, rig):
    store = rig[3]
    trips = _trips(tmp_path, [("trip-1", "CNTR-1", "SUPPLY", "ADMITTED", "GOAL_CONFIRMED")])
    [mission] = propose_arrived(trips, store, supply_place="SUPPLY", instance_id=store.installation.policy.primary[1])
    ports = PortEventStore(tmp_path / "ports.sqlite3")
    assert release_vehicles(trips, store, ports) == []  # proposed, not done: the vehicle stays
    with closing(store._journal._connect()) as connection:
        connection.execute("UPDATE fleet_cell_jobs SET status='GOAL_CONFIRMED' WHERE mission_id=?", (mission,))
        connection.commit()
    first = release_vehicles(trips, store, ports)
    assert release_vehicles(trips, store, ports) == first  # every pass rebuilds the same event: one row
    [row] = ports.after(0, 10)
    assert row["event"].kind == "vehicle.release_permitted" and row["event"].vehicle_id == "rosy_01"
    assert row["event"].object_ref is None  # the vehicle event names no container
