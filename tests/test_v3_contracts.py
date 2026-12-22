"""Agent-Eye v3.0.0 contract tests: envelopes, exit codes, policy, idempotency, StateGuard, HeldInputLedger."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from scripts.contracts import (
    ERROR_META,
    EXIT_ERROR,
    EXIT_HUMAN_OR_POLICY,
    EXIT_OK,
    EXIT_STALE_OR_UNCERTAIN,
    RISK_MUTATING,
    RISK_READ_ONLY,
    RISK_UNCERTAIN,
    SCHEMA_VERSION,
    IdempotencyStore,
    check_policy,
    classify_action,
    err_envelope,
    exit_code_for,
    fingerprint_request,
    is_overwrite_action,
    is_v3_envelope,
    new_request_id,
    normalize_to_v3,
    ok_envelope,
    warning,
)
from scripts.input_ledger import HeldInputLedger
from scripts.state_guard import StateGuard, make_process_generation


# ---------------------------------------------------------------------------
# 1. Envelopes, Normalization Idempotency & Exit Codes
# ---------------------------------------------------------------------------

def test_schema_version_and_envelope_shapes() -> None:
    assert SCHEMA_VERSION == "3.0.0"
    rid1, rid2 = new_request_id(), new_request_id()
    assert rid1 != rid2 and len(rid1) == 32

    w = warning("SCREEN_CHANGED", "Desktop changed", {"hwnd": 12})
    assert w == {"code": "SCREEN_CHANGED", "message": "Desktop changed", "details": {"hwnd": 12}}

    ok_env = ok_envelope({"count": 3}, request_id=rid1, warnings=[w])
    assert ok_env == {"ok": True, "request_id": rid1, "data": {"count": 3}, "warnings": [w]}
    assert is_v3_envelope(ok_env) is True

    ok_no_warn = ok_envelope({"hello": "world"})
    assert ok_no_warn["ok"] is True
    assert isinstance(ok_no_warn["request_id"], str) and ok_no_warn["request_id"]
    assert ok_no_warn["data"] == {"hello": "world"}
    assert ok_no_warn["warnings"] == []
    assert is_v3_envelope(ok_no_warn) is True

    err_env = err_envelope("STALE_STATE", "Expired", request_id=rid2, details={"state_id": "st_1"})
    assert err_env["ok"] is False
    assert err_env["request_id"] == rid2
    assert "warnings" not in err_env
    assert err_env["error"] == {
        "code": "STALE_STATE",
        "message": "Expired",
        "retryable": True,
        "uncertain": False,
        "details": {"state_id": "st_1"},
    }
    assert is_v3_envelope(err_env) is True

    err_with_warn = err_envelope("INTERNAL_ERROR", "Boom", warnings=[w])
    assert err_with_warn["warnings"] == [w]
    assert is_v3_envelope(err_with_warn) is True

    # Negative validation cases
    assert is_v3_envelope({"ok": True, "count": 1}) is False
    assert is_v3_envelope({"ok": True, "request_id": "", "data": {}, "warnings": []}) is False
    assert is_v3_envelope({"ok": False, "request_id": "r1", "error": "oops"}) is False
    assert is_v3_envelope("not-a-dict") is False


def test_normalize_to_v3_idempotent_and_preserves_legacy_fields() -> None:
    w1 = warning("W1", "first")
    w2 = warning("W2", "second")

    # Success legacy dict -> v3 -> normalize again is identity
    legacy_ok = {"ok": True, "tier": "tier2_uia", "count": 5}
    v3_ok = normalize_to_v3(legacy_ok, request_id="req_fixed", warnings=[w1])
    assert is_v3_envelope(v3_ok) is True
    assert v3_ok["request_id"] == "req_fixed"
    assert v3_ok["data"] == {"tier": "tier2_uia", "count": 5}
    assert v3_ok["warnings"] == [w1]
    assert normalize_to_v3(v3_ok) is v3_ok
    merged_ok = normalize_to_v3(v3_ok, warnings=[w1, w2])
    assert merged_ok["warnings"] == [w1, w2]

    # Error legacy dict -> v3 -> normalize again is identity
    legacy_err = {"ok": False, "code": "UIA_TIMEOUT", "error": "timed out", "invoke_in_flight": True}
    v3_err = normalize_to_v3(legacy_err, request_id="req_err")
    assert is_v3_envelope(v3_err) is True
    assert v3_err["request_id"] == "req_err"
    assert v3_err["error"]["code"] == "UIA_TIMEOUT"
    assert v3_err["error"]["message"] == "timed out"
    assert v3_err["error"]["retryable"] is True
    assert v3_err["error"]["uncertain"] is True
    assert v3_err["error"]["details"] == {"invoke_in_flight": True}
    assert normalize_to_v3(v3_err) is v3_err
    merged_err = normalize_to_v3(v3_err, warnings=[w2])
    assert merged_err["warnings"] == [w2]

    # Dict already shaped as {"ok": True, "data": {...}} does not double-wrap data
    wrapped = normalize_to_v3({"ok": True, "data": {"a": 1}})
    assert wrapped["data"] == {"a": 1}

    # Non-dict / missing ok convert cleanly to INTERNAL_ERROR
    bad_type = normalize_to_v3(["nope"], request_id="r_bad")  # type: ignore[arg-type]
    assert bad_type["ok"] is False and bad_type["error"]["code"] == "INTERNAL_ERROR"
    no_ok = normalize_to_v3({"foo": "bar"}, request_id="r_nook")
    assert no_ok["ok"] is False and no_ok["error"]["code"] == "INTERNAL_ERROR"


def test_exit_codes_0_1_2_3() -> None:
    assert exit_code_for(ok_envelope({})) == EXIT_OK == 0

    for code in ("INTERNAL_ERROR", "UNKNOWN_COMMAND", "INVALID_JSON", "REF_NOT_FOUND", "FILE_EXISTS_OVERWRITE_REQUIRED", "PATH_TRAVERSAL_BLOCKED", "SYMLINK_BLOCKED", "IDEMPOTENCY_CONFLICT", "WAIT_TIMEOUT"):
        assert ERROR_META[code][2] == EXIT_ERROR == 1
        assert exit_code_for(err_envelope(code, "msg")) == 1

    for code in ("HUMAN_HANDOFF_REQUIRED", "ELEVATION_REQUIRED", "POLICY_DENIED", "USER_INTERRUPT"):
        assert ERROR_META[code][2] == EXIT_HUMAN_OR_POLICY == 2
        assert exit_code_for(err_envelope(code, "msg")) == 2

    for code in ("STALE_STATE", "PROCESS_GENERATION_MISMATCH", "UNCERTAIN_ACTION", "UIA_TIMEOUT", "CDP_TIMEOUT", "SERVICE_TRANSPORT_ERROR", "IDEMPOTENCY_IN_PROGRESS"):
        assert ERROR_META[code][2] == EXIT_STALE_OR_UNCERTAIN == 3
        assert exit_code_for(err_envelope(code, "msg")) == 3

    # Explicit uncertain=True escalates exit 1 codes to exit 3 (while keeping exit 2 codes at 2)
    assert exit_code_for(err_envelope("INTERNAL_ERROR", "mid-mutation", uncertain=True)) == 3
    assert exit_code_for(err_envelope("USER_INTERRUPT", "ctrl-c", uncertain=True)) == 2


# ---------------------------------------------------------------------------
# 2. Risk Classification & Policy Gate
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("cmd", "args", "expected"),
    [
        ("doctor", {}, RISK_READ_ONLY),
        ("ping", {}, RISK_READ_ONLY),
        ("windows", {}, RISK_READ_ONLY),
        ("snapshot", {"mode": "dom"}, RISK_READ_ONLY),
        ("extract", {}, RISK_READ_ONLY),
        ("wait", {}, RISK_READ_ONLY),
        ("browser_screenshot", {}, RISK_READ_ONLY),
        ("events", {}, RISK_READ_ONLY),
        ("trace", {"request_id": "abc"}, RISK_READ_ONLY),
        ("stats", {}, RISK_READ_ONLY),
        ("list_archives", {}, RISK_READ_ONLY),
        ("file_read", {"path": "a.txt"}, RISK_READ_ONLY),
        ("file_list", {"path": "."}, RISK_READ_ONLY),
        ("op_status", {"operation_id": "op_1"}, RISK_READ_ONLY),
        ("op_list", {}, RISK_READ_ONLY),
        ("cdp_clipboard", {"action": "get"}, RISK_READ_ONLY),
        ("cdp_clipboard", {"action": "set", "text": "x"}, RISK_MUTATING),
        ("cdp_clipboard", {}, RISK_MUTATING),
        ("clipboard", {"action": "get"}, RISK_READ_ONLY),
        ("clipboard", {"action": "set", "text": "x"}, RISK_MUTATING),
        ("terminal_run", {"action": "status", "operation_id": "op_1"}, RISK_READ_ONLY),
        ("terminal_run", {"action": "list"}, RISK_READ_ONLY),
        ("terminal_run", {"action": "run", "command": "echo hi"}, RISK_MUTATING),
        ("terminal_run", {"command": "echo hi"}, RISK_MUTATING),
        ("terminal_run", {"action": "cancel", "operation_id": "op_1"}, RISK_MUTATING),
        ("recall_context", {}, RISK_READ_ONLY),
        ("recall_context", {"action": "recall", "archive_id": "a1"}, RISK_READ_ONLY),
        ("recall_context", {"action": "list"}, RISK_READ_ONLY),
        ("recall_context", {"action": "status"}, RISK_READ_ONLY),
        ("recall_context", {"action": "compact"}, RISK_MUTATING),
        ("compact", {}, RISK_MUTATING),
        ("compact", {"dry_run": True}, RISK_READ_ONLY),
        ("downloads", {"action": "list"}, RISK_READ_ONLY),
        ("downloads", {"action": "status"}, RISK_READ_ONLY),
        ("downloads", {"action": "progress"}, RISK_READ_ONLY),
        ("downloads", {"action": "set_dir", "download_dir": "/tmp"}, RISK_MUTATING),
        ("tabs", {}, RISK_READ_ONLY),
        ("tabs", {"new": "https://example.com"}, RISK_MUTATING),
        ("tabs", {"switch": "1"}, RISK_MUTATING),
        ("tabs", {"close": "1"}, RISK_MUTATING),
        ("context", {"action": "list"}, RISK_READ_ONLY),
        ("context", {"action": "create"}, RISK_MUTATING),
        ("daemon", {"action": "status"}, RISK_READ_ONLY),
        ("daemon", {"action": "restart"}, RISK_MUTATING),
        ("tray", {"action": "status"}, RISK_READ_ONLY),
        ("hud", {"action": "status"}, RISK_READ_ONLY),
        ("eval", {"expr": "1+1"}, RISK_UNCERTAIN),
        ("batch", {"steps": []}, RISK_UNCERTAIN),
        ("brand_new_unknown_cmd", {}, RISK_MUTATING),
    ],
)
def test_classify_action(cmd: str, args: dict[str, Any], expected: str) -> None:
    assert classify_action(cmd, args) == expected


def test_check_policy_auto_vs_strict_and_overwrite() -> None:
    assert is_overwrite_action("file_write", {"overwrite": True}) is True
    assert is_overwrite_action("file_write", {"overwrite": False}) is False
    assert is_overwrite_action("file_copy", {"overwrite": True}) is True
    assert is_overwrite_action("file_move", {"overwrite": True}) is True
    assert is_overwrite_action("file_read", {"overwrite": True}) is False

    # auto allows mutating & uncertain
    assert check_policy("click", {"x": 1, "y": 2}, policy="auto", approve_tools=False) is None
    assert check_policy("eval", {"expr": "1+1"}, policy="auto", approve_tools=False) is None

    # strict allows read-only
    for ro_cmd, ro_args in (
        ("list_archives", {}),
        ("file_list", {}),
        ("op_list", {}),
        ("cdp_clipboard", {"action": "get"}),
        ("terminal_run", {"action": "status"}),
        ("terminal_run", {"action": "list"}),
        ("recall_context", {"action": "recall"}),
        ("downloads", {"action": "progress"}),
    ):
        assert check_policy(ro_cmd, ro_args, policy="strict", approve_tools=False) is None

    # strict denies mutating/uncertain/overwrite without approve_tools
    for deny_cmd, deny_args in (
        ("click", {"ref": "b1"}),
        ("eval", {"expr": "1+1"}),
        ("compact", {}),
        ("cdp_clipboard", {"action": "set", "text": "secret"}),
        ("terminal_run", {"command": "echo 1"}),
        ("file_write", {"path": "a.txt", "content": "hi", "overwrite": True}),
    ):
        denied = check_policy(deny_cmd, deny_args, policy="strict", approve_tools=False, request_id="r_pol")
        assert denied is not None
        assert is_v3_envelope(denied) is True
        assert denied["ok"] is False
        assert denied["request_id"] == "r_pol"
        assert denied["error"]["code"] == "POLICY_DENIED"
        assert exit_code_for(denied) == 2

    # strict allows mutating/uncertain/overwrite WITH approve_tools=True
    assert check_policy("file_write", {"path": "a.txt", "content": "hi", "overwrite": True}, policy="strict", approve_tools=True) is None
    assert check_policy("eval", {"expr": "1+1"}, policy="strict", approve_tools=True) is None

    # unknown policy mode fails closed
    bad_pol = check_policy("doctor", {}, policy="yolo")
    assert bad_pol is not None and bad_pol["error"]["code"] == "POLICY_DENIED"


# ---------------------------------------------------------------------------
# 3. IdempotencyStore (file WAL + :memory:)
# ---------------------------------------------------------------------------

def test_fingerprint_ignores_transient_keys() -> None:
    fp1 = fingerprint_request("click", {"ref": "b1", "request_id": "r1", "debug": True, "compact": True, "idempotency_key": "k1"})
    fp2 = fingerprint_request("click", {"ref": "b1", "request_id": "r2", "debug": False, "compact": False, "idempotency_key": "k2"})
    fp3 = fingerprint_request("click", {"ref": "b2"})
    assert fp1 == fp2
    assert fp1 != fp3


@pytest.mark.parametrize("mode", ["memory", "wal_file"])
def test_idempotency_store_replay_conflict_tamper_and_fail_release(tmp_path: Path, mode: str) -> None:
    db_path: str | Path = ":memory:" if mode == "memory" else tmp_path / "idem.db"
    with IdempotencyStore(db_path) as store:
        if mode == "wal_file":
            jmode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
            assert str(jmode).lower() == "wal"

        fp_a = fingerprint_request("file_write", {"path": "a.txt", "content": "hello"})
        fp_b = fingerprint_request("file_write", {"path": "a.txt", "content": "different"})

        assert store.reserve("k1", fp_a) == ("new", None)
        assert store.reserve("k1", fp_a) == ("in_progress", None)

        status_conflict, err_conflict = store.reserve("k1", fp_b)
        assert status_conflict == "conflict"
        assert err_conflict is not None and err_conflict["error"]["code"] == "IDEMPOTENCY_CONFLICT"

        env = ok_envelope({"bytes_written": 5}, request_id="req_k1")
        store.complete("k1", env)

        # Replay returns exact stored envelope
        st_rep, replayed = store.reserve("k1", fp_a)
        assert st_rep == "replay"
        assert replayed == env

        # fail_release must NOT delete completed entries
        store.fail_release("k1")
        assert store.reserve("k1", fp_a)[0] == "replay"

        # fail_release removes in_progress entries
        assert store.reserve("k2", fp_a) == ("new", None)
        store.fail_release("k2")
        assert store.reserve("k2", fp_a) == ("new", None)
        store.fail_release("k2")

        # Tamper detection on corrupted stored JSON
        if mode == "wal_file":
            conn = sqlite3.connect(str(db_path))
            conn.execute("UPDATE idempotency SET response_json = '{\"ok\":false}' WHERE key = 'k1'")
            conn.commit()
            conn.close()
        else:
            store._conn.execute("UPDATE idempotency SET response_json = '{\"ok\":false}' WHERE key = 'k1'")
        st_tamper, err_tamper = store.reserve("k1", fp_a)
        assert st_tamper == "conflict"
        assert err_tamper is not None and err_tamper["error"]["code"] == "IDEMPOTENCY_CONFLICT"

        stats = store.stats()
        assert stats["total"] >= 1


def test_idempotency_store_thread_safety(tmp_path: Path) -> None:
    store = IdempotencyStore(tmp_path / "idem_mt.db")
    fp = fingerprint_request("click", {"ref": "b1"})
    results: list[str] = []
    lock = threading.Lock()

    def _worker() -> None:
        st, _ = store.reserve("race-key", fp)
        with lock:
            results.append(st)

    threads = [threading.Thread(target=_worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count("new") == 1
    assert results.count("in_progress") == 9
    store.close()


# ---------------------------------------------------------------------------
# 4. StateGuard
# ---------------------------------------------------------------------------

def test_state_guard_lifecycle_expiry_mismatch_and_raw_coord_warning() -> None:
    now = {"t": 1000.0}
    guard = StateGuard(clock=lambda: now["t"])

    g1 = make_process_generation(100, 4242, 999999, [42, 7])
    g2 = make_process_generation(100, 4242, 999999, [42, 8])
    assert len(g1) == 64
    assert g1 == make_process_generation(100, 4242, 999999, "42,7")
    assert g1 != g2

    rec = guard.issue(
        "uia",
        window_hwnd=100,
        pid=4242,
        process_generation=g1,
        url=None,
        screen_hash="abc123",
        ttl_s=60.0,
    )
    guard.bind_ref("e1", rec.state_id)
    assert guard.get_ref_state("e1") == rec

    # Matching verify passes
    ok, err = guard.verify(rec.state_id, current_hwnd=100, current_pid=4242, current_process_generation=g1, current_screen_hash="abc123")
    assert ok is True and err is None

    # Generation mismatch -> PROCESS_GENERATION_MISMATCH (exit 3)
    ok, err = guard.verify(rec.state_id, current_process_generation=g2, request_id="r_gen")
    assert ok is False and err is not None
    assert err["error"]["code"] == "PROCESS_GENERATION_MISMATCH"
    assert exit_code_for(err) == 3

    # PID mismatch -> PROCESS_GENERATION_MISMATCH
    ok, err = guard.verify(rec.state_id, current_pid=9999)
    assert ok is False and err is not None and err["error"]["code"] == "PROCESS_GENERATION_MISMATCH"

    # HWND / screen_hash mismatch -> STALE_STATE (exit 3)
    ok, err = guard.verify(rec.state_id, current_hwnd=200)
    assert ok is False and err is not None and err["error"]["code"] == "STALE_STATE"
    ok, err = guard.verify(rec.state_id, current_screen_hash="zzz999")
    assert ok is False and err is not None and err["error"]["code"] == "STALE_STATE"

    # Raw coord warning on unchanged vs changed vision state
    vrec = guard.issue("vision", window_hwnd=100, process_generation=g1, screen_hash="h_old", ttl_s=60.0)
    assert guard.check_raw_coord_warning("vision", current_hwnd=100, current_process_generation=g1, current_screen_hash="h_old") is None
    w = guard.check_raw_coord_warning("vision", current_hwnd=100, current_process_generation=g1, current_screen_hash="h_new")
    assert w is not None and w["code"] == "SCREEN_CHANGED"
    assert w["details"]["state_id"] == vrec.state_id
    assert "screen_hash_changed" in w["details"]["reasons"]

    # Expiry prunes both state record and bound ref
    now["t"] += 61.0
    assert guard.get(rec.state_id) is None
    assert guard.get_ref_state("e1") is None
    ok, err = guard.verify(rec.state_id)
    assert ok is False and err is not None and err["error"]["code"] == "STALE_STATE"

    # Invalidate surface per HWND
    d1 = guard.issue("dom", window_hwnd=10, url="https://a.com", ttl_s=60.0)
    d2 = guard.issue("dom", window_hwnd=20, url="https://b.com", ttl_s=60.0)
    assert guard.invalidate_surface("dom", window_hwnd=10) == 1
    assert guard.get(d1.state_id) is None
    assert guard.get(d2.state_id) is not None
    stats = guard.stats()
    assert stats["active_states"] == 1
    assert stats["expired_total"] >= 2
    assert stats["invalidated_total"] == 1


# ---------------------------------------------------------------------------
# 5. HeldInputLedger
# ---------------------------------------------------------------------------

def test_held_input_ledger_lifo_unconfirmed_and_guard_owner() -> None:
    ledger = HeldInputLedger()
    order: list[tuple[str, int | str]] = []

    ledger.key_down("req1", "ctrl")
    ledger.mouse_down("req1", "left")
    ledger.key_down("req1", "shift")
    # Re-press deduplicates and moves ctrl to top of LIFO stack
    ledger.key_down("req1", "ctrl")
    assert ledger.snapshot()["total_held"] == 3

    with pytest.raises(ValueError):
        ledger.mouse_down("req1", "invalid_btn")

    rel = ledger.release_owner("req1", release_fn=lambda k, item: (order.append((k, item)), True)[1])
    assert rel["ok"] is True
    assert order == [("key", "ctrl"), ("key", "shift"), ("mouse", "left")]
    assert ledger.snapshot()["total_held"] == 0

    # Unconfirmed entries are retained when release_fn raises or returns False
    ledger.key_down("req2", 0x11)
    ledger.mouse_down("req2", "x1")

    def _flaky(kind: str, item: int | str) -> bool:
        if item == "x1":
            raise RuntimeError("SendInput denied")
        return False

    res_fail = ledger.release_owner("req2", release_fn=_flaky)
    assert res_fail["ok"] is False
    assert len(res_fail["unconfirmed"]) == 2
    snap = ledger.snapshot()
    assert snap["total_held"] == 2
    assert snap["unconfirmed_count"] == 2

    # Retry succeeds and clears retained items
    res_retry = ledger.release_all(release_fn=lambda _k, _i: True)
    assert res_retry["ok"] is True
    assert ledger.snapshot()["total_held"] == 0

    # guard_owner auto-releases on exception
    released_on_exc: list[tuple[str, int | str]] = []
    with pytest.raises(RuntimeError, match="boom"):
        with ledger.guard_owner("req3", release_fn=lambda k, i: (released_on_exc.append((k, i)), True)[1]):
            ledger.key_down("req3", "alt")
            ledger.mouse_down("req3", "right")
            raise RuntimeError("boom")
    assert released_on_exc == [("mouse", "right"), ("key", "alt")]
    assert ledger.snapshot()["total_held"] == 0
