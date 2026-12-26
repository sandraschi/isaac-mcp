# pyright: reportMissingImports=false, reportAttributeAccessIssue=false
"""The long-lived Isaac Sim process behind the session tools.

Runs under Isaac's own Python (6.x, Python 3.12), never inside the MCP server. It boots
Isaac once, then answers a fixed set of typed commands on a 127.0.0.1 socket. There is no
command that runs code. Every caller must send the token from session.json, which only
this user can read.

Threads: the socket thread only queues commands. Everything that touches Isaac happens on
the main thread, between simulation steps.

Wire format, both ways: 4-byte big-endian length, JSON, and when the JSON has "blob": n,
n more bytes (camera images).
"""

from __future__ import annotations

import argparse
import csv
import faulthandler
import hmac
import io
import json
import math
import os
import queue
import socket
import struct
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

MAX_REQUEST = 1_000_000
CAMERA_ROOT = "/McpSession"
FRAME_SIZE = (960, 540)


class CommandError(Exception):
    """A refusal the caller should read: wrong name, out of range, not possible now."""


# --- socket side ---------------------------------------------------------------


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        part = conn.recv(n - len(data))
        if not part:
            raise ConnectionError("closed")
        data += part
    return data


def _send(conn: socket.socket, payload: dict, blob: bytes = b"") -> None:
    if blob:
        payload = {**payload, "blob": len(blob)}
    body = json.dumps(payload).encode()
    conn.sendall(struct.pack(">I", len(body)) + body + blob)


class Request:
    def __init__(self, name: str, args: dict):
        self.name, self.args = name, args
        self.done = threading.Event()
        self.payload: dict = {}
        self.blob = b""


class Bridge:
    """Accepts commands and hands them to the main thread."""

    def __init__(self, token: str):
        self.token = token
        self.inbox: queue.Queue[Request] = queue.Queue()
        self.phase = "booting"
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(120)
            try:
                size = struct.unpack(">I", _recv_exact(conn, 4))[0]
                if size > MAX_REQUEST:
                    return
                msg = json.loads(_recv_exact(conn, size))
                if not hmac.compare_digest(str(msg.get("token", "")), self.token):
                    _send(conn, {"ok": False, "error": "wrong token"})
                    return
                if self.phase != "ready":
                    _send(
                        conn, {"ok": False, "error": "Isaac is still starting", "phase": self.phase}
                    )
                    return
                req = Request(str(msg.get("cmd", "")), msg.get("args") or {})
                self.inbox.put(req)
                if not req.done.wait(110):
                    _send(conn, {"ok": False, "error": "Isaac did not answer within 110 s"})
                    return
                _send(conn, req.payload, req.blob)
            except (OSError, ValueError, struct.error):
                return


# --- helpers -------------------------------------------------------------------


def _vec(value, name: str, n: int = 3) -> list[float]:
    if not isinstance(value, list | tuple) or len(value) != n:
        raise CommandError(f"{name} must be a list of {n} numbers")
    try:
        out = [float(v) for v in value]
    except (TypeError, ValueError):
        raise CommandError(f"{name} must be a list of {n} numbers") from None
    if not all(math.isfinite(v) for v in out):
        raise CommandError(f"{name} must be finite")
    return out


def _round(values, digits: int = 5) -> list:
    # JSON has no infinity: an unlimited joint is reported as null.
    return [round(float(v), digits) if math.isfinite(float(v)) else None for v in values]


class Session:
    """All state that lives in Isaac. Methods named cmd_* are the command set."""

    def __init__(self, app, out_dir: Path, realtime: bool = True):
        import isaacsim.core.experimental.utils.app as app_utils
        import omni.physx
        import omni.timeline
        import omni.usd
        from isaacsim.core.simulation_manager import SimulationManager

        self.app, self.out_dir = app, out_dir
        self.app_utils, self.sim = app_utils, SimulationManager
        self.ctx = omni.usd.get_context()
        self.timeline = omni.timeline.get_timeline_interface()
        self.physx = omni.physx.get_physx_interface()
        self.physx_sim = omni.physx.get_physx_simulation_interface()
        self.physx_query = omni.physx.get_physx_scene_query_interface()
        self.realtime = realtime
        self.scene: str | None = None
        self.robots: dict = {}
        self.camera: Any = None
        self.sensor: Any = None
        self.camera_eye = [2.6, -2.6, 1.7]
        self.camera_target = [0.0, 0.0, 0.7]
        self.recording: dict | None = None
        self.cost: dict[str, float] = {}
        self.last_error = ""
        self.pace_wall = time.monotonic()
        self.pace_sim = 0.0
        self.quit = False

    # -- plumbing --

    @property
    def stage(self):
        stage = self.ctx.get_stage()
        if stage is None or self.scene is None:
            raise CommandError("No stage is open. Use stage_open or stage_new first.")
        return stage

    def tick(self, n: int = 1) -> None:
        for _ in range(n):
            begin = time.perf_counter()
            self.app.update()
            self._timed("draw_ms", begin)
            if self.recording and self.timeline.is_playing():
                self._record_row()

    def _timed(self, what: str, begin: float, n: int = 1) -> None:
        """A running average of what a picture and a physics step cost."""
        ms = 1000 * (time.perf_counter() - begin) / n
        self.cost[what] = 0.95 * self.cost.get(what, ms) + 0.05 * ms

    def sim_time(self) -> float:
        return float(self.sim.get_simulation_time())

    def _repace(self) -> None:
        self.pace_wall, self.pace_sim = time.monotonic(), self.sim_time()

    def pace(self) -> None:
        """Hold simulated time to the wall clock, unless asked to run flat out."""
        ahead = (self.sim_time() - self.pace_sim) - (time.monotonic() - self.pace_wall)
        if not self.realtime:
            return
        if ahead < -0.5:  # fell far behind: do not race to catch up
            self._repace()
        elif ahead > 0.001:
            time.sleep(min(ahead, 0.05))
        elif ahead < -1 / 60:
            # Drawing takes longer than a physics step. Take some steps without drawing, or
            # everything moves in slow motion as soon as somebody watches.
            def after(*_):
                if self.recording:
                    self._record_row()

            steps = min(int(-ahead * 60), 6)
            begin = time.perf_counter()
            self.sim.step(steps=steps, callback=after)
            self._timed("step_ms", begin, steps)

    def _prim(self, path: str):
        if not isinstance(path, str) or not path.startswith("/"):
            raise CommandError("A prim path starts with '/', for example /World/Box")
        prim = self.stage.GetPrimAtPath(path)
        if not prim or not prim.IsValid():
            raise CommandError(f"Nothing at {path}. Use stage_tree to see what is there.")
        if path.startswith(CAMERA_ROOT):
            raise CommandError("That belongs to the session camera.")
        return prim

    def _new_path(self, name: str) -> str:
        from pxr import Sdf

        if not isinstance(name, str) or not Sdf.Path.IsValidIdentifier(name):
            raise CommandError(f"'{name}' is not a valid name: use letters, digits and _")
        path = f"/World/{name}"
        if self.stage.GetPrimAtPath(path).IsValid():
            raise CommandError(f"{path} exists already. Choose another name or delete it.")
        return path

    def _prepare_stage(self) -> None:
        """Things every stage needs: a physics scene, light, and fresh handles."""
        from pxr import Gf, Usd, UsdGeom, UsdLux, UsdPhysics

        stage = self.ctx.get_stage()
        if not stage.GetPrimAtPath("/World").IsValid():
            UsdGeom.Xform.Define(stage, "/World")
        if not any(p.IsA(UsdPhysics.Scene) for p in stage.Traverse()):
            scene = UsdPhysics.Scene.Define(stage, "/World/PhysicsScene")
            scene.CreateGravityDirectionAttr(Gf.Vec3f(0, 0, -1))
            scene.CreateGravityMagnitudeAttr(9.81)
        # Camera and fill light live in the session layer, so they are never saved.
        with Usd.EditContext(stage, stage.GetSessionLayer()):
            dome = UsdLux.DomeLight.Define(stage, f"{CAMERA_ROOT}/Fill")
            dome.CreateIntensityAttr(450)
            dome.CreateColorAttr(Gf.Vec3f(0.82, 0.9, 1.0))
        # Without a time range Isaac's sensors stay silent; the end is days away.
        if stage.GetStartTimeCode() == stage.GetEndTimeCode():
            stage.SetStartTimeCode(0)
            stage.SetEndTimeCode(1e7)
        self.timeline.set_looping(False)
        self.camera = self.sensor = None
        self.recording = None
        self.robots = {}
        self.sim.setup_simulation(dt=1 / 60)
        # Poses go straight to the renderer. Writing each one into the stage first made a
        # driving robot run at 0.75 of real speed.
        self.sim.enable_fabric(True)

    def _leave_stage(self) -> None:
        """Stop, and take the camera down while its stage still exists. If that happens
        only after the switch, the next stage's pictures stay black."""
        self.timeline.stop()
        if self.sensor is not None:
            self.sensor._invalidate_sensor()
        self.camera = self.sensor = None
        for _ in range(3):
            self.app.update()

    def _load_wait(self, seconds: float = 90) -> None:
        end = time.monotonic() + seconds
        self.app.update()
        while self.ctx.get_stage_loading_status()[2] > 0:
            self.app.update()
            if time.monotonic() > end:
                raise CommandError("The stage is still loading its files; try again shortly.")

    def _find_robots(self) -> None:
        """Handles for every articulation, by the name the user sees in the tree."""
        from isaacsim.core.experimental.prims import Articulation
        from pxr import UsdPhysics

        found = {}
        for prim in self.stage.Traverse():
            if not prim.HasAPI(UsdPhysics.ArticulationRootAPI):
                continue
            path = str(prim.GetPath())
            parts = path.strip("/").split("/")
            name = parts[1] if len(parts) > 1 and parts[0] == "World" else parts[0]
            while name in found:
                name += "_2"
            old = self.robots.get(name)
            if old and old["path"] == path:
                found[name] = old
                continue
            found[name] = {
                "path": path,
                "top": "/" + "/".join(parts[: 2 if parts[0] == "World" else 1]),
            }
            found[name]["art"] = Articulation(path)
            found[name]["base"], found[name]["rest"] = self._chassis(found[name]["top"])
            found[name]["follows"] = self._followers(found[name]["top"])
            found[name]["velocity"] = {}
        self.robots = found

    def _followers(self, top: str) -> dict[str, str]:
        """Joints that are geared to another one, and which. They take no commands."""
        from pxr import Usd

        out = {}
        for prim in Usd.PrimRange(self.stage.GetPrimAtPath(top)):
            for rel in prim.GetRelationships():
                if rel.GetName().endswith(":referenceJoint") and rel.GetTargets():
                    out[prim.GetName()] = rel.GetTargets()[0].name
        return out

    def _chassis(self, top: str):
        """The body everything else hangs from, and where it sits in its model.

        PhysX takes the middle of the joint tree as an articulation's root (for Nori the lift
        column), so its pose is not what a person calls the robot's position."""
        from pxr import Usd, UsdGeom, UsdPhysics

        parents, children = set(), set()
        for prim in Usd.PrimRange(self.stage.GetPrimAtPath(top)):
            if not prim.IsA(UsdPhysics.Joint):
                continue
            joint = UsdPhysics.Joint(prim)
            one = [str(t) for t in joint.GetBody0Rel().GetTargets()]
            two = [str(t) for t in joint.GetBody1Rel().GetTargets()]
            if one and two:  # a joint with one body only ties the robot to the world
                parents.update(one)
                children.update(two)
        roots = sorted(parents - children)
        if len(roots) != 1 or not self._is_dynamic(self._prim(roots[0])):
            return None, None
        cache = UsdGeom.XformCache(Usd.TimeCode.Default())
        body = cache.GetLocalToWorldTransform(self.stage.GetPrimAtPath(roots[0]))
        model = cache.GetLocalToWorldTransform(self.stage.GetPrimAtPath(top))
        return roots[0], (body * model.GetInverse()).RemoveScaleShear()

    def _base_pose(self, robot: dict) -> dict:
        pose = self._body_pose(robot["base"]) if robot["base"] else None
        if pose:
            return pose
        position, quat = robot["art"].get_world_poses()
        return {
            "position": _round(position.numpy()[0]),
            "orientation_wxyz": _round(quat.numpy()[0]),
        }

    @staticmethod
    def _matrix(position, wxyz):
        from pxr import Gf

        w, x, y, z = (float(v) for v in wxyz)
        turn = Gf.Rotation(Gf.Quatd(w, x, y, z).GetNormalized())
        return Gf.Matrix4d(turn, Gf.Vec3d(*(float(v) for v in position)))

    def _move_robot(self, robot: dict, position, rotation_deg) -> None:
        """Set a running robot down so that its model's origin is at the position."""
        from pxr import Gf

        base = self._base_pose(robot)
        base_now = self._matrix(base["position"], base["orientation_wxyz"])
        rest = robot["rest"] or Gf.Matrix4d(1.0)
        model_now = rest.GetInverse() * base_now
        turn = model_now.ExtractRotationQuat()
        if rotation_deg is not None:
            turn = self._quat(rotation_deg)
        place = position if position is not None else model_now.ExtractTranslation()
        model_new = self._matrix(place, [turn.GetReal(), *turn.GetImaginary()])
        root_position, root_quat = robot["art"].get_world_poses()
        root_now = self._matrix(root_position.numpy()[0], root_quat.numpy()[0])
        root_new = root_now * base_now.GetInverse() * rest * model_new
        quat = root_new.ExtractRotationQuat()
        robot["art"].set_world_poses(
            positions=[list(root_new.ExtractTranslation())],
            orientations=[[quat.GetReal(), *quat.GetImaginary()]],
        )

    def _robot(self, name: str | None) -> dict:
        self._find_robots()
        if not self.robots:
            raise CommandError("There is no robot on the stage.")
        if not name:
            if len(self.robots) > 1:
                raise CommandError(f"Which robot? {sorted(self.robots)}")
            name = next(iter(self.robots))
        if name not in self.robots:
            raise CommandError(f"No robot '{name}'. On the stage: {sorted(self.robots)}")
        robot = self.robots[name]
        if not self._physics_running():
            raise CommandError("The simulation is stopped. Use session_play first.")
        return {**robot, "name": name}

    def _physics_running(self) -> bool:
        return not self.timeline.is_stopped()

    def _dofs(self, robot: dict, values: dict) -> tuple[list[int], list[float]]:
        if not isinstance(values, dict) or not values:
            raise CommandError("Give at least one joint, for example {'left_elbow': -0.5}")
        names = list(robot["art"].dof_names)
        unknown = [k for k in values if k not in names]
        if unknown:
            raise CommandError(f"Unknown joints {unknown}. {robot['name']} has: {names}")
        led = [f"{k} follows {robot['follows'][k]}" for k in values if k in robot["follows"]]
        if led:
            raise CommandError("; ".join(led) + ". Move the joint it follows instead.")
        numbers = _vec(list(values.values()), "joint values", len(values))
        return [names.index(k) for k in values], numbers

    def _within_limits(self, robot: dict, idx: list[int], values: list[float]) -> None:
        lower, upper = (a.numpy()[0] for a in robot["art"].get_dof_limits())
        names = robot["art"].dof_names
        bad = [
            f"{names[i]}={v:.3f} (allowed {lower[i]:.3f} to {upper[i]:.3f})"
            for i, v in zip(idx, values, strict=True)
            if v < lower[i] - 1e-3 or v > upper[i] + 1e-3
        ]
        if bad:
            raise CommandError("Outside the joint limits, nothing sent: " + "; ".join(bad))

    def _place(self, prim, position=None, rotation_deg=None) -> None:
        from pxr import Gf, UsdGeom

        ops = {op.GetOpType(): op for op in UsdGeom.Xformable(prim).GetOrderedXformOps()}
        kinds = UsdGeom.XformOp
        if position is not None:
            op = ops.get(kinds.TypeTranslate)
            if op is None:
                raise CommandError(f"{prim.GetPath()} has no simple position to change")
            op.Set(Gf.Vec3d(*position))
        if rotation_deg is not None:
            op = ops.get(kinds.TypeOrient)
            if op is None:
                raise CommandError(f"{prim.GetPath()} has no simple rotation to change")
            quat = self._quat(rotation_deg)
            double = op.GetPrecision() == kinds.PrecisionDouble
            op.Set(quat if double else Gf.Quatf(quat))

    @staticmethod
    def _quat(rotation_deg: list[float]):
        """Roll, pitch, yaw in degrees (about X, then Y, then Z, as in URDF)."""
        from pxr import Gf

        r, p, y = rotation_deg
        rot = (
            Gf.Rotation(Gf.Vec3d(1, 0, 0), r)
            * Gf.Rotation(Gf.Vec3d(0, 1, 0), p)
            * Gf.Rotation(Gf.Vec3d(0, 0, 1), y)
        )
        return rot.GetQuat()

    @staticmethod
    def _add_ops(prim, position, rotation_deg, scale=None) -> None:
        from pxr import Gf, UsdGeom

        xf = UsdGeom.Xformable(prim)
        xf.ClearXformOpOrder()
        xf.AddTranslateOp().Set(Gf.Vec3d(*position))
        xf.AddOrientOp(UsdGeom.XformOp.PrecisionDouble).Set(Session._quat(rotation_deg))
        if scale is not None:
            xf.AddScaleOp(UsdGeom.XformOp.PrecisionDouble).Set(Gf.Vec3d(*scale))

    def _body_pose(self, path: str) -> dict | None:
        pose = self.physx.get_rigidbody_transformation(path)
        if not pose.get("ret_val"):
            return None
        q = pose["rotation"]
        return {
            "position": _round(pose["position"]),
            "orientation_wxyz": _round([q[3], q[0], q[1], q[2]]),
        }

    def _is_dynamic(self, prim) -> bool:
        from pxr import UsdPhysics

        return prim.HasAPI(UsdPhysics.RigidBodyAPI)

    # -- session --

    def cmd_status(self, **_) -> dict:
        playing = self.timeline.is_playing()
        out = {
            "state": "playing" if playing else ("paused" if self._physics_running() else "stopped"),
            "scene": self.scene,
            "sim_time": round(self.sim_time(), 3) if self.scene else 0.0,
            "realtime": self.realtime,
            "robots": [],
            "recording": self.recording and self.recording["path"],
            "engine": str(self.sim.get_active_physics_engine()),
            "last_error": self.last_error,
            "cost": {k: round(v, 2) for k, v in self.cost.items()},
            "camera": {"eye": _round(self.camera_eye, 4), "target": _round(self.camera_target, 4)},
        }
        if self.scene:
            self._find_robots()
            out["robots"] = sorted(self.robots)
        return out

    def cmd_play(self, realtime=None, **_) -> dict:
        _ = self.stage
        if realtime is not None:
            self.realtime = bool(realtime)
        self.app_utils.play(commit=True)
        self._repace()
        return self.cmd_status()

    def cmd_pause(self, **_) -> dict:
        _ = self.stage
        self.timeline.pause()
        self.app.update()
        return self.cmd_status()

    def cmd_step(self, steps=1, **_) -> dict:
        """Advance exactly n physics steps, then hold."""
        _ = self.stage
        steps = int(steps)
        if not 1 <= steps <= 3600:
            raise CommandError("steps must be between 1 and 3600")
        # Starting to play may itself take a step, so count what physics did, not our calls.
        before = 0 if self.timeline.is_stopped() else self.sim.get_num_physics_steps()
        if not self.timeline.is_playing():
            self.timeline.play()
        done = 0
        for _ in range(steps + 10):
            self.tick()
            done = self.sim.get_num_physics_steps() - before
            if done >= steps:
                break
        self.timeline.pause()
        self.app.update()
        done = self.sim.get_num_physics_steps() - before
        return {**self.cmd_status(), "steps": done, "advanced_s": round(done / 60, 5)}

    def cmd_reset(self, play=True, **_) -> dict:
        """Everything back to where the stage had it."""
        _ = self.stage
        self.timeline.stop()
        self.tick(2)
        self.robots = {}
        if play:
            self.app_utils.play(commit=True)
            self.tick(1)
        self._repace()
        return self.cmd_status()

    def cmd_shutdown(self, **_) -> dict:
        self.quit = True
        return {"stopping": True}

    # -- stage --

    def cmd_stage_open(self, path="", play=True, **_) -> dict:
        file = Path(str(path))
        if file.suffix.lower() not in (".usd", ".usda", ".usdc", ".usdz"):
            raise CommandError("Only USD files can be opened (.usd .usda .usdc .usdz)")
        if not file.is_file():
            raise CommandError(f"No such file: {file}")
        self._leave_stage()
        if not self.ctx.open_stage(str(file)):
            self.scene = None
            raise CommandError(f"Isaac could not open {file}")
        self.scene = str(file)
        self._load_wait()
        return self._opened(play)

    def cmd_stage_new(self, ground=True, play=True, **_) -> dict:
        from pxr import Gf, UsdGeom, UsdLux, UsdPhysics

        self._leave_stage()
        self.ctx.new_stage()
        self.app.update()
        self.scene = "(new stage)"
        stage = self.stage
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        world = UsdGeom.Xform.Define(stage, "/World")
        stage.SetDefaultPrim(world.GetPrim())
        sun = UsdLux.DistantLight.Define(stage, "/World/Sun")
        sun.CreateIntensityAttr(1200)
        self._add_ops(sun.GetPrim(), [0, 0, 5], [35, 25, 0])
        if ground:
            # A true plane. A 40 m box in its place gave contacts so poor that Nori A3 fell over.
            floor = UsdGeom.Plane.Define(stage, "/World/Ground")
            floor.CreateAxisAttr("Z")
            floor.CreateWidthAttr(40)
            floor.CreateLengthAttr(40)
            floor.CreateDisplayColorAttr([Gf.Vec3f(0.32, 0.36, 0.42)])
            UsdPhysics.CollisionAPI.Apply(floor.GetPrim())
        return self._opened(play)

    def _opened(self, play: bool) -> dict:
        self._prepare_stage()
        self.app.update()
        if play:
            self.app_utils.play(commit=True)
            self.tick(2)
        self.cmd_camera_look(target=None)
        self._repace()
        return self.cmd_status()

    def cmd_stage_save(self, path="", **_) -> dict:
        """Write the stage as it was at rest: the simulation is stopped first."""
        file = Path(str(path))
        if file.suffix.lower() not in (".usd", ".usda"):
            raise CommandError("Save as .usd or .usda")
        if not file.parent.is_dir():
            raise CommandError(f"No such folder: {file.parent}")
        stage = self.stage
        self.timeline.stop()
        self.tick(2)
        if not stage.GetRootLayer().Export(str(file)):
            raise CommandError(f"Could not write {file}")
        self.robots = {}
        return {"path": str(file), "size_kb": round(file.stat().st_size / 1024, 1)}

    def cmd_stage_tree(self, path="/", depth=3, **_) -> dict:
        from pxr import UsdPhysics

        depth = max(1, min(int(depth), 12))
        root = self.stage.GetPseudoRoot() if path == "/" else self._prim(path)
        count = 0

        def node(prim, left: int) -> dict:
            nonlocal count
            count += 1
            tags = []
            if prim.HasAPI(UsdPhysics.ArticulationRootAPI):
                tags.append("robot")
            if self._is_dynamic(prim):
                tags.append("body")
            if prim.HasAPI(UsdPhysics.CollisionAPI):
                tags.append("collider")
            out = {
                "path": str(prim.GetPath()),
                "name": prim.GetName() or "/",
                "type": prim.GetTypeName() or "",
                "tags": tags,
            }
            kids = [c for c in prim.GetChildren() if not str(c.GetPath()).startswith(CAMERA_ROOT)]
            if kids and left > 1 and count < 1500:
                out["children"] = [node(c, left - 1) for c in kids]
            elif kids:
                out["more"] = len(kids)
            return out

        return {"tree": node(root, depth + (path == "/")), "shown": count}

    def cmd_prim_info(self, path="", **_) -> dict:
        from pxr import UsdPhysics

        prim = self._prim(path)
        attrs = {}
        for attr in prim.GetAttributes():
            value = attr.Get()
            if value is None:
                continue
            text = str(value)
            attrs[attr.GetName()] = text if len(text) < 200 else text[:200] + " ..."
        out = {
            "path": path,
            "type": prim.GetTypeName(),
            "schemas": list(prim.GetAppliedSchemas()),
            "attributes": attrs,
            "size": self._bounds(prim),
        }
        if self._is_dynamic(prim):
            out["pose"] = self._body_pose(path)
            mass = UsdPhysics.MassAPI(prim).GetMassAttr().Get()
            out["mass_kg"] = mass
        return out

    def _bounds(self, prim) -> dict | None:
        """The box around something as it is now. While physics runs, moving bodies are
        where physics has them; the stage still shows where they started."""
        from pxr import Gf, Usd, UsdGeom

        shown = ["default", "render", "proxy"]
        cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), shown)
        whole = Gf.Range3d()
        bodies = []
        if self._physics_running():
            bodies = [p for p in Usd.PrimRange(prim) if self._is_dynamic(p)]
        for body in bodies:
            pose = self._body_pose(str(body.GetPath()))
            box = cache.ComputeUntransformedBound(body)
            if pose is None or box.GetRange().IsEmpty():
                continue
            start = UsdGeom.XformCache().GetLocalToWorldTransform(body)
            size = Gf.Matrix4d().SetScale(Gf.Transform(start).GetScale())
            box.Transform(size * self._matrix(pose["position"], pose["orientation_wxyz"]))
            whole.UnionWith(box.ComputeAlignedRange())
        if not bodies:
            whole = cache.ComputeWorldBound(prim).ComputeAlignedRange()
        if whole.IsEmpty():
            return None
        return {"min": _round(whole.GetMin(), 3), "max": _round(whole.GetMax(), 3)}

    def cmd_add_object(
        self,
        shape="box",
        name="",
        position=(0, 0, 1),
        rotation_deg=(0, 0, 0),
        size=(0.2, 0.2, 0.2),
        mass=1.0,
        fixed=False,
        color=(0.9, 0.5, 0.15),
        **_,
    ) -> dict:
        from pxr import Gf, UsdGeom, UsdPhysics

        kinds = {
            "box": UsdGeom.Cube,
            "sphere": UsdGeom.Sphere,
            "cylinder": UsdGeom.Cylinder,
            "cone": UsdGeom.Cone,
            "capsule": UsdGeom.Capsule,
        }
        if shape not in kinds:
            raise CommandError(f"shape must be one of {sorted(kinds)}")
        position, rotation = _vec(position, "position"), _vec(rotation_deg, "rotation_deg")
        size, color = _vec(size, "size"), _vec(color, "color")
        if min(size) <= 0:
            raise CommandError("size must be positive")
        # Measured with Nori A3: she stands on a 10 m box and falls over on a 15 m one.
        if max(size) > 10:
            raise CommandError(
                "size must be 10 m or less: robots tip over on larger boxes. "
                "For a big floor use the built-in ground (stage_new with ground on)"
            )
        mass = float(mass)
        if not fixed and not 0 < mass < 1e6:
            raise CommandError("mass must be above 0 kg")
        path = self._new_path(name)
        geom = kinds[shape].Define(self.stage, path)
        prim = geom.GetPrim()
        scale = None
        if shape == "box":
            geom.CreateSizeAttr(1.0)
            scale = size
        else:
            geom.CreateRadiusAttr(size[0] / 2)
            if shape != "sphere":
                geom.CreateAxisAttr("Z")
                # A capsule's height leaves out its round ends.
                height = size[2] - size[0] if shape == "capsule" else size[2]
                if height <= 0:
                    raise CommandError("a capsule must be taller (size z) than it is wide (size x)")
                geom.CreateHeightAttr(height)
        geom.CreateDisplayColorAttr([Gf.Vec3f(*color)])
        self._add_ops(prim, position, rotation, scale)
        UsdPhysics.CollisionAPI.Apply(prim)
        if not fixed:
            UsdPhysics.RigidBodyAPI.Apply(prim)
            UsdPhysics.MassAPI.Apply(prim).CreateMassAttr(mass)
        self.tick(1)
        return {"path": path, "shape": shape, "fixed": bool(fixed)}

    def _asset_url(self, uri: str) -> str:
        if not uri.startswith("nvidia:"):
            if not Path(uri).is_file():
                raise CommandError(f"No such file: {uri}")
            return uri
        from isaacsim.storage.native import get_assets_root_path

        root = get_assets_root_path()
        if not root:
            raise CommandError("NVIDIA's asset library cannot be reached")
        part = uri[len("nvidia:") :].strip("/")
        if ".." in part.split("/"):
            raise CommandError("Bad asset path")
        return f"{root}/{part}"

    def cmd_add_model(
        self, uri="", name="", position=(0, 0, 0), rotation_deg=(0, 0, 0), scale=1.0, **_
    ) -> dict:
        """Put a USD file on the stage by reference."""
        from pxr import Usd, UsdGeom, UsdPhysics

        uri = str(uri)
        if Path(uri.split("?")[0]).suffix.lower() not in (".usd", ".usda", ".usdc", ".usdz"):
            raise CommandError("Only USD files can be added; convert a URDF first")
        position, rotation = _vec(position, "position"), _vec(rotation_deg, "rotation_deg")
        scale = float(scale)
        if not 0 < scale < 1000:
            raise CommandError("scale must be above 0")
        path = self._new_path(name)
        url = self._asset_url(uri)
        source = Usd.Stage.Open(url)
        if not source:
            raise CommandError(f"Could not read {uri}")
        # A file that is a whole scene brings its own floor and physics scene. If there is
        # a robot in it, take only the robot.
        part = None
        prims = list(source.Traverse())
        if any(p.IsA(UsdPhysics.Scene) for p in prims):
            roots = [p for p in prims if p.HasAPI(UsdPhysics.ArticulationRootAPI)]
            if roots:
                part = str(roots[0].GetPath())
        if part is None and not source.GetDefaultPrim():
            raise CommandError(f"{uri} has no default object to add")
        before = set(self.robots)
        # Physics must not run while the robot is half loaded: its parts would fall apart.
        playing = self.timeline.is_playing()
        if playing:
            self.timeline.pause()
            self.app.update()
        holder = UsdGeom.Xform.Define(self.stage, path).GetPrim()
        # Place it before filling it: a robot that appears at the origin and then jumps
        # collides with whatever stands there.
        self._add_ops(holder, position, rotation, [scale] * 3)
        if part:
            holder.GetReferences().AddReference(url, part)
        else:
            holder.GetReferences().AddReference(url)
        self._load_wait()
        self.app.update()
        if playing:
            self.timeline.play()
        self.tick(3)
        self._repace()
        self._find_robots()
        return {
            "path": path,
            "taken_from": part or str(source.GetDefaultPrim().GetPath()),
            "robots_added": sorted(set(self.robots) - before),
            "size": self._bounds(holder),
        }

    def cmd_prim_delete(self, path="", **_) -> dict:
        prim = self._prim(path)
        if path in ("/", "/World"):
            raise CommandError("Use stage_new to clear the stage")
        gone = [n for n, r in self.robots.items() if (r["path"] + "/").startswith(path + "/")]
        for name in gone:
            del self.robots[name]
        if not self.stage.RemovePrim(prim.GetPath()) or self.stage.GetPrimAtPath(path).IsValid():
            raise CommandError(
                f"{path} comes from a referenced file and cannot be deleted by itself"
            )
        self.tick(2)
        return {"deleted": path, "robots_removed": gone}

    def cmd_prim_move(self, path="", position=None, rotation_deg=None, **_) -> dict:
        prim = self._prim(path)
        if position is None and rotation_deg is None:
            raise CommandError("Give position, rotation_deg or both")
        position = _vec(position, "position") if position is not None else None
        rotation = _vec(rotation_deg, "rotation_deg") if rotation_deg is not None else None
        self._find_robots()
        robot = next((r for r in self.robots.values() if path in (r["path"], r["top"])), None)
        if robot and self._physics_running():
            self._move_robot(robot, position, rotation)
        else:
            self._place(prim, position, rotation)
        self.tick(1)
        return {"path": path, "position": position, "rotation_deg": rotation}

    def cmd_prim_color(self, path="", color=(1, 1, 1), **_) -> dict:
        from pxr import Gf, UsdGeom

        color = _vec(color, "color")
        prim = self._prim(path)
        if not prim.IsA(UsdGeom.Gprim):
            raise CommandError(f"{path} is a {prim.GetTypeName() or 'group'}, not a shape")
        UsdGeom.Gprim(prim).CreateDisplayColorAttr().Set([Gf.Vec3f(*color)])
        return {"path": path, "color": color}

    def cmd_gravity(self, z=-9.81, **_) -> dict:
        from pxr import Gf, UsdPhysics

        z = float(z)
        if not -1000 <= z <= 1000:
            raise CommandError("gravity must be between -1000 and 1000 m/s2")
        for prim in self.stage.Traverse():
            if prim.IsA(UsdPhysics.Scene):
                scene = UsdPhysics.Scene(prim)
                scene.CreateGravityDirectionAttr().Set(Gf.Vec3f(0, 0, -1 if z <= 0 else 1))
                scene.CreateGravityMagnitudeAttr().Set(abs(z))
        return {"gravity_z": z}

    def cmd_push(self, path="", impulse=(0, 0, 0), point=None, **_) -> dict:
        """A shove, in newton seconds, at the body's origin unless a point is given."""
        import carb
        from pxr import PhysicsSchemaTools, UsdUtils

        prim = self._prim(path)
        impulse = _vec(impulse, "impulse")
        if not self._is_dynamic(prim):
            bodies = [
                str(p.GetPath())
                for p in self.stage.Traverse()
                if str(p.GetPath()).startswith(path + "/") and self._is_dynamic(p)
            ]
            raise CommandError(f"{path} is not a moving body. Bodies below it: {bodies[:40]}")
        if not self.timeline.is_playing():
            raise CommandError("The simulation is not running. Use session_play first.")
        pose = self._body_pose(path)
        if pose is None:
            raise CommandError(f"Physics does not know {path} yet")
        at = _vec(point, "point") if point is not None else pose["position"]
        stage_id = UsdUtils.StageCache.Get().GetId(self.stage).ToLongInt()
        self.physx_sim.apply_force_at_pos(
            stage_id,
            PhysicsSchemaTools.sdfPathToInt(prim.GetPath()),
            carb.Float3(*impulse),
            carb.Float3(*at),
            "Impulse",
        )
        return {"path": path, "impulse_ns": impulse, "at": at}

    def cmd_raycast(self, origin=(0, 0, 1), direction=(0, 0, -1), distance=100.0, **_) -> dict:
        import carb

        origin, direction = _vec(origin, "origin"), _vec(direction, "direction")
        length = math.sqrt(sum(v * v for v in direction))
        if length < 1e-9:
            raise CommandError("direction must not be zero")
        if not self._physics_running():
            raise CommandError("The simulation is stopped. Use session_play first.")
        unit = carb.Float3(*(v / length for v in direction))
        hit = self.physx_query.raycast_closest(carb.Float3(*origin), unit, float(distance))
        if not hit.get("hit"):
            return {"hit": False}
        return {
            "hit": True,
            "path": hit.get("rigidBody") or hit.get("collision"),
            "distance_m": round(float(hit["distance"]), 5),
            "point": _round(hit["position"]),
            "normal": _round(hit["normal"]),
        }

    # -- robots --

    def cmd_robot_state(self, robot=None, bodies=False, **_) -> dict:
        r = self._robot(robot)
        art = r["art"]
        lower, upper = (a.numpy()[0] for a in art.get_dof_limits())
        pos, vel = art.get_dof_positions().numpy()[0], art.get_dof_velocities().numpy()[0]
        target = art.get_dof_position_targets().numpy()[0]
        joints = {}
        for i, name in enumerate(art.dof_names):
            low, high = _round([lower[i], upper[i]])
            # PhysX reports a huge number for "no limit".
            free = low is None or high is None or abs(low) > 1e6
            joints[name] = {
                "position": round(float(pos[i]), 5),
                "velocity": round(float(vel[i]), 5),
                "target": r["velocity"].get(name, round(float(target[i]), 5)),
                "mode": "velocity" if name in r["velocity"] else "position",
                "lower": None if free else low,
                "upper": None if free else high,
                "unit": "m" if "translation" in str(art.dof_types[i]).lower() else "rad",
                "follows": r["follows"].get(name),
            }
        out = {
            "robot": r["name"],
            "path": r["path"],
            "sim_time": round(self.sim_time(), 3),
            "base": self._base_pose(r),
            "joints": joints,
        }
        if bodies:
            out["bodies"] = {
                str(p.GetPath()): self._body_pose(str(p.GetPath()))
                for p in self.stage.Traverse()
                if self._is_dynamic(p) and str(p.GetPath()).startswith(r["top"])
            }
        return out

    def cmd_robot_move(self, robot=None, joints=None, **_) -> dict:
        """Position targets. Joints not named keep the target they have."""
        joints = joints or {}
        r = self._robot(robot)
        idx, values = self._dofs(r, joints)
        self._within_limits(r, idx, values)
        back = [i for i, k in zip(idx, joints, strict=True) if k in r["velocity"]]
        if back:
            r["art"].switch_dof_control_mode("position", dof_indices=back)
            r["art"].set_dof_velocity_targets([0.0] * len(back), dof_indices=back)
            for i in back:
                r["velocity"].pop(r["art"].dof_names[i])
        r["art"].set_dof_position_targets([values], dof_indices=idx)
        return {"robot": r["name"], "sent": dict(joints)}

    def cmd_robot_drive(self, robot=None, joints=None, **_) -> dict:
        """Speed targets, for wheels: the joint keeps turning until told otherwise."""
        joints = joints or {}
        r = self._robot(robot)
        idx, values = self._dofs(r, joints)
        r["art"].switch_dof_control_mode("velocity", dof_indices=idx)
        r["art"].set_dof_velocity_targets([values], dof_indices=idx)
        r["velocity"].update({k: float(v) for k, v in joints.items()})
        return {"robot": r["name"], "sent": dict(joints)}

    def cmd_robot_teleport(self, robot=None, joints=None, **_) -> dict:
        """Put joints there at once, without moving through the space between."""
        joints = joints or {}
        r = self._robot(robot)
        idx, values = self._dofs(r, joints)
        self._within_limits(r, idx, values)
        r["art"].set_dof_positions([values], dof_indices=idx)
        r["art"].set_dof_velocities([[0.0] * len(idx)], dof_indices=idx)
        r["art"].set_dof_position_targets([values], dof_indices=idx)
        return {"robot": r["name"], "set": dict(joints)}

    def cmd_robot_stop(self, **_) -> dict:
        """Hold every robot where it is now: the red button."""
        self._find_robots()
        if not self._physics_running():
            return {"held": []}
        for r in self.robots.values():
            art = r["art"]
            here = art.get_dof_positions().numpy()
            art.switch_dof_control_mode("position")
            art.set_dof_velocity_targets(0.0)
            art.set_dof_position_targets(here)
            r["velocity"].clear()
        return {"held": sorted(self.robots)}

    # -- recording --

    def cmd_record_start(self, robot=None, name="", **_) -> dict:
        if self.recording:
            raise CommandError(f"Already recording to {self.recording['path']}")
        r = self._robot(robot)
        safe = "".join(c for c in str(name) if c.isalnum() or c in "_-")[:60]
        folder = self.out_dir / "recordings"
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / f"{safe or r['name']}_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        handle = file.open("w", newline="", encoding="utf-8")
        writer = csv.writer(handle, lineterminator="\n")
        names = list(r["art"].dof_names)
        writer.writerow(
            ["time", *(f"{n}.pos" for n in names), *(f"{n}.target" for n in names)]
            + ["base.x", "base.y", "base.z"]
        )
        self.recording = {
            "path": str(file),
            "robot": r,
            "handle": handle,
            "writer": writer,
            "rows": 0,
        }
        return {"path": str(file), "robot": r["name"]}

    def _record_row(self) -> None:
        rec = self.recording
        if rec is None:
            return
        try:
            art = rec["robot"]["art"]
            row = [round(self.sim_time(), 5)]
            row += _round(art.get_dof_positions().numpy()[0])
            row += _round(art.get_dof_position_targets().numpy()[0])
            row += self._base_pose(rec["robot"])["position"]
            rec["writer"].writerow(row)
            rec["rows"] += 1
        except Exception as e:
            self.last_error = f"recording stopped: {e}"
            rec["handle"].close()
            self.recording = None

    def cmd_record_stop(self, **_) -> dict:
        if not self.recording:
            raise CommandError(
                "Nothing is being recorded" + (f" ({self.last_error})" if self.last_error else "")
            )
        rec, self.recording = self.recording, None
        rec["handle"].close()
        return {"path": rec["path"], "rows": rec["rows"]}

    # -- camera --

    def _focus(self) -> tuple[list[float], float]:
        """Centre and radius of what moves on the stage, ignoring floor and walls."""
        low, high = [math.inf] * 3, [-math.inf] * 3
        for prim in self.stage.Traverse():
            if not self._is_dynamic(prim):
                continue
            box = self._bounds(prim)
            if box is None:
                continue
            low = [min(a, b) for a, b in zip(low, box["min"], strict=True)]
            high = [max(a, b) for a, b in zip(high, box["max"], strict=True)]
        if not all(math.isfinite(v) for v in low + high):
            return [0.0, 0.0, 0.4], 1.0
        centre = [(a + b) / 2 for a, b in zip(low, high, strict=True)]
        return centre, max(0.15, min(math.dist(low, high) / 2, 30))

    def cmd_camera_look(self, eye=None, target=None, **_) -> dict:
        """Aim the camera. target may be a point, a prim path, or nothing for everything."""
        if isinstance(target, str):
            size = self._bounds(self._prim(target))
            if size is None:
                raise CommandError(f"{target} has nothing to look at")
            centre = [(a + b) / 2 for a, b in zip(size["min"], size["max"], strict=True)]
            radius = max(0.05, math.dist(size["min"], size["max"]) / 2)
        elif target is None:
            centre, radius = self._focus()
        else:
            centre, radius = _vec(target, "target"), None
        if eye is not None:
            self.camera_eye = _vec(eye, "eye")
        elif radius is not None:
            away = radius * 3.4 + 0.2
            self.camera_eye = [
                centre[0] + away * 0.68,
                centre[1] - away * 0.62,
                centre[2] + away * 0.36,
            ]
        if math.dist(self.camera_eye, centre) < 1e-3:
            raise CommandError("The camera cannot stand where it looks")
        self.camera_target = centre
        if self.camera is not None:
            self._aim()
        return {"eye": _round(self.camera_eye, 3), "target": _round(centre, 3)}

    def _aim(self) -> None:
        from pxr import Gf

        eye, target = Gf.Vec3d(*self.camera_eye), Gf.Vec3d(*self.camera_target)
        straight = abs(Gf.Dot((target - eye).GetNormalized(), Gf.Vec3d(0, 0, 1))) > 0.999
        up = Gf.Vec3d(0, 1, 0) if straight else Gf.Vec3d(0, 0, 1)
        quat = Gf.Matrix4d().SetLookAt(eye, target, up).GetInverse().ExtractRotationQuat()
        self.camera.set_world_poses(
            positions=[self.camera_eye], orientations=[[quat.GetReal(), *quat.GetImaginary()]]
        )

    def _ensure_camera(self) -> None:
        if self.sensor is not None:
            return
        from isaacsim.sensors.experimental.rtx import CameraSensor, RtxCamera
        from pxr import Usd

        stage = self.stage
        with Usd.EditContext(stage, stage.GetSessionLayer()):
            self.camera = RtxCamera(f"{CAMERA_ROOT}/Camera", tick_rate=0.0)
            # Isaac's default lens is a telephoto (24 degrees wide); this one sees 60.
            stage.GetPrimAtPath(f"{CAMERA_ROOT}/Camera").GetAttribute("focalLength").Set(18.0)
            self._aim()
            self.sensor = CameraSensor(
                self.camera,
                resolution=(FRAME_SIZE[1], FRAME_SIZE[0]),
                annotators=["rgb", "distance_to_image_plane"],
            )
        self._warm_up()

    def _warm_up(self) -> None:
        """The first pictures of a new camera are black while the renderer gets going."""
        for n in range(40):
            self._render()
            data = self.sensor.get_data("rgb")
            data = data[0] if isinstance(data, tuple) else data
            if data is not None and self._pixels("rgb").max() > 0:
                print(f"camera ready after {n + 1} frames", flush=True)
                return
        print("camera still black after 40 frames", flush=True)

    def _render(self) -> None:
        """One fresh picture. Sensors only fire while time moves, so when the simulation
        stands still, ask for a capture that leaves the clock alone."""
        if self.timeline.is_playing():
            self.tick()
            return
        import omni.replicator.core as rep

        rep.orchestrator.step(delta_time=0.0, pause_timeline=False, rt_subframes=2)

    def _pixels(self, kind: str):
        import numpy as np

        for _ in range(40):
            data = self.sensor.get_data(kind)
            data = data[0] if isinstance(data, tuple) else data
            if data is not None:
                array = np.asarray(data.numpy() if hasattr(data, "numpy") else data)
                if array.size:
                    return array
            self._render()
        raise CommandError("The camera gives no picture yet; try again in a moment")

    def cmd_frame(self, mode="rgb", quality=82, **_) -> tuple[dict, bytes]:
        import numpy as np
        from PIL import Image

        self._ensure_camera()
        if not self.timeline.is_playing():
            self._render()  # nothing refreshes the picture by itself now
        info = {
            "mode": mode,
            "sim_time": round(self.sim_time(), 3),
            "eye": _round(self.camera_eye, 4),
        }
        if mode == "rgb":
            image = self._pixels("rgb")[..., :3].astype("uint8")
        elif mode == "depth":
            depth = self._pixels("distance_to_image_plane").squeeze().astype("float32")
            seen = np.isfinite(depth)
            image = np.zeros((*depth.shape, 3), dtype="uint8")
            if seen.any():
                near, far = float(depth[seen].min()), float(np.percentile(depth[seen], 98))
                t = np.clip((depth - near) / max(far - near, 1e-6), 0, 1)
                t = np.where(seen, t, 1.0)
                # Near is warm, far is dark blue.
                image[..., 0] = 255 * np.clip(1.15 - 1.4 * t, 0, 1)
                image[..., 1] = 255 * np.clip(0.95 - np.abs(t - 0.35) * 1.5, 0, 1)
                image[..., 2] = 255 * np.clip(0.15 + 0.7 * t, 0, 1) * (1 - 0.45 * t)
                image[~seen] = 0
                middle = float(depth[depth.shape[0] // 2, depth.shape[1] // 2])
                info.update(
                    near_m=round(near, 3),
                    far_m=round(far, 3),
                    centre_m=round(middle, 3) if math.isfinite(middle) else None,
                )
        else:
            raise CommandError("mode must be rgb or depth")
        buffer = io.BytesIO()
        picture = Image.fromarray(image)
        picture.save(buffer, "JPEG", quality=max(30, min(int(quality), 95)))
        return {**info, "width": picture.width, "height": picture.height}, buffer.getvalue()

    # -- assets --

    def cmd_asset_browse(self, folder="Isaac/Robots", **_) -> dict:
        import omni.client

        folder = str(folder).strip("/")
        url = self._asset_url("nvidia:" + folder)
        result, entries = omni.client.list(url)
        if result != omni.client.Result.OK:
            raise CommandError(f"Cannot list '{folder}' in NVIDIA's library ({result})")
        folders, files = [], []
        for e in entries:
            if e.relative_path.startswith("."):
                continue
            if e.flags & omni.client.ItemFlags.CAN_HAVE_CHILDREN:
                folders.append(e.relative_path)
            elif e.relative_path.lower().endswith((".usd", ".usda", ".usdc")):
                files.append(e.relative_path)
        return {
            "folder": folder,
            "folders": sorted(folders),
            "models": [f"nvidia:{folder}/{f}" for f in sorted(files)],
        }

    # -- dispatch --

    def run(self, req: Request) -> None:
        handler = getattr(self, f"cmd_{req.name}", None)
        try:
            if handler is None:
                raise CommandError(f"Unknown command '{req.name}'")
            answer = handler(**req.args)
            if isinstance(answer, tuple):
                answer, req.blob = answer
            req.payload = {"ok": True, **answer}
        except CommandError as e:
            req.payload = {"ok": False, "error": str(e)}
        except Exception as e:
            traceback.print_exc()
            self.last_error = f"{req.name}: {type(e).__name__}: {e}"
            req.payload = {"ok": False, "error": self.last_error, "unexpected": True}
        finally:
            req.done.set()


# Looking at the status must not keep a forgotten session on the GPU.
PASSIVE = {"status"}


def _watch(beat: list[float], out_dir: Path, info: Path) -> None:
    """Isaac's own update froze once in many runs (2026-12-26, cause unknown). Say where after
    a minute; after five, give up and free the GPU instead of holding it for nothing."""
    told = 0.0
    while True:
        time.sleep(5)
        started = beat[0]
        stuck = time.monotonic() - started
        if stuck > 60 and told != started:
            told = started
            print(f"no sign of life for {stuck:.0f} s; every thread is at:", flush=True)
            faulthandler.dump_traceback(all_threads=True)
        if stuck > 300:
            (out_dir / "error.txt").write_text(
                "Isaac froze for five minutes and was ended. worker.log says where."
            )
            info.unlink(missing_ok=True)
            os._exit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    parser.add_argument("--idle-minutes", type=float, default=30)
    args = parser.parse_args()
    out_dir = Path(args.dir)
    token = os.environ.pop("ISAAC_MCP_SESSION_TOKEN")

    bridge = Bridge(token)
    info = out_dir / "session.json"
    tmp = info.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {"pid": os.getpid(), "port": bridge.port, "token": token, "started": time.time()}
        )
    )
    tmp.replace(info)

    if os.environ.get("ISAAC_MCP_EULA_ACCEPTED") == "1":
        os.environ.setdefault("OMNI_KIT_ACCEPT_EULA", "YES")
        os.environ.setdefault("ACCEPT_EULA", "Y")

    code = 0
    app = None
    try:
        from isaacsim import SimulationApp

        app = SimulationApp({"headless": True, "width": FRAME_SIZE[0], "height": FRAME_SIZE[1]})
        session = Session(app, out_dir)
        bridge.phase = "ready"
        active = time.monotonic()
        reason = "asked to stop"
        beat = [time.monotonic()]
        threading.Thread(target=_watch, args=(beat, out_dir, info), daemon=True).start()
        while not session.quit:
            beat[0] = time.monotonic()
            if not app.is_running():
                reason = "Isaac closed itself"
                break
            if time.monotonic() - active > args.idle_minutes * 60:
                reason = f"unused for {args.idle_minutes:g} minutes"
                break
            playing = session.timeline.is_playing()
            try:
                req = bridge.inbox.get(timeout=0 if playing else 0.05)
            except queue.Empty:
                req = None
            while req is not None:
                if req.name not in PASSIVE:
                    active = time.monotonic()
                session.run(req)
                try:
                    req = bridge.inbox.get_nowait()
                except queue.Empty:
                    req = None
            if session.timeline.is_playing():
                session.tick()
                session.pace()
        if session.recording:
            session.cmd_record_stop()
        (out_dir / "ended.txt").write_text(reason)
    except Exception:
        code = 1
        (out_dir / "error.txt").write_text(traceback.format_exc())
        traceback.print_exc()
    info.unlink(missing_ok=True)
    sys.stdout.flush()
    sys.stderr.flush()
    # A plain close() hangs on 6.3 and keeps the GPU memory (see _sim_runner._close).
    watchdog = threading.Timer(15.0, lambda: os._exit(code))
    watchdog.daemon = True
    watchdog.start()
    time.sleep(0.3)  # let the last answer leave the socket
    if app is not None:
        app.close(skip_cleanup=True, exit_code=code)
    os._exit(code)


if __name__ == "__main__":
    main()
