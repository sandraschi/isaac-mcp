"""MCP tools for the live Isaac Sim session.

Thin on purpose: each tool checks nothing the worker does not check itself, and passes on
the worker's own refusal. See session/worker.py for what a command really does.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Literal

import mcp.types as mt
from fastmcp.tools.tool import ToolResult

from isaac_mcp import session

READ = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
CHANGE = {**READ, "readOnlyHint": False, "idempotentHint": False}
LOSE = {**CHANGE, "destructiveHint": True}
FETCH = {**CHANGE, "openWorldHint": True}


def ask(command: str, message: str = "", **args) -> dict:
    """Send a command, leaving out arguments the caller did not give."""
    answer, _ = session.call(command, **{k: v for k, v in args.items() if v is not None})
    if answer["success"] and message:
        try:
            answer["message"] = message.format(**answer)
        except (KeyError, IndexError):
            answer["message"] = message
    return answer


def resolve_model(uri: str) -> str:
    """A depot name becomes its file; paths and nvidia: addresses stay as they are."""
    from isaac_mcp import server

    entry = server._load_depot().get(uri)
    return entry["path"] if entry else uri


def picture(mode: str) -> ToolResult | dict:
    answer, blob = session.call("frame", mode=mode)
    if not answer["success"]:
        return answer
    text = f"{mode} picture at {answer['sim_time']} s of simulated time"
    if answer.get("centre_m") is not None:
        text += f"; the middle is {answer['centre_m']} m away"
    return ToolResult(
        content=[
            mt.ImageContent(
                type="image", data=base64.b64encode(blob).decode(), mimeType="image/jpeg"
            ),
            mt.TextContent(type="text", text=text),
        ],
        structured_content={**answer, "message": text},
    )


def register(mcp) -> None:  # noqa: C901 - one flat list of tools
    # -- session --

    @mcp.tool(annotations=CHANGE)
    def session_start(
        min_free_mib: int = 8000, idle_minutes: int = 30, wait_seconds: int = 60
    ) -> dict:
        """Start the live Isaac Sim session. One per machine; it stays up between calls.

        Booting takes 20 to 40 seconds, then every other tool answers at once. Refuses with
        error_type gpu_busy when the card is too full (use gpu_status and free_gpu). The
        session ends by itself after idle_minutes without use, so it never blocks the GPU.

        min_free_mib: GPU memory that must be free. 0 skips the check.
        wait_seconds: how long to wait for the boot, 0 to return at once.

        ## Return Format
        Dict with success, state (starting, stopped, playing, paused), message

        ## Examples
        session_start()
        session_start(min_free_mib=12000, idle_minutes=120)
        """
        res = session.start(min_free_mib=min_free_mib, idle_minutes=idle_minutes)
        if not res["success"] or wait_seconds <= 0:
            return res
        now = session.wait_ready(min(wait_seconds, 300))
        if now["state"] == "crashed":
            return {**session._failure(f"Isaac crashed: {now['error']}", "crashed"), **now}
        ready = now["state"] not in ("starting", "busy")
        text = "Isaac is up. Open a stage with stage_open or stage_new."
        return {
            "success": True,
            **now,
            "message": text if ready else "Isaac is still starting; ask session_status shortly.",
        }

    @mcp.tool(annotations=READ)
    def session_status() -> dict:
        """What the live session is doing: off, starting, stopped, playing, paused, busy or crashed.

        ## Return Format
        Dict with success, state, scene, sim_time, robots, recording, last_error

        ## Examples
        session_status()
        """
        now = session.status()
        return {"success": True, "message": f"The session is {now['state']}.", **now}

    @mcp.tool(annotations=LOSE)
    def session_stop() -> dict:
        """End the live session and free the GPU. Unsaved changes to the stage are lost.

        ## Return Format
        Dict with success, message, forced

        ## Examples
        session_stop()
        """
        return session.stop()

    @mcp.tool(annotations=READ)
    def session_log(lines: int = 40) -> dict:
        """The last lines of Isaac's own log, for finding out why something failed.

        ## Return Format
        Dict with success, lines

        ## Examples
        session_log(lines=80)
        """
        got = session.log_lines(max(1, min(lines, 400)))
        return {"success": True, "message": f"{len(got)} log line(s).", "lines": got}

    @mcp.tool(annotations=CHANGE)
    def session_play(realtime: bool = True) -> dict:
        """Let the simulation run. realtime=false runs as fast as the machine can.

        ## Return Format
        Dict with success, state, sim_time

        ## Examples
        session_play()
        """
        return ask("play", "Running.", realtime=realtime)

    @mcp.tool(annotations=CHANGE)
    def session_pause() -> dict:
        """Freeze the simulation where it is. session_play continues it.

        ## Return Format
        Dict with success, state, sim_time

        ## Examples
        session_pause()
        """
        return ask("pause", "Paused at {sim_time} s.")

    @mcp.tool(annotations=CHANGE)
    def session_step(steps: int = 60) -> dict:
        """Advance exactly this many physics steps (60 are one second), then hold.

        ## Return Format
        Dict with success, steps, advanced_s, sim_time

        ## Examples
        session_step(steps=120)
        """
        return ask("step", "Advanced {advanced_s} s.", steps=steps)

    @mcp.tool(annotations=CHANGE)
    def session_reset(play: bool = True) -> dict:
        """Put everything back where the stage had it at the start.

        ## Return Format
        Dict with success, state, sim_time

        ## Examples
        session_reset()
        """
        return ask("reset", "Reset.", play=play)

    # -- stage --

    @mcp.tool(annotations=LOSE)
    def stage_open(scene: str, play: bool = True) -> dict:
        """Open a scene in the live session, replacing what is there.

        scene: a depot name (see list_scenes) or the path of a USD file

        ## Return Format
        Dict with success, scene, robots, state

        ## Examples
        stage_open("saschibot_sim")
        """
        path = resolve_model(scene)
        return ask("stage_open", "Open. Robots here: {robots}", path=path, play=play)

    @mcp.tool(annotations=LOSE)
    def stage_new(ground: bool = True, play: bool = True) -> dict:
        """Start an empty stage with a sun and an endless floor, replacing what is there.

        ## Return Format
        Dict with success, scene, state

        ## Examples
        stage_new()
        """
        return ask("stage_new", "Empty stage ready.", ground=ground, play=play)

    @mcp.tool(annotations=CHANGE)
    def stage_save(name: str) -> dict:
        """Save the stage into the scene depot. Stops the simulation and saves the resting state.

        name: letters, digits, _ and -. An existing scene of that name is not overwritten.

        ## Return Format
        Dict with success, name, path, size_kb

        ## Examples
        stage_save("my_test_course")
        """
        from isaac_mcp import server

        if not name or not all(c.isalnum() or c in "_-" for c in name):
            return session._failure("Use letters, digits, _ and - in the name.", "refused")
        file = Path(server.SCENES_DIR) / f"{name}.usda"
        depot = server._load_depot()
        if file.exists() or name in depot:
            return session._failure(f"There is already a scene '{name}'.", "refused")
        res = ask("stage_save", path=str(file.resolve()))
        if res["success"]:
            depot[name] = {
                "uri": "session",
                "path": res["path"],
                "size_kb": res["size_kb"],
                "format": ".usda",
            }
            server._save_depot(depot)
            res.update(name=name, message=f"Saved as '{name}'. The simulation is stopped.")
        return res

    @mcp.tool(annotations=READ)
    def stage_tree(path: str = "/", depth: int = 3) -> dict:
        """What is on the stage, as a tree. Tags say what is a robot, a body or a collider.

        ## Return Format
        Dict with success, tree (path, name, type, tags, children), shown

        ## Examples
        stage_tree()
        stage_tree(path="/World/Saschibot", depth=2)
        """
        return ask("stage_tree", "{shown} item(s).", path=path, depth=depth)

    @mcp.tool(annotations=READ)
    def prim_info(path: str) -> dict:
        """Everything about one thing on the stage: type, size, attributes, live pose, mass.

        ## Return Format
        Dict with success, type, schemas, attributes, size, pose, mass_kg

        ## Examples
        prim_info("/World/Ball")
        """
        return ask("prim_info", "{type}", path=path)

    @mcp.tool(annotations=CHANGE)
    def add_object(
        name: str,
        shape: Literal["box", "sphere", "cylinder", "cone", "capsule"] = "box",
        position: list[float] | None = None,
        size: list[float] | None = None,
        mass: float = 1.0,
        fixed: bool = False,
        rotation_deg: list[float] | None = None,
        color: list[float] | None = None,
    ) -> dict:
        """Put a solid object on the stage; it falls, rolls and collides.

        name: it becomes /World/<name>
        position: centre in metres, default [0, 0, 1]
        size: metres in x, y, z, default 0.2 each. Round shapes use x as diameter, z as height.
        fixed: true for walls and tables that never move
        rotation_deg: roll, pitch, yaw
        color: red, green, blue from 0 to 1

        ## Return Format
        Dict with success, path

        ## Examples
        add_object("Ball", shape="sphere", position=[0.5, 0, 2])
        add_object("Table", size=[1, 0.6, 0.7], position=[1, 0, 0.35], fixed=True)
        """
        return ask(
            "add_object",
            "Added {path}.",
            name=name,
            shape=shape,
            position=position,
            size=size,
            mass=mass,
            fixed=fixed,
            rotation_deg=rotation_deg,
            color=color,
        )

    @mcp.tool(annotations=FETCH)
    def add_model(
        model: str,
        name: str,
        position: list[float] | None = None,
        rotation_deg: list[float] | None = None,
        scale: float = 1.0,
    ) -> dict:
        """Put a robot or other USD model on the stage, also while the simulation runs.

        model: a depot name, the path of a USD file, or an address from asset_browse
            (nvidia:Isaac/Robots/...), which is downloaded on first use. From a whole scene
            with a robot in it, only the robot is taken.

        ## Return Format
        Dict with success, path, robots_added, size

        ## Examples
        add_model("nori_a3_sim", "Nori", position=[0, 1.5, 0])
        add_model("nvidia:Isaac/Robots/FrankaRobotics/FrankaPanda/franka.usd", "Franka")
        """
        return ask(
            "add_model",
            "Added {path}. New robots: {robots_added}",
            uri=resolve_model(model),
            name=name,
            position=position,
            rotation_deg=rotation_deg,
            scale=scale,
        )

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def asset_browse(folder: str = "Isaac/Robots") -> dict:
        """Look through NVIDIA's online library of robots, sensors, props and environments.

        ## Return Format
        Dict with success, folder, folders, models (addresses for add_model)

        ## Examples
        asset_browse()
        asset_browse("Isaac/Robots/Unitree")
        """
        return ask("asset_browse", "Contents of {folder}.", folder=folder)

    @mcp.tool(annotations=LOSE)
    def prim_delete(path: str) -> dict:
        """Remove something from the stage.

        ## Return Format
        Dict with success, deleted, robots_removed

        ## Examples
        prim_delete("/World/Ball")
        """
        return ask("prim_delete", "Deleted {deleted}.", path=path)

    @mcp.tool(annotations=CHANGE)
    def prim_move(
        path: str,
        position: list[float] | None = None,
        rotation_deg: list[float] | None = None,
    ) -> dict:
        """Put an object or a whole robot somewhere else at once.

        ## Return Format
        Dict with success, path, position, rotation_deg

        ## Examples
        prim_move("/World/Ball", position=[0, 0, 3])
        """
        return ask("prim_move", "Moved.", path=path, position=position, rotation_deg=rotation_deg)

    @mcp.tool(annotations=CHANGE)
    def prim_color(path: str, color: list[float]) -> dict:
        """Paint a shape. color is red, green, blue from 0 to 1.

        ## Return Format
        Dict with success, path, color

        ## Examples
        prim_color("/World/Ball", [1, 0.2, 0.1])
        """
        return ask("prim_color", "Painted.", path=path, color=color)

    @mcp.tool(annotations=CHANGE)
    def set_gravity(z: float = -9.81) -> dict:
        """Change gravity, in m/s2: -9.81 Earth, -3.72 Mars, -1.62 Moon, 0 none.

        ## Return Format
        Dict with success, gravity_z

        ## Examples
        set_gravity(-1.62)
        """
        return ask("gravity", "Gravity is {gravity_z} m/s2.", z=z)

    @mcp.tool(annotations=CHANGE)
    def push(path: str, impulse: list[float], point: list[float] | None = None) -> dict:
        """Shove a body once, for example to test whether a robot keeps its balance.

        path: a moving body (tag "body" in stage_tree), such as one link of a robot
        impulse: newton seconds in x, y, z; 1 Ns gives 1 kg a speed of 1 m/s
        point: where to push, default the body's origin

        ## Return Format
        Dict with success, path, impulse_ns, at

        ## Examples
        push("/World/Saschibot/head", [15, 0, 0])
        """
        return ask("push", "Pushed.", path=path, impulse=impulse, point=point)

    @mcp.tool(annotations=READ)
    def raycast(origin: list[float], direction: list[float], distance: float = 100.0) -> dict:
        """Measure what lies in a direction: the first collider hit and how far away it is.

        ## Return Format
        Dict with success, hit, path, distance_m, point, normal

        ## Examples
        raycast([0, 0, 0.5], [1, 0, 0])
        """
        return ask("raycast", "Done.", origin=origin, direction=direction, distance=distance)

    # -- robots --

    @mcp.tool(annotations=READ)
    def robot_state(robot: str | None = None, bodies: bool = False) -> dict:
        """Joint positions, speeds, targets and limits, and where the robot stands.

        robot: its name from session_status; not needed when there is only one
        bodies: also the pose of every link

        ## Return Format
        Dict with success, robot, base, joints {name: position, velocity, target, mode,
        lower, upper, unit}, bodies

        ## Examples
        robot_state()
        """
        return ask("robot_state", "State of {robot} at {sim_time} s.", robot=robot, bodies=bodies)

    @mcp.tool(annotations=CHANGE)
    def robot_move(joints: dict[str, float], robot: str | None = None) -> dict:
        """Move joints to positions (radians or metres) with the robot's own motors.

        Targets outside a joint's limits are refused and nothing is sent. The answer says what
        was sent; whether the robot got there is in robot_state.

        ## Return Format
        Dict with success, robot, sent

        ## Examples
        robot_move({"left_elbow": -0.6, "lift_stage3": 0.2})
        """
        return ask("robot_move", "Sent to {robot}.", robot=robot, joints=joints)

    @mcp.tool(annotations=CHANGE)
    def robot_drive(joints: dict[str, float], robot: str | None = None) -> dict:
        """Turn joints at a constant speed (rad/s), for wheels. They keep turning until told otherwise.

        ## Return Format
        Dict with success, robot, sent

        ## Examples
        robot_drive({"wheel_L_spin": 4, "wheel_R_spin": 4})
        """
        return ask("robot_drive", "{robot} is driving.", robot=robot, joints=joints)

    @mcp.tool(annotations=CHANGE)
    def robot_teleport(joints: dict[str, float], robot: str | None = None) -> dict:
        """Set joints to positions at once, without physically moving there.

        ## Return Format
        Dict with success, robot, set

        ## Examples
        robot_teleport({"left_elbow": 0})
        """
        return ask("robot_teleport", "Set.", robot=robot, joints=joints)

    @mcp.tool(annotations=CHANGE)
    def robot_stop() -> dict:
        """The red button: every robot stops its wheels and holds the pose it has now.

        ## Return Format
        Dict with success, held

        ## Examples
        robot_stop()
        """
        return ask("robot_stop", "Holding: {held}")

    # -- camera --

    @mcp.tool(annotations=CHANGE)
    def camera_look(
        target: str | list[float] | None = None, eye: list[float] | None = None
    ) -> dict:
        """Aim the camera at a point or at something on the stage. Without arguments it frames everything that moves.

        target: a path such as /World/Franka, or [x, y, z]
        eye: where the camera stands, default a good distance away

        ## Return Format
        Dict with success, eye, target

        ## Examples
        camera_look("/World/Saschibot")
        camera_look([0, 0, 0.5], eye=[3, 0, 1])
        """
        return ask("camera_look", "Camera aimed.", target=target, eye=eye)

    @mcp.tool(annotations=READ)
    def camera_image() -> ToolResult | dict:
        """A rendered picture of the simulation, so you can see what is going on.

        ## Return Format
        The picture, with sim_time, width and height

        ## Examples
        camera_image()
        """
        return picture("rgb")

    @mcp.tool(annotations=READ)
    def camera_depth() -> ToolResult | dict:
        """A distance picture from the same camera: warm is near, dark blue is far.

        ## Return Format
        The picture, with near_m, far_m and centre_m in metres

        ## Examples
        camera_depth()
        """
        return picture("depth")

    # -- recording --

    @mcp.tool(annotations=CHANGE)
    def record_start(name: str = "", robot: str | None = None) -> dict:
        """Record a robot's joints and position to a CSV file, one row per physics step.

        ## Return Format
        Dict with success, path, robot

        ## Examples
        record_start("wave")
        """
        return ask("record_start", "Recording {robot} to {path}.", name=name, robot=robot)

    @mcp.tool(annotations=CHANGE)
    def record_stop() -> dict:
        """Finish the recording.

        ## Return Format
        Dict with success, path, rows

        ## Examples
        record_stop()
        """
        return ask("record_stop", "{rows} rows in {path}.")
