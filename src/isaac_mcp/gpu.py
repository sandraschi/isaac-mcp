"""The GPU kicker-outer: who holds the card, and clearing it for Isaac Sim.

Isaac Sim renders and simulates on the GPU and wants most of a 24 GB card. Other programs
on the same card (loaded Ollama or LM Studio models above all) take memory a simulation
then cannot have, and Isaac crashes or crawls. This module lists the holders and frees
what the user chooses.

Rules that do not bend:
- Nothing is ended unless its pid is named, holds GPU memory right now, and is an ordinary
  app. System processes, this server and its Isaac worker are refused.
- Ollama and LM Studio are never ended: their models are unloaded and the apps keep running.

Adapted from mujoco-mcp's gpu.py (same fleet pattern), with LM Studio and a memory target.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

_WINDOWS = sys.platform == "win32"
_OLLAMA_URL = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")
# Holders below this are desktop noise (every window holds a few MiB).
_MIN_HOLDER_MIB = 100
_SETTLE_SECONDS = 1.5
# What a small headless Isaac Sim scene needs free to start without swapping (MiB).
DEFAULT_NEED_MIB = 8000

_CARD_QUERY = "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu"

# One PowerShell call: nvidia-smi cannot report per-process memory under Windows' driver
# model, the performance counters can.
_WINDOWS_HOLDERS = r"""
$mem = @{}
$samples = (Get-Counter '\GPU Process Memory(*)\Dedicated Usage' -ErrorAction SilentlyContinue).CounterSamples
foreach ($s in $samples) {
  if ($s.InstanceName -match 'pid_(\d+)_') { $mem[[int]$Matches[1]] += $s.CookedValue }
}
$procs = @{}
Get-CimInstance Win32_Process | ForEach-Object { $procs[[int]$_.ProcessId] = $_ }
$out = foreach ($id in $mem.Keys) {
  if ($mem[$id] -ge 50MB) {
    $p = $procs[$id]
    [pscustomobject]@{ pid = $id; name = $p.Name; bytes = [long]$mem[$id]; command = $p.CommandLine }
  }
}
ConvertTo-Json -Compress -InputObject @($out)
"""

_SYSTEM_NAMES = {
    "dwm",
    "csrss",
    "explorer",
    "system",
    "winlogon",
    "shellhost",
    "searchhost",
    "startmenuexperiencehost",
    "shellexperiencehost",
    "textinputhost",
    "xorg",
    "xwayland",
    "gnome-shell",
}


def _run(cmd: list[str], timeout: float = 10.0) -> str:
    # A packaged backend has no console, so without the flag Windows opens a window per call.
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def _number(text: str) -> int | None:
    match = re.search(r"-?\d+", text)
    return int(match.group()) if match else None


def parse_card(text: str) -> dict | None:
    """The first card of nvidia-smi's csv answer to ``_CARD_QUERY``."""
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 5 and _number(parts[3]):
            return {
                "name": parts[0],
                "utilization": _number(parts[1]),
                "memory_used_mib": _number(parts[2]),
                "memory_total_mib": _number(parts[3]),
                "temperature": _number(parts[4]),
            }
    return None


def _own_pids() -> set[int]:
    """This server and what it started (Isaac workers, sim runners)."""
    pids = {os.getpid(), os.getppid()}
    try:
        from isaac_mcp import server

        for job in server._jobs.values():
            proc = job.get("process") if isinstance(job, dict) else None
            if proc is not None and getattr(proc, "pid", None):
                pids.add(proc.pid)
    except Exception:
        pass
    return pids


def _command_of(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return ""


def _raw_holders() -> list[dict]:
    """pid, name, MiB and command line of each process holding GPU memory."""
    if _WINDOWS:
        rows = json.loads(
            _run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_HOLDERS],
                20.0,
            )
            or "[]"
        )
        return [
            {
                "pid": int(r["pid"]),
                "name": r.get("name") or "",
                "memory_mib": int(r.get("bytes") or 0) // 2**20,
                "command": r.get("command") or "",
            }
            for r in rows
        ]
    rows = []
    text = _run(
        ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader"]
    )
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3 or _number(parts[0]) is None:
            continue
        pid = _number(parts[0]) or 0
        rows.append(
            {
                "pid": pid,
                "name": os.path.basename(parts[1]),
                "memory_mib": _number(parts[2]) or 0,
                "command": _command_of(pid),
            }
        )
    return rows


def describe(raw: dict, own: set[int]) -> dict:
    """Classify one holder: what it is and whether the user may end it."""
    stem = re.sub(r"\.exe$", "", raw["name"], flags=re.IGNORECASE)
    low = stem.lower()
    command = raw["command"]
    command_low = command.lower()
    label = stem
    if low.startswith("python"):
        repo = re.search(r"[\\/]repos[\\/]([^\\/]+)[\\/]", command)
        if repo:
            label = f"{repo.group(1)} (python)"
    # The venv launcher starts Isaac as a child, and jobs outlive a server restart, so our
    # own simulations are also recognised by the script they run.
    if raw["pid"] in own or re.search(
        r"isaac_mcp[\\/](_sim_runner|session[\\/]worker)\.py", command
    ):
        kind, why = "isaac", "part of this Isaac server"
    elif "lm studio" in command_low or "lmstudio" in command_low or low == "lm studio":
        kind, why = "lmstudio", "unload its models instead"
    elif low in ("llama-server", "ollama_llama_server") or "ollama" in low:
        kind, why = "ollama", "unload its models instead"
    elif low in _SYSTEM_NAMES or re.match(r'^"?[a-z]:\\windows\\', command, re.IGNORECASE):
        kind, why = "system", "a system process"
    else:
        kind, why = "app", ""
    return {
        "pid": raw["pid"],
        "name": raw["name"],
        "label": label,
        "memory_mib": raw["memory_mib"],
        "kind": kind,
        "can_end": kind == "app",
        "why_not": why,
        "command": command[:300],
    }


# --- Ollama -----------------------------------------------------------------


def _ollama_loaded() -> list[dict]:
    try:
        answer = httpx.get(f"{_OLLAMA_URL}/api/ps", timeout=2.0)
        return list(answer.json().get("models") or [])
    except Exception:
        return []


def _ollama_unload(name: str) -> bool:
    """Ollama drops a model at once when asked to keep it for 0 seconds."""
    try:
        answer = httpx.post(
            f"{_OLLAMA_URL}/api/generate", json={"model": name, "keep_alive": 0}, timeout=15.0
        )
        return answer.status_code == 200
    except Exception:
        return False


# --- LM Studio ----------------------------------------------------------------


def _lms() -> str | None:
    """LM Studio's command line tool, if installed."""
    env = os.environ.get("LMS_PATH")
    if env and Path(env).exists():
        return env
    candidate = Path.home() / ".lmstudio" / "bin" / ("lms.exe" if _WINDOWS else "lms")
    return str(candidate) if candidate.exists() else None


def _lmstudio_loaded() -> list[dict]:
    lms = _lms()
    if not lms:
        return []
    try:
        rows = json.loads(_run([lms, "ps", "--json"], 10.0) or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)]


def _lmstudio_unload_all() -> bool:
    lms = _lms()
    if not lms:
        return False
    try:
        _run([lms, "unload", "--all"], 30.0)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# --- Status and freeing -----------------------------------------------------


def card(need_mib: int = DEFAULT_NEED_MIB) -> dict:
    """Just the card's memory, from one cheap nvidia-smi call (for a polled status chip)."""
    try:
        info = parse_card(_run(["nvidia-smi", _CARD_QUERY, "--format=csv,noheader,nounits"]))
    except (OSError, subprocess.SubprocessError):
        info = None
    if info is None:
        return {"available": False, "need_mib": need_mib, "fits": False}
    free_mib = info["memory_total_mib"] - info["memory_used_mib"]
    return {
        "available": True,
        **info,
        "memory_free_mib": free_mib,
        "need_mib": need_mib,
        "fits": free_mib >= need_mib,
    }


def status(need_mib: int = DEFAULT_NEED_MIB) -> dict:
    """The card, what holds its memory (largest first) and the loaded local models.

    ``fits`` says whether ``need_mib`` is free right now; ``reclaimable_mib`` is what
    unloading every listed model would give back.
    """
    try:
        card = parse_card(_run(["nvidia-smi", _CARD_QUERY, "--format=csv,noheader,nounits"]))
    except (OSError, subprocess.SubprocessError):
        card = None
    if card is None:
        return {
            "available": False,
            "note": "No NVIDIA GPU found (nvidia-smi did not answer).",
            "holders": [],
            "ollama_models": [],
            "lmstudio_models": [],
            "need_mib": need_mib,
            "fits": False,
        }
    note = ""
    try:
        raw = _raw_holders()
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raw, note = [], f"The processes on the GPU could not be listed: {e}"
    own = _own_pids()
    holders = sorted(
        (describe(r, own) for r in raw if r["memory_mib"] >= _MIN_HOLDER_MIB),
        key=lambda h: -h["memory_mib"],
    )
    ollama_models = [
        {
            "name": m.get("name", ""),
            "vram_mib": int(m.get("size_vram") or 0) // 2**20,
            # When Ollama will drop it by itself; a far-off time means something uses it.
            "expires_at": m.get("expires_at", ""),
        }
        for m in _ollama_loaded()
    ]
    lmstudio_models = [
        {
            "name": m.get("identifier") or m.get("modelKey") or m.get("path") or "",
            "vram_mib": int(m.get("sizeBytes") or 0) // 2**20,
        }
        for m in _lmstudio_loaded()
    ]
    # While Ollama is still loading a model it does not list it, but its server process
    # already holds the memory. Saying "nothing to unload" then would be wrong.
    loading = [h for h in holders if h["kind"] == "ollama" and h["memory_mib"] > 1000]
    if loading and not ollama_models:
        held = sum(h["memory_mib"] for h in loading)
        note = (note + " " if note else "") + (
            f"Ollama is loading or running a model that it does not list yet ({held} MiB). "
            "It can be unloaded once it is listed; look again in a moment."
        )
    free_mib = card["memory_total_mib"] - card["memory_used_mib"]
    reclaimable = sum(m["vram_mib"] for m in ollama_models + lmstudio_models)
    return {
        "available": True,
        **card,
        "memory_free_mib": free_mib,
        "need_mib": need_mib,
        "fits": free_mib >= need_mib,
        "reclaimable_mib": reclaimable,
        "fits_after_unload": free_mib + reclaimable >= need_mib,
        "holders": holders,
        "ollama_models": ollama_models,
        "lmstudio_models": lmstudio_models,
        "note": note,
    }


def _end(pid: int) -> None:
    if _WINDOWS:
        _run(["taskkill", "/PID", str(pid), "/T", "/F"])
    else:
        os.kill(pid, signal.SIGTERM)


def free(
    unload_models: bool = True,
    end_pids: list[int] | None = None,
    need_mib: int = DEFAULT_NEED_MIB,
) -> dict:
    """Unload local LLM models and end the named processes; report memory before and after."""
    before = status(need_mib)
    if not before["available"]:
        return {"success": False, "error": before["note"], "before": before, "after": before}
    unloaded, failed, ended, refused = [], [], [], []
    if unload_models:
        for model in before["ollama_models"]:
            name = f"ollama:{model['name']}"
            (unloaded if _ollama_unload(model["name"]) else failed).append(name)
        if before["lmstudio_models"]:
            names = [f"lmstudio:{m['name']}" for m in before["lmstudio_models"]]
            (unloaded if _lmstudio_unload_all() else failed).extend(names)
    holders = {h["pid"]: h for h in before["holders"]}
    for pid in end_pids or []:
        holder = holders.get(int(pid))
        if holder is None:
            refused.append({"pid": pid, "reason": "not holding GPU memory right now"})
        elif not holder["can_end"]:
            refused.append({"pid": pid, "reason": holder["why_not"]})
        else:
            try:
                _end(int(pid))
                ended.append(int(pid))
            except (OSError, subprocess.SubprocessError) as e:
                refused.append({"pid": pid, "reason": f"could not be ended: {e}"})
    if unloaded or ended:
        time.sleep(_SETTLE_SECONDS)
    after = status(need_mib)
    return {
        "success": not failed and not refused,
        "unloaded": unloaded,
        "unload_failed": failed,
        "ended": ended,
        "refused": refused,
        "freed_mib": (before["memory_used_mib"] - after["memory_used_mib"])
        if after["available"]
        else 0,
        "fits": bool(after.get("fits")),
        "before": before,
        "after": after,
    }


def guard(min_free_mib: int) -> dict | None:
    """None when ``min_free_mib`` is free (or there is no way to tell); else why not.

    A missing nvidia-smi is not a refusal: Isaac's own start-up reports that better.
    """
    if min_free_mib <= 0:
        return None
    now = status(min_free_mib)
    if not now["available"] or now["fits"]:
        return None
    top = [
        {"pid": h["pid"], "label": h["label"], "memory_mib": h["memory_mib"], "kind": h["kind"]}
        for h in now["holders"][:6]
    ]
    return {
        "memory_free_mib": now["memory_free_mib"],
        "need_mib": min_free_mib,
        "reclaimable_mib": now["reclaimable_mib"],
        "fits_after_unload": now["fits_after_unload"],
        "holders": top,
        "ollama_models": now["ollama_models"],
        "lmstudio_models": now["lmstudio_models"],
    }
