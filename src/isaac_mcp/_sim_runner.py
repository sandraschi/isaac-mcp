# pyright: reportMissingImports=false
"""Isaac Sim subprocess runner for isaac-mcp.

Implements the fleet file-protocol contract (same as mujoco-mcp/_sim_runner.py):
  jobs/{job_id}/metadata.json   - written once after scene load
  jobs/{job_id}/state.json      - joint positions/velocities, refreshed continuously
  jobs/{job_id}/control.json    - consumed and deleted each loop iteration
  jobs/{job_id}/stop.signal     - touch to request shutdown
  jobs/{job_id}/runner.pid      - pid of the real Isaac process (not the venv launcher)
  jobs/{job_id}/completed.txt   - written on clean exit
  jobs/{job_id}/error.txt       - written on crash

MUST run under the Isaac Sim Python environment (Python 3.12 for Isaac Sim 6.x;
pip: `pip install "isaacsim[all,extscache]==6.3.0.0" --extra-index-url https://pypi.nvidia.com`
or the binary install's python.bat). The MCP server itself runs on a normal
Python and only launches this script - see server._find_isaac_python().

API namespaces: Isaac Sim 5.x uses `isaacsim.core.api`; 4.x used
`omni.isaac.core`. Both are tried. SimulationApp must be created BEFORE any
other isaacsim/omni import - that is why imports below are deferred.
"""

import argparse
import json
import sys
import time
import traceback
from pathlib import Path


def _write_json(path: Path, payload: dict) -> bool:
    """Write atomically. False when a reader kept the file open the whole time.

    Windows refuses to replace a file that someone is reading. That used to raise here and
    end the simulation whenever the dashboard polled at the wrong moment.
    """
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload))
    for _ in range(20):
        try:
            tmp.replace(path)
            return True
        except PermissionError:
            time.sleep(0.002)
    return False


def _close(sim_app, exit_code: int) -> None:
    """End Isaac for certain. A plain close() hung for minutes on Isaac Sim 6.3 and kept
    the GPU memory, so ask for the immediate exit and force it if that stalls too."""
    import os
    import threading

    watchdog = threading.Timer(20.0, lambda: os._exit(exit_code))
    watchdog.daemon = True
    watchdog.start()
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        sim_app.close(skip_cleanup=True, exit_code=exit_code)
    except TypeError:  # older Isaac Sim without these arguments
        sim_app.close()
    os._exit(exit_code)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scene-path", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--jobs-dir", required=True)
    parser.add_argument("--headless", action="store_true", default=False)
    parser.add_argument("--physics-dt", type=float, default=1.0 / 60.0)
    args = parser.parse_args()

    job_dir = Path(args.jobs_dir) / args.job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    state_path = job_dir / "state.json"
    control_path = job_dir / "control.json"
    stop_path = job_dir / "stop.signal"

    import os

    (job_dir / "runner.pid").write_text(str(os.getpid()))

    step = 0
    sim_app = None
    exit_code = 0
    try:
        # --- SimulationApp must exist before any other Isaac import ---

        # NVIDIA's license is accepted only when the user has recorded acceptance: the
        # server passes ISAAC_MCP_EULA_ACCEPTED=1 once its marker file exists. This script
        # used to set the accept flags silently on every run.
        if os.environ.get("ISAAC_MCP_EULA_ACCEPTED") == "1":
            os.environ.setdefault("OMNI_KIT_ACCEPT_EULA", "YES")
            os.environ.setdefault("ACCEPT_EULA", "Y")
        try:
            from isaacsim import SimulationApp  # Isaac Sim 4.x/5.x pip + binary
        except ImportError:
            from omni.isaac.kit import SimulationApp  # legacy 2023.x binary

        sim_app = SimulationApp({"headless": args.headless})

        # --- Core API: 5.x namespace first, 4.x fallback ---
        try:
            from isaacsim.core.api import World
            from isaacsim.core.prims import Articulation as ArticulationView
            from isaacsim.core.utils.stage import open_stage
        except ImportError:
            from omni.isaac.core import World
            from omni.isaac.core.articulations import ArticulationView
            from omni.isaac.core.utils.stage import open_stage

        from pxr import UsdPhysics  # available once the app is up

        scene_path = str(Path(args.scene_path).resolve())
        if not scene_path.lower().endswith((".usd", ".usda", ".usdc")):
            raise RuntimeError(
                f"Runner loads USD stages; got '{scene_path}'. "
                "Convert URDF via Isaac's URDF importer first (future tool)."
            )
        open_stage(scene_path)

        world = World(physics_dt=args.physics_dt, stage_units_in_meters=1.0)
        world.reset()

        # --- Discover the first articulation root on the stage ---
        import omni.usd

        stage = omni.usd.get_context().get_stage()
        art_root = None
        body_paths: list[str] = []
        for prim in stage.Traverse():
            if art_root is None and prim.HasAPI(UsdPhysics.ArticulationRootAPI):
                art_root = str(prim.GetPath())
            if prim.HasAPI(UsdPhysics.RigidBodyAPI):
                body_paths.append(str(prim.GetPath()))

        articulation = None
        joint_names: list[str] = []
        if art_root:
            articulation = ArticulationView(art_root)
            # 5.x Articulation initializes lazily; 4.x ArticulationView needs world registration
            try:
                world.scene.add(articulation)
            except Exception:
                pass
            world.reset()
            joint_names = list(articulation.dof_names or [])

        # Every rigid body, so callers can see whether a robot stands or fell over.
        bodies = None
        bodies_error = None
        if body_paths:
            try:
                from isaacsim.core.prims import RigidPrim

                bodies = RigidPrim(prim_paths_expr=body_paths, name="mcp_bodies")
                bodies.initialize()
            except Exception as e:
                bodies, bodies_error = None, f"body poses unavailable: {e}"

        # Commanded positions persist between commands. They used to be rebuilt from the
        # measured pose each time, so every command let the other joints sag a bit further.
        import numpy as np

        targets = np.zeros(len(joint_names), dtype=np.float32)
        if articulation is not None:
            # Start from the pose the stage gives the robot, not from zero.
            start = np.asarray(articulation.get_joint_positions(), dtype=np.float32)
            targets = (start[0] if start.ndim > 1 else start).copy()
        commanded: dict[str, float] = {}
        rejected: list[str] = []

        wrote_metadata = _write_json(
            job_dir / "metadata.json",
            {
                "scene_path": scene_path,
                "headless": args.headless,
                "physics_dt": args.physics_dt,
                "articulation_root": art_root,
                "actuator_names": joint_names,
                "num_dof": len(joint_names),
                "body_paths": body_paths,
                "bodies_error": bodies_error,
            },
        )

        if not wrote_metadata:
            raise RuntimeError("metadata.json could not be written")

        def write_state() -> None:
            qpos: list = []
            qvel: list = []
            read_error = None
            body_poses: dict = {}
            if bodies is not None:
                try:
                    pos, quat = bodies.get_world_poses()
                    for path, p, q in zip(body_paths, pos.tolist(), quat.tolist(), strict=True):
                        body_poses[path] = {"position": p, "orientation_wxyz": q}
                except Exception as e:
                    read_error = f"body poses: {e}"
            if articulation is not None:
                try:
                    p = articulation.get_joint_positions()
                    v = articulation.get_joint_velocities()
                    # 5.x returns (count, dof) arrays for view prims; flatten first env
                    qpos = (
                        (p[0] if getattr(p, "ndim", 1) > 1 else p).tolist() if p is not None else []
                    )
                    qvel = (
                        (v[0] if getattr(v, "ndim", 1) > 1 else v).tolist() if v is not None else []
                    )
                except Exception as e:
                    read_error = f"joint state: {e}"
            _write_json(
                state_path,
                {
                    "time": float(world.current_time),
                    "step": step,
                    "qpos": qpos,
                    "qvel": qvel,
                    "actuator_values": dict(zip(joint_names, qpos, strict=False)),
                    "commanded": commanded,
                    "rejected_controls": rejected,
                    "bodies": body_poses,
                    "read_error": read_error,
                    "wall_time": time.time(),
                },
            )

        write_state()

        # --- Main loop: file-protocol control + stepping ---
        while not stop_path.exists():
            if not sim_app.is_running():
                break

            if control_path.exists() and articulation is not None and joint_names:
                try:
                    cmds = json.loads(control_path.read_text())
                    rejected.clear()
                    for key, val in cmds.items():
                        idx = (
                            joint_names.index(key)
                            if key in joint_names
                            else (
                                int(key) if key.isdigit() and int(key) < len(joint_names) else None
                            )
                        )
                        if idx is None:
                            rejected.append(key)
                        else:
                            targets[idx] = float(val)
                            commanded[joint_names[idx]] = float(val)
                    articulation.set_joint_position_targets(targets.reshape(1, -1))
                except Exception as e:  # malformed control is non-fatal
                    rejected.append(f"command failed: {e}")
                    print(f"control.json rejected: {e}", file=sys.stderr)
                finally:
                    control_path.unlink(missing_ok=True)

            world.step(render=not args.headless)
            step += 1
            if step % 5 == 0:
                write_state()

        write_state()
    except Exception:
        exit_code = 1
        (job_dir / "error.txt").write_text(traceback.format_exc())
        traceback.print_exc()
        if sim_app is None:
            raise
    else:
        # Only a clean exit counts as completed. This used to sit in `finally`, so a
        # crashed run was reported as completed too.
        (job_dir / "completed.txt").write_text(
            f"completed at step {step} ({time.strftime('%Y-%m-%d %H:%M:%S')})"
        )
    finally:
        if sim_app is not None:
            _close(sim_app, exit_code)


if __name__ == "__main__":
    main()
