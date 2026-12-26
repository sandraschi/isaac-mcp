"""Live proof on a real Isaac Sim: boots it headless and checks physics through the tools.

Skipped unless ISAAC_LIVE=1, because it needs an RTX card, an Isaac Sim install, an
accepted NVIDIA license and about 8 GB of free GPU memory. Nothing here is mocked.

    $env:ISAAC_LIVE = "1"; uv run pytest tests/test_live_isaac.py -s --no-cov
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import time

import pytest

import isaac_mcp.server as srv

pytestmark = pytest.mark.skipif(
    os.environ.get("ISAAC_LIVE") != "1", reason="live Isaac Sim run; set ISAAC_LIVE=1"
)

BOOT_SECONDS = 240


@pytest.fixture
def run_scene(tmp_path, monkeypatch):
    """Start a repo scene through start_sim, and always stop it again."""
    repo_scenes = srv.REPO_ROOT / "scenes"
    monkeypatch.setattr(srv, "SCENES_DIR", tmp_path / "scenes")
    monkeypatch.setattr(srv, "JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(srv, "DEPOT_FILE", tmp_path / "scenes" / "registry.json")
    (tmp_path / "scenes").mkdir()
    (tmp_path / "jobs").mkdir()
    started: list[str] = []

    def start(name: str) -> str:
        if name not in srv._load_depot():
            assert srv.load_scene(uri=str(repo_scenes / f"{name}.usda"), name=name)["success"]
        res = srv.start_sim(name)
        assert res["success"], res
        job = res["job_id"]
        started.append(job)
        deadline = time.time() + BOOT_SECONDS
        while time.time() < deadline:
            error = srv.JOBS_DIR / job / "error.txt"
            assert not error.exists(), error.read_text()
            if (srv.JOBS_DIR / job / "state.json").exists():
                return job
            time.sleep(0.5)
        raise AssertionError(f"Isaac did not start within {BOOT_SECONDS} s")

    yield start
    for job in started:
        srv.stop_sim(job)
        keep = os.environ.get("ISAAC_LIVE_KEEP")
        if keep:
            shutil.copytree(srv.JOBS_DIR / job, f"{keep}/{job}", dirs_exist_ok=True)


def _run_converted(tmp_path) -> str:
    res = srv.convert_urdf_to_usd(
        str(srv.REPO_ROOT / "scenes" / "sources" / "saschirob.urdf"), "conv"
    )
    assert res["success"], res
    return "conv"


def _wait_sim_seconds(job: str, seconds: float) -> dict:
    start = srv.get_state(job)["time"]
    deadline = time.time() + 120
    while time.time() < deadline:
        state = srv.get_state(job)
        assert state["live"], state["message"]
        if state["time"] - start >= seconds:
            return state
        time.sleep(0.1)
    raise AssertionError("simulated time does not advance")


def test_box_falls_and_comes_to_rest_on_the_ground(run_scene):
    job = run_scene("drop_test")
    state = _wait_sim_seconds(job, 3.0)
    assert state["read_error"] is None
    box = state["bodies"]["/World/Box"]["position"]
    print("box at rest:", box)
    # Released at 2.25 m; a 0.5 m cube rests with its centre at 0.25 m.
    assert box[2] == pytest.approx(0.25, abs=0.01)

    stopped = srv.stop_sim(job)
    assert stopped["stopped"] and stopped["completed"], stopped
    assert stopped["forced"] is False, "Isaac must exit by itself and release the GPU"
    assert srv.get_state(job)["job_id"] == job
    assert srv.apply_control(job, {"x": 1.0})["success"] is False


def _drawn_pose(scene: str) -> dict[str, float]:
    """The joint positions the scene file starts with, in rad and m."""
    text = (srv.REPO_ROOT / "scenes" / f"{scene}.usda").read_text(encoding="utf-8")
    found = re.findall(
        r'Joint "(\w+)" \((?:(?!Joint ").)*?state:(angular|linear):physics:position = ([-\d.]+)',
        text,
        re.S,
    )
    return {n: float(v) * (math.pi / 180 if kind == "angular" else 1) for n, kind, v in found}


@pytest.mark.parametrize(
    ("scene", "command"),
    [
        (
            "saschibot_sim",
            {
                "left_elbow": -0.5,
                "right_elbow": -0.5,
                "left_shoulder_lift": 0.4,
                "lift_stage2": 0.1,
            },
        ),
        (
            "nori_a3_sim",
            {
                "left_elbow_pitch_joint": -0.5,
                "right_elbow_pitch_joint": -0.5,
                "left_shoulder_roll_joint": 0.4,
                "lift_extension_joint": 0.2,
            },
        ),
    ],
)
def test_twin_stands_holds_and_follows_commands(run_scene, scene, command):
    job = run_scene(scene)
    drawn = _drawn_pose(scene)
    rest = _wait_sim_seconds(job, 3.0)
    assert rest["read_error"] is None
    assert set(drawn) == set(rest["actuator_values"])
    moved = {k: v - drawn[k] for k, v in rest["actuator_values"].items()}
    sag = {k: round(v, 3) for k, v in moved.items() if abs(v) > 0.02}
    print(scene, "joints that left the drawn pose:", sag)

    assert srv.apply_control(job, {"no_such_joint": 1.0})["success"] is False
    assert srv.apply_control(job, command)["success"] is True
    state = _wait_sim_seconds(job, 5.0)
    assert state["commanded"] == command and state["rejected_controls"] == []
    reached = {k: round(state["actuator_values"][k], 3) for k in command}
    print(scene, "commanded", command, "reached", json.dumps(reached))
    ups = {}
    for path, pose in state["bodies"].items():
        if path.endswith("/base_link"):
            _, x, y, _ = pose["orientation_wxyz"]
            ups[path] = 1 - 2 * (x * x + y * y)
    print(scene, "base up-vector z:", ups)

    assert not sag, f"joints sag without a command: {sag}"
    for joint, target in command.items():
        assert reached[joint] == pytest.approx(target, abs=0.05), joint
    assert ups and all(z > 0.98 for z in ups.values()), "the robot tipped over"


def test_converted_urdf_is_a_robot_with_working_motors(run_scene, tmp_path):
    job = run_scene(_run_converted(tmp_path))
    command = {"left_elbow": -0.5, "right_wrist_roll": 0.7}
    assert srv.apply_control(job, command)["success"]
    values = _wait_sim_seconds(job, 5.0)["actuator_values"]
    print("converted reached", {k: round(values[k], 3) for k in command})
    for joint, target in command.items():
        assert values[joint] == pytest.approx(target, abs=0.05), joint
