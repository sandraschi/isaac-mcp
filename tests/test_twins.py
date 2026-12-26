"""The robot twins and the URDF converter must say what the URDF says.

All of these were wrong until 2026-12-24 and nothing noticed: motors declared under names
PhysX ignores, reversed joint axes, and an invented 0.25 kg on every camera frame. These
checks read text only, so they run in CI. The physics is proven in test_live_isaac.py.

The twins are generated (scripts/build_twins.py). Rebuilding them here and comparing is what
keeps anyone from editing them by hand, which is how they drifted from their sources before.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from isaac_mcp.robotics_pipeline import convert_urdf_to_usda
from isaac_mcp.urdf_to_usd import UrdfError, convert, joint_values, read_urdf

SCENES = Path(__file__).resolve().parent.parent / "scenes"
SOURCES = SCENES / "sources"
NORI_URDF = SOURCES / "nori_a3.urdf"


def _rotate(quat: list[float], v: list[float]) -> np.ndarray:
    w, q = quat[0], np.array(quat[1:])
    vec = np.array(v, dtype=float)
    return vec + 2 * np.cross(q, np.cross(q, vec) + w * vec)


def _joints(text: str) -> dict[str, dict]:
    """Moving joints: kind, axis as seen from the child link, limits and drive."""
    found = {}
    for m in re.finditer(
        r'def Physics(Revolute|Prismatic)Joint "(\w+)" \((.*?)\n            }', text, re.S
    ):
        kind, name, body = m.groups()
        token = re.search(r'physics:axis = "(\w)"', body)[1]
        rot = re.search(r"localRot1 = \(([^)]*)\)", body)[1]
        unit = {"X": [1, 0, 0], "Y": [0, 1, 0], "Z": [0, 0, 1]}[token]
        found[name] = {
            "kind": kind,
            "axis": _rotate([float(v) for v in rot.split(",")], unit),
            "body": body,
        }
    return found


@pytest.fixture(scope="module")
def nori() -> str:
    return (SCENES / "nori_a3_sim.usda").read_text(encoding="utf-8")


def test_twins_are_exactly_what_their_sources_give():
    done = subprocess.run(
        [sys.executable, str(SCENES.parent / "scripts" / "build_twins.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_every_twin_says_where_it_comes_from():
    told = json.loads((SOURCES / "SOURCES.json").read_text(encoding="utf-8"))
    assert set(told) == {"nori_a3_sim", "saschibot_sim"}
    for name, src in told.items():
        head = (SCENES / f"{name}.usda").read_text(encoding="utf-8")[:900]
        assert src["repo"] in head and src["commit"][:7] in head and "ours" in head
        assert src["licence"] in head


@pytest.mark.parametrize("twin", ["nori_a3_sim", "saschibot_sim"])
def test_motors_use_names_physx_understands(twin):
    text = (SCENES / f"{twin}.usda").read_text(encoding="utf-8")
    joints = _joints(text)
    assert len(joints) >= 20
    for name, joint in joints.items():
        if "MimicJoint" in joint["body"]:
            assert "drive:" not in joint["body"], f"{name} follows; a motor would fight it"
            continue
        drive = {"Revolute": "angular", "Prismatic": "linear"}[joint["kind"]]
        assert f'"PhysicsDriveAPI:{drive}"' in joint["body"], name
        assert f"drive:{drive}:physics:stiffness" in joint["body"], name
    assert not re.search(r"drive:[XYZ]:|DriveAPI:[XYZ]", text)


def test_joint_axes_match_the_urdf_including_sign(nori):
    joints = _joints(nori)
    for el in ET.parse(NORI_URDF).getroot().findall("joint"):
        if el.get("type") == "fixed":
            continue
        expected = [float(v) for v in el.find("axis").get("xyz").split()]
        got = joints[el.get("name")]["axis"]
        assert np.allclose(got, expected, atol=1e-4), f"{el.get('name')}: {got} != {expected}"


def test_saschibot_gripper_fingers_move_in_opposite_directions():
    joints = _joints((SCENES / "saschibot_sim.usda").read_text(encoding="utf-8"))
    for side in ("left", "right"):
        a, b = joints[f"{side}_finger_l"]["axis"], joints[f"{side}_finger_r"]["axis"]
        assert np.allclose(a, -b, atol=1e-4)


def test_masses_match_the_urdf_and_frames_weigh_nothing(nori):
    usd, link_name = {}, ""
    for line in nori.split("\n"):
        if m := re.search(r'def Xform "(\w+)"', line):
            link_name = m[1]
        elif m := re.search(r"physics:mass = ([\d.]+)", line):
            usd[link_name] = float(m[1])
    for link in ET.parse(NORI_URDF).getroot().findall("link"):
        mass = link.find("inertial/mass")
        expected = float(mass.get("value")) if mass is not None else 0.001
        assert usd[link.get("name")] == pytest.approx(expected, abs=1e-3), link.get("name")


def test_centres_of_mass_and_linked_joints_are_carried_over(nori):
    base = nori[nori.index('def Xform "base_link"') :][:900]
    assert "physics:centerOfMass = (-0.125901, -0.001064, 0.075847)" in base
    assert "physics:diagonalInertia" in base
    joints = _joints(nori)
    middle = joints["lift_middle_joint"]["body"]
    assert "Joints/lift_extension_joint>" in middle and "rotX:gearing = -0.5" in middle
    assert "rotX:gearing = 1\n" in joints["left_gripper_idler_joint"]["body"]


def test_limits_and_motor_ceilings_are_carried_over(nori):
    joints = _joints(nori)
    elbow = joints["left_elbow_pitch_joint"]["body"]
    assert "physics:lowerLimit = -95\n" in elbow and "physics:upperLimit = 95\n" in elbow
    assert "drive:angular:physics:maxForce = 4\n" in elbow
    assert "Limit" not in joints["left_wheel_joint"]["body"], "wheels turn without end"


def test_followers_take_the_pose_of_their_leader():
    _, _, joints = read_urdf(SOURCES / "saschirob.urdf")
    values = joint_values(joints, {"lift_stage2": 0.2, "left_elbow": 99})
    assert values["lift_stage3"] == pytest.approx(0.4)
    assert values["left_elbow"] == 2.2, "a pose stays inside the limits"
    with pytest.raises(UrdfError, match="tail"):
        joint_values(joints, {"tail": 1})


def test_a_missing_shape_is_an_error_and_not_a_small_cube(tmp_path):
    """The old converter drew a 5 cm cube for every mesh and called it success."""
    with pytest.raises(UrdfError, match="give its folder"):
        convert(NORI_URDF, tmp_path / "x.usda")
    res = convert_urdf_to_usda(NORI_URDF, "x", tmp_path)
    assert res["success"] is False and "give its folder" in res["error"]
    res = convert_urdf_to_usda(SOURCES / "saschirob.urdf", "ok", tmp_path)
    assert (
        res["success"] and res["links"] == 30 and res["followers"] == {"lift_stage3": "lift_stage2"}
    )
