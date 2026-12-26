"""URDF to a ready-to-run Isaac scene, without inventing anything.

What the URDF says is carried over: frames, joint axes and limits, masses, centres of mass,
inertia, shapes, colours and joints that follow another joint. What a URDF cannot say is
decided here, in one place, and listed under "ours" in the scene's own ``doc``: motor
stiffness, sliding casters, no self-collision, the resting pose and the floor.

The two twins in ``scenes/`` are made with this by ``scripts/build_twins.py``. Nobody edits
them by hand; ``tests/test_twins.py`` rebuilds them and compares.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

# Stiff enough to hold a pose; the URDF's effort is the ceiling. (stiffness, damping)
ANGULAR_DRIVE = (80.0, 4.0)
LINEAR_DRIVE = (50000.0, 5000.0)
GREY = (0.7, 0.72, 0.75)

OURS = (
    "motor stiffness and damping, casters that slide instead of swivel, "
    "no self-collision, the resting pose and the floor"
)


class UrdfError(ValueError):
    """The URDF cannot be converted, with a reason a person can act on."""


@dataclass
class Joint:
    name: str
    kind: str
    parent: str
    child: str
    xyz: np.ndarray
    rot: np.ndarray
    axis: np.ndarray
    lower: float | None = None
    upper: float | None = None
    effort: float = 0.0
    follows: tuple[str, float, float] | None = None

    @property
    def moves(self) -> bool:
        return self.kind != "fixed"

    @property
    def angular(self) -> bool:
        return self.kind in ("revolute", "continuous")


@dataclass
class Shape:
    kind: str
    size: tuple[float, ...]
    xyz: np.ndarray
    rot: np.ndarray
    color: tuple[float, ...]
    mesh: str = ""
    scale: tuple[float, ...] = (1.0, 1.0, 1.0)

    def same_place(self, other: Shape) -> bool:
        return (
            self.kind == other.kind
            and self.size == other.size
            and np.allclose(self.xyz, other.xyz)
            and np.allclose(self.rot, other.rot)
        )


@dataclass
class Link:
    name: str
    mass: float = 0.001
    com: np.ndarray = field(default_factory=lambda: np.zeros(3))
    inertia: tuple[np.ndarray, np.ndarray] | None = None
    seen: list[Shape] = field(default_factory=list)
    solid: list[Shape] = field(default_factory=list)


def safe_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)


# --- reading ---------------------------------------------------------------------


def _numbers(text: str | None, default: str) -> np.ndarray:
    return np.array([float(v) for v in (text or default).split()], dtype=float)


def _rpy(r: float, p: float, y: float) -> np.ndarray:
    cr, sr, cp, sp = math.cos(r), math.sin(r), math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    return np.array(
        [
            [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
            [-sp, cp * sr, cp * cr],
        ]
    )


def _origin(el: ET.Element) -> tuple[np.ndarray, np.ndarray]:
    o = el.find("origin")
    attrs = o.attrib if o is not None else {}
    return _numbers(attrs.get("xyz"), "0 0 0"), _rpy(*_numbers(attrs.get("rpy"), "0 0 0"))


def _shape(el: ET.Element, colors: dict[str, tuple[float, ...]]) -> Shape | None:
    holder = el.find("geometry")
    if holder is None or len(holder) == 0:
        return None
    g = holder[0]
    xyz, rot = _origin(el)
    color: tuple[float, ...] = GREY
    material = el.find("material")
    if material is not None:
        own = material.find("color")
        if own is not None:
            color = tuple(_numbers(own.get("rgba"), "1 1 1 1")[:3])
        else:
            color = colors.get(material.get("name", ""), GREY)
    if g.tag == "box":
        return Shape("box", tuple(_numbers(g.get("size"), "0 0 0")), xyz, rot, color)
    if g.tag == "cylinder":
        size = (float(g.attrib["radius"]), float(g.attrib["length"]))
        return Shape("cylinder", size, xyz, rot, color)
    if g.tag == "sphere":
        return Shape("sphere", (float(g.attrib["radius"]),), xyz, rot, color)
    if g.tag == "mesh":
        scale = tuple(_numbers(g.get("scale"), "1 1 1"))
        return Shape("mesh", (), xyz, rot, color, g.attrib["filename"], scale)
    raise UrdfError(f"unknown shape <{g.tag}>")


def _principal(inertia: ET.Element, rot: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Principal moments and the axes they belong to."""
    v = {k: float(inertia.get(k, 0)) for k in ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")}
    m = np.array(
        [
            [v["ixx"], v["ixy"], v["ixz"]],
            [v["ixy"], v["iyy"], v["iyz"]],
            [v["ixz"], v["iyz"], v["izz"]],
        ]
    )
    if not np.any(m):
        return None
    if np.allclose(m, np.diag(np.diag(m)), atol=1e-12):
        return np.diag(m).copy(), rot
    moments, axes = np.linalg.eigh(m)
    if moments.min() <= 0:
        raise UrdfError("an inertia tensor is not positive")
    # Fix the order's and the signs' freedom, so that a rebuild gives the same file.
    for i in range(3):
        if axes[np.argmax(np.abs(axes[:, i])), i] < 0:
            axes[:, i] *= -1
    if np.linalg.det(axes) < 0:
        axes[:, 2] *= -1
    return moments, rot @ axes


def read_urdf(path: Path) -> tuple[str, dict[str, Link], list[Joint]]:
    root = ET.parse(path).getroot()
    if root.tag != "robot":
        raise UrdfError("this is not a URDF: the outer element must be <robot>")
    colors = {}
    for m in root.findall("material"):
        c = m.find("color")
        if c is not None:
            colors[m.get("name", "")] = tuple(_numbers(c.get("rgba"), "1 1 1 1")[:3])
    links: dict[str, Link] = {}
    for el in root.findall("link"):
        link = Link(el.attrib["name"])
        inertial = el.find("inertial")
        if inertial is not None:
            mass = inertial.find("mass")
            link.mass = max(float(mass.get("value", 0)) if mass is not None else 0, 0.001)
            link.com, turn = _origin(inertial)
            tensor = inertial.find("inertia")
            if tensor is not None:
                link.inertia = _principal(tensor, turn)
        link.seen = [s for v in el.findall("visual") if (s := _shape(v, colors))]
        link.solid = [s for v in el.findall("collision") if (s := _shape(v, colors))]
        links[link.name] = link
    joints = []
    for el in root.findall("joint"):
        parent, child = el.find("parent"), el.find("child")
        if parent is None or child is None:
            raise UrdfError(f"joint {el.get('name')} lacks a parent or a child")
        kind = el.get("type", "fixed")
        if kind not in ("fixed", "revolute", "continuous", "prismatic"):
            raise UrdfError(f"joint type '{kind}' ({el.get('name')}) is not supported")
        xyz, rot = _origin(el)
        axis_el = el.find("axis")
        axis = _numbers(axis_el.get("xyz") if axis_el is not None else None, "1 0 0")
        joint = Joint(
            el.attrib["name"], kind, parent.attrib["link"], child.attrib["link"], xyz, rot, axis
        )
        if joint.parent not in links or joint.child not in links:
            raise UrdfError(f"joint {joint.name} connects a link that does not exist")
        limit = el.find("limit")
        if limit is not None:
            joint.effort = float(limit.get("effort", 0))
            if kind != "continuous" and "lower" in limit.attrib and "upper" in limit.attrib:
                joint.lower = float(limit.attrib["lower"])
                joint.upper = float(limit.attrib["upper"])
        mimic = el.find("mimic")
        if mimic is not None:
            joint.follows = (
                mimic.attrib["joint"],
                float(mimic.get("multiplier", 1)),
                float(mimic.get("offset", 0)),
            )
        joints.append(joint)
    if not links:
        raise UrdfError("the URDF has no links")
    return safe_name(root.get("name", "robot")), links, joints


# --- maths -----------------------------------------------------------------------


def _quat(rot: np.ndarray) -> np.ndarray:
    """Rotation matrix to w, x, y, z with w not negative."""
    k = np.array(
        [
            1 + rot[0, 0] + rot[1, 1] + rot[2, 2],
            1 + rot[0, 0] - rot[1, 1] - rot[2, 2],
            1 - rot[0, 0] + rot[1, 1] - rot[2, 2],
            1 - rot[0, 0] - rot[1, 1] + rot[2, 2],
        ]
    )
    i = int(np.argmax(k))
    a, b, c = rot[2, 1] - rot[1, 2], rot[0, 2] - rot[2, 0], rot[1, 0] - rot[0, 1]
    d, e, f = rot[1, 0] + rot[0, 1], rot[0, 2] + rot[2, 0], rot[2, 1] + rot[1, 2]
    q = np.array([[k[0], a, b, c], [a, k[1], d, e], [b, d, k[2], f], [c, e, f, k[3]]][i])
    q = q / np.linalg.norm(q)
    return -q if q[0] < 0 else q


def _turn(axis: np.ndarray, angle: float) -> np.ndarray:
    x, y, z = axis / np.linalg.norm(axis)
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * k @ k


def _x_onto(axis: np.ndarray) -> np.ndarray:
    """A rotation that takes +X onto the joint's axis, sign included."""
    a = axis / np.linalg.norm(axis)
    if a[0] > 1 - 1e-9:
        return np.eye(3)
    if a[0] < -1 + 1e-9:
        return np.diag([-1.0, -1.0, 1.0])
    return _turn(np.cross([1.0, 0, 0], a), math.acos(float(np.clip(a[0], -1, 1))))


def joint_values(joints: list[Joint], pose: dict[str, float]) -> dict[str, float]:
    """The pose for every moving joint: inside its limits, followers included."""
    by_name = {j.name: j for j in joints if j.moves}
    unknown = sorted(set(pose) - set(by_name))
    if unknown:
        raise UrdfError(f"the pose names joints that do not exist: {unknown}")
    values = {}
    for j in by_name.values():
        value = pose.get(j.name, 0.0)
        if j.lower is not None and j.upper is not None:
            value = min(max(value, j.lower), j.upper)
        values[j.name] = value
    for j in by_name.values():
        if j.follows:
            leader, factor, offset = j.follows
            if leader not in values:
                raise UrdfError(f"{j.name} follows '{leader}', which does not exist")
            values[j.name] = values[leader] * factor + offset
    return values


def link_frames(
    links: dict[str, Link], joints: list[Joint], values: dict[str, float]
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Where every link is in the robot's own frame."""
    children: dict[str, list[Joint]] = {}
    for j in joints:
        children.setdefault(j.parent, []).append(j)
    roots = sorted(set(links) - {j.child for j in joints})
    if len(roots) != 1:
        raise UrdfError(f"the robot must hang from exactly one link, found {roots}")
    frames = {roots[0]: (np.zeros(3), np.eye(3))}
    todo = [roots[0]]
    while todo:
        name = todo.pop()
        at, turned = frames[name]
        for j in children.get(name, []):
            if j.child in frames:
                raise UrdfError(f"link {j.child} is reached twice")
            here, rot = at + turned @ j.xyz, turned @ j.rot
            if j.kind == "prismatic":
                here = here + rot @ (j.axis / np.linalg.norm(j.axis)) * values[j.name]
            elif j.moves:
                rot = rot @ _turn(j.axis, values[j.name])
            frames[j.child] = (here, rot)
            todo.append(j.child)
    return frames


# --- writing ---------------------------------------------------------------------


def _n(value: float, digits: int = 6) -> str:
    text = f"{round(float(value), digits) + 0.0:.{digits}f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _t(values: Any, digits: int = 6) -> str:
    return "(" + ", ".join(_n(v, digits) for v in values) + ")"


def read_stl(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Points and triangles of a binary STL, with shared corners joined."""
    raw = path.read_bytes()
    count = int(np.frombuffer(raw, "<u4", 1, 80)[0])
    if len(raw) != 84 + 50 * count:
        raise UrdfError(f"{path.name} is not a binary STL")
    row = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    corners = np.frombuffer(raw, row, count, 84)["v"].reshape(-1, 3)
    points, index = np.unique(np.round(corners, 3), axis=0, return_inverse=True)
    faces = index.reshape(-1, 3)
    good = (
        (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    )
    return points, faces[good]


def slim(points: np.ndarray, faces: np.ndarray, grid: float) -> tuple[np.ndarray, np.ndarray]:
    """The same part with fewer triangles: corners within one grid cell become one."""
    cell = np.floor(points / grid).astype(np.int64)
    _, index = np.unique(cell, axis=0, return_inverse=True)
    index = index.reshape(-1)
    count = np.bincount(index).astype(float)
    merged = np.stack([np.bincount(index, points[:, k]) / count for k in range(3)], axis=1)
    f = index[faces]
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])]
    # Turn each triangle so that its smallest corner comes first, then drop doubles.
    first = np.argmin(f, axis=1)
    f = np.stack([f[np.arange(len(f)), (first + k) % 3] for k in range(3)], axis=1)
    f = np.unique(f, axis=0)
    used = np.unique(f)
    renumber = np.zeros(len(merged), dtype=np.int64)
    renumber[used] = np.arange(len(used))
    return np.round(merged[used], 1), renumber[f]


class _Writer:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.depth = 0

    def __call__(self, *lines: str) -> None:
        self.lines += ["    " * self.depth + line if line else "" for line in lines]

    def open(self, head: str, *apis: str) -> None:
        if apis:
            listed = ", ".join(f'"{a}"' for a in apis)
            self(f"{head} (", f"    prepend apiSchemas = [{listed}]", ")", "{")
        else:
            self(head, "{")
        self.depth += 1

    def close(self) -> None:
        self.depth -= 1
        self("}")

    def pose(self, xyz: np.ndarray, rot: np.ndarray, scale: Any = None) -> None:
        self(f"double3 xformOp:translate = {_t(xyz)}", f"quatf xformOp:orient = {_t(_quat(rot))}")
        order = ["translate", "orient"]
        if scale is not None:
            self(f"double3 xformOp:scale = {_t(scale)}")
            order.append("scale")
        listed = ", ".join(f'"xformOp:{o}"' for o in order)
        self(f"uniform token[] xformOpOrder = [{listed}]")


def _write_shape(
    w: _Writer,
    name: str,
    shape: Shape,
    *,
    solid: bool,
    hidden: bool,
    slides: str,
    mesh: Callable[[str], tuple[np.ndarray, np.ndarray]],
) -> None:
    kind = {"box": "Cube", "cylinder": "Cylinder", "sphere": "Sphere", "mesh": "Mesh"}[shape.kind]
    scale: Any = None
    apis = ["PhysicsCollisionAPI"] if solid else []
    if solid and slides:
        apis.append("MaterialBindingAPI")
    w.open(f'def {kind} "{name}"', *apis)
    if shape.kind == "mesh":
        points, faces = mesh(shape.mesh)
        w(
            "int[] faceVertexCounts = [" + ", ".join(["3"] * len(faces)) + "]",
            "int[] faceVertexIndices = [" + ", ".join(map(str, faces.ravel().tolist())) + "]",
            "point3f[] points = [" + ", ".join(_t(p, 3) for p in points) + "]",
            'uniform token subdivisionScheme = "none"',
        )
        scale = shape.scale
    elif shape.kind == "sphere":
        w(f"double radius = {_n(shape.size[0])}")
    elif shape.kind == "cylinder":
        w(
            f"double radius = {_n(shape.size[0])}",
            f"double height = {_n(shape.size[1])}",
            'uniform token axis = "Z"',
        )
    else:
        w("double size = 1")
        scale = shape.size
    w(f"color3f[] primvars:displayColor = [{_t(shape.color, 3)}]")
    if hidden:
        w('token visibility = "invisible"')
    if solid and slides:
        w(f"rel material:binding:physics = <{slides}>")
    w.pose(shape.xyz, shape.rot, scale)
    w.close()


def _write_joint(
    w: _Writer, j: Joint, base: str, value: float, effort: float, others: dict[str, Joint]
) -> None:
    kind = {"fixed": "Fixed", "prismatic": "Prismatic"}.get(j.kind, "Revolute")
    drive = "angular" if j.angular else "linear"
    unit = math.degrees(1) if j.angular else 1.0
    apis = []
    if j.moves:
        apis = [f"PhysicsJointStateAPI:{drive}"]
        apis.append("PhysxMimicJointAPI:rotX" if j.follows else f"PhysicsDriveAPI:{drive}")
    w.open(f'def Physics{kind}Joint "{safe_name(j.name)}"', *apis)
    # The joint always moves along its own X. Both of its frames are turned so that this X
    # lies on the URDF's axis.
    onto = _x_onto(j.axis) if j.moves else np.eye(3)
    w(
        f"rel physics:body0 = <{base}/{safe_name(j.parent)}>",
        f"rel physics:body1 = <{base}/{safe_name(j.child)}>",
        f"point3f physics:localPos0 = {_t(j.xyz)}",
        f"quatf physics:localRot0 = {_t(_quat(j.rot @ onto))}",
        "point3f physics:localPos1 = (0, 0, 0)",
        f"quatf physics:localRot1 = {_t(_quat(onto))}",
    )
    if j.moves:
        w('uniform token physics:axis = "X"')
        if j.lower is not None and j.upper is not None:
            w(
                f"float physics:lowerLimit = {_n(j.lower * unit, 4)}",
                f"float physics:upperLimit = {_n(j.upper * unit, 4)}",
            )
        if j.follows:
            leader, factor, offset = j.follows
            if others[leader].angular != j.angular:
                raise UrdfError(f"{j.name} follows a joint of another kind")
            w(
                f"rel physxMimicJoint:rotX:referenceJoint = <{base}/Joints/{safe_name(leader)}>",
                'uniform token physxMimicJoint:rotX:referenceJointAxis = "rotX"',
                f"float physxMimicJoint:rotX:gearing = {_n(-factor)}",
                f"float physxMimicJoint:rotX:offset = {_n(-offset * unit)}",
            )
        else:
            stiffness, damping = ANGULAR_DRIVE if j.angular else LINEAR_DRIVE
            w(f'uniform token drive:{drive}:physics:type = "force"')
            if effort > 0:
                w(f"float drive:{drive}:physics:maxForce = {_n(effort)}")
            w(
                f"float drive:{drive}:physics:stiffness = {_n(stiffness)}",
                f"float drive:{drive}:physics:damping = {_n(damping)}",
                f"float drive:{drive}:physics:targetPosition = {_n(value * unit, 4)}",
            )
        w(f"float state:{drive}:physics:position = {_n(value * unit, 4)}")
    w.close()


def convert(
    urdf: Path,
    out: Path,
    *,
    robot: str = "",
    pose: dict[str, float] | None = None,
    efforts: dict[str, float] | None = None,
    source: str = "",
    mesh_dir: Path | None = None,
    parts: dict[str, dict[str, list]] | None = None,
) -> dict[str, Any]:
    """Write a scene with the robot, a floor and a light.

    pose: joint values to start and rest in (rad or m); zero for the others.
    efforts: motor ceilings that replace the URDF's, by joint.
    source: where the URDF comes from; goes into the file.
    mesh_dir: folder with the STL files that the URDF names.
    parts: shapes by STL file name ({"points": ..., "faces": ...}), used where there is no file.
    """
    named, links, joints = read_urdf(urdf)
    robot = safe_name(robot or named)
    values = joint_values(joints, pose or {})
    frames = link_frames(links, joints, values)
    efforts = efforts or {}
    unknown = sorted(set(efforts) - {j.name for j in joints})
    if unknown:
        raise UrdfError(f"efforts name joints that do not exist: {unknown}")
    base = f"/World/{robot}"
    rolls = {n for n in links if "caster" in n.lower() and links[n].solid}
    found = {p.name: p for p in sorted(Path(mesh_dir).rglob("*.stl"))} if mesh_dir else {}

    def mesh(name: str) -> tuple[np.ndarray, np.ndarray]:
        key = Path(name).name
        if key in found:
            return read_stl(found[key])
        if parts and key in parts:
            part = parts[key]
            return np.array(part["points"]).reshape(-1, 3), np.array(part["faces"]).reshape(-1, 3)
        raise UrdfError(f"the shape {name} is a file of its own; give its folder as mesh_dir")

    w = _Writer()
    about = f"Generated by isaac_mcp.urdf_to_usd; do not edit. Source: {source or urdf.name}. "
    w(
        "#usda 1.0",
        "(",
        '    defaultPrim = "World"',
        "    metersPerUnit = 1",
        "    kilogramsPerUnit = 1",
        '    upAxis = "Z"',
        f'    doc = "{about}Not from the source but ours: {OURS}."',
        ")",
        "",
    )
    w.open('def Xform "World"')
    w.open('def PhysicsScene "PhysicsScene"')
    w("vector3f physics:gravityDirection = (0, 0, -1)", "float physics:gravityMagnitude = 9.81")
    w.close()
    w.open('def DistantLight "Sun"')
    w("float inputs:intensity = 1200", "float inputs:angle = 0.53")
    w("float3 xformOp:rotateXYZ = (35, 25, 0)")
    w('uniform token[] xformOpOrder = ["xformOp:rotateXYZ"]')
    w.close()
    w.open('def Plane "GroundPlane"', "PhysicsCollisionAPI")
    w('uniform token axis = "Z"', "double width = 40", "double length = 40")
    w("color3f[] primvars:displayColor = [(0.32, 0.36, 0.42)]")
    w.close()

    w.open(f'def Xform "{robot}"', "PhysicsArticulationRootAPI", "PhysxArticulationAPI")
    w("bool physxArticulation:enabledSelfCollisions = false")
    if rolls:
        w("# Casters do not swivel here. With friction they would hold the robot like brakes.")
        w.open('def Material "CasterRoll"', "PhysicsMaterialAPI", "PhysxMaterialAPI")
        w(
            "float physics:staticFriction = 0",
            "float physics:dynamicFriction = 0",
            "float physics:restitution = 0",
            'uniform token physxMaterial:frictionCombineMode = "min"',
        )
        w.close()
    for name, link in links.items():
        w.open(f'def Xform "{safe_name(name)}"', "PhysicsRigidBodyAPI", "PhysicsMassAPI")
        w.pose(*frames[name])
        w(f"float physics:mass = {_n(link.mass)}", f"point3f physics:centerOfMass = {_t(link.com)}")
        if link.inertia:
            moments, axes = link.inertia
            w(
                f"float3 physics:diagonalInertia = {_t(moments, 9)}",
                f"quatf physics:principalAxes = {_t(_quat(axes))}",
            )
        slides = f"{base}/CasterRoll" if name in rolls else ""
        # A shape that is both seen and solid is written once.
        both = [s for s in link.solid if any(s.same_place(v) for v in link.seen)]
        i = 0
        for shape in link.seen:
            solid = any(shape.same_place(s) for s in both)
            _write_shape(
                w, f"visual_{i}", shape, solid=solid, hidden=False, slides=slides, mesh=mesh
            )
            i += 1
        i = 0
        for shape in link.solid:
            if any(shape is s for s in both):
                continue
            hidden = bool(link.seen)
            _write_shape(
                w, f"collision_{i}", shape, solid=True, hidden=hidden, slides=slides, mesh=mesh
            )
            i += 1
        w.close()
    w.open('def Scope "Joints"')
    by_name = {j.name: j for j in joints}
    for j in joints:
        effort = efforts.get(j.name, j.effort)
        _write_joint(w, j, base, values.get(j.name, 0.0), effort, by_name)
    w.close()
    w.close()
    w.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(("\n".join(w.lines) + "\n").encode("utf-8"))
    return {
        "robot": robot,
        "links": len(links),
        "joints": len(joints),
        "motors": sum(j.moves and not j.follows for j in joints),
        "followers": {j.name: j.follows[0] for j in joints if j.follows},
        "mass_kg": round(sum(link.mass for link in links.values()), 3),
    }
