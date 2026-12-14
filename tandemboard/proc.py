"""Checking and stopping agent processes the same way on Linux, macOS and Windows.

A run stores its pid together with the process start time (`started`), an opaque token: if the pid has been
reused by another process since, the tokens differ and the run's process counts as gone.

Never use `os.kill(pid, 0)` to check a pid: on Windows `os.kill` with any signal other than CTRL_C/CTRL_BREAK
terminates the process.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WINDOWS = os.name == 'nt'


# ---------- Windows ----------

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    # mypy checks on Linux, where ctypes has no Windows names
    _k32: Any = ctypes.WinDLL('kernel32', use_last_error=True)  # type: ignore[attr-defined]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
    _QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    _SYNCHRONIZE = 0x00100000
    _ACCESS_DENIED = 5
    _WAIT_TIMEOUT = 0x102


def _win_alive(pid: int) -> bool:
    handle = _k32.OpenProcess(_QUERY | _SYNCHRONIZE, False, pid)
    if not handle:
        error: int = ctypes.get_last_error()  # type: ignore[attr-defined]
        return error == _ACCESS_DENIED  # exists, but belongs to someone else
    try:
        return bool(_k32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT)
    finally:
        _k32.CloseHandle(handle)


def _win_start_time(pid: int) -> str:
    handle = _k32.OpenProcess(_QUERY, False, pid)
    if not handle:
        return ''
    try:
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not _k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return ''
        return str(times[0].value)  # creation time, 100 ns since 1601
    finally:
        _k32.CloseHandle(handle)


# ---------- Unix ----------


def _unix_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, but belongs to another user
    except (OSError, ValueError, OverflowError):
        return False
    return True


def _linux_start_time(pid: int) -> str:
    try:
        stat = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''
    fields = stat.rpartition(')')[2].split()  # the name in parentheses may contain spaces
    return fields[19] if len(fields) > 19 else ''  # field 22: start time in clock ticks after boot


def _mac_start_time(pid: int) -> str:
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
    buf = ctypes.create_string_buffer(1024)  # struct kinfo_proc is 648 bytes
    size = ctypes.c_size_t(len(buf))
    if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0 or size.value < 16:
        return ''
    # kinfo_proc starts with extern_proc, which starts with p_starttime (struct timeval: 8-byte sec, 4-byte usec)
    sec = int.from_bytes(buf.raw[0:8], sys.byteorder)
    usec = int.from_bytes(buf.raw[8:12], sys.byteorder)
    return f'{sec}.{usec:06d}' if sec else ''


def _ps_start_time(pid: int) -> str:
    try:
        out = subprocess.run(
            ['ps', '-o', 'lstart=', '-p', str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={**os.environ, 'LC_ALL': 'C'},
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    return ' '.join(out.stdout.split())


# ---------- public ----------


def start_time(pid: int | None) -> str:
    """An opaque token for when the process started, '' if unknown. Equal tokens mean the same process."""
    if not pid or pid < 0:
        return ''
    try:
        if WINDOWS:
            return _win_start_time(pid)
        if sys.platform.startswith('linux'):
            return _linux_start_time(pid)
        if sys.platform == 'darwin':
            return _mac_start_time(pid)
        return _ps_start_time(pid)
    except (OSError, ValueError, AttributeError):
        return ''


def alive(pid: int | None, started: str = '') -> bool:
    """Is the process running? With `started`, a process that reused the pid does not count."""
    if not pid or pid < 0:
        return False
    if not (_win_alive(pid) if WINDOWS else _unix_alive(pid)):
        return False
    if started:
        now = start_time(pid)
        if now and now != started:
            return False  # the pid belongs to another process now
    return True


def terminate_tree(pid: int | None, started: str = '', force: bool = False) -> bool:
    """Stop the process and the processes it started. Returns False if there was nothing to stop.

    Unix: SIGTERM (SIGKILL with `force`) to the process group if the process leads one (background runs start a new
    session), otherwise to the process; `tandem run --attach` stops its agent on SIGTERM.
    Windows: `taskkill /T /F` ends the whole tree (there is no SIGTERM for console programs)."""
    if not alive(pid, started):
        return False
    assert pid
    if WINDOWS:
        try:
            subprocess.run(
                ['taskkill', '/PID', str(pid), '/T', '/F'],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return True
    sig = signal.SIGKILL if force else signal.SIGTERM
    with contextlib.suppress(OSError):
        if os.getpgid(pid) == pid:
            os.killpg(pid, sig)
            return True
    try:
        os.kill(pid, sig)
    except OSError:
        return False
    return True


def wait_gone(pid: int | None, started: str = '', timeout: float = 5.0) -> bool:
    """Wait until the process has ended. For a process that is not our child (our own children: `Popen.wait`)."""
    deadline = time.monotonic() + timeout
    while alive(pid, started):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True
