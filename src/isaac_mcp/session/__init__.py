"""Starting, finding, asking and stopping the one long-lived Isaac Sim session.

The MCP server (stdio) and the web backend are separate processes, so nothing is kept in
memory: session.json in the jobs folder says where the worker is, and both use it.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from isaac_mcp import process

WORKER = Path(__file__).with_name("worker.py")
BOOT_LIMIT_SECONDS = 600
# On a busy machine: up to 10 s for the answer, then the worker's own 15 s limit to exit.
STOP_GRACE_SECONDS = 45
DEFAULT_IDLE_MINUTES = 30


def _server():
    from isaac_mcp import server

    return server


def folder() -> Path:
    path = _server().JOBS_DIR / "session"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _info() -> dict | None:
    try:
        return json.loads((folder() / "session.json").read_text())
    except (OSError, ValueError):
        return None


def _is_ours(pid: int) -> bool | None:
    """Whether the process is our worker (pids get reused). None: could not find out."""
    line = process.command_line(pid).strip()
    if not line:
        return None
    return bool(re.search(r"isaac_mcp[\\/]session[\\/]worker\.py", line))


def _alive(info: dict | None) -> bool:
    """The worker is running. Not being able to find out counts as running: calling a
    live session gone would leave the GPU taken with nobody looking."""
    return (
        bool(info) and process.exists(int(info["pid"])) and _is_ours(int(info["pid"])) is not False
    )


def _recv(conn: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        part = conn.recv(min(n - len(data), 1 << 20))
        if not part:
            raise ConnectionError("Isaac closed the connection")
        data += part
    return data


def exchange(info: dict, command: str, args: dict, timeout: float) -> tuple[dict, bytes]:
    """One request, one answer."""
    body = json.dumps({"token": info["token"], "cmd": command, "args": args}).encode()
    with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=3) as conn:
        conn.settimeout(timeout)
        conn.sendall(struct.pack(">I", len(body)) + body)
        payload = json.loads(_recv(conn, struct.unpack(">I", _recv(conn, 4))[0]))
        blob = _recv(conn, payload.pop("blob")) if payload.get("blob") else b""
    return payload, blob


def call(command: str, timeout: float = 115, **args: Any) -> tuple[dict, bytes]:
    """Send a command. The answer always has ``success`` and ``message`` or ``error``."""
    info = _info()
    if info is None:
        return _no_session(), b""
    try:
        payload, blob = exchange(info, command, args, timeout)
    except TimeoutError:
        return _failure("Isaac is busy and did not answer in time.", "timeout"), b""
    except (OSError, ValueError, struct.error):
        return _no_session(), b""
    ok = payload.pop("ok", False)
    if ok:
        return {"success": True, **payload}, blob
    kind = "starting" if payload.get("phase") else "refused"
    if payload.get("unexpected"):
        kind = "isaac_error"
    return _failure(payload.get("error", "Isaac refused"), kind), blob


def _failure(error: str, kind: str) -> dict:
    return {"success": False, "error": error, "message": error, "error_type": kind}


def _no_session() -> dict:
    now = status()
    if now["state"] == "starting":
        return _failure("Isaac is still starting. Ask session_status in a few seconds.", "starting")
    detail = f" It crashed: {now['error']}" if now["state"] == "crashed" else ""
    return _failure(f"No Isaac session is running. Use session_start.{detail}", "no_session")


def log_lines(lines: int = 40) -> list[str]:
    try:
        text = (folder() / "worker.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [x[:400] for x in text.splitlines() if "] startup" not in x][-lines:]


def _starting_since() -> float | None:
    try:
        since = float((folder() / "starting.lock").read_text())
    except (OSError, ValueError):
        return None
    return since if time.time() - since < BOOT_LIMIT_SECONDS else None


def status() -> dict:
    """What the session is doing: off, starting, playing, paused, stopped, busy or crashed."""
    info = _info()
    if info:
        try:
            payload, _ = exchange(info, "status", {}, 4)
            if payload.get("ok"):
                (folder() / "starting.lock").unlink(missing_ok=True)
                payload.pop("ok")
                return {"up_s": round(time.time() - info["started"]), "pid": info["pid"], **payload}
            return {"state": "starting", "for_s": round(time.time() - info["started"])}
        except (OSError, ValueError, struct.error):
            if _alive(info):
                young = _starting_since() is not None
                return {"state": "starting" if young else "busy", "pid": info["pid"]}
        # The process is gone without saying goodbye.
        (folder() / "session.json").unlink(missing_ok=True)
        (folder() / "starting.lock").unlink(missing_ok=True)
        return {"state": "crashed", "error": _why()}
    since = _starting_since()
    error = folder() / "error.txt"
    if since is not None and not error.exists():
        return {"state": "starting", "for_s": round(time.time() - since)}
    if error.exists():
        return {"state": "crashed", "error": _why()}
    try:
        ended = (folder() / "ended.txt").read_text()
    except OSError:
        ended = ""
    return {"state": "off", "last_end": ended}


def _why() -> str:
    try:
        text = (folder() / "error.txt").read_text().strip()
        return text.splitlines()[-1][:500]
    except (OSError, IndexError):
        tail = log_lines(3)
        return "Isaac ended without a message. Last log lines: " + " | ".join(tail)


def start(min_free_mib: int = 8000, idle_minutes: float = DEFAULT_IDLE_MINUTES) -> dict:
    """Launch the worker unless one is there already. Returns at once."""
    srv = _server()
    now = status()
    if now["state"] not in ("off", "crashed"):
        return {"success": True, "message": f"The session is already {now['state']}.", **now}
    python = srv._find_isaac_python()
    if not python:
        return _failure(
            "Isaac Sim is not installed for this server (see docs/SETUP.md).", "not_installed"
        )
    if not srv._eula_accepted():
        return _failure(
            "NVIDIA's Isaac Sim license has not been accepted on this machine. Read it, then run "
            f"scripts/first_launch.ps1 or create {srv.EULA_MARKER}.",
            "license_not_accepted",
        )
    from isaac_mcp import gpu

    busy = gpu.guard(min_free_mib)
    if busy:
        error = (
            f"GPU too full for Isaac: {busy['memory_free_mib']} MiB free, {min_free_mib} needed. "
            "Use gpu_status and free_gpu."
        )
        return {**_failure(error, "gpu_busy"), "gpu": busy}

    here = folder()
    lock = here / "starting.lock"
    if _starting_since() is None:
        lock.unlink(missing_ok=True)
    try:
        with lock.open("x") as f:
            f.write(str(time.time()))
    except FileExistsError:
        return {"success": True, "message": "The session is already starting.", "state": "starting"}
    for name in ("error.txt", "ended.txt", "session.json"):
        (here / name).unlink(missing_ok=True)
    env = {
        **os.environ,
        "ISAAC_MCP_EULA_ACCEPTED": "1",
        "ISAAC_MCP_SESSION_TOKEN": secrets.token_urlsafe(32),
        "PYTHONUNBUFFERED": "1",
    }
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        with (here / "worker.log").open("w", encoding="utf-8") as log:
            subprocess.Popen(
                [str(python), str(WORKER), "--dir", str(here), "--idle-minutes", str(idle_minutes)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=flags,
                start_new_session=sys.platform != "win32",
            )
    except OSError as e:
        lock.unlink(missing_ok=True)
        return _failure(f"Isaac could not be launched: {e}", "launch_failed")
    return {
        "success": True,
        "message": "Isaac is starting; it takes about 20 to 40 seconds.",
        "state": "starting",
    }


def wait_ready(seconds: float) -> dict:
    end = time.time() + seconds
    while (now := status())["state"] in ("starting", "busy") and time.time() < end:
        time.sleep(0.5)
    return now


def stop() -> dict:
    """End the session and free the GPU, by force only if asking does not work."""
    info = _info()
    if not info or not _alive(info):
        now = status()
        if now["state"] == "starting":
            return _failure("Isaac is only just launching. Try again in a few seconds.", "starting")
        return {"success": True, "message": "No session was running.", "forced": False}
    try:
        exchange(info, "shutdown", {}, 10)
    except (OSError, ValueError, struct.error):
        pass
    end = time.time() + STOP_GRACE_SECONDS
    while process.exists(int(info["pid"])) and time.time() < end:
        time.sleep(0.3)
    forced = _alive(info)
    if forced:
        if not _is_ours(int(info["pid"])):
            return _failure(
                f"Isaac does not end, and process {info['pid']} could not be identified, so it "
                "was not killed. Try again, or end it in the Task Manager.",
                "stuck",
            )
        _server()._kill_pid(int(info["pid"]))
        time.sleep(1.5)
        if _alive(info):
            return _failure("Isaac could not be ended.", "stuck")
    for name in ("session.json", "starting.lock"):
        (folder() / name).unlink(missing_ok=True)
    if forced:
        (folder() / "ended.txt").write_text("forced to stop")
    how = "by force" if forced else "cleanly"
    return {"success": True, "message": f"Isaac ended {how} and freed the GPU.", "forced": forced}
