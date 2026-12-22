"""Agent-Eye v3.0.0 core contracts, error taxonomy, policy gate, and idempotency store.

Pure stdlib + sqlite3 only (no pydantic/fastapi). Windows-first Python 3.10+.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
import uuid

SCHEMA_VERSION = "3.0.0"

# Canonical CLI exit codes
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_HUMAN_OR_POLICY = 2
EXIT_STALE_OR_UNCERTAIN = 3

# Action risk classifications
RISK_READ_ONLY = "read-only"
RISK_MUTATING = "mutating"
RISK_UNCERTAIN = "uncertain"

TRANSIENT_FINGERPRINT_KEYS = frozenset({"request_id", "idempotency_key", "debug", "compact"})

# Error taxonomy: code -> (retryable, uncertain, exit_code)
_ERR_STATIC = (
    "INTERNAL_ERROR", "UNKNOWN_COMMAND", "UNKNOWN_BATCH_ACTION", "INVALID_JSON",
    "INVALID_STEPS_JSON", "INVALID_ACTION", "INVALID_ELEMENT", "INVALID_SHORTCUT",
    "INVALID_PATH", "INVALID_STATE_ID", "MISSING_TARGET", "MISSING_KEY",
    "MISSING_EXPRESSION", "MISSING_OPTION", "MISSING_STEPS", "MISSING_URL",
    "REF_NOT_FOUND", "WINDOW_NOT_FOUND", "ELEMENT_NOT_FOUND", "ELEMENT_NOT_EDITABLE",
    "OPTION_NOT_FOUND", "TAB_NOT_FOUND", "DIALOG_EDIT_NOT_FOUND", "STEPS_FILE_NOT_FOUND",
    "ARCHIVE_NOT_FOUND", "FILE_NOT_FOUND", "OCR_TEXT_NOT_FOUND", "NO_BROWSER_FOUND",
    "NO_CDP_ENDPOINT", "JS_EVAL_ERROR", "PROTECTED_PROCESS", "BLOCKED_SHORTCUT",
    "AUTH_FAILED", "UIA_VALUE_UNSUPPORTED", "UIA_NO_WINDOW", "UIA_NO_ROOT",
    "UIA_NO_BOUNDS", "UIA_NO_PATTERN_HAS_BOUNDS", "UIA_NOT_FOUND", "OCR_UNAVAILABLE",
    "UNKNOWN_KEY", "COMMAND_FAILED", "FILE_EXISTS_OVERWRITE_REQUIRED",
    "PATH_TRAVERSAL_BLOCKED", "SYMLINK_BLOCKED", "OPERATION_NOT_FOUND",
    "IDEMPOTENCY_CONFLICT",
)
_ERR_RETRYABLE = (
    "LAUNCH_FAILED", "NAVIGATION_FAILED", "NEW_TAB_FAILED", "CLOSE_TAB_FAILED",
    "SCREENSHOT_FAILED", "DESKTOP_CAPTURE_UNAVAILABLE", "UIA_EMPTY_TREE", "UIA_ERROR",
    "OCR_WORKER_CRASH", "CLIPBOARD_LOCKED", "CDP_ERROR", "CDP_CONNECTION_ERROR",
    "CDP_START_TIMEOUT", "DAEMON_START_FAILED", "DAEMON_UNAVAILABLE", "HUD_START_TIMEOUT",
    "COMMAND_TIMEOUT", "WAIT_TIMEOUT", "WAIT_TEXT_TIMEOUT", "WAIT_WINDOW_TIMEOUT",
)

ERROR_META: dict[str, tuple[bool, bool, int]] = {
    **{c: (False, False, EXIT_ERROR) for c in _ERR_STATIC},
    **{c: (True, False, EXIT_ERROR) for c in _ERR_RETRYABLE},
    # Exit 2: human handoff / elevation / policy denial / user interrupt
    "HUMAN_HANDOFF_REQUIRED": (False, False, EXIT_HUMAN_OR_POLICY),
    "ELEVATION_REQUIRED": (False, False, EXIT_HUMAN_OR_POLICY),
    "POLICY_DENIED": (False, False, EXIT_HUMAN_OR_POLICY),
    "USER_INTERRUPT": (False, True, EXIT_HUMAN_OR_POLICY),
    # Exit 3: stale state / process generation mismatch / uncertain outcome
    "STALE_STATE": (True, False, EXIT_STALE_OR_UNCERTAIN),
    "PROCESS_GENERATION_MISMATCH": (True, False, EXIT_STALE_OR_UNCERTAIN),
    "UNCERTAIN_ACTION": (False, True, EXIT_STALE_OR_UNCERTAIN),
    "UIA_TIMEOUT": (True, True, EXIT_STALE_OR_UNCERTAIN),
    "CDP_TIMEOUT": (True, True, EXIT_STALE_OR_UNCERTAIN),
    "SERVICE_TRANSPORT_ERROR": (True, True, EXIT_STALE_OR_UNCERTAIN),
    "RPC_ERROR": (True, True, EXIT_STALE_OR_UNCERTAIN),
    "IDEMPOTENCY_IN_PROGRESS": (True, True, EXIT_STALE_OR_UNCERTAIN),
}

_ALWAYS_READ_ONLY_CMDS = frozenset({
    "doctor", "ping", "windows", "snapshot", "extract", "wait", "browser_screenshot",
    "events", "trace", "stats", "list_archives", "op_status", "operation_status",
    "op_list", "operation_list", "file_read", "file_list",
})
_UNCERTAIN_CMDS = frozenset({"eval", "batch", "run_command", "terminal", "shell", "exec"})
_OVERWRITE_CMDS = frozenset({"file_write", "file_copy", "file_move"})
_ACTION_READ_ONLY: dict[str, tuple[str, frozenset[str]]] = {
    "clipboard": ("", frozenset({"get"})),
    "cdp_clipboard": ("", frozenset({"get"})),
    "terminal_run": ("run", frozenset({"status", "list"})),
    "recall_context": ("recall", frozenset({"recall", "list", "status"})),
    "daemon": ("", frozenset({"status"})),
    "tray": ("", frozenset({"status"})),
    "hud": ("", frozenset({"status"})),
    "downloads": ("list", frozenset({"list", "status", "progress"})),
    "context": ("list", frozenset({"list"})),
}

_OK_ENVELOPE_KEYS = frozenset({"ok", "request_id", "data", "warnings"})
_ERR_ENVELOPE_KEYS = frozenset({"ok", "request_id", "error", "warnings"})
_ERR_BODY_REQUIRED_KEYS = frozenset({"code", "message", "retryable", "uncertain", "details"})
_RESERVED_ERR_KEYS = frozenset(
    {"ok", "request_id", "error", "code", "message", "retryable", "uncertain", "details"}
)


def new_request_id() -> str:
    """Return a fresh 32-char lowercase hex UUID4 request identifier."""
    return uuid.uuid4().hex


def warning(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Construct a structured v3.0.0 warning entry."""
    return {"code": str(code), "message": str(message), "details": dict(details) if details else {}}


def error_meta(code: str) -> tuple[bool, bool, int]:
    """Return (retryable, uncertain, exit_code) for an error code."""
    return ERROR_META.get(str(code), (False, False, EXIT_ERROR))


def ok_envelope(
    data: dict[str, Any],
    *,
    request_id: str | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a strict v3.0.0 success envelope."""
    return {
        "ok": True,
        "request_id": request_id or new_request_id(),
        "data": dict(data),
        "warnings": list(warnings) if warnings else [],
    }


def err_envelope(
    code: str,
    message: str,
    *,
    request_id: str | None = None,
    retryable: bool | None = None,
    uncertain: bool | None = None,
    details: dict[str, Any] | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a strict v3.0.0 error envelope."""
    def_retry, def_unc, _ = error_meta(code)
    env: dict[str, Any] = {
        "ok": False,
        "request_id": request_id or new_request_id(),
        "error": {
            "code": str(code),
            "message": str(message),
            "retryable": def_retry if retryable is None else bool(retryable),
            "uncertain": def_unc if uncertain is None else bool(uncertain),
            "details": dict(details) if details else {},
        },
    }
    if warnings:
        env["warnings"] = list(warnings)
    return env


def _is_warning_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _merge_warnings(existing: list[dict[str, Any]], extra: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    merged = list(existing)
    for item in extra or ():
        if item not in merged:
            merged.append(item)
    return merged


def is_v3_envelope(obj: Any) -> bool:
    """Return True if obj already conforms strictly to the v3.0.0 envelope schema."""
    if not isinstance(obj, dict) or not isinstance(obj.get("request_id"), str) or not obj["request_id"]:
        return False
    if obj.get("ok") is True:
        return (
            set(obj) <= _OK_ENVELOPE_KEYS
            and isinstance(obj.get("data"), dict)
            and _is_warning_list(obj.get("warnings"))
        )
    if obj.get("ok") is False:
        err = obj.get("error")
        return (
            set(obj) <= _ERR_ENVELOPE_KEYS
            and isinstance(err, dict)
            and _ERR_BODY_REQUIRED_KEYS.issubset(err)
            and isinstance(err.get("code"), str)
            and isinstance(err.get("message"), str)
            and isinstance(err.get("retryable"), bool)
            and isinstance(err.get("uncertain"), bool)
            and isinstance(err.get("details"), dict)
            and ("warnings" not in obj or _is_warning_list(obj["warnings"]))
        )
    return False


def normalize_to_v3(
    legacy: dict[str, Any],
    *,
    request_id: str | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Convert a legacy internal dict into a strict v3.0.0 envelope (idempotent on v3 inputs)."""
    if not isinstance(legacy, dict):
        return err_envelope(
            "INTERNAL_ERROR",
            f"Invalid response payload type: {type(legacy).__name__}",
            request_id=request_id,
            warnings=warnings,
        )

    if is_v3_envelope(legacy):
        existing_w = legacy["warnings"] if legacy["ok"] is True else legacy.get("warnings", [])
        merged_w = _merge_warnings(existing_w, warnings)
        if merged_w == existing_w:
            return legacy
        if legacy["ok"] is True:
            return {"ok": True, "request_id": legacy["request_id"], "data": dict(legacy["data"]), "warnings": merged_w}
        out: dict[str, Any] = {"ok": False, "request_id": legacy["request_id"], "error": dict(legacy["error"])}
        if merged_w:
            out["warnings"] = merged_w
        return out

    raw_rid = legacy.get("request_id")
    rid = raw_rid if isinstance(raw_rid, str) and raw_rid else (request_id or new_request_id())
    has_valid_w = _is_warning_list(legacy.get("warnings"))
    merged_w = _merge_warnings(legacy["warnings"] if has_valid_w else [], warnings)

    ok_val = legacy.get("ok")
    if ok_val is True:
        skip = {"ok", "request_id", *({"warnings"} if has_valid_w else ())}
        payload = {k: v for k, v in legacy.items() if k not in skip}
        data = dict(payload["data"]) if set(payload) == {"data"} and isinstance(payload["data"], dict) else payload
        return ok_envelope(data, request_id=rid, warnings=merged_w)

    if ok_val is False or "error" in legacy or "code" in legacy:
        raw_err = legacy.get("error")
        is_err_dict = isinstance(raw_err, dict)
        src = raw_err if is_err_dict else legacy
        code = str(src.get("code") or legacy.get("code") or "INTERNAL_ERROR")
        msg_src = (
            raw_err.get("message") if is_err_dict and raw_err.get("message") is not None
            else (raw_err if not is_err_dict and raw_err is not None else legacy.get("message"))
        )
        message = str(msg_src) if msg_src is not None else code
        retryable = src["retryable"] if isinstance(src.get("retryable"), bool) else None
        uncertain = src["uncertain"] if isinstance(src.get("uncertain"), bool) else None
        details = dict(src["details"]) if isinstance(src.get("details"), dict) else {}
        reserved = _RESERVED_ERR_KEYS | ({"warnings"} if has_valid_w else set())
        for k, v in legacy.items():
            if k not in reserved and k not in details:
                details[k] = v
        return err_envelope(
            code,
            message,
            request_id=rid,
            retryable=retryable,
            uncertain=uncertain,
            details=details,
            warnings=merged_w or None,
        )

    return err_envelope(
        "INTERNAL_ERROR",
        "Missing boolean 'ok' field in response envelope.",
        request_id=rid,
        details={"raw": dict(legacy)},
        warnings=merged_w or None,
    )


def exit_code_for(envelope: dict[str, Any]) -> int:
    """Map a v3.0.0 (or legacy) response envelope to a canonical CLI exit code."""
    if not isinstance(envelope, dict):
        return EXIT_ERROR
    if envelope.get("ok") is True:
        return EXIT_OK
    err = envelope.get("error")
    src = err if isinstance(err, dict) else envelope
    code = str(src.get("code") or "INTERNAL_ERROR")
    _, _, mapped = error_meta(code)
    if mapped in (EXIT_HUMAN_OR_POLICY, EXIT_STALE_OR_UNCERTAIN):
        return mapped
    return EXIT_STALE_OR_UNCERTAIN if src.get("uncertain") is True else mapped


def is_overwrite_action(cmd: str, args: dict[str, Any] | None = None) -> bool:
    """Return True if command is a file write/copy/move requesting overwrite=True."""
    return (cmd or "").strip().lower() in _OVERWRITE_CMDS and bool((args or {}).get("overwrite"))


def classify_action(cmd: str, args: dict[str, Any] | None = None) -> str:
    """Classify a command as 'read-only', 'mutating', or 'uncertain' (unknown defaults to mutating)."""
    c = (cmd or "").strip().lower()
    a = args or {}
    if c in _ALWAYS_READ_ONLY_CMDS:
        return RISK_READ_ONLY
    if c in _UNCERTAIN_CMDS:
        return RISK_UNCERTAIN
    if c == "tabs":
        if any(a.get(k) is not None for k in ("new", "switch", "close")):
            return RISK_MUTATING
        return RISK_READ_ONLY if str(a.get("action") or "list").strip().lower() == "list" else RISK_MUTATING
    if c == "compact":
        return RISK_READ_ONLY if bool(a.get("dry_run")) else RISK_MUTATING
    rule = _ACTION_READ_ONLY.get(c)
    if rule is not None:
        default_action, ro_actions = rule
        return RISK_READ_ONLY if str(a.get("action") or default_action).strip().lower() in ro_actions else RISK_MUTATING
    return RISK_MUTATING


def check_policy(
    cmd: str,
    args: dict[str, Any] | None = None,
    *,
    policy: str = "auto",
    approve_tools: bool = False,
    request_id: str | None = None,
) -> dict[str, Any] | None:
    """Evaluate execution policy; return None when allowed or a POLICY_DENIED envelope."""
    p = (policy or "auto").strip().lower()
    risk = classify_action(cmd, args)
    overwrite = is_overwrite_action(cmd, args)
    if p not in {"auto", "strict"}:
        return err_envelope(
            "POLICY_DENIED",
            f"Unknown policy mode: {policy!r}. Expected 'auto' or 'strict'.",
            request_id=request_id,
            details={"cmd": cmd, "risk": risk, "policy": policy, "overwrite": overwrite},
        )
    if p == "strict" and (risk in {RISK_MUTATING, RISK_UNCERTAIN} or overwrite) and not approve_tools:
        detail = (
            "Overwrite operations require explicit --overwrite and --approve-tools under strict policy."
            if overwrite
            else f"Command '{cmd}' ({risk}) is denied under strict policy; pass --approve-tools to allow."
        )
        return err_envelope(
            "POLICY_DENIED",
            detail,
            request_id=request_id,
            details={"cmd": cmd, "risk": risk, "policy": p, "overwrite": overwrite, "approve_tools_required": True},
        )
    return None


def fingerprint_request(cmd: str, args: dict[str, Any] | None = None) -> str:
    """Compute canonical JSON SHA-256 fingerprint, ignoring transient transport keys."""
    cleaned = {k: v for k, v in (args or {}).items() if k not in TRANSIENT_FINGERPRINT_KEYS}
    canonical = json.dumps(
        {"cmd": str(cmd), "args": cleaned}, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IdempotencyStore:
    """Thread-safe SQLite-backed idempotency ledger with integrity verification."""

    def __init__(self, db_path: str | Path | None = None, *, ttl_s: float = 86_400.0) -> None:
        self._lock = threading.RLock()
        self._ttl_s = float(ttl_s)
        self._is_memory = db_path is None or str(db_path) == ":memory:"
        if self._is_memory:
            target = ":memory:"
        else:
            p = Path(db_path)  # type: ignore[arg-type]
            p.parent.mkdir(parents=True, exist_ok=True)
            target = str(p)

        # isolation_level=None lets us manage BEGIN IMMEDIATE / COMMIT explicitly.
        self._conn = sqlite3.connect(target, timeout=30.0, isolation_level=None, check_same_thread=False)
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS idempotency (
                    key TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT,
                    byte_length INTEGER,
                    response_sha256 TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )"""
            )

    @staticmethod
    def fingerprint_request(cmd: str, args: dict[str, Any] | None = None) -> str:
        """Compute canonical request SHA-256 fingerprint."""
        return fingerprint_request(cmd, args)

    @contextmanager
    def _tx(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def _prune_locked(self, now: float) -> None:
        if self._ttl_s > 0:
            self._conn.execute(
                "DELETE FROM idempotency WHERE status = 'completed' AND updated_at < ?",
                (now - self._ttl_s,),
            )

    def reserve(self, key: str, fingerprint: str) -> tuple[str, dict[str, Any] | None]:
        """Reserve an idempotency key: returns ('new'|'replay'|'in_progress'|'conflict', payload)."""
        if not isinstance(key, str) or not key.strip():
            raise ValueError("idempotency key must be a non-empty string")
        if not isinstance(fingerprint, str) or not fingerprint.strip():
            raise ValueError("fingerprint must be a non-empty string")

        now = time.time()
        with self._tx():
            self._prune_locked(now)
            row = self._conn.execute(
                "SELECT fingerprint, status, response_json, byte_length, response_sha256 FROM idempotency WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO idempotency VALUES (?, ?, 'in_progress', NULL, NULL, NULL, ?, ?)",
                    (key, fingerprint, now, now),
                )
                return ("new", None)

        stored_fp, status, response_json, byte_length, response_sha256 = row
        if stored_fp != fingerprint:
            return (
                "conflict",
                err_envelope(
                    "IDEMPOTENCY_CONFLICT",
                    f"Idempotency key '{key}' was already used with a different request payload.",
                    details={"idempotency_key": key, "expected_fingerprint": stored_fp, "actual_fingerprint": fingerprint},
                ),
            )
        if status == "completed" and response_json is not None:
            raw_bytes = response_json.encode("utf-8")
            actual_bytes, actual_sha = len(raw_bytes), hashlib.sha256(raw_bytes).hexdigest()
            if actual_bytes != byte_length or actual_sha != response_sha256:
                return (
                    "conflict",
                    err_envelope(
                        "IDEMPOTENCY_CONFLICT",
                        f"Stored response integrity check failed for idempotency key '{key}'.",
                        details={
                            "idempotency_key": key,
                            "expected_bytes": byte_length,
                            "actual_bytes": actual_bytes,
                            "expected_sha256": response_sha256,
                            "actual_sha256": actual_sha,
                        },
                    ),
                )
            return ("replay", json.loads(response_json))
        return ("in_progress", None)

    def complete(self, key: str, envelope: dict[str, Any]) -> None:
        """Persist canonical JSON response envelope with UTF-8 byte length and SHA-256."""
        canonical = json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        raw_bytes = canonical.encode("utf-8")
        with self._tx():
            cur = self._conn.execute(
                """UPDATE idempotency SET status='completed', response_json=?, byte_length=?,
                   response_sha256=?, updated_at=? WHERE key=?""",
                (canonical, len(raw_bytes), hashlib.sha256(raw_bytes).hexdigest(), time.time(), key),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Idempotency key not reserved: {key}")

    def fail_release(self, key: str) -> None:
        """Release an in-progress reservation; completed entries are never removed."""
        with self._tx():
            self._conn.execute("DELETE FROM idempotency WHERE key = ? AND status = 'in_progress'", (key,))

    def stats(self) -> dict[str, Any]:
        """Return lightweight counts for diagnostics."""
        with self._lock:
            self._prune_locked(time.time())
            rows = self._conn.execute("SELECT status, COUNT(*) FROM idempotency GROUP BY status").fetchall()
        counts = {str(s): int(c) for s, c in rows}
        completed, in_progress = counts.get("completed", 0), counts.get("in_progress", 0)
        return {"total": completed + in_progress, "completed": completed, "in_progress": in_progress}

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> IdempotencyStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
