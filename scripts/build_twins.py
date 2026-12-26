"""Build the robot twins in scenes/ from their pinned sources.

    uv run python scripts/build_twins.py                 rebuild the committed twins
    uv run python scripts/build_twins.py --check         only say whether they are up to date
    uv run python scripts/build_twins.py --cad FOLDER    also make scenes/nori_a3_cad.usda with
                                                         the real CAD shapes (stays local)

Sources, versions, licences and checksums: scenes/sources/SOURCES.json. To take a newer source,
put its URDF there, update the entry, and run this.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from isaac_mcp.urdf_to_usd import convert  # noqa: E402

SCENES = ROOT / "scenes"
SOURCES = SCENES / "sources"
D = math.radians(1)


def _sides(**joints: float) -> dict[str, float]:
    """The same value for left_... and right_...; m_ marks one that is mirrored."""
    out = {}
    for name, value in joints.items():
        mirrored = name.startswith("m_")
        name = name.removeprefix("m_")
        out[f"left_{name}"] = value
        out[f"right_{name}"] = -value if mirrored else value
    return out


TWINS = {
    "saschibot_sim": {
        "robot": "Saschibot",
        "pose": {
            "lift_stage2": 0.175,
            **_sides(
                m_shoulder_pan=6.875 * D,
                shoulder_lift=-25.783 * D,
                elbow=-48.702 * D,
                wrist_pitch=22.919 * D,
                finger_l=0.02,
                finger_r=0.02,
            ),
        },
        # The URDF writes 100 for every joint, which is a placeholder. Ours until the design
        # names real motors. The lift needs 232 N to hold still: 2 kg of stage 2 plus twice the
        # 10.8 kg that ride on stage 3, which moves twice as far.
        "efforts": {"wheel_L_spin": 35, "wheel_R_spin": 35, "lift_stage2": 400},
    },
    "nori_a3_sim": {
        "robot": "NoriA3",
        "pose": {
            "lift_extension_joint": 0.26,
            **_sides(
                shoulder_pitch_joint=20.054 * D,
                m_shoulder_roll_joint=65.89 * D,
                elbow_pitch_joint=40.107 * D,
            ),
        },
        # Nori's lift effort of 1.0 is a command range, not newtons. Ours: enough to lift.
        "efforts": {"lift_extension_joint": 150},
    },
}


def sources() -> dict:
    return json.loads((SOURCES / "SOURCES.json").read_text(encoding="utf-8"))


def build(name: str, out: Path, mesh_dir: Path | None = None) -> dict:
    twin, src = TWINS[name], sources()[name]
    urdf = SOURCES / src["file"]
    # The same bytes everywhere, whatever git does to line ends.
    digest = hashlib.sha256(urdf.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if digest != src["sha256"]:
        raise SystemExit(f"{src['file']} is not the file SOURCES.json describes ({digest})")
    parts = SOURCES / f"{name}_parts.json"
    return convert(
        urdf,
        out,
        robot=twin["robot"],
        pose=twin["pose"],
        efforts=twin["efforts"],
        source=f"{src['repo']} {src['version']} ({src['commit'][:7]}, {src['date']}), {src['licence']}",
        mesh_dir=mesh_dir,
        parts=json.loads(parts.read_text(encoding="utf-8")) if parts.exists() else None,
    )


def main() -> int:
    args = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    args.add_argument("--check", action="store_true")
    args.add_argument("--cad", type=Path, help="checkout of Nori-Robotics/nori_description")
    opt = args.parse_args()
    stale = []
    with tempfile.TemporaryDirectory() as tmp:
        for name in TWINS:
            fresh = Path(tmp) / f"{name}.usda"
            info = build(name, fresh)
            target = SCENES / f"{name}.usda"
            same = target.exists() and target.read_bytes() == fresh.read_bytes()
            if not same:
                stale.append(name)
                if not opt.check:
                    target.write_bytes(fresh.read_bytes())
            print(f"{name}: {'up to date' if same else 'STALE' if opt.check else 'written'} {info}")
    if opt.cad:
        out = SCENES / "nori_a3_cad.usda"
        build("nori_a3_sim", out, opt.cad / "meshes")
        print(f"{out.name}: written, {out.stat().st_size / 1e6:.1f} MB")
    return 1 if opt.check and stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
