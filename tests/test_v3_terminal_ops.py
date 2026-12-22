"""Agent-Eye v3.0.0 tests for Tier 5 TerminalManager and safe file operations."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import sys
import time

import pytest

from scripts.engines.tier5_terminal import (
    TerminalManager,
    _validate_safe_path,
    file_copy,
    file_list,
    file_move,
    file_read,
    file_write,
)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ---------------------------------------------------------------------------
# 1. TerminalManager
# ---------------------------------------------------------------------------

def test_terminal_sync_ok_fail_truncation_and_timeout() -> None:
    mgr = TerminalManager(default_timeout_s=5.0, max_output_bytes=1024)
    try:
        ok_res = mgr.run_command([sys.executable, "-c", "print('hello-v3')"])
        assert ok_res["ok"] is True
        assert ok_res["status"] == "succeeded"
        assert ok_res["exit_code"] == 0
        assert "hello-v3" in ok_res["stdout"]
        assert ok_res["truncated"] is False

        fail_res = mgr.run_command([sys.executable, "-c", "import sys; sys.stderr.write('boom\\n'); sys.exit(7)"])
        assert fail_res["ok"] is False
        assert fail_res["code"] == "COMMAND_FAILED"
        assert fail_res["status"] == "failed"
        assert fail_res["exit_code"] == 7
        assert "boom" in fail_res["stderr"]

        # Output truncation cap (1024 bytes) drains without deadlock
        trunc_res = mgr.run_command([sys.executable, "-c", "print('X' * 50000)"])
        assert trunc_res["ok"] is True
        assert trunc_res["truncated"] is True
        assert len(trunc_res["stdout"].encode("utf-8")) <= 1024

        # Timeout kills long-running sync command
        to_res = mgr.run_command([sys.executable, "-c", "import time; time.sleep(10)"], timeout_s=0.25)
        assert to_res["ok"] is False
        assert to_res["code"] == "COMMAND_TIMEOUT"
        assert to_res["status"] == "timed_out"

        # Null byte rejected
        bad_res = mgr.run_command("echo hi\x00evil")
        assert bad_res["ok"] is False and bad_res["code"] == "INVALID_COMMAND"
    finally:
        mgr.shutdown()


def test_terminal_background_paging_list_cancel_and_shutdown(tmp_path: Path) -> None:
    mgr = TerminalManager(default_timeout_s=15.0)
    try:
        # Background command printing > 200 chars for paging
        bg = mgr.run_command(
            [sys.executable, "-c", "import sys; sys.stdout.write('0123456789' * 25); sys.stdout.flush()"],
            background=True,
        )
        assert bg["ok"] is True
        op_id = bg["operation_id"]

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st = mgr.op_status(op_id, offset=0, limit=100)
            if st["status"] != "running":
                break
            time.sleep(0.05)

        p1 = mgr.op_status(op_id, offset=0, limit=100)
        assert p1["ok"] is True
        assert p1["status"] == "succeeded"
        assert len(p1["stdout"]) == 100
        assert p1["stdout_eof"] is False
        assert p1["stdout_next_offset"] == 100

        p2 = mgr.op_status(op_id, offset=100, limit=200)
        assert len(p2["stdout"]) == 150
        assert p2["stdout_eof"] is True

        # Missing op
        assert mgr.op_status("op_missing")["code"] == "OPERATION_NOT_FOUND"

        # Cancelling already-finished op reports already_finished
        fin_cancel = mgr.op_cancel(op_id)
        assert fin_cancel["ok"] is True
        assert fin_cancel["already_finished"] is True
        assert fin_cancel["cancelled"] is False

        # op_list includes completed op
        listed = mgr.op_list()
        assert listed["ok"] is True
        assert listed["count"] >= 1
        assert any(item["operation_id"] == op_id for item in listed["operations"])

        # Cancel kills a SIGTERM-ignoring grandchild process tree (POSIX)
        if sys.platform != "win32":
            pid_file = tmp_path / "grandchild.pid"
            parent_code = (
                "import os, signal, subprocess, sys, time; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "gc = subprocess.Popen([sys.executable, '-c', "
                "\"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)\"]); "
                f"open({str(pid_file)!r}, 'w').write(str(gc.pid)); "
                "time.sleep(60)"
            )
            bg_tree = mgr.run_command([sys.executable, "-c", parent_code], background=True)
            assert bg_tree["ok"] is True

            wait_dl = time.monotonic() + 5.0
            while not pid_file.exists() and time.monotonic() < wait_dl:
                time.sleep(0.05)
            assert pid_file.exists(), "Grandchild PID file was not written"
            gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
            assert _pid_alive(gc_pid) is True

            assert mgr.op_list()["running_count"] >= 1
            cx = mgr.op_cancel(bg_tree["operation_id"])
            assert cx["ok"] is True
            assert cx["cancelled"] is True
            assert cx["status"] == "cancelled"

            kill_dl = time.monotonic() + 3.0
            while _pid_alive(gc_pid) and time.monotonic() < kill_dl:
                time.sleep(0.05)
            assert _pid_alive(gc_pid) is False, f"Grandchild PID {gc_pid} survived op_cancel!"

        # shutdown() cancels remaining running background ops
        bg_long = mgr.run_command([sys.executable, "-c", "import time; time.sleep(60)"], background=True)
        assert mgr.op_list()["running_count"] >= 1
        mgr.shutdown()
        assert mgr.op_status(bg_long["operation_id"])["status"] == "cancelled"
    finally:
        mgr.shutdown()


# ---------------------------------------------------------------------------
# 2. Safe File Operations
# ---------------------------------------------------------------------------

def test_file_ops_write_read_copy_move_list_and_overwrite_safety(tmp_path: Path) -> None:
    base = tmp_path / "sandbox"
    base.mkdir()

    # Write new file with mkdirs
    w1 = file_write("sub/hello.txt", "Xin chào v3!", base_dir=str(base), mkdirs=True)
    assert w1["ok"] is True
    assert w1["overwritten"] is False
    assert w1["bytes_written"] == len("Xin chào v3!".encode("utf-8"))
    assert len(w1["sha256"]) == 64

    # Refuse overwrite without overwrite=True
    w_refused = file_write("sub/hello.txt", "new", base_dir=str(base), overwrite=False)
    assert w_refused["ok"] is False
    assert w_refused["code"] == "FILE_EXISTS_OVERWRITE_REQUIRED"

    # Explicit overwrite succeeds
    w2 = file_write("sub/hello.txt", "0123456789ABCDEF", base_dir=str(base), overwrite=True)
    assert w2["ok"] is True and w2["overwritten"] is True

    # Paged read
    r1 = file_read("sub/hello.txt", base_dir=str(base), offset=0, limit=10)
    assert r1["ok"] is True
    assert r1["content"] == "0123456789"
    assert r1["eof"] is False
    assert r1["next_offset"] == 10
    assert r1["sha256"] == w2["sha256"]

    r2 = file_read("sub/hello.txt", base_dir=str(base), offset=10, limit=10)
    assert r2["content"] == "ABCDEF" and r2["eof"] is True

    # Copy: new, same-file no-truncate, overwrite refusal, explicit overwrite
    c1 = file_copy("sub/hello.txt", "sub/copy.txt", base_dir=str(base))
    assert c1["ok"] is True and c1["bytes_copied"] == 16 and c1["sha256"] == w2["sha256"]

    c_same_refuse = file_copy("sub/hello.txt", "sub/hello.txt", base_dir=str(base), overwrite=False)
    assert c_same_refuse["code"] == "FILE_EXISTS_OVERWRITE_REQUIRED"

    c_same_ok = file_copy("sub/hello.txt", "sub/hello.txt", base_dir=str(base), overwrite=True)
    assert c_same_ok["ok"] is True
    assert file_read("sub/hello.txt", base_dir=str(base))["content"] == "0123456789ABCDEF"

    c_refuse = file_copy("sub/hello.txt", "sub/copy.txt", base_dir=str(base), overwrite=False)
    assert c_refuse["code"] == "FILE_EXISTS_OVERWRITE_REQUIRED"

    c_over = file_copy("sub/hello.txt", "sub/copy.txt", base_dir=str(base), overwrite=True)
    assert c_over["ok"] is True and c_over["overwritten"] is True

    # Move: overwrite refusal, explicit overwrite, removes source
    m_refuse = file_move("sub/copy.txt", "sub/hello.txt", base_dir=str(base), overwrite=False)
    assert m_refuse["code"] == "FILE_EXISTS_OVERWRITE_REQUIRED"

    m_ok = file_move("sub/copy.txt", "sub/moved.txt", base_dir=str(base))
    assert m_ok["ok"] is True and m_ok["bytes_moved"] == 16
    assert not (base / "sub" / "copy.txt").exists()
    assert (base / "sub" / "moved.txt").exists()

    # List directory with max_entries truncation and symlink flag
    outside = tmp_path / "outside.txt"
    outside.write_text("ext", encoding="utf-8")
    (base / "sub" / "sym.txt").symlink_to(outside)

    lst = file_list("sub", base_dir=str(base))
    assert lst["ok"] is True and lst["count"] == 3 and lst["truncated"] is False
    sym_entry = next(e for e in lst["entries"] if e["name"] == "sym.txt")
    assert sym_entry["is_symlink"] is True and sym_entry["type"] == "symlink"

    lst_trunc = file_list("sub", base_dir=str(base), max_entries=1)
    assert lst_trunc["count"] == 1 and lst_trunc["truncated"] is True


def test_file_ops_block_traversal_null_byte_prefix_and_symlinks(tmp_path: Path) -> None:
    base = tmp_path / "root"
    sibling = tmp_path / "root_evil"
    base.mkdir()
    sibling.mkdir()
    secret = sibling / "secret.txt"
    secret.write_text("no-peeking", encoding="utf-8")

    # Traversal, absolute escape, prefix bypass, null byte
    for bad in ("../root_evil/secret.txt", str(secret), "a\x00b.txt", ""):
        p, err = _validate_safe_path(bad, base_dir=str(base))
        assert p is None and err is not None
        assert err["code"] == "PATH_TRAVERSAL_BLOCKED"

    # Symlink file & dangling symlink blocked across read/write/copy/move/list
    sym = base / "escape.txt"
    sym.symlink_to(secret)
    dangling = base / "dangling.txt"
    dangling.symlink_to(base / "nonexistent_target.txt")

    assert file_read("escape.txt", base_dir=str(base))["code"] == "SYMLINK_BLOCKED"
    assert file_write("escape.txt", "x", base_dir=str(base), overwrite=True)["code"] == "SYMLINK_BLOCKED"
    assert file_write("dangling.txt", "x", base_dir=str(base), overwrite=True)["code"] == "SYMLINK_BLOCKED"
    assert file_copy("escape.txt", "dst.txt", base_dir=str(base))["code"] == "SYMLINK_BLOCKED"
    assert file_move("escape.txt", "dst.txt", base_dir=str(base))["code"] == "SYMLINK_BLOCKED"

    sym_dir = base / "symdir"
    sym_dir.symlink_to(sibling)
    assert file_list("symdir", base_dir=str(base))["code"] == "SYMLINK_BLOCKED"
