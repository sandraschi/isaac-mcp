"""The GPU kicker-outer: listing holders, freeing memory, and the start guard.

Nothing here touches the real card or ends a real process: nvidia-smi, the process list,
Ollama, LM Studio and taskkill are all replaced.
"""

from __future__ import annotations

import pytest

from isaac_mcp import gpu

CARD_CSV = "NVIDIA GeForce RTX 4090, 12, 20000, 24564, 51\n"


def _raw(pid: int, name: str, mib: int, command: str = "") -> dict:
    return {"pid": pid, "name": name, "memory_mib": mib, "command": command}


HOLDERS = [
    _raw(10, "dwm.exe", 900, r"C:\Windows\System32\dwm.exe"),
    _raw(
        20, "llama-server.exe", 9500, r"C:\Users\x\AppData\Local\Programs\Ollama\llama-server.exe"
    ),
    _raw(30, "LM Studio.exe", 4000, r"C:\Program Files\LM Studio\LM Studio.exe"),
    _raw(40, "blender.exe", 3000, r"C:\Program Files\Blender\blender.exe"),
    _raw(50, "python.exe", 2500, r"C:\py\python.exe D:\Dev\repos\isaac-mcp\src\x.py"),
    _raw(60, "notepad.exe", 5, r"C:\apps\notepad.exe"),
]


@pytest.fixture
def card(monkeypatch):
    """A 24 GB card with 20 GB in use, and a recorder for what gets unloaded or ended."""
    seen = {"ended": [], "ollama_unloaded": [], "lmstudio_unloaded": 0, "used": 20000}

    def fake_run(cmd, timeout=10.0):
        if cmd[0] == "nvidia-smi":
            return f"NVIDIA GeForce RTX 4090, 12, {seen['used']}, 24564, 51\n"
        raise AssertionError(f"unexpected command: {cmd}")

    def end(pid):
        seen["ended"].append(pid)
        seen["used"] -= 3000

    def ollama_unload(name):
        seen["ollama_unloaded"].append(name)
        seen["used"] -= 9500
        return True

    def lmstudio_unload_all():
        seen["lmstudio_unloaded"] += 1
        seen["used"] -= 4000
        return True

    monkeypatch.setattr(gpu, "_run", fake_run)
    monkeypatch.setattr(gpu, "_raw_holders", lambda: list(HOLDERS))
    monkeypatch.setattr(gpu, "_own_pids", lambda: {50})
    monkeypatch.setattr(
        gpu,
        "_ollama_loaded",
        lambda: [
            {"name": "qwen:27b", "size_vram": 9500 * 2**20, "expires_at": "2026-12-24T15:00:00Z"}
        ],
    )
    monkeypatch.setattr(
        gpu, "_lmstudio_loaded", lambda: [{"identifier": "gemma-12b", "sizeBytes": 4000 * 2**20}]
    )
    monkeypatch.setattr(gpu, "_end", end)
    monkeypatch.setattr(gpu, "_ollama_unload", ollama_unload)
    monkeypatch.setattr(gpu, "_lmstudio_unload_all", lmstudio_unload_all)
    monkeypatch.setattr(gpu, "_SETTLE_SECONDS", 0)
    return seen


def test_parse_card():
    parsed = gpu.parse_card(CARD_CSV)
    assert parsed == {
        "name": "NVIDIA GeForce RTX 4090",
        "utilization": 12,
        "memory_used_mib": 20000,
        "memory_total_mib": 24564,
        "temperature": 51,
    }
    assert gpu.parse_card("no gpu here") is None


def test_holders_are_classified(card):
    report = gpu.status()
    by_pid = {h["pid"]: h for h in report["holders"]}
    assert 60 not in by_pid, "desktop noise under 100 MiB is left out"
    assert by_pid[10]["kind"] == "system" and not by_pid[10]["can_end"]
    assert by_pid[20]["kind"] == "ollama" and not by_pid[20]["can_end"]
    assert by_pid[30]["kind"] == "lmstudio" and not by_pid[30]["can_end"]
    assert by_pid[40]["kind"] == "app" and by_pid[40]["can_end"]
    assert by_pid[50]["kind"] == "isaac" and not by_pid[50]["can_end"]
    assert [h["pid"] for h in report["holders"]][0] == 20, "largest holder first"


def test_status_says_whether_isaac_fits(card):
    report = gpu.status(need_mib=8000)
    assert report["memory_free_mib"] == 4564
    assert report["fits"] is False
    assert report["reclaimable_mib"] == 13500
    assert report["fits_after_unload"] is True
    assert report["ollama_models"][0]["expires_at"] == "2026-12-24T15:00:00Z"
    assert gpu.status(need_mib=4000)["fits"] is True


def test_free_unloads_models_and_keeps_the_apps_running(card):
    report = gpu.free(unload_models=True, need_mib=8000)
    assert report["success"] is True
    assert report["unloaded"] == ["ollama:qwen:27b", "lmstudio:gemma-12b"]
    assert card["ollama_unloaded"] == ["qwen:27b"] and card["lmstudio_unloaded"] == 1
    assert card["ended"] == [], "unloading must never end a process"
    assert report["freed_mib"] == 13500
    assert report["fits"] is True


def test_free_ends_only_the_app_that_was_named(card):
    report = gpu.free(unload_models=False, end_pids=[40])
    assert report["ended"] == [40]
    assert card["ended"] == [40]
    assert card["ollama_unloaded"] == [] and card["lmstudio_unloaded"] == 0


@pytest.mark.parametrize(
    ("pid", "reason"),
    [
        (10, "a system process"),
        (20, "unload its models instead"),
        (30, "unload its models instead"),
        (50, "part of this Isaac server"),
        (60, "not holding GPU memory right now"),
        (999, "not holding GPU memory right now"),
    ],
)
def test_free_refuses_what_must_not_be_ended(card, pid, reason):
    report = gpu.free(unload_models=False, end_pids=[pid])
    assert card["ended"] == []
    assert report["success"] is False
    assert report["refused"] == [{"pid": pid, "reason": reason}]


def test_no_gpu_is_reported_not_faked(monkeypatch):
    def no_smi(cmd, timeout=10.0):
        raise FileNotFoundError("nvidia-smi")

    monkeypatch.setattr(gpu, "_run", no_smi)
    report = gpu.status()
    assert report["available"] is False and report["fits"] is False
    assert gpu.free()["success"] is False
    assert gpu.card()["available"] is False
    assert gpu.guard(8000) is None, "no card to measure: Isaac's own start-up reports that"


def test_guard(card):
    assert gpu.guard(0) is None
    assert gpu.guard(4000) is None
    busy = gpu.guard(8000)
    assert busy["memory_free_mib"] == 4564 and busy["need_mib"] == 8000
    assert busy["fits_after_unload"] is True
    assert busy["holders"][0]["pid"] == 20


def test_card_is_one_cheap_call(card, monkeypatch):
    def boom():
        raise AssertionError("the chip must not list processes")

    monkeypatch.setattr(gpu, "_raw_holders", boom)
    light = gpu.card(8000)
    assert light["available"] is True and light["memory_free_mib"] == 4564
    assert light["fits"] is False


def test_start_sim_is_refused_on_a_full_card(card, tmp_path, monkeypatch):
    import isaac_mcp.server as srv

    monkeypatch.setattr(srv, "_load_depot", lambda: {"room": {"path": str(tmp_path / "r.usda")}})
    monkeypatch.setattr(srv, "JOBS_DIR", tmp_path / "jobs")
    (tmp_path / "jobs").mkdir()

    res = srv.start_sim(scene_name="room")
    assert res["success"] is False
    assert res["error_type"] == "gpu_busy"
    assert "free_gpu()" in res["message"]
    assert res["gpu"]["need_mib"] == 8000
    assert not any((tmp_path / "jobs").iterdir()), "no job may be created"


def test_gpu_tools_are_registered_with_honest_annotations():
    import asyncio

    from isaac_mcp.server import mcp

    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert tools["gpu_status"].annotations.readOnlyHint is True
    assert tools["free_gpu"].annotations.destructiveHint is True


def test_gpu_tools_shape(card):
    from isaac_mcp.server import free_gpu, gpu_status

    status = gpu_status(need_mib=8000)
    assert status["success"] is True and "NOT enough" in status["message"]
    freed = free_gpu(unload_models=True, need_mib=8000)
    assert freed["success"] is True and "Enough" in freed["message"]


def test_isaac_started_before_a_server_restart_is_still_ours():
    command = r"C:\py\python.exe D:\x\src\isaac_mcp\_sim_runner.py --job-id abc"
    holder = gpu.describe(_raw(70, "python.exe", 5000, command), own=set())
    assert holder["kind"] == "isaac" and holder["can_end"] is False
