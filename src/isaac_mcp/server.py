import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
from fastmcp import Context, FastMCP

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("isaac-mcp")


def _fail(error: str) -> dict:
    """Dialogic failure shape: machine-readable error + human message twin."""
    logger.warning("tool failure: %s", error)
    return {"success": False, "error": error, "message": error}


def _ok(payload: dict, message: str) -> dict:
    """Dialogic success shape: payload merged with a human message."""
    return {"success": True, "message": message, **payload}


mcp = FastMCP("isaac-mcp")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCENES_DIR = REPO_ROOT / "scenes"
JOBS_DIR = REPO_ROOT / "jobs"
DEPOT_FILE = SCENES_DIR / ".depot" / "registry.json"

SCENES_DIR.mkdir(parents=True, exist_ok=True)
JOBS_DIR.mkdir(parents=True, exist_ok=True)
DEPOT_FILE.parent.mkdir(parents=True, exist_ok=True)

_jobs: dict = {}

ISAAC_SIM_PATH = Path(os.environ.get("ISAAC_SIM_PATH", "C:/Program Files/NVIDIA/Isaac Sim"))

# Created by the user (Setup page, scripts/first_launch.ps1 or by hand) to record that
# they accepted NVIDIA's Isaac Sim license. Local and gitignored.
EULA_MARKER = REPO_ROOT / ".isaac-eula-accepted"


def _read_json(path: Path) -> dict:
    """Read a file the runner replaces many times a second (Windows can refuse briefly)."""
    for _ in range(20):
        try:
            return json.loads(path.read_text())
        except PermissionError:
            time.sleep(0.005)
    return json.loads(path.read_text())


STOP_GRACE_SECONDS = 30.0
# A running simulation rewrites its state many times a second.
LIVE_STATE_SECONDS = 5.0


def _runner_pid(job_id: str) -> int | None:
    """Pid of a job's Isaac process, if that process is still alive and still ours."""
    try:
        pid = int((JOBS_DIR / job_id / "runner.pid").read_text())
    except (OSError, ValueError):
        return None
    if sys.platform == "win32":
        # Pids get reused, so check the command line before trusting one.
        query = f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}").CommandLine'
        try:
            command = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", query],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    else:
        try:
            command = Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " ")
        except OSError:
            return None
    return pid if "_sim_runner.py" in command and job_id in command else None


def _job_running(job_id: str) -> bool:
    proc = _jobs.get(job_id, {}).get("process")
    if proc is not None:
        return proc.poll() is None
    return _runner_pid(job_id) is not None


def _kill_pid(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15)
    else:
        os.kill(pid, 9)


def _eula_accepted() -> bool:
    return EULA_MARKER.exists() or os.environ.get("ISAAC_MCP_EULA_ACCEPTED") == "1"


def _find_isaac_python() -> Path | None:
    """Locate a Python that can import isaacsim.

    Priority: ISAAC_PYTHON env var -> repo-local pip venvs, newest first
    (.venv-isaac312 = Python 3.12 + Isaac Sim 6.x, then the older .venv-isaac311 =
    Python 3.11 + Isaac Sim 5.1) -> binary installs.
    """
    env_py = os.environ.get("ISAAC_PYTHON")
    if env_py and Path(env_py).exists():
        return Path(env_py)
    candidates = [
        REPO_ROOT / ".venv-isaac312" / "Scripts" / "python.exe",
        REPO_ROOT / ".venv-isaac312" / "bin" / "python",
        REPO_ROOT / ".venv-isaac311" / "Scripts" / "python.exe",
        REPO_ROOT / ".venv-isaac311" / "bin" / "python",
        ISAAC_SIM_PATH / "python.bat",
        ISAAC_SIM_PATH / "python.sh",
        Path("C:/Program Files/NVIDIA/Isaac Sim/python.bat"),
        Path("C:/Program Files/NVIDIA/Isaac Sim/python.sh"),
    ]
    for c in candidates:
        if c.exists():
            return c
    from glob import glob

    for p in glob(str(Path.home() / ".local/share/ov/pkg/isaac_sim-*/python.sh")):
        return Path(p)
    return None


def _isaac_version() -> str | None:
    py = _find_isaac_python()
    if not py:
        return None
    try:
        r = subprocess.run(
            [str(py), "-c", "import importlib.metadata as m; print(m.version('isaacsim'))"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return r.stdout.strip() or "unknown"
    except Exception:
        logger.debug("Isaac version probe failed (Isaac likely absent)")
        return None


def _gpu_info() -> list:
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode == 0:
            return [line.strip() for line in r.stdout.strip().split("\n") if line.strip()]
    except FileNotFoundError:
        pass
    return []


def _load_depot() -> dict:
    if DEPOT_FILE.exists():
        return json.loads(DEPOT_FILE.read_text())
    return {}


def _save_depot(depot: dict):
    DEPOT_FILE.write_text(json.dumps(depot, indent=2))


# ---------------------------------------------------------------------------
# 10 Sim Tools
# ---------------------------------------------------------------------------


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def sim_status() -> dict:
    """Health check: Isaac Sim availability, GPU info, depot, active jobs.

    ## Return Format
    Dict with isaac_available, gpus, scenes/jobs status

    ## Examples
    ```python
    sim_status()
    ```
    """

    omni_ok = False
    try:
        import omni.isaac.core  # noqa: F401  # pyright: ignore[reportMissingImports]

        omni_ok = True
    except ImportError:
        pass

    isaac_py = _find_isaac_python()
    version = _isaac_version() if isaac_py else None
    gpus = _gpu_info()

    return _ok(
        {
            "isaac_available": omni_ok or isaac_py is not None,
            "isaac_version": version,
            "isaac_python": str(isaac_py) if isaac_py else None,
            "gpus": gpus,
            "scenes_dir_exists": SCENES_DIR.exists(),
            "scenes_in_depot": len(_load_depot()),
            "active_jobs": sum(
                1 for j in _jobs.values() if j.get("process") and j["process"].poll() is None
            ),
            "jobs_dir_exists": JOBS_DIR.exists(),
        },
        "Isaac Sim status retrieved.",
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def load_scene(uri: str, name: str) -> dict:
    """Load a USD/URDF scene into the simulation depot.

    uri: local file path or URL (will download via httpx)
    name: friendly name for the depot

    Returns scene metadata.

    ## Return Format
    Dict with success, name, path, size_kb, format

    ## Examples
    ```python
    load_scene("C:/scenes/room.usd", "room")
    ```
    """
    depot = _load_depot()

    ext = Path(uri).suffix.lower()
    if ext not in (".usd", ".usda", ".usdc", ".urdf", ".sdf", ".stl", ".step"):
        ext = ".usd"
    dest = SCENES_DIR / f"{name}{ext}"

    if uri.startswith(("http://", "https://", "ftp://")):
        resp = httpx.get(uri, follow_redirects=True, timeout=120)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
    else:
        src = Path(uri)
        if not src.exists():
            return _fail(f"File not found: {uri}")
        shutil.copy2(src, dest)

    size_kb = round(dest.stat().st_size / 1024, 1)
    depot[name] = {"uri": uri, "path": str(dest.resolve()), "size_kb": size_kb, "format": ext}
    _save_depot(depot)

    return _ok(
        {"name": name, "path": str(dest), "size_kb": size_kb, "format": ext},
        f"Scene '{name}' loaded ({size_kb} KB).",
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def spawn_model(uri: str, name: str, scene: str = "") -> dict:
    """Stage a USD/URDF model file next to a depot scene. It does NOT add it to the stage yet.

    uri: local path or URL to the model file
    name: friendly name for the staged model
    scene: target scene name (default: first scene in depot)

    Honest status: this only copies the file into the scene's models folder. Placing the
    model on the USD stage of a running simulation needs the live session bridge, which is
    not built yet (docs/superpowers/specs/2026-12-24-isaac-workbench-design.md). The answer
    says so: `staged` is true, `on_stage` is false.

    ## Return Format
    Dict with success, name, scene, path, format, staged, on_stage, not_implemented

    ## Examples
    ```python
    spawn_model("C:/models/arm.usd", "arm", "room")
    ```
    """
    depot = _load_depot()
    if scene and scene not in depot:
        return _fail(f"Scene '{scene}' not found in depot")
    if not depot:
        return _fail("No scenes in depot. Load a scene first.")

    target_scene = scene or list(depot.keys())[0]
    scene_dir = SCENES_DIR / target_scene / "models"
    scene_dir.mkdir(parents=True, exist_ok=True)

    ext = Path(uri).suffix.lower() or ".usd"
    dest = scene_dir / f"{name}{ext}"

    if uri.startswith(("http://", "https://", "ftp://")):
        resp = httpx.get(uri, follow_redirects=True, timeout=120)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
    else:
        src = Path(uri)
        if not src.exists():
            return _fail(f"File not found: {uri}")
        shutil.copy2(src, dest)

    logger.info("spawn_model: staged %s beside scene %s (not on stage)", name, target_scene)
    return _ok(
        {
            "name": name,
            "scene": target_scene,
            "path": str(dest),
            "format": ext,
            "staged": True,
            "on_stage": False,
            "not_implemented": "adding the model to the USD stage (needs the live session bridge)",
        },
        f"Model file '{name}' staged beside scene '{target_scene}'. It is NOT on the stage: "
        "placing models in a simulation is not implemented yet.",
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def start_sim(scene_name: str, headless: bool = True, min_free_mib: int = 8000) -> dict:
    """Start Isaac Sim as a background subprocess.

    scene_name: name from load_scene / list_scenes
    headless: if True, runs without the GUI viewer
    min_free_mib: GPU memory that must be free before launching (default 8000). When the
        card is fuller than that the start is refused and the answer lists who holds the
        memory; call free_gpu, then start again. Pass 0 to skip the check.

    Returns job_id for use with get_state, stop_sim, apply_control.

    ## Return Format
    Dict with success, job_id, scene_name, headless, scene_loaded. On a full GPU:
    success false, error_type "gpu_busy", gpu (free, needed, holders, loaded models).

    ## Examples
    ```python
    start_sim("room")
    start_sim("room", min_free_mib=14000)
    ```
    """
    depot = _load_depot()
    if scene_name not in depot:
        return _fail(f"Scene '{scene_name}' not found in depot")

    from isaac_mcp import gpu

    busy = gpu.guard(min_free_mib)
    if busy:
        hint = (
            "free_gpu() unloads the local LLM models and would make room."
            if busy["fits_after_unload"]
            else "free_gpu(end_pids=[...]) with pids from gpu_status is needed to make room."
        )
        message = (
            f"GPU too full to start Isaac Sim: {busy['memory_free_mib']} MiB free, "
            f"{busy['need_mib']} MiB needed. {hint}"
        )
        logger.warning("start_sim refused: %s", message)
        return {
            "success": False,
            "error": message,
            "message": message,
            "error_type": "gpu_busy",
            "gpu": busy,
        }

    isaac_py = _find_isaac_python()
    if not isaac_py:
        return _fail("Isaac Sim Python not found. Install Isaac Sim or set ISAAC_SIM_PATH.")

    runner = Path(__file__).parent / "_sim_runner.py"
    if not runner.exists():
        return _fail(f"Sim runner not found at {runner}")

    if not _eula_accepted():
        message = (
            "NVIDIA's Isaac Sim license has not been accepted on this machine. Read it "
            "(it is linked from NVIDIA's Isaac Sim download page), then record acceptance by "
            f"creating the file {EULA_MARKER} or setting ISAAC_MCP_EULA_ACCEPTED=1. "
            "isaac-mcp does not accept it for you."
        )
        return {**_fail(message), "error_type": "license_not_accepted"}

    job_id = uuid.uuid4().hex[:8]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(isaac_py),
        str(runner),
        "--scene-path",
        depot[scene_name]["path"],
        "--job-id",
        job_id,
        "--jobs-dir",
        str(JOBS_DIR),
    ]
    if headless:
        cmd.append("--headless")

    # Log to file, never PIPE: undrained pipes deadlock chatty sims, and
    # Isaac's first launch (extension pull) can write a LOT.
    log_path = job_dir / "runner.log"
    log_fh = open(log_path, "w", encoding="utf-8")  # noqa: SIM115 - owned by child
    creationflags = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
    )
    proc = subprocess.Popen(
        cmd,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        creationflags=creationflags,
        env={**os.environ, "ISAAC_MCP_EULA_ACCEPTED": "1"},
    )

    _jobs[job_id] = {
        "process": proc,
        "scene_name": scene_name,
        "headless": headless,
        "started_at": time.time(),
        "log_path": str(log_path),
    }

    # Isaac's FIRST run pulls extensions and can take 10+ minutes; don't block
    # the MCP call on that. Wait briefly for fast-fail or fast-start, then return.
    loaded = False
    for _ in range(80):  # ~20 s
        if (job_dir / "metadata.json").exists():
            loaded = True
            break
        if proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            logger.warning("start_sim: job %s runner exited immediately", job_id)
            return {
                "success": False,
                "error": f"Runner exited immediately ({proc.returncode}).",
                "message": f"Runner exited immediately ({proc.returncode}). See log_tail.",
                "log_tail": tail,
            }
        time.sleep(0.25)

    logger.info(
        "start_sim: job %s scene %s headless=%s loaded=%s", job_id, scene_name, headless, loaded
    )
    return {
        "success": True,
        "message": f"Simulation started (job {job_id})."
        if loaded
        else f"Simulation starting (job {job_id}); poll get_state or list_jobs.",
        "job_id": job_id,
        "scene_name": scene_name,
        "headless": headless,
        "scene_loaded": loaded,
        "note": None
        if loaded
        else "Isaac still starting (first launch pulls extensions, 10+ min); poll get_state or list_jobs.",
    }


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def stop_sim(job_id: str) -> dict:
    """Stop a running simulation by job_id.

    ## Return Format
    Dict with success, job_id, stopped, completed

    ## Examples
    ```python
    stop_sim("abc12345")
    ```
    """
    job_dir = JOBS_DIR / job_id
    if not job_dir.exists():
        return _fail(f"Job '{job_id}' not found")

    (job_dir / "stop.signal").touch()

    # Let the runner leave its loop and release the GPU; force it only if it does not.
    # The process used to be terminated at once, so no run ever finished cleanly.
    deadline = time.time() + STOP_GRACE_SECONDS
    while _job_running(job_id) and time.time() < deadline:
        time.sleep(0.25)
    forced = _job_running(job_id)
    if forced:
        pid = _runner_pid(job_id)
        if pid is not None:
            _kill_pid(pid)
        proc = _jobs.get(job_id, {}).get("process")
        if proc and proc.poll() is None:
            proc.kill()
        time.sleep(1.0)

    stopped = not _job_running(job_id)
    completed = (job_dir / "completed.txt").exists()
    logger.info("stop_sim: job %s stopped=%s completed=%s", job_id, stopped, completed)
    payload = {"job_id": job_id, "stopped": stopped, "completed": completed, "forced": forced}
    if not stopped:
        return {**_fail(f"Simulation {job_id} is still running and could not be ended."), **payload}
    how = "forced" if forced else ("cleanly" if completed else "it was not running")
    return _ok(payload, f"Simulation {job_id} stopped ({how}).")


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def isaac_shutdown(confirmed: bool = False) -> dict:
    """Shut down the isaac-mcp server: stop active sims, then terminate.

    ## Return Format
    Dict with success, stopped_jobs, message

    ## Examples
    ```python
    isaac_shutdown(confirmed=True)
    ```
    """
    if not confirmed:
        return {
            "success": False,
            "message": "Refusing: pass confirmed=true to stop active sims and terminate the server.",
        }
    stopped = []
    for jid, info in list(_jobs.items()):
        proc = info.get("process")
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            stopped.append(jid)
    import os as _os
    import signal as _signal

    _os.kill(_os.getpid(), _signal.SIGTERM)
    return {"success": True, "stopped_jobs": stopped, "message": "isaac-mcp server terminating."}


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def get_state(job_id: str) -> dict:
    """Get current simulation state: joint positions, velocities, sensor data, time.

    ## Return Format
    Dict with success, job_id plus state fields

    ## Examples
    ```python
    get_state("abc12345")
    ```
    """
    state_path = JOBS_DIR / job_id / "state.json"
    if not state_path.exists():
        return _fail(f"No state data for job '{job_id}'")

    state = _read_json(state_path)
    age = round(time.time() - state_path.stat().st_mtime, 1)
    live = age < LIVE_STATE_SECONDS
    return {
        "success": True,
        "message": f"State of job {job_id}, {age} s old."
        if live
        else f"Job {job_id} is NOT running: this is its last state, {age} s old.",
        "job_id": job_id,
        "live": live,
        "state_age_s": age,
        **state,
    }


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def apply_control(job_id: str, ctrl: dict) -> dict:
    """Send joint position targets to a running simulation.

    ctrl: dict of {joint_name_or_index: target}; radians for revolute joints, metres for
        prismatic ones. Joints not named keep their last target. Torque and velocity
        control are not implemented.

    The answer confirms what was SENT. Whether the robot got there is in get_state
    (actuator_values against commanded): a weak motor or an obstacle can stop it.

    ## Return Format
    Dict with success, job_id, sent, unknown_joints

    ## Examples
    ```python
    apply_control("abc12345", {"joint_1": 0.5})
    ```
    """
    job_dir = JOBS_DIR / job_id
    if not job_dir.exists():
        return _fail(f"Job '{job_id}' not found")

    try:
        joints = json.loads((job_dir / "metadata.json").read_text())["actuator_names"]
        age = time.time() - (job_dir / "state.json").stat().st_mtime
    except (OSError, ValueError, KeyError):
        return _fail(f"Job '{job_id}' has not finished loading its scene yet.")
    if age > LIVE_STATE_SECONDS:
        return _fail(f"Job '{job_id}' is not running (last state {age:.0f} s ago). Nothing sent.")
    if not joints:
        return _fail(f"Job '{job_id}' has no robot with joints on its stage.")
    unknown = [k for k in ctrl if k not in joints and not (k.isdigit() and int(k) < len(joints))]
    if unknown or not ctrl:
        return {
            **_fail(f"Nothing sent. Unknown joints: {unknown}. Joints here: {joints}"),
            "unknown_joints": unknown,
        }

    tmp = job_dir / "control.json.tmp"
    tmp.write_text(json.dumps(ctrl))
    tmp.replace(job_dir / "control.json")
    return _ok(
        {"job_id": job_id, "sent": ctrl, "unknown_joints": []},
        f"Sent {len(ctrl)} joint target(s) to job {job_id}; check get_state for the motion.",
    )


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def list_scenes() -> dict:
    """List all loaded scenes in the depot with metadata.

    ## Return Format
    Dict with success, scenes, count

    ## Examples
    ```python
    list_scenes()
    ```
    """
    depot = _load_depot()
    return {
        "success": True,
        "message": f"{len(depot)} scene(s) in depot.",
        "scenes": depot,
        "count": len(depot),
    }


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def list_jobs() -> dict:
    """List active and completed simulation jobs.

    ## Return Format
    Dict with success, active, completed, total

    ## Examples
    ```python
    list_jobs()
    ```
    """
    active = []
    completed = []

    for jid, info in _jobs.items():
        proc = info.get("process")
        if proc and proc.poll() is None:
            active.append({"job_id": jid, "scene_name": info["scene_name"], "running": True})
        else:
            completed.append({"job_id": jid, "scene_name": info["scene_name"], "running": False})

    for job_dir in sorted(JOBS_DIR.iterdir()):
        if not job_dir.is_dir() or job_dir.name in _jobs:
            continue
        meta_path = job_dir / "metadata.json"
        if meta_path.exists():
            meta = json.loads(meta_path.read_text())
            scene_name = Path(meta.get("scene_path", "")).stem
            completed.append(
                {
                    "job_id": job_dir.name,
                    "scene_name": scene_name,
                    "completed": (job_dir / "completed.txt").exists(),
                }
            )

    return {
        "success": True,
        "message": f"{len(active) + len(completed)} job(s) tracked.",
        "active": active,
        "completed": completed,
        "total": len(active) + len(completed),
    }


# ---------------------------------------------------------------------------
# AI workflow helpers
# ---------------------------------------------------------------------------


def _job_dir_for(job_id: str) -> Path:
    return JOBS_DIR / job_id


def _extract_json(text: str) -> dict | None:
    for m in re.finditer(r"\{[^{}]*\}", text):
        try:
            return json.loads(m.group())
        except json.JSONDecodeError:
            continue
    return None


def _extract_json_array(text: str) -> list:
    for m in re.finditer(r"\[.*?\]", text, re.DOTALL):
        try:
            return json.loads(m.group())
        except json.JSONDecodeError:
            continue
    return []


# ---------------------------------------------------------------------------
# 5 AI workflow tools
# ---------------------------------------------------------------------------


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
async def agentic_sim_workflow(goal: str, ctx: Context) -> dict:
    """Execute an autonomous multi-step simulation workflow using the host LLM.

    The LLM plans a sequence of tool calls (load_scene, start_sim, get_state,
    apply_control, etc.) to achieve the described goal. Falls back to Ollama
    when ctx.sample is unavailable.

    ## Return Format
    {"success": bool, "message": str, "plan_and_result": str, "sampling_used": bool}

    ## Examples
    agentic_sim_workflow(goal="Load the Franka Panda URDF and start a sim")
    agentic_sim_workflow(goal="Start a sim, apply torques, then check the state")
    """
    tools_desc = """
Available tools (invoke with JSON):
- sim_status() - health check (GPU, Isaac availability)
- load_scene(uri, name) - download USD/URDF scene
- spawn_model(uri, name, scene) - spawn a model into a scene
- start_sim(scene_name, headless) - launch Isaac Sim, returns job_id
- stop_sim(job_id) - stop sim
- get_state(job_id) - read joint positions/velocities
- apply_control(job_id, ctrl) - set actuator controls
- list_scenes() - show depot scenes
- list_jobs() - show active/completed jobs
- natural_language_control(prompt, job_id, ctx) - NL to actuator values
- analyze_sim_state(job_id, ctx) - describe robot posture
- analyze_sim_logs(job_id, ctx) - diagnose sim issues
- discover_model(description, ctx) - find + load USD/URDF from GitHub
"""
    prompt = f"""You are a robotics simulation engineer using NVIDIA Isaac Sim. Your goal: {goal}

{tools_desc}

Plan and execute the steps. Show your reasoning before each tool call.
After completion, summarize what happened and any observations."""

    try:
        result = await ctx.sample(prompt)
        text = getattr(result, "text", None) or str(result)
        return {
            "success": True,
            "message": "Workflow completed.",
            "plan_and_result": text.strip(),
            "sampling_used": True,
        }
    except Exception as e:
        logger.exception("ctx.sample failed; falling back to Ollama")
        try:
            resp = await asyncio.to_thread(
                httpx.post,
                "http://127.0.0.1:11434/api/generate",
                json={"model": "llama3.2:3b", "prompt": prompt, "stream": False},
                timeout=120,
            )
            return {
                "success": True,
                "message": "Workflow completed (Ollama).",
                "plan_and_result": resp.json().get("response", ""),
                "sampling_used": False,
                "model": "ollama",
            }
        except Exception as ollama_e:
            return {
                "success": False,
                "message": f"Both sampling and Ollama fallback failed: {e}; {ollama_e}",
            }


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
async def natural_language_control(prompt: str, job_id: str, ctx: Context) -> dict:
    """Convert a natural language command to actuator control values for a running sim.

    Reads the job's metadata.json for actuator names and state.json for current
    values, then asks the LLM to produce actuator values that fulfill the user's
    intent. Writes the result to the job's control.json.

    ## Return Format
    {"success": bool, "message": str, "controls": dict, "source": str}

    ## Examples
    natural_language_control(prompt="bend the right arm 30 degrees", job_id="abc12345")
    natural_language_control(prompt="stand up straight", job_id="abc12345")
    """
    job_dir = _job_dir_for(job_id)
    meta_path = job_dir / "metadata.json"
    state_path = job_dir / "state.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    state = json.loads(state_path.read_text()) if state_path.exists() else {}

    nl_prompt = f"""You are a robot control engineer using NVIDIA Isaac Sim. The robot has these actuators:
{json.dumps(meta.get("actuator_names", []), indent=2)}

Current state:
{json.dumps(state, indent=2)}

The user says: "{prompt}"

Respond with ONLY a JSON object mapping actuator names to float values.
If an actuator is not relevant, omit it (it keeps its current value).
Example: {{"shoulder_joint": 0.5, "elbow_joint": -0.3}}"""

    sampling_used = False
    try:
        result = await ctx.sample(nl_prompt)
        text = getattr(result, "text", None) or str(result)
        sampling_used = True
    except Exception:
        logger.exception("ctx.sample unavailable; falling back to Ollama")
        try:
            resp = await asyncio.to_thread(
                httpx.post,
                "http://127.0.0.1:11434/api/generate",
                json={"model": "llama3.2:3b", "prompt": nl_prompt, "stream": False},
                timeout=30,
            )
            text = resp.json().get("response", "")
        except Exception as e:
            return {"success": False, "message": f"LLM unavailable: {e}"}

    ctrl = _extract_json(text)
    if not ctrl:
        return {
            "success": False,
            "message": "Could not parse LLM output as actuator commands.",
            "raw_llm_output": text,
        }

    # Same checks as a direct command: a made-up joint name or a dead job is an error.
    sent = apply_control(job_id, ctrl)
    if not sent["success"]:
        return {**sent, "controls": ctrl, "source": "sampling" if sampling_used else "ollama"}

    return {
        "success": True,
        "message": sent["message"],
        "controls": ctrl,
        "source": "sampling" if sampling_used else "ollama",
    }


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def analyze_sim_state(job_id: str, ctx: Context) -> dict:
    """Read the current sim state and produce a natural-language analysis of what the robot is doing.

    Analyzes joint positions, velocities, contacts, and sensor readings to
    describe the robot's behaviour (standing, walking, falling, etc.).

    ## Return Format
    {"success": bool, "message": str, "analysis": str, "sampling_used": bool}

    ## Examples
    analyze_sim_state(job_id="abc12345")
    """
    job_dir = _job_dir_for(job_id)
    meta_path = job_dir / "metadata.json"
    state_path = job_dir / "state.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    state = json.loads(state_path.read_text()) if state_path.exists() else {}

    if not state:
        return {"success": False, "message": f"No state data found for job {job_id}."}

    analyze_prompt = f"""You are a robotics analyst using NVIDIA Isaac Sim. Given this robot metadata and state, describe what the robot is doing.

Metadata:
{json.dumps(meta, indent=2)}

State:
{json.dumps(state, indent=2)}

Describe in plain English:
1. What is the robot's posture/stance?
2. Is it stable or falling?
3. What are the key joint angles telling you?
4. Any anomalies or interesting observations?"""

    try:
        result = await ctx.sample(analyze_prompt)
        text = getattr(result, "text", None) or str(result)
        return {
            "success": True,
            "message": "State analyzed.",
            "analysis": text.strip(),
            "sampling_used": True,
        }
    except Exception:
        logger.exception("ctx.sample unavailable; falling back to Ollama")
        try:
            resp = await asyncio.to_thread(
                httpx.post,
                "http://127.0.0.1:11434/api/generate",
                json={"model": "llama3.2:3b", "prompt": analyze_prompt, "stream": False},
                timeout=30,
            )
            return {
                "success": True,
                "message": "State analyzed (Ollama).",
                "analysis": resp.json().get("response", ""),
                "sampling_used": False,
            }
        except Exception as e:
            return {"success": False, "message": f"LLM unavailable: {e}"}


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
async def analyze_sim_logs(job_id: str, ctx: Context) -> dict:
    """Read the sim stderr log and ask the LLM for root-cause analysis.

    Checks for error.txt and reads stderr from the process if still tracked.
    Useful after a sim crash or unexpected behaviour.

    ## Return Format
    {"success": bool, "message": str, "analysis": str, "sampling_used": bool}

    ## Examples
    analyze_sim_logs(job_id="abc12345")
    """
    job_dir = _job_dir_for(job_id)
    error_path = job_dir / "error.txt"
    error_text = ""
    if error_path.exists():
        error_text = error_path.read_text()

    job_info = _jobs.get(job_id)
    stderr_text = ""
    log_path = JOBS_DIR / job_id / "runner.log"
    if log_path.exists():
        stderr_text = log_path.read_text(encoding="utf-8", errors="replace")
    elif job_info and job_info.get("log_path") and Path(job_info["log_path"]).exists():
        stderr_text = Path(job_info["log_path"]).read_text(encoding="utf-8", errors="replace")

    log_sources = []
    if error_text:
        log_sources.append(f"=== error.txt ===\n{error_text}")
    if stderr_text:
        log_sources.append(f"=== runner.log (tail) ===\n{stderr_text[-4000:]}")
    if not log_sources:
        completed = (job_dir / "completed.txt").exists()
        return {
            "success": True,
            "message": "No errors in log output.",
            "analysis": f"Job {job_id}: {'completed normally' if completed else 'still running or unknown'}. No error logs found.",
        }

    combined = "\n\n".join(log_sources)

    log_prompt = f"""You are a robotics debug engineer using NVIDIA Isaac Sim. Given these simulation logs, diagnose any issues.

Job id: {job_id}

{combined}

Provide:
1. What went wrong (or is everything OK)?
2. Root cause hypotheses
3. Specific suggestions to fix or improve"""

    try:
        result = await ctx.sample(log_prompt)
        text = getattr(result, "text", None) or str(result)
        return {
            "success": True,
            "message": "Logs analyzed.",
            "analysis": text.strip(),
            "sampling_used": True,
        }
    except Exception:
        logger.exception("ctx.sample unavailable; falling back to Ollama")
        try:
            resp = await asyncio.to_thread(
                httpx.post,
                "http://127.0.0.1:11434/api/generate",
                json={"model": "llama3.2:3b", "prompt": log_prompt, "stream": False},
                timeout=30,
            )
            return {
                "success": True,
                "message": "Logs analyzed (Ollama).",
                "analysis": resp.json().get("response", ""),
                "sampling_used": False,
            }
        except Exception as e:
            return {"success": False, "message": f"LLM unavailable: {e}"}


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
async def discover_model(description: str, ctx: Context) -> dict:
    """Search for and download a USD/URDF robot model from GitHub given a natural-language description.

    The LLM generates candidate GitHub raw URLs based on known open-source robot
    repos, then the tool attempts to download and validate each URL. Valid models
    are loaded into the depot via load_scene's logic.

    ## Return Format
    {"success": bool, "message": str, "models_loaded": list, "urls_tried": list}

    ## Examples
    discover_model(description="Franka Panda robot URDF")
    discover_model(description="Boston Dynamics Spot USD model")
    """
    prompt = f"""Given this description: "{description}"

Suggest up to 4 GitHub raw URLs that might contain a USD, URDF, or SDF robot model file matching this description.
Focus on known open-source robot repos (NVIDIA Isaac Sim assets, Franka, Unitree, Boston Dynamics research, etc.).
Return ONLY a JSON array of URLs, nothing else.
Example: ["https://raw.githubusercontent.com/NVIDIA-Omniverse/IsaacSim-omni.isaac.sim/main/assets/robot.usd"]"""

    try:
        result = await ctx.sample(prompt)
        urls = _extract_json_array(getattr(result, "text", None) or str(result))
    except Exception:
        logger.exception("ctx.sample unavailable; falling back to Ollama")
        try:
            resp = await asyncio.to_thread(
                httpx.post,
                "http://127.0.0.1:11434/api/generate",
                json={"model": "llama3.2:3b", "prompt": prompt, "stream": False},
                timeout=30,
            )
            urls = _extract_json_array(resp.json().get("response", ""))
        except Exception:
            logger.exception("Ollama fallback failed for model discovery")
            return {"success": False, "message": "LLM unavailable for model discovery."}

    if not urls:
        return {"success": False, "message": "Could not generate model URLs from description."}

    loaded = []
    for url in urls[:4]:
        try:
            resp = await asyncio.to_thread(httpx.get, url, follow_redirects=True, timeout=30)
            if resp.status_code == 200:
                name = Path(url).stem
                ext = Path(url).suffix.lower() or ".usd"
                dest = SCENES_DIR / f"{name}{ext}"
                dest.write_bytes(resp.content)
                size_kb = round(dest.stat().st_size / 1024, 1)
                depot = _load_depot()
                depot[name] = {
                    "uri": url,
                    "path": str(dest.resolve()),
                    "size_kb": size_kb,
                    "format": ext,
                }
                _save_depot(depot)
                loaded.append({"url": url, "name": name, "path": str(dest), "size_kb": size_kb})
        except Exception:
            continue

    return {
        "success": len(loaded) > 0,
        "message": f"Loaded {len(loaded)}/{len(urls)} models."
        if loaded
        else "No models could be downloaded.",
        "models_loaded": loaded,
        "urls_tried": urls,
    }


@mcp.resource("isaac://depot")
def depot_resource() -> str:
    """Scene depot registry snapshot (JSON)."""
    return json.dumps(_load_depot(), indent=2)


@mcp.prompt()
def sim_quickstart(goal: str = "run a first simulation") -> str:
    """Starter prompt for Isaac Sim workflows via isaac-mcp.

    ## Return Format
    Prompt text guiding load -> start -> control -> stop.

    ## Examples
    sim_quickstart("drive the Franka Panda arm")
    """
    return (
        f"You are driving NVIDIA Isaac Sim through isaac-mcp. Goal: {goal}\n"
        "1. sim_status() to confirm the Isaac interpreter and GPUs.\n"
        "2. load_scene(uri, name), then start_sim(name) for a job_id.\n"
        "3. get_state(job_id) for joint names, apply_control(job_id, {...}) to move.\n"
        "4. stop_sim(job_id) when done; analyze_sim_logs(job_id) on crashes."
    )


try:
    from isaac_mcp.prefab_cards import register_prefab_cards

    register_prefab_cards(mcp)
except Exception as prefab_exc:
    logger.info("Prefab cards not loaded: %s", prefab_exc)


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def convert_urdf_to_usd(urdf_path: str, name: str) -> dict:
    """Convert a URDF file into a simulation-ready OpenUSD (.usda) stage with full FK and PhysX/Newton schemas, and register it in the depot.

    urdf_path: path to .urdf file (e.g. saschirob.urdf or nori_a3.urdf)
    name: friendly scene name for the depot

    ## Return Format
    Dict with success, name, path, size_kb, links, joints

    ## Examples
    ```python
    convert_urdf_to_usd("D:/Dev/repos/rust-saschirob-mcp/models/saschirob.urdf", "saschibot_sim")
    ```
    """
    from isaac_mcp.robotics_pipeline import convert_urdf_to_usda

    res = convert_urdf_to_usda(urdf_path=urdf_path, scene_name=name, scenes_dir=SCENES_DIR)
    if not res.get("success"):
        return _fail(res.get("error", "URDF conversion failed"))

    depot = _load_depot()
    depot[name] = {
        "uri": str(urdf_path),
        "path": res["path"],
        "size_kb": res["size_kb"],
        "format": ".usda",
        "robot": res["robot_name"],
        "links": res["links"],
        "joints": res["joints"],
    }
    _save_depot(depot)
    return _ok(
        res, f"Converted URDF to '{name}.usda' ({res['links']} links, {res['joints']} joints)."
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def run_active_inference(
    robot: str = "saschibot",
    task: str = "bimanual_reach",
    cycles: int = 50,
    job_id: str = "",
) -> dict:
    """Run the standalone Active Inference demo script for saschibot or nori_a3 and return its log.

    Honest status: the script is a kinematic demo that runs on its own. It is not connected
    to Isaac Sim: `task` and `cycles` are not passed to it, it emits no joint targets, and
    nothing is streamed to a job. Earlier versions returned hardcoded targets as if they had
    been computed; that is gone. `joint_targets` is null and `streamed_to_job` false until
    the controller is wired to the live session.

    robot: 'saschibot', 'nori_a3', or 'supervisor'
    task: recorded in the answer only (not used by the script yet)
    cycles: recorded in the answer only (not used by the script yet)
    job_id: accepted for compatibility; nothing is streamed to it

    ## Return Format
    Dict with success, robot, usd_scene, joint_targets (null), streamed_to_job (false),
    not_implemented, log_tail

    ## Examples
    ```python
    run_active_inference(robot="saschibot", task="bimanual_reach")
    run_active_inference(robot="nori_a3", task="countertop_grasp")
    ```
    """
    from isaac_mcp.robotics_pipeline import run_active_inference_twin

    res = run_active_inference_twin(
        robot=robot,
        task=task,
        cycles=cycles,
        job_id=job_id or None,
        jobs_dir=JOBS_DIR,
    )
    if not res.get("success"):
        return _fail(res.get("error", "Active Inference execution failed"))
    return _ok(
        res,
        f"Active Inference demo script ran for '{robot}'. It is not connected to Isaac Sim: "
        "no joint targets were produced or streamed.",
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def isaac_pipeline(
    operation: str = "status",
    stage: str = "all",
    robot: str = "saschibot",
    model_family: str = "gr00t_n1_5",
    num_envs: int = 4096,
    dry_run: bool = True,
) -> dict:
    """Manage and execute the 10-stage CAD -> OpenUSD -> Isaac Lab / Newton -> ROS 2 -> Active Inference pipeline and SOTA model families (GR00T N1.5, pi0.5-FAST, SmolVLA, RSL-RL PPO, Newton-Warp).

    operation: 'status', 'list_models', or 'run_stage'
    stage: pipeline stage id (e.g. '03_isaac_lab_runner', '09_saschibot_active_inference')
    robot: 'saschibot' or 'nori_a3'
    model_family: 'gr00t_n1_5', 'pi0_5_fast', 'smolvla', 'rsl_rl_ppo', or 'newton_warp'

    ## Return Format
    Dict with pipeline stages, SOTA model families, or stage execution result

    ## Examples
    ```python
    isaac_pipeline(operation="status")
    isaac_pipeline(operation="list_models")
    isaac_pipeline(operation="run_stage", stage="09_saschibot_active_inference", dry_run=False)
    ```
    """
    from isaac_mcp.robotics_pipeline import inspect_or_run_pipeline

    res = inspect_or_run_pipeline(
        operation=operation,
        stage=stage,
        robot=robot,
        model_family=model_family,
        num_envs=num_envs,
        dry_run=dry_run,
    )
    if not res.get("success"):
        failure = _fail(res.get("error", "Pipeline operation failed"))
        return {**res, **failure}
    return _ok(res, f"Pipeline operation '{operation}' succeeded.")


# ---------------------------------------------------------------------------
# GPU kicker-outer
# ---------------------------------------------------------------------------


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def gpu_status(need_mib: int = 8000) -> dict:
    """Show the GPU: memory used and free, which programs hold it, and loaded local LLM models.

    Isaac Sim simulates and renders on the GPU and wants most of the card. Call this before
    start_sim: `fits` says whether `need_mib` is free now, `fits_after_unload` whether
    unloading the listed Ollama and LM Studio models would be enough. Each holder has a
    `kind` (app, ollama, lmstudio, system, isaac) and `can_end`.

    need_mib: memory the next run needs free (default 8000; use 14000 or more for training
        with many environments or RTX rendering).

    ## Return Format
    Dict with success, available, name, memory_used_mib, memory_total_mib, memory_free_mib,
    need_mib, fits, reclaimable_mib, fits_after_unload, holders, ollama_models,
    lmstudio_models, note

    ## Examples
    ```python
    gpu_status()
    gpu_status(need_mib=16000)
    ```
    """
    from isaac_mcp import gpu

    report = gpu.status(need_mib)
    if not report["available"]:
        return {**_fail(report["note"]), **report}
    return _ok(
        report,
        f"{report['memory_free_mib']} of {report['memory_total_mib']} MiB free; "
        f"{'enough' if report['fits'] else 'NOT enough'} for {need_mib} MiB.",
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def free_gpu(
    unload_models: bool = True,
    end_pids: list[int] | None = None,
    need_mib: int = 8000,
) -> dict:
    """Kick other programs off the GPU so Isaac Sim has room.

    Unloads the models Ollama and LM Studio have loaded (the apps keep running and reload a
    model on its next use) and ends the programs named in `end_pids`. Ending a program
    closes it without saving, so name only pids the user agreed to close. A pid is refused
    unless gpu_status lists it with can_end true: system processes, Ollama, LM Studio and
    this server's own Isaac processes are never ended.

    unload_models: unload Ollama and LM Studio models. Default true.
    end_pids: pids from gpu_status to end. Default none.
    need_mib: the memory target; the answer's `fits` says whether it is free afterwards.

    ## Return Format
    Dict with success, unloaded, unload_failed, ended, refused, freed_mib, fits, before, after

    ## Examples
    ```python
    free_gpu()
    free_gpu(unload_models=False, end_pids=[16232])
    ```
    """
    from isaac_mcp import gpu

    report = gpu.free(unload_models=unload_models, end_pids=end_pids, need_mib=need_mib)
    if "error" in report:
        return {**_fail(report["error"]), **report}
    report["message"] = (
        f"Freed {report['freed_mib']} MiB: unloaded {len(report['unloaded'])} model(s), "
        f"ended {len(report['ended'])} program(s), refused {len(report['refused'])}. "
        f"{'Enough' if report['fits'] else 'Still NOT enough'} for {need_mib} MiB."
    )
    return report


def main():
    mcp.run()
