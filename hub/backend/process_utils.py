"""Cross-platform child process-tree termination helpers."""
from __future__ import annotations

import os
import subprocess
import sys
import time


def _kill_pid_tree_psutil(pid: int) -> None:
    try:
        import psutil
    except Exception:
        return
    try:
        parent = psutil.Process(pid)
    except psutil.Error:
        return
    try:
        children = parent.children(recursive=True)
    except psutil.Error:
        children = []
    for proc in children + [parent]:
        try:
            proc.terminate()
        except psutil.Error:
            pass
    gone, alive = psutil.wait_procs(children + [parent], timeout=0.8)
    for proc in alive:
        try:
            proc.kill()
        except psutil.Error:
            pass


def kill_process_tree(pid: int) -> None:
    """Force-kill a child process and all of its descendants.

    Windows uses ``taskkill /PID <pid> /T /F`` plus a psutil fallback sweep.
    POSIX signals the process group when available. Never targets our own pid.
    """
    if not pid or pid == os.getpid():
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
        _kill_pid_tree_psutil(pid)
    else:
        try:
            os.killpg(os.getpgid(pid), 9)
        except Exception:
            pass
        _kill_pid_tree_psutil(pid)
        try:
            os.kill(pid, 9)
        except Exception:
            pass
