"""Make scenes/sources/nori_a3_sim_parts.json: Nori's CAD parts with fewer triangles.

    uv run python scripts/slim_parts.py FOLDER [GRID_MM]

FOLDER is a checkout of https://github.com/Nori-Robotics/nori_description. Needed only when
that source changes; build_twins.py reads the result. The parts stay under Nori Robotics'
licence, CC BY-NC-SA 4.0 (see scenes/sources/README.md).
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from isaac_mcp.urdf_to_usd import read_stl, slim  # noqa: E402

SOURCES = ROOT / "scenes" / "sources"


def main() -> None:
    folder, grid = Path(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 4.0
    files = {p.name: p for p in folder.rglob("*.stl")}
    out, before, after = {}, 0, 0
    for mesh in ET.parse(SOURCES / "nori_a3.urdf").getroot().iterfind(".//mesh"):
        name = Path(mesh.attrib["filename"]).name
        if name in out:
            continue
        points, faces = read_stl(files[name])
        small, kept = slim(points, faces, grid)
        before, after = before + len(faces), after + len(kept)
        out[name] = {"points": small.ravel().tolist(), "faces": kept.ravel().tolist()}
    target = SOURCES / "nori_a3_sim_parts.json"
    lines = [
        f"{json.dumps(k)}: {json.dumps(v, separators=(',', ':'))}" for k, v in sorted(out.items())
    ]
    target.write_bytes(("{\n" + ",\n".join(lines) + "\n}\n").encode("utf-8"))
    print(f"{len(out)} parts, {before} to {after} triangles, {target.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
