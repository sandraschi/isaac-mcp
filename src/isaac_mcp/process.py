"""Is a process still there, and which one is it? Shared by the session and the jobs.

``exists`` asks the system directly. ``command_line`` goes through PowerShell on Windows and
can fail; callers must treat its "" as "unknown", never as "gone".
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def command_line(pid: int) -> str:
    """The process's command line, or "" when it cannot be found out."""
    if sys.platform == "win32":
        query = f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}").CommandLine'
        try:
            return subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", query],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
    try:
        return Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " ")
    except OSError:
        return ""


def exists(pid: int) -> bool:
    """Whether a process with this number is running at all."""
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    import ctypes

    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    synchronize, access_denied, still_running = 0x00100000, 5, 0x102
    handle = kernel.OpenProcess(synchronize, False, pid)
    if not handle:
        return kernel.GetLastError() == access_denied
    try:
        return kernel.WaitForSingleObject(handle, 0) == still_running
    finally:
        kernel.CloseHandle(handle)
