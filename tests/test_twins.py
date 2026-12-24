"""The robot twins and the URDF converter must say what the URDF says.

All of these were wrong until 2026-12-24 and nothing noticed: motors declared under names
PhysX ignores, reversed joint axes, and an invented 0.25 kg on every camera frame. These
checks read text only, so they run in CI. The physics is proven in test_live_isaac.py.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from isaac_mcp.robotics_pipeline import convert_urdf_to_usda

SCENES = Path(__file__).resolve().parent.parent / "scenes"
NORI_URDF = SCENES / "nori_a3.urdf"


def _rotate(quat: list[float], v: list[float]) -> np.ndarray:
    w, q = quat[0], np.array(quat[1:])
    vec = np.array(v, dtype=float)
    return vec + 2 * np.cross(q, np.cross(q, vec) + w * vec)


def _joints(text: str) -> dict[str, dict]:
    """Moving joints: kind, axis as seen from the child link, limits and drive."""
    found = {}
    for m in re.finditer(
        r'def Physics(Revolute|Prismatic)Joint "(\w+)" \((.*?)\n        }', text, re.S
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
def converted(tmp_path_factory) -> str:
    out = tmp_path_factory.mktemp("usd")
    res = convert_urdf_to_usda(NORI_URDF, "nori_converted", out)
    assert res["success"]
    return Path(res["path"]).read_text(encoding="utf-8")


@pytest.fixture(params=["nori twin", "converted nori"])
def nori(request, converted) -> str:
    if request.param == "nori twin":
        return (SCENES / "nori_a3_sim.usda").read_text(encoding="utf-8")
    return converted


@pytest.mark.parametrize("twin", ["nori_a3_sim", "saschibot_sim"])
def test_motors_use_names_physx_understands(twin):
    text = (SCENES / f"{twin}.usda").read_text(encoding="utf-8")
    joints = _joints(text)
    assert len(joints) >= 20
    for name, joint in joints.items():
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


def test_converter_carries_limits_and_drives(converted):
    joints = _joints(converted)
    elbow = joints["left_elbow_pitch_joint"]["body"]
    assert "physics:lowerLimit = -90.0000" in elbow and "physics:upperLimit = 90.0000" in elbow
    assert "drive:angular:physics:maxForce = 4.000" in elbow
    assert "Limit" not in joints["left_wheel_joint"]["body"], "wheels turn without end"
    assert "drive:linear:physics:stiffness" in joints["lift_extension_joint"]["body"]
