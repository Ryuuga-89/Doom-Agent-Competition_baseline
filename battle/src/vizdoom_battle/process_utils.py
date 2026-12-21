"""同期PoCとMatch Workerが共有するLinuxプロセス管理。"""

import os
from pathlib import Path
import time


def terminate_worker(*_) -> None:
    raise SystemExit(143)


def group_engines(group: int) -> dict[int, str]:
    """初期化途中でも、自分のプロセスグループからEngineのIPC識別子を得る。"""
    engines = {}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            if os.getpgid(int(entry.name)) != group:
                continue
            arguments = (entry / 'cmdline').read_bytes().decode().split('\0')
            if '+viz_instance_id' in arguments:
                engines[int(entry.name)] = arguments[arguments.index('+viz_instance_id') + 1]
        except (OSError, ValueError):
            continue
    return engines


def wait_for_engines(groups: list[int], timeout: float = 1.) -> dict[int, str]:
    """SIGKILL送信と実際の終了の間を期限付きで待ち、残存を正直に返す。"""
    deadline = time.monotonic() + timeout
    while True:
        remaining = {pid: instance for group in groups for pid, instance in group_engines(group).items()}
        if not remaining or time.monotonic() >= deadline:
            return remaining
        time.sleep(min(.01, max(0, deadline - time.monotonic())))


def set_parent_death_signal(parent_pid: int) -> None:
    """Linux: even SIGKILL of the owning worker must not orphan a host GUI."""
    import ctypes
    import signal
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'PR_SET_PDEATHSIG failed')
    # Cover parent death between fork/exec and prctl.
    if os.getppid() != parent_pid:
        raise SystemExit(1)
