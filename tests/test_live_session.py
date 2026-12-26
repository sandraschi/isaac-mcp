"""Live proof of the long-lived session on a real Isaac Sim. Opt-in, like test_live_isaac.

    $env:ISAAC_LIVE = "1"; uv run pytest tests/test_live_session.py -s --no-cov

One Isaac boot serves every test here, which is the point of the session. The numbers are
compared with physics worked out by hand. Nothing is mocked.
"""

from __future__ import annotations

import csv
import io
import math
import os
import shutil
import time
from pathlib import Path

import pytest

import isaac_mcp.server as srv
from isaac_mcp import session

pytestmark = pytest.mark.skipif(
    os.environ.get("ISAAC_LIVE") != "1", reason="live Isaac Sim run; set ISAAC_LIVE=1"
)

SCENES = srv.REPO_ROOT / "scenes"
KEEP = os.environ.get("ISAAC_LIVE_KEEP")


@pytest.fixture(scope="module")
def isaac(tmp_path_factory):
    if session.status()["state"] not in ("off", "crashed"):
        pytest.skip("a real session is in use; not touching it")
    old, srv.JOBS_DIR = srv.JOBS_DIR, tmp_path_factory.mktemp("jobs")
    try:
        t = time.time()
        started = session.start()
        assert started["success"], started
        now = session.wait_ready(300)
        assert now["state"] == "stopped", (now, session.log_lines(30))
        print(f"\nsession up in {time.time() - t:.1f} s")
        yield
        stopped = session.stop()
        print("stop:", stopped["message"])
        assert stopped["success"] and not stopped["forced"], stopped
        assert session.status()["state"] == "off"
    finally:
        if KEEP:
            shutil.copytree(srv.JOBS_DIR, KEEP, dirs_exist_ok=True)
        srv.JOBS_DIR = old


def ask(command: str, **args) -> dict:
    t = time.time()
    answer, blob = session.call(command, **args)
    assert answer["success"], (command, answer, session.log_lines(12))
    if blob:
        answer["blob"] = blob
    answer["ms"] = round((time.time() - t) * 1000)
    return answer


def refused(command: str, **args) -> str:
    answer, _ = session.call(command, **args)
    assert answer["success"] is False, (command, answer)
    assert answer["error_type"] == "refused", (command, answer)
    return answer["error"]


def keep(name: str, blob: bytes) -> None:
    if KEEP:
        Path(KEEP).mkdir(parents=True, exist_ok=True)
        (Path(KEEP) / name).write_bytes(blob)


def z_of(path: str) -> float:
    return ask("prim_info", path=path)["pose"]["position"][2]


def test_wrong_token_and_unknown_command_are_refused(isaac):
    info = session._info()
    payload, _ = session.exchange({**info, "token": "guess"}, "status", {}, 5)
    assert payload == {"ok": False, "error": "wrong token"}
    assert "Unknown command" in refused("exec", code="1+1")


def test_nothing_works_without_a_stage(isaac):
    assert "No stage is open" in refused("add_object", name="Box")


def test_free_fall_matches_the_formula(isaac):
    ask("stage_new", play=False)
    ask("add_object", shape="sphere", name="Ball", position=[0, 0, 5], size=[0.2, 0.2, 0.2])
    step = ask("step", steps=30)
    assert step["state"] == "paused"
    t, z = step["advanced_s"], z_of("/World/Ball")
    expected = 5 - 0.5 * 9.81 * t**2
    print(f"fall for {t} s: z={z:.4f}, formula {expected:.4f}")
    assert step["steps"] == 30 and t == 0.5
    # Sixty steps a second fall g*t*dt/2 = 0.041 m further than the formula.
    assert z == pytest.approx(expected - 9.81 * t / 120, abs=0.002)
    ask("step", steps=180)
    assert z_of("/World/Ball") == pytest.approx(0.1, abs=0.005)


def test_pause_really_holds_and_reset_really_resets(isaac):
    before = ask("status")["sim_time"]
    time.sleep(0.5)
    assert ask("status")["sim_time"] == before
    ask("reset", play=False)
    ask("step", steps=1)
    assert z_of("/World/Ball") > 4.9


def test_zero_gravity_push_gives_the_right_speed(isaac):
    ask("stage_new", ground=False, play=False)
    ask("gravity", z=0)
    ask("add_object", shape="box", name="Puck", position=[0, 0, 1], mass=2.0)
    assert "not running" in refused("push", path="/World/Puck", impulse=[1, 0, 0])
    ask("play", realtime=False)
    ask("push", path="/World/Puck", impulse=[1, 0, 0])
    ask("step", steps=60)
    a = ask("prim_info", path="/World/Puck")["pose"]["position"]
    ask("step", steps=60)
    b = ask("prim_info", path="/World/Puck")["pose"]["position"]
    print("1 Ns on 2 kg:", b[0] - a[0], "m in the next second")
    assert b[0] - a[0] == pytest.approx(0.5, rel=0.08)  # impulse / mass
    assert abs(b[2] - 1) < 0.01


def test_raycast_measures_distance(isaac):
    ask("stage_new")
    ask("add_object", shape="box", name="Wall", position=[2, 0, 0.5], size=[0.2, 2, 1], fixed=True)
    ask("step", steps=2)
    hit = ask("raycast", origin=[0, 0, 0.5], direction=[1, 0, 0])
    assert hit["hit"] and hit["distance_m"] == pytest.approx(1.9, abs=0.002)
    assert "Wall" in hit["path"]
    assert ask("raycast", origin=[0, 0, 5], direction=[0, 0, 1])["hit"] is False


def test_robot_moves_refuses_and_drives(isaac):
    opened = ask("stage_open", path=str(SCENES / "saschibot_sim.usda"))
    print(f"scene switch: {opened['ms']} ms")
    assert opened["robots"] == ["Saschibot"] and opened["state"] == "playing"
    ask("play", realtime=False)
    ask("robot_move", joints={"left_elbow": -0.6, "right_shoulder_lift": 0.5})
    ask("step", steps=180)
    state = ask("robot_state", bodies=True)
    assert state["joints"]["left_elbow"]["position"] == pytest.approx(-0.6, abs=0.02)
    assert state["joints"]["right_shoulder_lift"]["position"] == pytest.approx(0.5, abs=0.02)
    assert state["joints"]["lift_stage3"]["unit"] == "m"
    assert state["joints"]["wheel_L_spin"]["lower"] is None
    assert len(state["bodies"]) > 20

    assert "Outside the joint limits" in refused("robot_move", joints={"left_elbow": 9})
    assert "Unknown joints" in refused("robot_move", joints={"tail": 1})
    assert "lift_stage3 follows lift_stage2" in refused("robot_move", joints={"lift_stage3": 0.1})
    assert "No robot" in refused("robot_state", robot="Marvin")
    after = ask("robot_state")["joints"]["left_elbow"]
    assert after["target"] == pytest.approx(-0.6, abs=1e-4), "a refused command changed the target"

    ask("play")
    ask("robot_drive", joints={"wheel_L_spin": 4.0, "wheel_R_spin": 4.0})
    start = ask("robot_state")["base"]["position"]
    ask("step", steps=180)
    moved = ask("robot_state")
    distance = math.dist(start[:2], moved["base"]["position"][:2])
    print(
        "drove", round(distance, 3), "m, wheel speed", moved["joints"]["wheel_L_spin"]["velocity"]
    )
    assert moved["joints"]["wheel_L_spin"]["mode"] == "velocity"
    assert distance > 0.3
    ask("play")
    ask("robot_stop")
    ask("step", steps=60)
    top = ask("prim_info", path="/World/Saschibot/head")["size"]["max"][2]
    ask("robot_move", joints={"lift_stage2": 0.3})
    ask("step", steps=180)
    lifted = ask("robot_state")["joints"]
    assert lifted["lift_stage3"]["position"] == pytest.approx(
        2 * lifted["lift_stage2"]["position"], abs=0.005
    )
    rose = ask("prim_info", path="/World/Saschibot/head")["size"]["max"][2] - top
    print("lift_stage2 up to", lifted["lift_stage2"]["position"], "head rose", round(rose, 3))
    assert rose == pytest.approx(0.25, abs=0.02), "sizes must follow the moving robot"
    halted = ask("robot_state")
    assert abs(halted["joints"]["wheel_L_spin"]["velocity"]) < 0.05
    assert halted["joints"]["left_elbow"]["position"] == pytest.approx(-0.6, abs=0.03)


def _upright(robot: str | None = None) -> float:
    _, x, y, _ = ask("robot_state", robot=robot)["base"]["orientation_wxyz"]
    return 1 - 2 * (x * x + y * y)


@pytest.mark.parametrize("twin", ["nori_a3_sim", "saschibot_sim"])
@pytest.mark.parametrize("floor", ["plane", "10 m box"])
def test_twins_stand_in_their_drawn_pose_on_any_floor(isaac, twin, floor):
    ask("stage_new", ground=floor == "plane", play=False)
    if floor == "10 m box":
        ask("add_object", name="Floor", position=[0, 0, -0.05], size=[10, 10, 0.1], fixed=True)
    ask("add_model", uri=str(SCENES / f"{twin}.usda"), name="Twin")
    ask("step", steps=1)
    drawn = {k: j["position"] for k, j in ask("robot_state")["joints"].items()}
    ask("step", steps=180)
    after = {k: j["position"] for k, j in ask("robot_state")["joints"].items()}
    off = {k: round(after[k] - drawn[k], 3) for k in drawn if abs(after[k] - drawn[k]) > 0.02}
    print(twin, floor, "upright", round(_upright(), 4), "left the pose:", off)
    assert _upright() > 0.999
    assert not off
    assert max(abs(v) for v in drawn.values()) > 0.5, "the drawn pose is not zero"


def test_boxes_that_make_robots_fall_over_are_refused(isaac):
    ask("stage_new", play=False)
    assert "10 m or less" in refused("add_object", size=[15, 15, 0.1], fixed=True)


def test_second_robot_joins_a_running_scene(isaac):
    ask("stage_open", path=str(SCENES / "saschibot_sim.usda"))
    ask("play")
    added = ask(
        "add_model",
        uri=str(SCENES / "nori_a3_sim.usda"),
        name="Nori",
        position=[0, 1.6, 0],
        rotation_deg=[0, 0, 90],
    )
    print("added", added["taken_from"], added["robots_added"], f"{added['ms']} ms")
    assert added["robots_added"] == ["Nori"]
    assert "Which robot" in refused("robot_state")
    ask("robot_move", robot="Nori", joints={"left_elbow_pitch_joint": -0.5})
    ask("step", steps=180)
    nori = ask("robot_state", robot="Nori")
    assert _upright("Nori") > 0.999
    assert nori["joints"]["left_elbow_pitch_joint"]["position"] == pytest.approx(-0.5, abs=0.03)
    assert nori["base"]["position"][1] == pytest.approx(1.6, abs=0.02)
    # A running robot can be picked up and set down elsewhere, wheels on the floor.
    height = nori["base"]["position"][2]
    assert height == pytest.approx(0, abs=0.01), "her base_footprint belongs on the floor"
    ask("prim_move", path="/World/Nori", position=[1.5, -1.5, 0], rotation_deg=[0, 0, 45])
    ask("step", steps=180)
    nori = ask("robot_state", robot="Nori")["base"]
    print("set down at", nori["position"])
    assert nori["position"] == pytest.approx([1.5, -1.5, height], abs=0.02)
    assert _upright("Nori") > 0.999
    ask("prim_move", path="/World/Nori", position=[0, 1.6, 0], rotation_deg=[0, 0, 90])
    # The first robot is still under control.
    ask("robot_move", robot="Saschibot", joints={"left_elbow": 0.4})
    ask("step", steps=180)
    sasch = ask("robot_state", robot="Saschibot")
    assert sasch["joints"]["left_elbow"]["position"] == pytest.approx(0.4, abs=0.03)


def test_camera_sees_the_scene_change(isaac):
    import numpy as np

    image = pytest.importorskip("PIL.Image")

    def pixels(**kw) -> np.ndarray:
        shot = ask("frame", **kw)
        name = kw.get("name", "")
        keep(f"frame_{kw.get('mode', 'rgb')}{name}.jpg", shot["blob"])
        return np.asarray(image.open(io.BytesIO(shot["blob"])).convert("RGB")).astype(int)

    ask("camera_look")
    keep("two_robots.jpg", ask("frame")["blob"])
    ask("stage_new")
    ask("camera_look", eye=[2, -2, 1.2], target=[0, 0, 0.3])
    empty = pixels()
    assert empty.shape == (540, 960, 3) and empty.mean() > 20, "the picture is black"
    ask(
        "add_object", shape="box", name="Red", position=[0, 0, 0.3], size=[0.6] * 3, color=[1, 0, 0]
    )
    ask("step", steps=60)
    after = pixels()
    clock = ask("status")["sim_time"]
    ask("frame")
    assert ask("status")["sim_time"] == clock, "taking a picture moved time"
    centre = after[230:310, 440:520].reshape(-1, 3).mean(axis=0)
    print("centre pixel before", empty[270, 480], "after", centre.round())
    assert centre[0] > centre[1] * 1.8, "no red box in the middle"
    depth = ask("frame", mode="depth")
    keep("frame_depth.jpg", depth["blob"])
    # The camera is 2.98 m from the target; the box comes about 0.3 to 0.45 m nearer.
    print("depth at centre", depth["centre_m"])
    assert 2.4 < depth["centre_m"] < 2.8
    ask("play")
    t = time.time()
    for _ in range(20):
        ask("frame")
    print(f"{20 / (time.time() - t):.0f} frames per second while simulating")


def test_tree_edit_delete_save_and_reload(isaac, tmp_path):
    ask("stage_new")
    ask("add_object", shape="cylinder", name="Can", position=[1, 0, 0.5], size=[0.1, 0.1, 0.2])
    ask("prim_color", path="/World/Can", color=[0, 1, 0])
    ask("prim_move", path="/World/Can", position=[0.5, 0.5, 2])
    ask("step", steps=1)
    assert z_of("/World/Can") > 1.9
    ask("add_object", shape="cone", name="Gone", position=[0, 0, 1])
    ask("prim_delete", path="/World/Gone")
    names = [c["name"] for c in ask("stage_tree", path="/World")["tree"]["children"]]
    assert "Can" in names and "Gone" not in names
    assert "McpSession" not in str(ask("stage_tree")["tree"])
    assert "exists already" in refused("add_object", name="Can")
    assert "not a valid name" in refused("add_object", name="a b")

    saved = ask("stage_save", path=str(tmp_path / "mine.usda"))
    text = Path(saved["path"]).read_text(encoding="utf-8")
    assert "Can" in text and "McpSession" not in text
    ask("stage_open", path=saved["path"])
    names = [c["name"] for c in ask("stage_tree", path="/World")["tree"]["children"]]
    assert "Can" in names


def test_recording_writes_what_happened(isaac):
    ask("stage_open", path=str(SCENES / "saschibot_sim.usda"))
    path = Path(ask("record_start", name="proof")["path"])
    ask("robot_move", joints={"left_elbow": -0.5})
    ask("step", steps=120)
    done = ask("record_stop")
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert len(rows) == done["rows"] >= 120
    assert float(rows[-1]["left_elbow.pos"]) == pytest.approx(-0.5, abs=0.03)
    times = [float(r["time"]) for r in rows]
    assert times == sorted(times)
    assert "Nothing is being recorded" in refused("record_stop")


def test_nvidia_library_robot_can_be_added_and_moved(isaac):
    top = ask("asset_browse")
    assert "FrankaRobotics" in top["folders"]
    folder = ask("asset_browse", folder="Isaac/Robots/FrankaRobotics/FrankaPanda")
    model = next(m for m in folder["models"] if m.endswith("/franka.usd"))
    ask("stage_new")
    added = ask("add_model", uri=model, name="Franka")
    print("franka:", added["robots_added"], f"{added['ms']} ms")
    assert added["robots_added"] == ["Franka"]
    ask("robot_move", robot="Franka", joints={"panda_joint2": -0.5, "panda_joint4": -1.8})
    ask("step", steps=240)
    joints = ask("robot_state")["joints"]
    assert joints["panda_joint4"]["position"] == pytest.approx(-1.8, abs=0.05)
    ask("camera_look")
    keep("franka.jpg", ask("frame")["blob"])


def test_watching_does_not_slow_the_robot_down(isaac):
    import csv

    ask("stage_open", path=str(SCENES / "saschibot_sim.usda"))
    ask("play", realtime=True)
    ask("frame")
    ask("record_start", name="watched")
    ask("robot_drive", joints={"wheel_L_spin": 4.0, "wheel_R_spin": 4.0})
    t, begin, pictures = time.time(), ask("status")["sim_time"], 0
    while time.time() - t < 6:
        ask("frame")
        pictures += 1
    speed = (ask("status")["sim_time"] - begin) / (time.time() - t)
    written = ask("record_stop")["path"]
    print(f"watched at {pictures / 6:.0f} pictures per second, {speed:.2f} x real time")
    assert 0.95 < speed < 1.05
    times = [float(r["time"]) for r in csv.DictReader(open(written, encoding="utf-8"))]
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    print(f"{len(times)} recorded steps, gaps {min(gaps):.4f} to {max(gaps):.4f} s")
    assert max(gaps) < 0.0175 and min(gaps) > 0.016, "steps are missing from the recording"
