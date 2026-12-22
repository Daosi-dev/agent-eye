"""Process-tree managed subprocess execution for Tier 5."""

from __future__ import annotations

from collections import OrderedDict
import ctypes
from dataclasses import dataclass, field
import os
from pathlib import Path
import shlex
import signal
import subprocess
import threading
import time
from typing import Any
import uuid

from . import DEFAULT_MAX_OPERATIONS, DEFAULT_MAX_OUTPUT_BYTES, DEFAULT_STATUS_LIMIT, DEFAULT_TIMEOUT_S, TIER_NAME, _err

_KILL_GRACE_S = 0.5
_STREAM_CHUNK_BYTES = 8_192
_MAX_STATUS_LIMIT = 200_000
_IS_WINDOWS = os.name == "nt"
_HAS_WAITID_NOWAIT = not _IS_WINDOWS and hasattr(os, "waitid") and hasattr(os, "WNOWAIT")

if _IS_WINDOWS:
    from ctypes import wintypes

    _CREATE_NEW_PROCESS_GROUP, _CREATE_NO_WINDOW = 0x00000200, 0x08000000
    _JOB_LIMIT_KILL_ON_CLOSE, _JOB_EXTENDED_LIMIT_CLASS = 0x00002000, 9
    _PROCESS_SET_QUOTA, _PROCESS_TERMINATE = 0x0100, 0x0001

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for _fn, _args, _res in (
        ("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        ("SetInformationJobObject", [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        ("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
    ):
        setattr(getattr(_k32, _fn), "argtypes", _args)
        setattr(getattr(_k32, _fn), "restype", _res)


class _WinJobObject:
    """Thin RAII wrapper around a Windows Job Object with KILL_ON_JOB_CLOSE."""

    def __init__(self, handle: Any = None) -> None:
        self._handle: Any = handle
        self._assigned = False
        self._lock = threading.Lock()

    @classmethod
    def create(cls) -> _WinJobObject | None:
        if not _IS_WINDOWS:
            return None
        try:
            handle = _k32.CreateJobObjectW(None, None)
            if not handle:
                return None
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_LIMIT_KILL_ON_CLOSE
            if not _k32.SetInformationJobObject(handle, _JOB_EXTENDED_LIMIT_CLASS, ctypes.byref(info), ctypes.sizeof(info)):
                _k32.CloseHandle(handle)
                return None
            return cls(handle)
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
                proc_handle = _k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid))
                if not proc_handle:
                    return False
                ok = bool(_k32.AssignProcessToJobObject(self._handle, proc_handle))
                self._assigned = self._assigned or ok
                return ok
            except Exception:
                return False
            finally:
                if proc_handle:
                    try:
                        _k32.CloseHandle(proc_handle)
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
                return bool(_k32.TerminateJobObject(self._handle, int(exit_code)))
            except Exception:
                return False

    def close(self) -> None:
        if not _IS_WINDOWS:
            return
        with self._lock:
            handle, self._handle, self._assigned = self._handle, None, False
        if handle:
            try:
                _k32.CloseHandle(handle)
            except Exception:
                pass


class _BoundedStreamBuffer:
    """Thread-safe byte accumulator capped at ``max_bytes`` while draining pipes."""

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max(0, int(max_bytes))
        self._data = bytearray()
        self._truncated = self._eof = False
        self._cached_len, self._cached_text = -1, ""
        self._lock = threading.Lock()

    def append(self, chunk: bytes) -> None:
        if not chunk:
            return
        with self._lock:
            rem = self._max_bytes - len(self._data)
            if rem <= 0:
                self._truncated = True
            elif len(chunk) > rem:
                self._data.extend(chunk[:rem])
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

    def get_text(self) -> tuple[str, bool, bool]:
        with self._lock:
            cur_len = len(self._data)
            if cur_len != self._cached_len:
                self._cached_text = bytes(self._data).decode("utf-8", errors="replace")
                self._cached_len = cur_len
            return self._cached_text, self._truncated, self._eof


def _drain_stream(stream: Any, buf: _BoundedStreamBuffer) -> None:
    try:
        while chunk := stream.read(_STREAM_CHUNK_BYTES):
            buf.append(chunk)
    except Exception:
        pass
    finally:
        buf.mark_eof()
        try:
            stream.close()
        except Exception:
            pass


def _prepare_command(command: str | list[str], shell: bool) -> tuple[str | list[str] | None, str, dict[str, Any] | None]:
    if isinstance(command, str):
        if "\x00" in command:
            return None, "", _err("INVALID_COMMAND", "Command contains null byte.")
        if not command.strip():
            return None, "", _err("INVALID_COMMAND", "Command must not be empty.")
        if shell or _IS_WINDOWS:
            return command, command, None
        try:
            parts = shlex.split(command, posix=True)
        except ValueError as exc:
            return None, "", _err("INVALID_COMMAND", f"Failed to parse command: {exc}")
        return (parts, command, None) if parts else (None, "", _err("INVALID_COMMAND", "Command must not be empty."))
    if isinstance(command, (list, tuple)):
        if not command:
            return None, "", _err("INVALID_COMMAND", "Command list must not be empty.")
        parts = [str(item) for item in command]
        if any("\x00" in p for p in parts):
            return None, "", _err("INVALID_COMMAND", "Command contains null byte.")
        if not parts[0]:
            return None, "", _err("INVALID_COMMAND", "Command executable must not be empty.")
        display = subprocess.list2cmdline(parts) if _IS_WINDOWS else shlex.join(parts)
        return (display if shell else parts), display, None
    return None, "", _err("INVALID_COMMAND", "Command must be a string or list of strings.")


def _signal_pgid(pgid: int, sig: int) -> bool:
    """Signal a POSIX process group; return False only if the group no longer exists."""
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _safe_wait(proc: subprocess.Popen[bytes], timeout: float) -> None:
    try:
        proc.wait(timeout=timeout)
    except Exception:
        pass


def _safe_kill_proc(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None if _IS_WINDOWS else proc.returncode is None:
        try:
            proc.kill()
        except Exception:
            pass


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
        while len(self._ops) >= self.max_operations:
            victim = next((op_id for op_id, op in self._ops.items() if op.done_event.is_set()), None)
            if victim is None:
                return False
            self._ops.pop(victim, None)
        return True

    def _wait_leader_unreaped(
        self, op: _Operation, proc: subprocess.Popen[bytes], timeout_s: float, *, stop_on_cancel: bool = True,
    ) -> bool:
        """Wait for leader exit without reaping on POSIX when waitid(WNOWAIT) exists."""
        if _HAS_WAITID_NOWAIT and op.pid is not None:
            deadline = time.monotonic() + max(0.0, timeout_s)
            while True:
                if stop_on_cancel:
                    with op.lock:
                        if op.cancel_requested:
                            return True
                try:
                    if os.waitid(os.P_PID, op.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None:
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

    def _kill_operation_tree(self, op: _Operation, grace_s: float = _KILL_GRACE_S) -> None:
        """Terminate an operation's entire process tree safely."""
        with op.kill_lock:
            proc, pid = op.proc, op.pid
            if proc is None or pid is None:
                return
            if _IS_WINDOWS:
                killed_job = False
                if op.win_job is not None and op.win_job.assigned:
                    killed_job = op.win_job.terminate(1)
                    op.win_job.close()
                if not killed_job or proc.poll() is None:
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=5.0, check=False, creationflags=_CREATE_NO_WINDOW,
                        )
                    except Exception:
                        pass
                _safe_kill_proc(proc)
                return

            # POSIX: signal process group from start_new_session=True; wait unreaped so PGID
            # cannot be recycled before we escalate surviving grandchildren to SIGKILL.
            pgid = op.pgid if op.pgid is not None else pid
            group_alive = _signal_pgid(pgid, signal.SIGTERM)
            if group_alive and grace_s > 0:
                self._wait_leader_unreaped(op, proc, grace_s, stop_on_cancel=False)
            if group_alive and proc.returncode is None:
                _signal_pgid(pgid, signal.SIGKILL)
            _safe_kill_proc(proc)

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
                if self._wait_leader_unreaped(op, proc, min(remaining, 0.25)):
                    break
                with op.lock:
                    if op.cancel_requested:
                        break
            # Hold kill_lock before reaping so any in-flight kill sends SIGKILL first.
            with op.kill_lock:
                if proc.returncode is None:
                    _safe_wait(proc, 2.0)
            if proc.returncode is None:
                self._kill_operation_tree(op, grace_s=0.0)
                _safe_wait(proc, 2.0)
            for thread in op.reader_threads:
                thread.join(timeout=1.5)
        finally:
            if op.win_job is not None:
                op.win_job.close()
            with op.lock:
                op.exit_code, op.finished_at = proc.returncode, time.monotonic()
                op.status = (
                    "cancelled" if op.cancel_requested else
                    "timed_out" if op.timed_out else
                    "succeeded" if op.exit_code == 0 else "failed"
                )
                op.done_event.set()

    def _build_run_result(self, op: _Operation) -> dict[str, Any]:
        stdout_text, stdout_trunc, _ = op.stdout_buf.get_text()
        stderr_text, stderr_trunc, _ = op.stderr_buf.get_text()
        with op.lock:
            status, pid, exit_code, elapsed_ms, timeout_s = op.status, op.pid, op.exit_code, op.elapsed_ms(), op.timeout_s
        base: dict[str, Any] = {
            "ok": status in ("running", "succeeded"), "tier": TIER_NAME, "operation_id": op.operation_id,
            "status": status, "pid": pid, "exit_code": exit_code,
            "stdout": stdout_text, "stderr": stderr_text,
            "truncated": stdout_trunc or stderr_trunc, "elapsed_ms": elapsed_ms,
        }
        err_map = {
            "failed": ("COMMAND_FAILED", f"Command exited with code {exit_code}."),
            "timed_out": ("COMMAND_TIMEOUT", f"Command timed out after {timeout_s:g}s."),
            "cancelled": ("COMMAND_CANCELLED", "Command was cancelled."),
        }
        if status in err_map:
            base["code"], base["error"] = err_map[status]
        return base

    def run_command(
        self, command: str | list[str], *, cwd: str | None = None, env: dict[str, str] | None = None,
        shell: bool = False, timeout_s: float | None = None, background: bool = False,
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

        proc_env = {**os.environ, **{str(k): str(v) for k, v in env.items()}} if env is not None else None
        op_id = f"op_{uuid.uuid4().hex[:12]}"
        stdout_buf, stderr_buf = _BoundedStreamBuffer(self.max_output_bytes), _BoundedStreamBuffer(self.max_output_bytes)
        op = _Operation(
            operation_id=op_id, command_display=display, cwd=resolved_cwd,
            shell=bool(shell), background=bool(background), timeout_s=effective_timeout,
            started_at=time.monotonic(), started_wall=time.time(), stdout_buf=stdout_buf, stderr_buf=stderr_buf,
        )
        with self._lock:
            if not self._evict_if_needed_locked():
                return _err("MAX_OPERATIONS_REACHED", f"Maximum active operations ({self.max_operations}) reached.")
            self._ops[op_id] = op

        popen_kwargs: dict[str, Any] = {
            "cwd": resolved_cwd, "env": proc_env, "shell": bool(shell),
            "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "bufsize": 0,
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

        op.proc, op.pid, op.win_job = proc, proc.pid, win_job
        if _IS_WINDOWS:
            if win_job is not None:
                win_job.assign(proc.pid)
        else:
            op.pgid = proc.pid

        op.reader_threads = [
            threading.Thread(target=_drain_stream, args=(stream, buf), name=f"tier5-{lbl}-{op_id}", daemon=True)
            for lbl, stream, buf in (("stdout", proc.stdout, stdout_buf), ("stderr", proc.stderr, stderr_buf))
        ]
        for t in op.reader_threads:
            t.start()
        op.monitor_thread = threading.Thread(target=self._monitor_operation, args=(op,), name=f"tier5-monitor-{op_id}", daemon=True)
        op.monitor_thread.start()

        if background:
            return self._build_run_result(op)
        if not op.done_event.wait(timeout=effective_timeout + 5.0):
            with op.lock:
                if op.status == "running" and not op.cancel_requested:
                    op.timed_out = True
            self._kill_operation_tree(op, grace_s=0.0)
            op.done_event.wait(timeout=2.0)
        return self._build_run_result(op)

    def _get_op(self, operation_id: str) -> tuple[_Operation | None, dict[str, Any] | None]:
        with self._lock:
            op = self._ops.get(operation_id)
        return (op, None) if op is not None else (None, _err("OPERATION_NOT_FOUND", f"Operation '{operation_id}' not found.", operation_id=operation_id))

    def op_status(self, operation_id: str, *, offset: int = 0, limit: int = DEFAULT_STATUS_LIMIT) -> dict[str, Any]:
        """Return paged stdout/stderr and execution status for an operation."""
        op, err = self._get_op(operation_id)
        if err is not None or op is None:
            return err  # type: ignore[return-value]
        safe_offset = max(0, int(offset))
        safe_limit = max(0, min(int(limit), _MAX_STATUS_LIMIT))
        so_full, so_trunc, so_eof = op.stdout_buf.get_text()
        se_full, se_trunc, se_eof = op.stderr_buf.get_text()
        so_slice, se_slice = so_full[safe_offset : safe_offset + safe_limit], se_full[safe_offset : safe_offset + safe_limit]
        with op.lock:
            status, pid, exit_code, elapsed_ms = op.status, op.pid, op.exit_code, op.elapsed_ms()
        return {
            "ok": True, "tier": TIER_NAME, "operation_id": operation_id, "status": status, "pid": pid,
            "exit_code": exit_code, "stdout": so_slice, "stderr": se_slice, "offset": safe_offset, "limit": safe_limit,
            "stdout_total_chars": len(so_full), "stderr_total_chars": len(se_full),
            "stdout_next_offset": safe_offset + len(so_slice), "stderr_next_offset": safe_offset + len(se_slice),
            "stdout_eof": so_eof and (safe_offset + len(so_slice) >= len(so_full)),
            "stderr_eof": se_eof and (safe_offset + len(se_slice) >= len(se_full)),
            "truncated": so_trunc or se_trunc, "stdout_truncated": so_trunc, "stderr_truncated": se_trunc,
            "elapsed_ms": elapsed_ms,
        }

    def op_list(self) -> dict[str, Any]:
        """List all tracked operations with summary metadata."""
        with self._lock:
            ops = list(self._ops.values())
        items, running_count = [], 0
        for op in ops:
            with op.lock:
                status, pid, exit_code, elapsed_ms = op.status, op.pid, op.exit_code, op.elapsed_ms()
            running_count += status == "running"
            items.append({
                "operation_id": op.operation_id, "command": op.command_display, "cwd": op.cwd,
                "shell": op.shell, "background": op.background, "status": status, "pid": pid,
                "exit_code": exit_code, "truncated": op.stdout_buf.truncated or op.stderr_buf.truncated, "elapsed_ms": elapsed_ms,
            })
        return {"ok": True, "tier": TIER_NAME, "operations": items, "count": len(items), "running_count": running_count}

    def op_cancel(self, operation_id: str) -> dict[str, Any]:
        """Cancel a running operation and kill its entire process tree."""
        op, err = self._get_op(operation_id)
        if err is not None or op is None:
            return err  # type: ignore[return-value]
        with op.lock:
            if op.status != "running":
                return {
                    "ok": True, "tier": TIER_NAME, "operation_id": operation_id,
                    "cancelled": False, "already_finished": True,
                    "status": op.status, "pid": op.pid, "exit_code": op.exit_code, "elapsed_ms": op.elapsed_ms(),
                }
            op.cancel_requested = True
        self._kill_operation_tree(op, grace_s=_KILL_GRACE_S)
        op.done_event.wait(timeout=3.0)
        with op.lock:
            return {
                "ok": True, "tier": TIER_NAME, "operation_id": operation_id,
                "cancelled": True, "already_finished": False,
                "status": op.status, "pid": op.pid, "exit_code": op.exit_code, "elapsed_ms": op.elapsed_ms(),
            }

    def shutdown(self) -> None:
        """Cancel all still-running operations cleanly."""
        with self._lock:
            running_ids = [op_id for op_id, op in self._ops.items() if not op.done_event.is_set()]
        for op_id in running_ids:
            try:
                self.op_cancel(op_id)
            except Exception:
                pass
