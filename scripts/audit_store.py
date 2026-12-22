"""Integrity-scoped SQLite audit event store and payload redaction for Agent-Eye v3.0.0."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

REDACTED_VALUE = "[REDACTED]"
DEFAULT_MAX_STR = 512
DEFAULT_CLIPBOARD_MAX_STR = 256
DEFAULT_MAX_EVENTS = 10_000
DEFAULT_MAX_AGE_DAYS = 14
DEFAULT_QUERY_LIMIT = 100
MAX_QUERY_LIMIT = 1_000

_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|auth|cookie|credential|session[_-]?key|authorization)"
)
_SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_CLIPBOARD_CMDS = frozenset({"clipboard", "clipboard_get", "clipboard_set", "cdp_clipboard_get", "cdp_clipboard_set"})
_CLIPBOARD_KEYS = frozenset({
    "action", "text", "mode", "ok", "length", "chars", "truncated",
    "source", "target", "cdp_port", "cdp_url", "request_id",
})
_EVENT_COLS = (
    "seq, ts, iso_ts, request_id, cmd, tier, risk, ok, error_code, "
    "retryable, uncertain, elapsed_ms, state_id, policy, idempotency_key, "
    "args_json, summary_json, artifacts_json"
)


def _sanitize_integrity_tag(integrity_tag: str) -> str:
    tag = str(integrity_tag or "medium").strip().lower()
    if not _SAFE_TAG_RE.match(tag):
        raise ValueError(f"INVALID_INTEGRITY_TAG: {integrity_tag!r}")
    return tag


def get_audit_db_path(state_dir: Path, integrity_tag: str = "medium") -> Path:
    """Return the integrity-scoped SQLite audit database path."""
    return Path(state_dir) / f"audit_{_sanitize_integrity_tag(integrity_tag)}.db"


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _truncate_str(value: str, limit: int) -> str:
    return value if len(value) <= limit else f"{value[:limit]}...[truncated {len(value) - limit} chars]"


def _as_text(value: Any) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, (bytes, bytearray)) else str(value)


def _is_clipboard_mapping(mapping: dict[Any, Any]) -> bool:
    if str(mapping.get("cmd", "")).strip().lower() in _CLIPBOARD_CMDS:
        return True
    if str(mapping.get("tier", "")).strip().lower().startswith("clipboard"):
        return True
    return (
        str(mapping.get("action", "")).strip().lower() in {"get", "set"}
        and "text" in mapping
        and {str(k).lower() for k in mapping} <= _CLIPBOARD_KEYS
    )


def _redact_recursive(
    obj: Any, *, max_str: int, clipboard_max_str: int, in_clipboard: bool, seen: set[int], depth: int,
) -> Any:
    if depth > 32:
        return "...[truncated depth]"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, (str, bytes, bytearray, Path)):
        return _truncate_str(_as_text(obj), max_str)

    obj_id = id(obj)
    if obj_id in seen:
        return "[CIRCULAR]"
    if isinstance(obj, dict):
        seen.add(obj_id)
        try:
            clip_ctx = in_clipboard or _is_clipboard_mapping(obj)
            out: dict[str, Any] = {}
            for raw_k, raw_v in obj.items():
                k = str(raw_k)
                if _SENSITIVE_KEY_RE.search(k):
                    out[k] = REDACTED_VALUE
                elif clip_ctx and k.lower() == "text" and isinstance(raw_v, (str, bytes, bytearray)):
                    out[k] = _truncate_str(_as_text(raw_v), clipboard_max_str)
                else:
                    out[k] = _redact_recursive(
                        raw_v, max_str=max_str, clipboard_max_str=clipboard_max_str,
                        in_clipboard=clip_ctx or (k.lower() in _CLIPBOARD_CMDS), seen=seen, depth=depth + 1,
                    )
            return out
        finally:
            seen.discard(obj_id)
    if isinstance(obj, (list, tuple, set, frozenset)):
        seen.add(obj_id)
        try:
            return [
                _redact_recursive(
                    item, max_str=max_str, clipboard_max_str=clipboard_max_str,
                    in_clipboard=in_clipboard, seen=seen, depth=depth + 1,
                )
                for item in obj
            ]
        finally:
            seen.discard(obj_id)
    return _truncate_str(str(obj), max_str)


def redact_payload(obj: Any, *, max_str: int = DEFAULT_MAX_STR) -> Any:
    """Redact sensitive dictionary values and truncate overly long strings/clipboard text."""
    safe_max = max(0, int(max_str))
    return _redact_recursive(obj, max_str=safe_max, clipboard_max_str=min(safe_max, DEFAULT_CLIPBOARD_MAX_STR), in_clipboard=False, seen=set(), depth=0)


def _safe_json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def _safe_json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "seq": int(row["seq"]),
        "ts": float(row["ts"]),
        "iso_ts": row["iso_ts"],
        "request_id": row["request_id"],
        "cmd": row["cmd"],
        "tier": row["tier"],
        "risk": row["risk"],
        "ok": bool(row["ok"]),
        "error_code": row["error_code"],
        "retryable": bool(row["retryable"]),
        "uncertain": bool(row["uncertain"]),
        "elapsed_ms": float(row["elapsed_ms"]),
        "state_id": row["state_id"],
        "policy": row["policy"],
        "idempotency_key": row["idempotency_key"],
        "args": _safe_json_loads(row["args_json"], {}),
        "summary": _safe_json_loads(row["summary_json"], {}),
        "artifacts": _safe_json_loads(row["artifacts_json"], []),
    }


class AuditStore:
    """Thread-safe SQLite WAL audit trace store with redaction and bounded retention."""

    def __init__(self, db_path: Path | str, *, max_events: int = DEFAULT_MAX_EVENTS, max_age_days: int = DEFAULT_MAX_AGE_DAYS) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = Path(":memory:") if self._is_memory else Path(db_path)
        self.max_events = max(0, int(max_events))
        self.max_age_days = max(0, int(max_age_days))
        self._prune_interval = max(1, min(100, self.max_events // 5)) if self.max_events > 0 else 1
        self._insert_count = 0
        self._closed = False
        self._lock = threading.Lock()
        if not self._is_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(":memory:" if self._is_memory else str(self.db_path), timeout=10.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM events").fetchone()
            self._approx_count = int(row["cnt"]) if row is not None else 0

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout=5000")
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(
                "CREATE TABLE IF NOT EXISTS events ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, iso_ts TEXT NOT NULL, "
                "request_id TEXT NOT NULL, cmd TEXT NOT NULL, tier TEXT NOT NULL DEFAULT '', "
                "risk TEXT NOT NULL DEFAULT '', ok INTEGER NOT NULL, error_code TEXT, "
                "retryable INTEGER NOT NULL DEFAULT 0, uncertain INTEGER NOT NULL DEFAULT 0, "
                "elapsed_ms REAL NOT NULL DEFAULT 0.0, state_id TEXT, policy TEXT NOT NULL DEFAULT 'auto', "
                "idempotency_key TEXT, args_json TEXT NOT NULL DEFAULT '{}', "
                "summary_json TEXT NOT NULL DEFAULT '{}', artifacts_json TEXT NOT NULL DEFAULT '[]');"
                "CREATE INDEX IF NOT EXISTS idx_events_request_id ON events(request_id);"
                "CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);"
                "CREATE INDEX IF NOT EXISTS idx_events_cmd ON events(cmd);"
                "CREATE INDEX IF NOT EXISTS idx_events_ok ON events(ok);"
            )
            self._conn.commit()

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise RuntimeError("AuditStore is closed")

    def _prune_locked(self, *, now: float | None = None) -> int:
        deleted = 0
        current_ts = time.time() if now is None else float(now)
        if self.max_age_days >= 0:
            deleted += max(0, self._conn.execute("DELETE FROM events WHERE ts < ?", (current_ts - self.max_age_days * 86_400.0,)).rowcount or 0)
        if self.max_events == 0:
            cur = self._conn.execute("DELETE FROM events")
        else:
            cur = self._conn.execute("DELETE FROM events WHERE seq NOT IN (SELECT seq FROM events ORDER BY seq DESC LIMIT ?)", (self.max_events,))
        deleted += max(0, cur.rowcount or 0)
        self._conn.commit()
        cnt_row = self._conn.execute("SELECT COUNT(*) AS cnt FROM events").fetchone()
        self._approx_count = int(cnt_row["cnt"]) if cnt_row is not None else 0
        return deleted

    def record(
        self, *, request_id: str, cmd: str, tier: str = "", risk: str = "", ok: bool = True,
        error_code: str | None = None, retryable: bool = False, uncertain: bool = False,
        elapsed_ms: float = 0.0, state_id: str | None = None, policy: str = "auto",
        idempotency_key: str | None = None, args: Any = None, summary: Any = None,
        artifacts: Any = None, ts: float | None = None,
    ) -> int:
        """Record one redacted audit event and periodically enforce retention bounds."""
        event_ts = time.time() if ts is None else float(ts)
        cmd_str = str(cmd or "")
        is_clip_cmd = cmd_str.strip().lower() in _CLIPBOARD_CMDS
        clip_max = min(DEFAULT_MAX_STR, DEFAULT_CLIPBOARD_MAX_STR)
        red = lambda val, clip: _safe_json_dumps(
            _redact_recursive(val, max_str=DEFAULT_MAX_STR, clipboard_max_str=clip_max, in_clipboard=clip, seen=set(), depth=0)
        )
        with self._lock:
            self._ensure_open_locked()
            cur = self._conn.execute(
                "INSERT INTO events (ts, iso_ts, request_id, cmd, tier, risk, ok, error_code, retryable, uncertain, "
                "elapsed_ms, state_id, policy, idempotency_key, args_json, summary_json, artifacts_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event_ts, _utc_iso(event_ts), str(request_id or ""), cmd_str, str(tier or ""),
                    str(risk or ""), int(bool(ok)), str(error_code) if error_code is not None else None,
                    int(bool(retryable)), int(bool(uncertain)), float(elapsed_ms or 0.0),
                    str(state_id) if state_id is not None else None, str(policy or "auto"),
                    str(idempotency_key) if idempotency_key is not None else None,
                    red(args if args is not None else {}, is_clip_cmd),
                    red(summary if summary is not None else {}, is_clip_cmd),
                    red(artifacts if artifacts is not None else [], False),
                ),
            )
            seq = int(cur.lastrowid)
            self._conn.commit()
            self._insert_count += 1
            self._approx_count += 1
            if self._approx_count > self.max_events or self._insert_count % self._prune_interval == 0:
                self._prune_locked()
            return seq

    def prune(self) -> int:
        """Explicitly prune expired events and enforce max_events retention."""
        with self._lock:
            self._ensure_open_locked()
            return self._prune_locked()

    def events(
        self, *, after_seq: int = 0, limit: int = DEFAULT_QUERY_LIMIT,
        cmd: str | None = None, ok: bool | None = None, request_id: str | None = None,
    ) -> dict[str, Any]:
        """Return a paged slice of events ordered by ascending seq."""
        safe_after, safe_limit = max(0, int(after_seq)), max(1, min(int(limit), MAX_QUERY_LIMIT))
        clauses: list[str] = []
        params: list[Any] = []
        for col, val in (("cmd", cmd), ("ok", int(bool(ok)) if ok is not None else None), ("request_id", request_id)):
            if val is not None:
                clauses.append(f"{col} = ?")
                params.append(val if col == "ok" else str(val))
        total_where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        page_where = f"WHERE {' AND '.join(['seq > ?', *clauses])}"
        with self._lock:
            self._ensure_open_locked()
            total_row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM events {total_where}", params).fetchone()
            rows = self._conn.execute(
                f"SELECT {_EVENT_COLS} FROM events {page_where} ORDER BY seq ASC LIMIT ?",
                [safe_after, *params, safe_limit + 1],
            ).fetchall()
        has_more = len(rows) > safe_limit
        items = [_row_to_event(r) for r in rows[:safe_limit]]
        return {"items": items, "next_after": items[-1]["seq"] if has_more and items else None, "has_more": has_more, "total": int(total_row["cnt"]) if total_row is not None else 0}

    def trace(self, request_id: str) -> dict[str, Any]:
        """Return all events associated with a single request_id in chronological order."""
        rid = str(request_id or "")
        with self._lock:
            self._ensure_open_locked()
            rows = self._conn.execute(f"SELECT {_EVENT_COLS} FROM events WHERE request_id = ? ORDER BY seq ASC", (rid,)).fetchall()
        items = [_row_to_event(r) for r in rows]
        return {"request_id": rid, "items": items, "count": len(items), "ok": all(i["ok"] for i in items) if items else None, "total_elapsed_ms": round(sum(i["elapsed_ms"] for i in items), 3)}

    def stats(self) -> dict[str, Any]:
        """Return aggregate audit counts, latency average, time bounds, and DB size."""
        with self._lock:
            self._ensure_open_locked()
            srow = self._conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN ok = 1 THEN 1 ELSE 0 END), 0) AS ok_count, "
                "COALESCE(SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END), 0) AS err_count, COALESCE(AVG(elapsed_ms), 0.0) AS avg_elapsed_ms, "
                "MIN(iso_ts) AS oldest_iso, MAX(iso_ts) AS newest_iso FROM events"
            ).fetchone()
            cmd_rows = self._conn.execute("SELECT cmd, COUNT(*) AS cnt FROM events GROUP BY cmd ORDER BY cnt DESC, cmd ASC").fetchall()
            tier_rows = self._conn.execute("SELECT tier, COUNT(*) AS cnt FROM events GROUP BY tier ORDER BY cnt DESC, tier ASC").fetchall()
        db_size_bytes = 0
        if not self._is_memory:
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{self.db_path}{suffix}")
                try:
                    if p.is_file():
                        db_size_bytes += p.stat().st_size
                except OSError:
                    pass
        return {
            "total": int(srow["total"]) if srow is not None else 0,
            "ok_count": int(srow["ok_count"]) if srow is not None else 0,
            "err_count": int(srow["err_count"]) if srow is not None else 0,
            "by_cmd": {str(r["cmd"]): int(r["cnt"]) for r in cmd_rows},
            "by_tier": {str(r["tier"]): int(r["cnt"]) for r in tier_rows},
            "avg_elapsed_ms": round(float(srow["avg_elapsed_ms"] or 0.0), 3) if srow is not None else 0.0,
            "db_size_bytes": db_size_bytes,
            "oldest_iso": srow["oldest_iso"] if srow is not None else None,
            "newest_iso": srow["newest_iso"] if srow is not None else None,
        }

    def close(self) -> None:
        """Close the underlying SQLite connection safely."""
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._conn.close()
                except Exception:
                    pass

    def __enter__(self) -> AuditStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


__all__ = ["AuditStore", "DEFAULT_MAX_AGE_DAYS", "DEFAULT_MAX_EVENTS", "DEFAULT_MAX_STR", "REDACTED_VALUE", "get_audit_db_path", "redact_payload"]
