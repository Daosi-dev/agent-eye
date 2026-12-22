"""Agent-Eye v3.0.0 tests for AuditStore and ContextArchive."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time

import pytest

from scripts.audit_store import AuditStore, REDACTED_VALUE, get_audit_db_path, redact_payload
from scripts.context_archive import (
    DEFAULT_PAGE_CHARS,
    MAX_PAGE_CHARS,
    RECALL_NOTE,
    ContextArchive,
    _safe_archive_path,
)


# ---------------------------------------------------------------------------
# 1. AuditStore
# ---------------------------------------------------------------------------

def test_audit_db_path_integrity_scoping(tmp_path: Path) -> None:
    assert get_audit_db_path(tmp_path, "medium") == tmp_path / "audit_medium.db"
    assert get_audit_db_path(tmp_path, "high") == tmp_path / "audit_high.db"
    with pytest.raises(ValueError, match="INVALID_INTEGRITY_TAG"):
        get_audit_db_path(tmp_path, "../escape")


def test_redact_payload_secrets_clipboard_and_truncation() -> None:
    payload = {
        "password": "pw",
        "api_key": "sk-123",
        "API-KEY": "sk-456",
        "auth_token": "tok",
        "session_key": "skey",
        "Cookie": "sid=xyz",
        "Authorization": "Bearer abc",
        "credentials": {"user": "admin"},
        "safe": "x" * 700,
        "clipboard": {"action": "set", "text": "c" * 400},
    }
    red = redact_payload(payload, max_str=512)
    for k in ("password", "api_key", "API-KEY", "auth_token", "session_key", "Cookie", "Authorization", "credentials"):
        assert red[k] == REDACTED_VALUE
    assert "...[truncated " in red["safe"]
    assert red["safe"].startswith("x" * 512)
    # Clipboard text capped at 256 chars
    assert "...[truncated 144 chars]" in red["clipboard"]["text"]
    assert len(red["clipboard"]["text"]) < 300

    # Circular reference guard
    cyc: dict[str, object] = {"a": 1}
    cyc["self"] = cyc
    assert redact_payload(cyc)["self"] == "[CIRCULAR]"


def test_audit_store_pruning_pagination_trace_and_stats(tmp_path: Path) -> None:
    db_path = get_audit_db_path(tmp_path, "medium")
    with AuditStore(db_path, max_events=5, max_age_days=14) as store:
        # Old event beyond max_age_days is auto-pruned (prune_interval=1 for max_events=5)
        old_ts = time.time() - (20 * 86_400)
        store.record(request_id="old", cmd="doctor", tier="sys", ok=True, elapsed_ms=1.0, ts=old_ts)
        assert store.stats()["total"] == 0

        # Explicit prune() removes aged rows inserted directly
        store._conn.execute(
            "INSERT INTO events (ts, iso_ts, request_id, cmd, ok) VALUES (?, '2020-01-01T00:00:00Z', 'old_sql', 'doctor', 1)",
            (old_ts,),
        )
        store._conn.commit()
        assert store.prune() == 1
        assert store.stats()["total"] == 0

        # Secret + clipboard auto-redaction on record
        store.record(
            request_id="r_clip",
            cmd="clipboard",
            tier="tier4_lowlevel",
            risk="mutating",
            ok=True,
            elapsed_ms=2.5,
            args={"action": "set", "text": "z" * 400, "token": "secret123"},
        )
        ev_clip = store.trace("r_clip")["items"][0]
        assert ev_clip["args"]["token"] == REDACTED_VALUE
        assert "...[truncated 144 chars]" in ev_clip["args"]["text"]

        # Record multi-step trace & trigger max_events=5 cap
        store.record(request_id="r_multi", cmd="snapshot", tier="tier1_browser", ok=True, elapsed_ms=10.0, state_id="st_1")
        store.record(request_id="r_multi", cmd="click", tier="tier1_browser", ok=False, error_code="STALE_STATE", retryable=True, elapsed_ms=5.0)
        store.record(request_id="r_3", cmd="windows", tier="win32", ok=True, elapsed_ms=3.0)
        store.record(request_id="r_4", cmd="doctor", tier="sys", ok=True, elapsed_ms=4.0)
        store.record(request_id="r_5", cmd="doctor", tier="sys", ok=True, elapsed_ms=6.0)

        # Should cap at max_events=5 (r_clip dropped)
        st = store.stats()
        assert st["total"] == 5
        assert st["ok_count"] == 4
        assert st["err_count"] == 1
        assert st["by_cmd"]["doctor"] == 2
        assert st["db_size_bytes"] > 0
        assert st["oldest_iso"] is not None and st["newest_iso"] is not None

        # Paged events + filters
        page1 = store.events(after_seq=0, limit=2)
        assert len(page1["items"]) == 2
        assert page1["has_more"] is True
        assert page1["next_after"] == page1["items"][-1]["seq"]
        assert page1["total"] == 5

        page2 = store.events(after_seq=page1["next_after"], limit=10)
        assert len(page2["items"]) == 3
        assert page2["has_more"] is False
        assert page2["next_after"] is None

        only_err = store.events(ok=False)
        assert only_err["total"] == 1 and only_err["items"][0]["error_code"] == "STALE_STATE"

        only_doc = store.events(cmd="doctor")
        assert only_doc["total"] == 2

        by_req = store.events(request_id="r_multi")
        assert by_req["total"] == 2

        tr = store.trace("r_multi")
        assert tr["count"] == 2
        assert tr["ok"] is False
        assert tr["total_elapsed_ms"] == 15.0

    with pytest.raises(RuntimeError, match="closed"):
        store.stats()


def test_audit_store_concurrent_writes() -> None:
    with AuditStore(":memory:", max_events=1000) as store:
        def _writer(tid: int) -> None:
            for i in range(25):
                store.record(request_id=f"t{tid}_{i}", cmd="ping", ok=True, elapsed_ms=0.5)

        threads = [threading.Thread(target=_writer, args=(t,)) for t in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert store.stats()["total"] == 100


# ---------------------------------------------------------------------------
# 2. ContextArchive
# ---------------------------------------------------------------------------

def test_safe_archive_path_blocks_traversal_ads_drive_and_symlinks(tmp_path: Path) -> None:
    archive_dir = tmp_path / "archives_medium"
    archive_dir.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")

    for bad in (
        "",
        "../secret.txt",
        "sub/../../secret.txt",
        "/etc/passwd",
        "\\windows\\system32",
        "C:\\temp\\evil.json",
        "file.txt:stream",
        "bad\x00name.txt",
        "bad<name>.txt",
    ):
        with pytest.raises(ValueError, match="PATH_TRAVERSAL_BLOCKED"):
            _safe_archive_path(archive_dir, bad)

    # Symlink file & dir blocked
    sym_file = archive_dir / "link.txt"
    sym_dir = archive_dir / "link_dir"
    sym_file.symlink_to(outside)
    sym_dir.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="SYMLINK_BLOCKED"):
        _safe_archive_path(archive_dir, "link.txt")
    with pytest.raises(ValueError, match="SYMLINK_BLOCKED"):
        _safe_archive_path(archive_dir, "link_dir/secret.txt")

    safe = _safe_archive_path(archive_dir, "nested/ok.jsonl")
    assert safe == (archive_dir / "nested" / "ok.jsonl").resolve()


def test_context_archive_save_list_recall_paging_and_symlink_swap(tmp_path: Path) -> None:
    big_text = "A" * 25_000
    with ContextArchive(tmp_path, integrity_tag="medium") as arc:
        info1 = arc.save_archive("first.txt", big_text, metadata={"tag": "test"})
        info2 = arc.save_archive("first.txt", "second payload")
        assert info1["archive_id"] != info2["archive_id"]
        assert info1["path"] != info2["path"]
        assert info1["total_chars"] == 25_000
        assert info1["size_bytes"] == 25_000
        assert len(info1["sha256"]) == 64

        listed = arc.list_archives()
        assert [item["archive_id"] for item in listed] == [info1["archive_id"], info2["archive_id"]]

        # Default limit is 6_000; > 20_000 clamps to 20_000
        p1 = arc.recall(info1["archive_id"])
        assert p1["limit"] == DEFAULT_PAGE_CHARS == 6_000
        assert len(p1["content"]) == 6_000
        assert p1["eof"] is False
        assert p1["next_offset"] == 6_000
        assert p1["note"] == RECALL_NOTE

        p_clamp = arc.recall(info1["archive_id"], offset=0, limit=999_999)
        assert p_clamp["limit"] == MAX_PAGE_CHARS == 20_000
        assert len(p_clamp["content"]) == 20_000
        assert p_clamp["eof"] is False
        assert p_clamp["next_offset"] == 20_000

        p_tail = arc.recall(info1["archive_id"], offset=20_000, limit=10_000)
        assert len(p_tail["content"]) == 5_000
        assert p_tail["eof"] is True
        assert p_tail["next_offset"] is None

        with pytest.raises(FileNotFoundError, match="ARCHIVE_NOT_FOUND"):
            arc.recall("arc_does_not_exist")

        # Post-save symlink swap must be blocked on recall
        outside = tmp_path / "outside.txt"
        outside.write_text("hijacked", encoding="utf-8")
        saved_path = Path(info2["path"])
        saved_path.unlink()
        saved_path.symlink_to(outside)
        with pytest.raises(ValueError, match="SYMLINK_BLOCKED"):
            arc.recall(info2["archive_id"])


def test_context_archive_build_handoff_5_sections_and_summary_file(tmp_path: Path) -> None:
    events = [
        {
            "seq": 1,
            "request_id": "r1",
            "cmd": "snapshot",
            "tier": "tier1_browser",
            "ok": True,
            "state_id": "st_dom_1",
            "policy": "strict",
            "args": {"url": "https://example.com/app", "title": "App"},
            "summary": {},
            "artifacts": ["snap1.png"],
        },
        {
            "seq": 2,
            "request_id": "r2",
            "cmd": "click",
            "tier": "tier1_browser",
            "ok": False,
            "error_code": "UIA_TIMEOUT",
            "retryable": True,
            "uncertain": True,
            "summary": {"message": "Timed out waiting for button"},
            "artifacts": ["snap2.png"],
        },
    ]

    with ContextArchive(tmp_path, integrity_tag="high") as arc:
        res = arc.build_handoff(events, objective="Submit checkout form", max_events=50)
        handoff = res["handoff"]
        assert {
            "objective_and_constraints",
            "verified_progress",
            "working_state",
            "unresolved_details",
            "remaining_work",
        }.issubset(handoff.keys())
        assert handoff["objective_and_constraints"]["objective"] == "Submit checkout form"
        assert len(handoff["verified_progress"]) == 1
        assert handoff["working_state"]["last_url"] == "https://example.com/app"
        assert handoff["working_state"]["last_state_id"] == "st_dom_1"
        assert len(handoff["unresolved_details"]["errors"]) == 1
        assert len(handoff["unresolved_details"]["uncertain_actions"]) == 1
        assert len(handoff["unresolved_details"]["timeouts"]) == 1
        assert len(handoff["unresolved_details"]["artifacts"]) == 2
        assert len(handoff["remaining_work"]) == 1
        for heading in (
            "## 1. Objective and Constraints",
            "## 2. Verified Progress",
            "## 3. Working State",
            "## 4. Unresolved Details",
            "## 5. Remaining Work",
        ):
            assert heading in res["markdown"]
        assert res["archive"]["archive_id"] in [a["archive_id"] for a in res["archives"]]

        # Valid summary_file embeds cleanly
        sf = tmp_path / "summary.md"
        sf.write_text("Custom handoff summary body.", encoding="utf-8")
        res_sf = arc.build_handoff(events, objective="With file", summary_file=str(sf))
        assert res_sf["handoff"]["mode"] == "summary_file"
        assert "Custom handoff summary body." in res_sf["markdown"]

        # Invalid summary_file cases (symlink, dir, missing)
        sym = tmp_path / "sym_summary.md"
        sym.symlink_to(sf)
        with pytest.raises(ValueError, match="SYMLINK_BLOCKED"):
            arc.build_handoff(events, summary_file=str(sym))
        with pytest.raises(ValueError, match="SUMMARY_FILE_NOT_REGULAR"):
            arc.build_handoff(events, summary_file=str(tmp_path))
        with pytest.raises(FileNotFoundError, match="SUMMARY_FILE_NOT_FOUND"):
            arc.build_handoff(events, summary_file=str(tmp_path / "missing.md"))
