"""The session client, tools and API, against a stand-in worker on a real socket.

The stand-in speaks the worker's own protocol (its Bridge class is used unchanged), but
there is no Isaac behind it. What Isaac really does is proven in test_live_session.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

import isaac_mcp.server as srv
from isaac_mcp import gpu, process, session
from isaac_mcp.session import worker

JPEG = b"\xff\xd8 not really a picture \xff\xd9"


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(srv, "SCENES_DIR", tmp_path / "scenes")
    monkeypatch.setattr(srv, "DEPOT_FILE", tmp_path / "scenes" / "registry.json")
    (tmp_path / "scenes").mkdir()
    return tmp_path


@pytest.fixture
def isaac(jobs, monkeypatch):
    """A stand-in session that records what it is asked."""
    bridge = worker.Bridge("secret-token")
    bridge.phase = "ready"
    heard: list[tuple[str, dict]] = []
    quit_ = threading.Event()

    def answer(req: worker.Request) -> None:
        heard.append((req.name, req.args))
        if req.name == "status":
            req.payload = {"ok": True, "state": "playing", "scene": "x", "robots": ["Bot"]}
        elif req.name == "frame":
            still = {"sim_time": 1.5, "eye": [1, 2, 3], "centre_m": 2.5}
            req.payload, req.blob = {"ok": True, "mode": req.args.get("mode"), **still}, JPEG
        elif req.name == "robot_move" and "tail" in req.args["joints"]:
            req.payload = {"ok": False, "error": "Unknown joints ['tail']"}
        elif req.name == "stage_save":
            req.payload = {"ok": True, "path": req.args["path"], "size_kb": 1.0}
        else:
            req.payload = {"ok": True, "robot": "Bot", "path": "/World/A"}
        req.done.set()

    def loop() -> None:
        while not quit_.is_set():
            try:
                answer(bridge.inbox.get(timeout=0.05))
            except worker.queue.Empty:
                continue

    threading.Thread(target=loop, daemon=True).start()
    info = {"pid": 1, "port": bridge.port, "token": "secret-token", "started": time.time()}
    (session.folder() / "session.json").write_text(json.dumps(info))
    monkeypatch.setattr(session, "_alive", lambda i: bool(i) and not quit_.is_set())
    yield heard
    quit_.set()
    bridge.server.close()


def tool(tool_name: str, /, **args):
    return asyncio.run(srv.mcp.call_tool(tool_name, args))


# --- client --------------------------------------------------------------------


def test_call_carries_arguments_and_pictures(isaac):
    answer, blob = session.call("frame", mode="depth")
    assert answer["success"] and answer["mode"] == "depth"
    assert blob == JPEG
    assert isaac[-1] == ("frame", {"mode": "depth"})


def test_worker_refuses_a_wrong_token(isaac):
    info = {**session._info(), "token": "guess"}
    assert session.exchange(info, "status", {}, 5)[0]["error"] == "wrong token"
    assert isaac == []


def test_refusal_is_a_failure_with_its_reason(isaac):
    answer, _ = session.call("robot_move", joints={"tail": 1})
    assert answer["success"] is False
    assert answer["error_type"] == "refused" and "tail" in answer["error"]


def test_no_session_says_how_to_start_one(jobs):
    answer, blob = session.call("play")
    assert answer["error_type"] == "no_session" and "session_start" in answer["error"]
    assert blob == b""
    assert session.status()["state"] == "off"


def test_vanished_worker_is_reported_as_crashed_with_the_reason(jobs):
    info = {"pid": 4_000_000, "port": 9, "token": "x", "started": time.time()}
    (session.folder() / "session.json").write_text(json.dumps(info))
    (session.folder() / "error.txt").write_text("Traceback\nRuntimeError: no RTX card")
    now = session.status()
    assert now["state"] == "crashed" and now["error"] == "RuntimeError: no RTX card"
    assert not (session.folder() / "session.json").exists()


def test_booting_worker_answers_starting(isaac, monkeypatch):
    info = session._info()
    booting = worker.Bridge("secret-token")
    (session.folder() / "session.json").write_text(json.dumps({**info, "port": booting.port}))
    assert session.status()["state"] == "starting"
    assert session.call("play")[0]["error_type"] == "starting"
    booting.server.close()


# --- starting ------------------------------------------------------------------


@pytest.fixture
def launches(jobs, monkeypatch):
    seen = []
    monkeypatch.setattr(srv, "_find_isaac_python", lambda: jobs / "python.exe")
    monkeypatch.setattr(srv, "_eula_accepted", lambda: True)
    monkeypatch.setattr(gpu, "guard", lambda need: None)
    monkeypatch.setattr(session.subprocess, "Popen", lambda cmd, **kw: seen.append((cmd, kw)))
    return seen


def test_start_launches_once(launches):
    assert session.start()["state"] == "starting"
    assert session.start()["state"] == "starting"
    assert len(launches) == 1
    command, options = launches[0]
    assert command[1].endswith("worker.py")
    assert len(options["env"]["ISAAC_MCP_SESSION_TOKEN"]) > 30
    assert options["env"]["ISAAC_MCP_SESSION_TOKEN"] not in " ".join(command)


def test_start_respects_license_and_gpu(launches, monkeypatch):
    monkeypatch.setattr(gpu, "guard", lambda need: {"memory_free_mib": 700, "need_mib": need})
    busy = session.start(min_free_mib=9000)
    assert busy["error_type"] == "gpu_busy" and "700" in busy["error"]
    monkeypatch.setattr(srv, "_eula_accepted", lambda: False)
    assert session.start()["error_type"] == "license_not_accepted"
    assert launches == []


# --- tools ---------------------------------------------------------------------


def test_every_session_tool_reaches_a_real_worker_command(isaac):
    """A tool that asks for a command the worker lacks would always fail."""
    needs = {
        "stage_open": {"scene": "a.usda"},
        "stage_save": {"name": "mine"},
        "prim_info": {"path": "/World/A"},
        "add_object": {"name": "A"},
        "add_model": {"model": "a.usda", "name": "A"},
        "prim_delete": {"path": "/World/A"},
        "prim_move": {"path": "/World/A", "position": [0, 0, 1]},
        "prim_color": {"path": "/World/A", "color": [1, 0, 0]},
        "push": {"path": "/World/A", "impulse": [1, 0, 0]},
        "raycast": {"origin": [0, 0, 1], "direction": [0, 0, -1]},
        "robot_move": {"joints": {"a": 1}},
        "robot_drive": {"joints": {"a": 1}},
        "robot_teleport": {"joints": {"a": 1}},
    }
    plain = """session_play session_pause session_step session_reset stage_new stage_tree
        asset_browse set_gravity robot_state robot_stop camera_look camera_image camera_depth
        record_start record_stop""".split()
    for name in [*needs, *plain]:
        tool(name, **needs.get(name, {}))
        command = isaac[-1][0]
        assert hasattr(worker.Session, f"cmd_{command}"), f"{name} asks for '{command}'"
    assert len(isaac) == len(needs) + len(plain)


def test_camera_image_returns_a_picture(isaac):
    result = tool("camera_image")
    image = next(c for c in result.content if c.type == "image")
    assert image.mimeType == "image/jpeg"
    import base64

    assert base64.b64decode(image.data) == JPEG


def test_stage_save_goes_to_the_depot_and_never_overwrites(isaac, jobs):
    first = tool("stage_save", name="mine").structured_content
    assert first["success"] and "mine" in srv._load_depot()
    assert tool("stage_save", name="mine").structured_content["success"] is False
    assert tool("stage_save", name="../evil").structured_content["success"] is False


def test_depot_names_become_paths(isaac, jobs):
    srv._save_depot({"room": {"path": "C:/x/room.usda"}})
    tool("stage_open", scene="room")
    assert isaac[-1][1]["path"] == "C:/x/room.usda"


# --- API -----------------------------------------------------------------------


@pytest.fixture
def web():
    from web_sota.backend.server import app

    return TestClient(app)


def test_api_passes_commands_and_pictures(isaac, web):
    assert web.get("/api/session").json()["state"] == "playing"
    assert web.post("/api/session/do/robot_move", json={"joints": {"a": 1}}).json()["success"]
    assert isaac[-1] == ("robot_move", {"joints": {"a": 1}})
    shot = web.get("/api/session/frame.jpg")
    assert shot.content == JPEG and shot.headers["content-type"] == "image/jpeg"


def test_api_keeps_file_paths_away_from_the_browser(isaac, web):
    before = len(isaac)
    for command in ("stage_open", "stage_save", "add_model", "shutdown", "nonsense"):
        assert web.post(f"/api/session/do/{command}", json={"path": "C:/x"}).status_code == 404
    assert web.post("/api/session/open", json={"scene": "C:/Windows/x.usd"}).status_code == 404
    assert web.post("/api/session/add_model", json={"model": "C:/x.usd"}).status_code == 404
    assert len(isaac) == before


def test_api_allows_only_commands_the_worker_has():
    from web_sota.backend.routes.session import COMMANDS

    missing = [c for c in COMMANDS if not hasattr(worker.Session, f"cmd_{c}")]
    assert missing == []


def test_gpu_status_explains_a_model_that_is_still_loading(monkeypatch):
    llama = {"pid": 5, "name": "llama-server.exe", "memory_mib": 18864, "command": "ollama"}
    monkeypatch.setattr(gpu, "_run", lambda cmd, timeout=10.0: "RTX 4090, 9, 23000, 24564, 50\n")
    monkeypatch.setattr(gpu, "_raw_holders", lambda: [llama])
    monkeypatch.setattr(gpu, "_ollama_loaded", lambda: [])
    monkeypatch.setattr(gpu, "_lmstudio_loaded", lambda: [])
    assert "18864 MiB" in gpu.status()["note"]


def test_a_failing_process_check_does_not_mean_gone(monkeypatch):
    """Once, a slow PowerShell made stop() say "nothing was running" beside a live Isaac."""
    me = {"pid": os.getpid()}
    monkeypatch.setattr(process, "command_line", lambda pid: "")
    assert session._alive(me) is True
    monkeypatch.setattr(process, "command_line", lambda pid: "notepad.exe")
    assert session._alive(me) is False


def test_an_ended_process_is_gone():
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    assert process.exists(os.getpid())
    ended.wait(20)
    assert not process.exists(ended.pid)
