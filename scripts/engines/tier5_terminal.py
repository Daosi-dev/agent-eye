"""Tier 5: Managed Terminal Execution & Safe File Operations.

Provides:
- ``TerminalManager``: thread-safe managed command execution with bounded
  stdout/stderr capture, sync and background modes, paged output polling,
  timeout enforcement, and full process-tree cancellation (Windows Job Object
  with ``taskkill /T /F`` fallback; POSIX process groups with SIGTERM -> SIGKILL).
- Safe file operations (``file_read``, ``file_write``, ``file_copy``,
  ``file_move``, ``file_list``) enforcing null-byte rejection, path-traversal
  confinement, symlink/junction blocking, atomic temp+replace writes, and
  explicit overwrite opt-in.

Pure Python 3.10+ stdlib + ``ctypes`` only; imports and runs cleanly on both
Windows and POSIX platforms.
"""

from __future__ import annotations

from collections import OrderedDict
import ctypes
from dataclasses import dataclass, field
import errno
import hashlib
import os
from pathlib import Path
import shlex
import signal
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any
import uuid

TIER_NAME = "tier5_terminal"

DEFAULT_TIMEOUT_S = 60.0
DEFAULT_MAX_OUTPUT_BYTES = 2_000_000
DEFAULT_MAX_OPERATIONS = 200
DEFAULT_STATUS_LIMIT = 6_000
DEFAULT_READ_LIMIT = 65_536
DEFAULT_LIST_LIMIT = 200
_KILL_GRACE_S = 0.5
_STREAM_CHUNK_BYTES = 8_192
_FILE_CHUNK_BYTES = 65_536
_MAX_STATUS_LIMIT = 200_000
_MAX_READ_LIMIT = 1_000_000
_MAX_LIST_LIMIT = 10_000

_IS_WINDOWS = os.name == "nt"

# ---------------------------------------------------------------------------
# Optional Windows Job Object support (ctypes, guarded for non-Windows)
# ---------------------------------------------------------------------------

if _IS_WINDOWS:
    from ctypes import wintypes

    _CREATE_NEW_PROCESS_GROUP = 0x00000200
    _CREATE_NO_WINDOW = 0x08000000
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _win_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _win_kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _win_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _win_kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _win_kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _win_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _win_kernel32.OpenProcess.restype = wintypes.HANDLE
    _win_kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _win_kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _win_kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _win_kernel32.TerminateJobObject.restype = wintypes.BOOL
    _win_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _win_kernel32.CloseHandle.restype = wintypes.BOOL


class _WinJobObject:
    """Thin RAII wrapper around a Windows Job Object with KILL_ON_JOB_CLOSE."""

    def __init__(self) -> None:
        self._handle: Any = None
        self._assigned = False
        self._lock = threading.Lock()

    @classmethod
    def create(cls) -> _WinJobObject | None:
        if not _IS_WINDOWS:
            return None
        try:
            handle = _win_kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = _win_kernel32.SetInformationJobObject(
                handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                _win_kernel32.CloseHandle(handle)
                return None
            job = cls()
            job._handle = handle
            return job
        except Exception:
            return None

    def assign(self, pid: int) -> bool:
        if not _IS_WINDOWS or not pid:
            return False
        with self._lock:
            if not self._handle:
                return False
            proc_handle = None
            try:
                proc_handle = _win_kernel32.OpenProcess(
                    _PROCESS_SET_QUOTA | _PROCESS_TERMINATE,
                    False,
                    int(pid),
                )
                if not proc_handle:
                    return False
                ok = bool(_win_kernel32.AssignProcessToJobObject(self._handle, proc_handle))
                if ok:
                    self._assigned = True
                return ok
            except Exception:
                return False
            finally:
                if proc_handle:
                    try:
                        _win_kernel32.CloseHandle(proc_handle)
                    except Exception:
                        pass

    @property
    def assigned(self) -> bool:
        with self._lock:
            return self._assigned

    def terminate(self, exit_code: int = 1) -> bool:
        if not _IS_WINDOWS:
            return False
        with self._lock:
            if not self._handle or not self._assigned:
                return False
            try:
                return bool(_win_kernel32.TerminateJobObject(self._handle, int(exit_code)))
            except Exception:
                return False

    def close(self) -> None:
        if not _IS_WINDOWS:
            return
        with self._lock:
            handle = self._handle
            self._handle = None
            self._assigned = False
        if handle:
            try:
                _win_kernel32.CloseHandle(handle)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _err(code: str, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "tier": TIER_NAME,
        "code": code,
        "error": message,
    }
    payload.update(extra)
    return payload


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            return False
    return False


class _BoundedStreamBuffer:
    """Thread-safe byte accumulator capped at ``max_bytes`` while draining pipes."""

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max(0, int(max_bytes))
        self._data = bytearray()
        self._truncated = False
        self._eof = False
        self._cached_len = -1
        self._cached_text = ""
        self._lock = threading.Lock()

    def append(self, chunk: bytes) -> None:
        if not chunk:
            return
        with self._lock:
            remaining = self._max_bytes - len(self._data)
            if remaining <= 0:
                self._truncated = True
                return
            if len(chunk) > remaining:
                self._data.extend(chunk[:remaining])
                self._truncated = True
            else:
                self._data.extend(chunk)

    def mark_eof(self) -> None:
        with self._lock:
            self._eof = True

    @property
    def truncated(self) -> bool:
        with self._lock:
            return self._truncated

    @property
    def eof(self) -> bool:
        with self._lock:
            return self._eof

    def get_text(self) -> tuple[str, bool, bool]:
        with self._lock:
            cur_len = len(self._data)
            if cur_len != self._cached_len:
                self._cached_text = bytes(self._data).decode("utf-8", errors="replace")
                self._cached_len = cur_len
            return self._cached_text, self._truncated, self._eof


def _drain_stream(stream: Any, buf: _BoundedStreamBuffer) -> None:
    try:
        while True:
            chunk = stream.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            buf.append(chunk)
    except Exception:
        pass
    finally:
        buf.mark_eof()
        try:
            stream.close()
        except Exception:
            pass


def _format_command(command: str | list[str]) -> str:
    if isinstance(command, str):
        return command
    if _IS_WINDOWS:
        return subprocess.list2cmdline(command)
    return shlex.join(command)


def _prepare_command(command: str | list[str], shell: bool) -> tuple[str | list[str] | None, str, dict[str, Any] | None]:
    if isinstance(command, str):
        if "\x00" in command:
            return None, "", _err("INVALID_COMMAND", "Command contains null byte.")
        if not command.strip():
            return None, "", _err("INVALID_COMMAND", "Command must not be empty.")
        if shell:
            return command, command, None
        if _IS_WINDOWS:
            return command, command, None
        try:
            parts = shlex.split(command, posix=True)
        except ValueError as exc:
            return None, "", _err("INVALID_COMMAND", f"Failed to parse command: {exc}")
        if not parts:
            return None, "", _err("INVALID_COMMAND", "Command must not be empty.")
        return parts, command, None

    if isinstance(command, (list, tuple)):
        if not command:
            return None, "", _err("INVALID_COMMAND", "Command list must not be empty.")
        parts = [str(item) for item in command]
        if any("\x00" in part for part in parts):
            return None, "", _err("INVALID_COMMAND", "Command contains null byte.")
        if not parts[0]:
            return None, "", _err("INVALID_COMMAND", "Command executable must not be empty.")
        display = _format_command(parts)
        if shell:
            return display, display, None
        return parts, display, None

    return None, "", _err("INVALID_COMMAND", "Command must be a string or list of strings.")


@dataclass
class _Operation:
    operation_id: str
    command_display: str
    cwd: str | None
    shell: bool
    background: bool
    timeout_s: float
    started_at: float
    started_wall: float
    stdout_buf: _BoundedStreamBuffer
    stderr_buf: _BoundedStreamBuffer
    status: str = "running"
    pid: int | None = None
    pgid: int | None = None
    proc: subprocess.Popen[bytes] | None = None
    win_job: _WinJobObject | None = None
    exit_code: int | None = None
    finished_at: float | None = None
    cancel_requested: bool = False
    timed_out: bool = False
    error: str | None = None
    done_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    kill_lock: threading.Lock = field(default_factory=threading.Lock)
    monitor_thread: threading.Thread | None = None
    reader_threads: list[threading.Thread] = field(default_factory=list)

    def elapsed_ms(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return round(max(0.0, (end - self.started_at) * 1000.0), 2)


# ---------------------------------------------------------------------------
# Managed Terminal Execution
# ---------------------------------------------------------------------------


class TerminalManager:
    """Thread-safe manager for sync/background subprocesses with tree cancellation."""

    def __init__(
        self,
        default_timeout_s: float = DEFAULT_TIMEOUT_S,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
        max_operations: int = DEFAULT_MAX_OPERATIONS,
    ) -> None:
        self.default_timeout_s = max(0.001, float(default_timeout_s))
        self.max_output_bytes = max(0, int(max_output_bytes))
        self.max_operations = max(1, int(max_operations))
        self._lock = threading.Lock()
        self._ops: OrderedDict[str, _Operation] = OrderedDict()

    def _evict_if_needed_locked(self) -> bool:
        """Evict oldest completed operations to stay within ``max_operations``."""
        while len(self._ops) >= self.max_operations:
            victim_id: str | None = None
            for op_id, op in self._ops.items():
                if op.done_event.is_set():
                    victim_id = op_id
                    break
            if victim_id is None:
                return False
            self._ops.pop(victim_id, None)
        return True

    def _kill_operation_tree(self, op: _Operation, grace_s: float = _KILL_GRACE_S) -> None:
        """Terminate an operation's entire process tree safely."""
        with op.kill_lock:
            proc = op.proc
            pid = op.pid
            if proc is None or pid is None:
                return

            if _IS_WINDOWS:
                killed_via_job = False
                if op.win_job is not None and op.win_job.assigned:
                    killed_via_job = op.win_job.terminate(1)
                    op.win_job.close()
                if not killed_via_job or proc.poll() is None:
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5.0,
                            check=False,
                            creationflags=_CREATE_NO_WINDOW,
                        )
                    except Exception:
                        pass
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return

            # POSIX: signal the entire process group created via start_new_session=True.
            pgid = op.pgid if op.pgid is not None else pid
            group_alive = True
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                group_alive = False
            except PermissionError:
                pass
            except OSError:
                pass

            if group_alive and grace_s > 0:
                deadline = time.monotonic() + grace_s
                if hasattr(os, "waitid") and hasattr(os, "WNOWAIT"):
                    # Wait for the leader without reaping so PGID cannot be recycled
                    # before we decide whether surviving grandchildren need SIGKILL.
                    while time.monotonic() < deadline:
                        try:
                            info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
                            if info is not None:
                                break
                        except ChildProcessError:
                            break
                        except OSError:
                            break
                        time.sleep(0.02)
                else:
                    try:
                        proc.wait(timeout=grace_s)
                    except subprocess.TimeoutExpired:
                        pass
                    except Exception:
                        pass

            # Only signal PGID if the leader has not already been reaped by Popen.
            if group_alive and proc.returncode is None:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    pass
                except OSError:
                    pass

            if proc.returncode is None:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _wait_leader_unreaped(self, op: _Operation, proc: subprocess.Popen[bytes], timeout_s: float) -> bool:
        """Wait for leader exit without reaping on POSIX when waitid(WNOWAIT) exists.

        Returns True if the leader exited (or was already reaped), False on timeout.
        """
        if not _IS_WINDOWS and hasattr(os, "waitid") and hasattr(os, "WNOWAIT") and op.pid is not None:
            deadline = time.monotonic() + max(0.0, timeout_s)
            while True:
                with op.lock:
                    if op.cancel_requested:
                        return True
                try:
                    info = os.waitid(os.P_PID, op.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
                    if info is not None:
                        return True
                except ChildProcessError:
                    return True
                except OSError:
                    return proc.poll() is not None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(0.02, remaining))

        try:
            proc.wait(timeout=max(0.0, timeout_s))
            return True
        except subprocess.TimeoutExpired:
            return False
        except Exception:
            return True

    def _monitor_operation(self, op: _Operation) -> None:
        proc = op.proc
        assert proc is not None
        deadline = op.started_at + op.timeout_s
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    with op.lock:
                        if op.status == "running" and not op.cancel_requested:
                            op.timed_out = True
                    self._kill_operation_tree(op, grace_s=_KILL_GRACE_S)
                    break
                exited = self._wait_leader_unreaped(op, proc, min(remaining, 0.25))
                if exited:
                    break
                with op.lock:
                    if op.cancel_requested:
                        break

            # Wait until any in-flight process-tree kill finishes sending SIGKILL
            # before reaping the leader (preventing PGID reuse or skipped SIGKILL).
            with op.kill_lock:
                if proc.returncode is None:
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        pass
                    except Exception:
                        pass

            if proc.returncode is None:
                self._kill_operation_tree(op, grace_s=0.0)
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass

            for thread in op.reader_threads:
                thread.join(timeout=1.5)
        finally:
            if op.win_job is not None:
                op.win_job.close()
            with op.lock:
                op.exit_code = proc.returncode
                op.finished_at = time.monotonic()
                if op.cancel_requested:
                    op.status = "cancelled"
                elif op.timed_out:
                    op.status = "timed_out"
                elif op.exit_code == 0:
                    op.status = "succeeded"
                else:
                    op.status = "failed"
                op.done_event.set()

    def _build_run_result(self, op: _Operation) -> dict[str, Any]:
        stdout_text, stdout_trunc, _ = op.stdout_buf.get_text()
        stderr_text, stderr_trunc, _ = op.stderr_buf.get_text()
        truncated = stdout_trunc or stderr_trunc
        with op.lock:
            status = op.status
            pid = op.pid
            exit_code = op.exit_code
            elapsed_ms = op.elapsed_ms()
            timeout_s = op.timeout_s

        base: dict[str, Any] = {
            "ok": status in ("running", "succeeded"),
            "tier": TIER_NAME,
            "operation_id": op.operation_id,
            "status": status,
            "pid": pid,
            "exit_code": exit_code,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "truncated": truncated,
            "elapsed_ms": elapsed_ms,
        }
        if status == "failed":
            base["code"] = "COMMAND_FAILED"
            base["error"] = f"Command exited with code {exit_code}."
        elif status == "timed_out":
            base["code"] = "COMMAND_TIMEOUT"
            base["error"] = f"Command timed out after {timeout_s:g}s."
        elif status == "cancelled":
            base["code"] = "COMMAND_CANCELLED"
            base["error"] = "Command was cancelled."
        return base

    def run_command(
        self,
        command: str | list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        shell: bool = False,
        timeout_s: float | None = None,
        background: bool = False,
    ) -> dict[str, Any]:
        """Run a command synchronously or in the background with bounded capture."""
        prepared, display, prep_err = _prepare_command(command, shell=shell)
        if prep_err is not None or prepared is None:
            return prep_err or _err("INVALID_COMMAND", "Invalid command.")

        effective_timeout = self.default_timeout_s if timeout_s is None else float(timeout_s)
        if effective_timeout <= 0:
            return _err("INVALID_TIMEOUT", "timeout_s must be greater than 0.")

        resolved_cwd: str | None = None
        if cwd is not None:
            if "\x00" in str(cwd):
                return _err("PATH_TRAVERSAL_BLOCKED", "Working directory contains null byte.")
            cwd_path = Path(cwd)
            if not cwd_path.exists():
                return _err("CWD_NOT_FOUND", f"Working directory does not exist: '{cwd}'.")
            if not cwd_path.is_dir():
                return _err("CWD_NOT_A_DIRECTORY", f"Working directory is not a directory: '{cwd}'.")
            resolved_cwd = str(cwd_path)

        proc_env: dict[str, str] | None = None
        if env is not None:
            proc_env = os.environ.copy()
            for key, value in env.items():
                proc_env[str(key)] = str(value)

        op_id = f"op_{uuid.uuid4().hex[:12]}"
        stdout_buf = _BoundedStreamBuffer(self.max_output_bytes)
        stderr_buf = _BoundedStreamBuffer(self.max_output_bytes)
        now_mono = time.monotonic()
        now_wall = time.time()

        op = _Operation(
            operation_id=op_id,
            command_display=display,
            cwd=resolved_cwd,
            shell=bool(shell),
            background=bool(background),
            timeout_s=effective_timeout,
            started_at=now_mono,
            started_wall=now_wall,
            stdout_buf=stdout_buf,
            stderr_buf=stderr_buf,
        )

        with self._lock:
            if not self._evict_if_needed_locked():
                return _err(
                    "MAX_OPERATIONS_REACHED",
                    f"Maximum active operations ({self.max_operations}) reached.",
                )
            self._ops[op_id] = op

        popen_kwargs: dict[str, Any] = {
            "cwd": resolved_cwd,
            "env": proc_env,
            "shell": bool(shell),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "bufsize": 0,
        }
        win_job: _WinJobObject | None = None
        if _IS_WINDOWS:
            popen_kwargs["creationflags"] = _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
            win_job = _WinJobObject.create()
        else:
            popen_kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(prepared, **popen_kwargs)
        except OSError as exc:
            if win_job is not None:
                win_job.close()
            with self._lock:
                self._ops.pop(op_id, None)
            return _err("LAUNCH_FAILED", f"Failed to launch command: {exc}", operation_id=op_id)

        op.proc = proc
        op.pid = proc.pid
        op.win_job = win_job
        if _IS_WINDOWS:
            if win_job is not None:
                win_job.assign(proc.pid)
        else:
            op.pgid = proc.pid

        t_out = threading.Thread(
            target=_drain_stream,
            args=(proc.stdout, stdout_buf),
            name=f"tier5-stdout-{op_id}",
            daemon=True,
        )
        t_err = threading.Thread(
            target=_drain_stream,
            args=(proc.stderr, stderr_buf),
            name=f"tier5-stderr-{op_id}",
            daemon=True,
        )
        op.reader_threads = [t_out, t_err]
        t_out.start()
        t_err.start()

        monitor = threading.Thread(
            target=self._monitor_operation,
            args=(op,),
            name=f"tier5-monitor-{op_id}",
            daemon=True,
        )
        op.monitor_thread = monitor
        monitor.start()

        if background:
            return self._build_run_result(op)

        # Wait slightly beyond timeout_s so the monitor thread normally finishes cleanly.
        if not op.done_event.wait(timeout=effective_timeout + 5.0):
            with op.lock:
                if op.status == "running" and not op.cancel_requested:
                    op.timed_out = True
            self._kill_operation_tree(op, grace_s=0.0)
            op.done_event.wait(timeout=2.0)

        return self._build_run_result(op)

    def op_status(
        self,
        operation_id: str,
        *,
        offset: int = 0,
        limit: int = DEFAULT_STATUS_LIMIT,
    ) -> dict[str, Any]:
        """Return paged stdout/stderr and execution status for an operation."""
        with self._lock:
            op = self._ops.get(operation_id)
        if op is None:
            return _err(
                "OPERATION_NOT_FOUND",
                f"Operation '{operation_id}' not found.",
                operation_id=operation_id,
            )

        safe_offset = max(0, int(offset))
        safe_limit = max(0, min(int(limit), _MAX_STATUS_LIMIT))

        stdout_full, stdout_trunc, stdout_eof = op.stdout_buf.get_text()
        stderr_full, stderr_trunc, stderr_eof = op.stderr_buf.get_text()
        stdout_slice = stdout_full[safe_offset : safe_offset + safe_limit]
        stderr_slice = stderr_full[safe_offset : safe_offset + safe_limit]

        with op.lock:
            status = op.status
            pid = op.pid
            exit_code = op.exit_code
            elapsed_ms = op.elapsed_ms()

        return {
            "ok": True,
            "tier": TIER_NAME,
            "operation_id": operation_id,
            "status": status,
            "pid": pid,
            "exit_code": exit_code,
            "stdout": stdout_slice,
            "stderr": stderr_slice,
            "offset": safe_offset,
            "limit": safe_limit,
            "stdout_total_chars": len(stdout_full),
            "stderr_total_chars": len(stderr_full),
            "stdout_next_offset": safe_offset + len(stdout_slice),
            "stderr_next_offset": safe_offset + len(stderr_slice),
            "stdout_eof": stdout_eof and (safe_offset + len(stdout_slice) >= len(stdout_full)),
            "stderr_eof": stderr_eof and (safe_offset + len(stderr_slice) >= len(stderr_full)),
            "truncated": stdout_trunc or stderr_trunc,
            "stdout_truncated": stdout_trunc,
            "stderr_truncated": stderr_trunc,
            "elapsed_ms": elapsed_ms,
        }

    def op_list(self) -> dict[str, Any]:
        """List all tracked operations with summary metadata."""
        with self._lock:
            ops = list(self._ops.values())

        items: list[dict[str, Any]] = []
        running_count = 0
        for op in ops:
            with op.lock:
                status = op.status
                pid = op.pid
                exit_code = op.exit_code
                elapsed_ms = op.elapsed_ms()
            if status == "running":
                running_count += 1
            items.append(
                {
                    "operation_id": op.operation_id,
                    "command": op.command_display,
                    "cwd": op.cwd,
                    "shell": op.shell,
                    "background": op.background,
                    "status": status,
                    "pid": pid,
                    "exit_code": exit_code,
                    "truncated": op.stdout_buf.truncated or op.stderr_buf.truncated,
                    "elapsed_ms": elapsed_ms,
                }
            )
        return {
            "ok": True,
            "tier": TIER_NAME,
            "operations": items,
            "count": len(items),
            "running_count": running_count,
        }

    def op_cancel(self, operation_id: str) -> dict[str, Any]:
        """Cancel a running operation and kill its entire process tree."""
        with self._lock:
            op = self._ops.get(operation_id)
        if op is None:
            return _err(
                "OPERATION_NOT_FOUND",
                f"Operation '{operation_id}' not found.",
                operation_id=operation_id,
            )

        with op.lock:
            if op.status != "running":
                return {
                    "ok": True,
                    "tier": TIER_NAME,
                    "operation_id": operation_id,
                    "cancelled": False,
                    "already_finished": True,
                    "status": op.status,
                    "pid": op.pid,
                    "exit_code": op.exit_code,
                    "elapsed_ms": op.elapsed_ms(),
                }
            op.cancel_requested = True

        self._kill_operation_tree(op, grace_s=_KILL_GRACE_S)
        op.done_event.wait(timeout=3.0)

        with op.lock:
            return {
                "ok": True,
                "tier": TIER_NAME,
                "operation_id": operation_id,
                "cancelled": True,
                "already_finished": False,
                "status": op.status,
                "pid": op.pid,
                "exit_code": op.exit_code,
                "elapsed_ms": op.elapsed_ms(),
            }

    def shutdown(self) -> None:
        """Cancel all still-running operations cleanly."""
        with self._lock:
            running_ids = [
                op_id for op_id, op in self._ops.items() if not op.done_event.is_set()
            ]
        for op_id in running_ids:
            try:
                self.op_cancel(op_id)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Safe File Operations
# ---------------------------------------------------------------------------


def _validate_safe_path(
    path: str | Path,
    *,
    base_dir: str | Path | None = None,
    allow_symlink: bool = False,
) -> tuple[Path | None, dict[str, Any] | None]:
    """Validate path against null bytes, traversal escapes, and symlinks."""
    raw_str = str(path)
    if "\x00" in raw_str:
        return None, _err("PATH_TRAVERSAL_BLOCKED", "Path contains null byte.")
    if raw_str == "":
        return None, _err("PATH_TRAVERSAL_BLOCKED", "Path must not be empty.")

    raw_path = Path(raw_str)

    if base_dir is not None:
        base_str = str(base_dir)
        if "\x00" in base_str:
            return None, _err("PATH_TRAVERSAL_BLOCKED", "base_dir contains null byte.")
        if base_str == "":
            return None, _err("PATH_TRAVERSAL_BLOCKED", "base_dir must not be empty.")
        base_path = Path(base_str)
        base_resolved = base_path.resolve(strict=False)

        if raw_path.is_absolute():
            # Allow absolute paths that sit under either the caller's base_dir
            # spelling or its resolved path, then walk relative segments strictly.
            rel: Path | None = None
            for anchor in (base_resolved, base_path):
                try:
                    rel = raw_path.relative_to(anchor)
                    break
                except ValueError:
                    continue
            if rel is None:
                return None, _err(
                    "PATH_TRAVERSAL_BLOCKED",
                    f"Path '{raw_str}' escapes base_dir '{base_resolved}'.",
                    path=raw_str,
                )
            rel_parts = rel.parts
        else:
            rel_parts = raw_path.parts

        cur = base_resolved
        depth = 0
        for part in rel_parts:
            if part in ("", "."):
                continue
            if part == "..":
                depth -= 1
                if depth < 0:
                    return None, _err(
                        "PATH_TRAVERSAL_BLOCKED",
                        f"Path '{raw_str}' traverses outside base_dir '{base_resolved}'.",
                        path=raw_str,
                    )
                cur = cur.parent
                continue
            cur = cur / part
            depth += 1
            if not allow_symlink and _is_link_or_junction(cur):
                return None, _err(
                    "SYMLINK_BLOCKED",
                    f"Symlink component blocked: '{cur}'.",
                    path=raw_str,
                )

        resolved = cur.resolve(strict=False)
        if not resolved.is_relative_to(base_resolved):
            return None, _err(
                "PATH_TRAVERSAL_BLOCKED",
                f"Resolved path '{resolved}' escapes base_dir '{base_resolved}'.",
                path=raw_str,
            )
        if not allow_symlink and resolved.parent != cur.parent.resolve(strict=False):
            return None, _err(
                "SYMLINK_BLOCKED",
                f"Resolved parent differs for '{raw_str}'.",
                path=raw_str,
            )
        if not allow_symlink and _is_link_or_junction(resolved):
            return None, _err(
                "SYMLINK_BLOCKED",
                f"Symlink target blocked: '{resolved}'.",
                path=raw_str,
            )
        return resolved, None

    # No base_dir specified: walk components from anchor/cwd and block symlinks.
    if raw_path.is_absolute():
        cur = Path(raw_path.anchor)
        walk_parts = raw_path.parts[1:]
    else:
        cur = Path.cwd().resolve(strict=False)
        walk_parts = raw_path.parts

    for part in walk_parts:
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if not allow_symlink and _is_link_or_junction(cur):
            return None, _err(
                "SYMLINK_BLOCKED",
                f"Symlink component blocked: '{cur}'.",
                path=raw_str,
            )

    resolved = cur.resolve(strict=False)
    if not allow_symlink and _is_link_or_junction(resolved):
        return None, _err(
            "SYMLINK_BLOCKED",
            f"Symlink target blocked: '{resolved}'.",
            path=raw_str,
        )
    if not allow_symlink and resolved.parent != cur.parent:
        # Guard against a parent component turning into a symlink between checks.
        check_cur = cur.parent
        while check_cur != check_cur.parent:
            if _is_link_or_junction(check_cur):
                return None, _err(
                    "SYMLINK_BLOCKED",
                    f"Symlink parent component blocked: '{check_cur}'.",
                    path=raw_str,
                )
            check_cur = check_cur.parent
    return resolved, None


def _open_read_nofollow(path: Path) -> Any:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    return os.fdopen(fd, "rb")


def _hash_file_nofollow(path: Path) -> tuple[str | None, int, dict[str, Any] | None]:
    hasher = hashlib.sha256()
    total = 0
    try:
        with _open_read_nofollow(path) as handle:
            while True:
                chunk = handle.read(_FILE_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
                total += len(chunk)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, 0, _err("SYMLINK_BLOCKED", f"Symlink target blocked: '{path}'.", path=str(path))
        if exc.errno == errno.ENOENT:
            return None, 0, _err("FILE_NOT_FOUND", f"File not found: '{path}'.", path=str(path))
        if exc.errno == errno.EISDIR:
            return None, 0, _err("NOT_A_FILE", f"Path is not a regular file: '{path}'.", path=str(path))
        return None, 0, _err("IO_ERROR", f"Failed to read '{path}': {exc}", path=str(path))
    return hasher.hexdigest(), total, None


def _commit_temp_file(tmp_path: str, dst_path: Path, *, overwrite: bool) -> dict[str, Any] | None:
    """Commit temp file to ``dst_path`` atomically, honoring ``overwrite``."""
    if overwrite:
        os.replace(tmp_path, dst_path)
        return None
    try:
        os.link(tmp_path, dst_path)
    except FileExistsError:
        return _err(
            "FILE_EXISTS_OVERWRITE_REQUIRED",
            f"File already exists; pass overwrite=True to replace '{dst_path}'.",
            path=str(dst_path),
        )
    except OSError as exc:
        # Fallback for filesystems that do not support hard links.
        if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, getattr(errno, "ENOTSUP", -1)):
            raise
        if dst_path.exists() or _is_link_or_junction(dst_path):
            return _err(
                "FILE_EXISTS_OVERWRITE_REQUIRED",
                f"File already exists; pass overwrite=True to replace '{dst_path}'.",
                path=str(dst_path),
            )
        os.replace(tmp_path, dst_path)
        return None
    else:
        os.unlink(tmp_path)
        return None


def file_read(
    path: str,
    *,
    base_dir: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_READ_LIMIT,
    encoding: str = "utf-8",
) -> dict[str, Any]:
    """Read a UTF-8 (or specified encoding) text file with paging and SHA-256."""
    target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
    if err is not None or target is None:
        return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")

    try:
        st = target.lstat()
    except FileNotFoundError:
        return _err("FILE_NOT_FOUND", f"File not found: '{target}'.", path=str(target))
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to stat '{target}': {exc}", path=str(target))

    if stat.S_ISLNK(st.st_mode):
        return _err("SYMLINK_BLOCKED", f"Symlink target blocked: '{target}'.", path=str(target))
    if not stat.S_ISREG(st.st_mode):
        return _err("NOT_A_FILE", f"Path is not a regular file: '{target}'.", path=str(target))

    safe_offset = max(0, int(offset))
    safe_limit = max(0, min(int(limit), _MAX_READ_LIMIT))

    sha256_hex, size_bytes, hash_err = _hash_file_nofollow(target)
    if hash_err is not None or sha256_hex is None:
        return hash_err or _err("IO_ERROR", f"Failed to hash '{target}'.", path=str(target))

    chunks: list[str] = []
    collected = 0
    total_chars = 0
    try:
        with _open_read_nofollow(target) as raw_handle:
            with open(raw_handle.fileno(), "r", encoding=encoding, closefd=False) as text_handle:
                while True:
                    block = text_handle.read(_FILE_CHUNK_BYTES)
                    if not block:
                        break
                    block_start = total_chars
                    block_end = total_chars + len(block)
                    total_chars = block_end
                    if collected < safe_limit and block_end > safe_offset:
                        start_idx = max(0, safe_offset - block_start)
                        take = safe_limit - collected
                        part = block[start_idx : start_idx + take]
                        chunks.append(part)
                        collected += len(part)
    except UnicodeDecodeError as exc:
        return _err("DECODE_ERROR", f"Failed to decode '{target}' as {encoding}: {exc}", path=str(target))
    except LookupError as exc:
        return _err("INVALID_ENCODING", f"Invalid encoding '{encoding}': {exc}", path=str(target))
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return _err("SYMLINK_BLOCKED", f"Symlink target blocked: '{target}'.", path=str(target))
        return _err("IO_ERROR", f"Failed to read '{target}': {exc}", path=str(target))

    content = "".join(chunks)
    next_offset = safe_offset + len(content)
    return {
        "ok": True,
        "tier": TIER_NAME,
        "path": str(target),
        "content": content,
        "offset": safe_offset,
        "limit": safe_limit,
        "next_offset": next_offset,
        "eof": next_offset >= total_chars,
        "total_chars": total_chars,
        "size_bytes": size_bytes,
        "sha256": sha256_hex,
        "encoding": encoding,
    }


def file_write(
    path: str,
    content: str,
    *,
    base_dir: str | None = None,
    overwrite: bool = False,
    mkdirs: bool = False,
    encoding: str = "utf-8",
) -> dict[str, Any]:
    """Atomically write text content, refusing overwrite unless explicitly allowed."""
    target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
    if err is not None or target is None:
        return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")

    if target.exists() and target.is_dir():
        return _err("IS_A_DIRECTORY", f"Destination is a directory: '{target}'.", path=str(target))

    overwritten = target.exists()
    if overwritten and not overwrite:
        return _err(
            "FILE_EXISTS_OVERWRITE_REQUIRED",
            f"File already exists; pass overwrite=True to replace '{target}'.",
            path=str(target),
        )

    try:
        raw = content.encode(encoding)
    except UnicodeEncodeError as exc:
        return _err("ENCODE_ERROR", f"Failed to encode content as {encoding}: {exc}", path=str(target))
    except LookupError as exc:
        return _err("INVALID_ENCODING", f"Invalid encoding '{encoding}': {exc}", path=str(target))

    if not target.parent.exists():
        if not mkdirs:
            return _err(
                "PARENT_DIR_NOT_FOUND",
                f"Parent directory does not exist: '{target.parent}'.",
                path=str(target),
            )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return _err("IO_ERROR", f"Failed to create parent directory: {exc}", path=str(target))
        target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
        if err is not None or target is None:
            return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")

    sha256_hex = hashlib.sha256(raw).hexdigest()
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target.parent),
            prefix=".agenteye_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())

        commit_err = _commit_temp_file(tmp_path, target, overwrite=overwrite)
        if commit_err is not None:
            return commit_err
        tmp_path = None
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to write '{target}': {exc}", path=str(target))
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return {
        "ok": True,
        "tier": TIER_NAME,
        "path": str(target),
        "bytes_written": len(raw),
        "sha256": sha256_hex,
        "overwritten": overwritten,
        "encoding": encoding,
    }


def file_copy(
    src: str,
    dst: str,
    *,
    base_dir: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Atomically copy a regular file without symlink escape or silent overwrite."""
    src_path, src_err = _validate_safe_path(src, base_dir=base_dir, allow_symlink=False)
    if src_err is not None or src_path is None:
        return src_err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid source path.")

    dst_path, dst_err = _validate_safe_path(dst, base_dir=base_dir, allow_symlink=False)
    if dst_err is not None or dst_path is None:
        return dst_err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid destination path.")

    try:
        st = src_path.lstat()
    except FileNotFoundError:
        return _err("FILE_NOT_FOUND", f"Source file not found: '{src_path}'.", path=str(src_path))
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to stat '{src_path}': {exc}", path=str(src_path))

    if stat.S_ISLNK(st.st_mode):
        return _err("SYMLINK_BLOCKED", f"Symlink source blocked: '{src_path}'.", path=str(src_path))
    if not stat.S_ISREG(st.st_mode):
        return _err("NOT_A_FILE", f"Source is not a regular file: '{src_path}'.", path=str(src_path))

    if dst_path.exists() and dst_path.is_dir():
        return _err("IS_A_DIRECTORY", f"Destination is a directory: '{dst_path}'.", path=str(dst_path))

    overwritten = dst_path.exists()
    if overwritten and not overwrite:
        return _err(
            "FILE_EXISTS_OVERWRITE_REQUIRED",
            f"File already exists; pass overwrite=True to replace '{dst_path}'.",
            path=str(dst_path),
        )

    if src_path == dst_path:
        sha256_hex, size_bytes, hash_err = _hash_file_nofollow(src_path)
        if hash_err is not None or sha256_hex is None:
            return hash_err or _err("IO_ERROR", f"Failed to read '{src_path}'.", path=str(src_path))
        return {
            "ok": True,
            "tier": TIER_NAME,
            "src": str(src_path),
            "dst": str(dst_path),
            "bytes_copied": size_bytes,
            "sha256": sha256_hex,
            "overwritten": True,
        }

    if not dst_path.parent.exists():
        return _err(
            "PARENT_DIR_NOT_FOUND",
            f"Destination parent directory does not exist: '{dst_path.parent}'.",
            path=str(dst_path),
        )

    hasher = hashlib.sha256()
    bytes_copied = 0
    tmp_path: str | None = None
    try:
        with _open_read_nofollow(src_path) as src_handle:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(dst_path.parent),
                prefix=".agenteye_",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                while True:
                    chunk = src_handle.read(_FILE_CHUNK_BYTES)
                    if not chunk:
                        break
                    tmp.write(chunk)
                    hasher.update(chunk)
                    bytes_copied += len(chunk)
                tmp.flush()
                os.fsync(tmp.fileno())
        try:
            os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        except OSError:
            pass

        commit_err = _commit_temp_file(tmp_path, dst_path, overwrite=overwrite)
        if commit_err is not None:
            return commit_err
        tmp_path = None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return _err("SYMLINK_BLOCKED", f"Symlink source blocked: '{src_path}'.", path=str(src_path))
        return _err("IO_ERROR", f"Failed to copy '{src_path}' -> '{dst_path}': {exc}", path=str(dst_path))
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return {
        "ok": True,
        "tier": TIER_NAME,
        "src": str(src_path),
        "dst": str(dst_path),
        "bytes_copied": bytes_copied,
        "sha256": hasher.hexdigest(),
        "overwritten": overwritten,
    }


def file_move(
    src: str,
    dst: str,
    *,
    base_dir: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Atomically move a regular file without symlink escape or silent overwrite."""
    src_path, src_err = _validate_safe_path(src, base_dir=base_dir, allow_symlink=False)
    if src_err is not None or src_path is None:
        return src_err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid source path.")

    dst_path, dst_err = _validate_safe_path(dst, base_dir=base_dir, allow_symlink=False)
    if dst_err is not None or dst_path is None:
        return dst_err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid destination path.")

    try:
        st = src_path.lstat()
    except FileNotFoundError:
        return _err("FILE_NOT_FOUND", f"Source file not found: '{src_path}'.", path=str(src_path))
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to stat '{src_path}': {exc}", path=str(src_path))

    if stat.S_ISLNK(st.st_mode):
        return _err("SYMLINK_BLOCKED", f"Symlink source blocked: '{src_path}'.", path=str(src_path))
    if not stat.S_ISREG(st.st_mode):
        return _err("NOT_A_FILE", f"Source is not a regular file: '{src_path}'.", path=str(src_path))

    if dst_path.exists() and dst_path.is_dir():
        return _err("IS_A_DIRECTORY", f"Destination is a directory: '{dst_path}'.", path=str(dst_path))

    overwritten = dst_path.exists()
    if overwritten and not overwrite:
        return _err(
            "FILE_EXISTS_OVERWRITE_REQUIRED",
            f"File already exists; pass overwrite=True to replace '{dst_path}'.",
            path=str(dst_path),
        )

    sha256_hex, size_bytes, hash_err = _hash_file_nofollow(src_path)
    if hash_err is not None or sha256_hex is None:
        return hash_err or _err("IO_ERROR", f"Failed to read '{src_path}'.", path=str(src_path))

    if src_path == dst_path:
        return {
            "ok": True,
            "tier": TIER_NAME,
            "src": str(src_path),
            "dst": str(dst_path),
            "bytes_moved": size_bytes,
            "sha256": sha256_hex,
            "overwritten": True,
        }

    if not dst_path.parent.exists():
        return _err(
            "PARENT_DIR_NOT_FOUND",
            f"Destination parent directory does not exist: '{dst_path.parent}'.",
            path=str(dst_path),
        )

    try:
        if overwrite:
            try:
                os.replace(src_path, dst_path)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                copy_res = file_copy(str(src_path), str(dst_path), base_dir=base_dir, overwrite=True)
                if not copy_res.get("ok"):
                    return copy_res
                os.unlink(src_path)
        else:
            try:
                os.link(src_path, dst_path)
            except FileExistsError:
                return _err(
                    "FILE_EXISTS_OVERWRITE_REQUIRED",
                    f"File already exists; pass overwrite=True to replace '{dst_path}'.",
                    path=str(dst_path),
                )
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, getattr(errno, "ENOTSUP", -1)):
                    raise
                copy_res = file_copy(str(src_path), str(dst_path), base_dir=base_dir, overwrite=False)
                if not copy_res.get("ok"):
                    return copy_res
                os.unlink(src_path)
            else:
                os.unlink(src_path)
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to move '{src_path}' -> '{dst_path}': {exc}", path=str(dst_path))

    return {
        "ok": True,
        "tier": TIER_NAME,
        "src": str(src_path),
        "dst": str(dst_path),
        "bytes_moved": size_bytes,
        "sha256": sha256_hex,
        "overwritten": overwritten,
    }


def file_list(
    path: str = ".",
    *,
    base_dir: str | None = None,
    max_entries: int = DEFAULT_LIST_LIMIT,
) -> dict[str, Any]:
    """List directory entries safely without following symlinks."""
    target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
    if err is not None or target is None:
        return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")

    if not target.exists():
        return _err("FILE_NOT_FOUND", f"Directory not found: '{target}'.", path=str(target))
    if not target.is_dir():
        return _err("NOT_A_DIRECTORY", f"Path is not a directory: '{target}'.", path=str(target))

    safe_max = max(1, min(int(max_entries), _MAX_LIST_LIMIT))
    entries: list[dict[str, Any]] = []
    truncated = False
    try:
        with os.scandir(target) as it:
            for entry in it:
                if len(entries) >= safe_max:
                    truncated = True
                    break
                try:
                    is_sym = entry.is_symlink()
                    st = entry.stat(follow_symlinks=False)
                    if is_sym:
                        kind = "symlink"
                    elif stat.S_ISDIR(st.st_mode):
                        kind = "dir"
                    elif stat.S_ISREG(st.st_mode):
                        kind = "file"
                    else:
                        kind = "other"
                    entries.append(
                        {
                            "name": entry.name,
                            "type": kind,
                            "is_symlink": is_sym,
                            "size_bytes": st.st_size if kind == "file" else 0,
                            "mtime": round(st.st_mtime, 3),
                        }
                    )
                except OSError:
                    entries.append(
                        {
                            "name": entry.name,
                            "type": "unknown",
                            "is_symlink": False,
                            "size_bytes": 0,
                            "mtime": 0.0,
                        }
                    )
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to list directory '{target}': {exc}", path=str(target))

    entries.sort(key=lambda item: (item["type"] != "dir", item["name"].lower()))
    return {
        "ok": True,
        "tier": TIER_NAME,
        "path": str(target),
        "entries": entries,
        "count": len(entries),
        "truncated": truncated,
    }


__all__ = [
    "TIER_NAME",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_MAX_OPERATIONS",
    "TerminalManager",
    "_validate_safe_path",
    "file_read",
    "file_write",
    "file_copy",
    "file_move",
    "file_list",
]
