"""Agent-Eye v3.0.0 core contracts, error taxonomy, policy gate, and idempotency store.

Pure stdlib + sqlite3 only (no pydantic/fastapi). Windows-first Python 3.10+.
"""

from __future__ import annotations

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

# Transient request fields excluded from idempotency request fingerprints
TRANSIENT_FINGERPRINT_KEYS = frozenset(
    {"request_id", "idempotency_key", "debug", "compact"}
)

# Error taxonomy: code -> (retryable, uncertain, exit_code)
ERROR_META: dict[str, tuple[bool, bool, int]] = {
    # Exit 1: normal errors
    "INTERNAL_ERROR": (False, False, EXIT_ERROR),
    "UNKNOWN_COMMAND": (False, False, EXIT_ERROR),
    "UNKNOWN_BATCH_ACTION": (False, False, EXIT_ERROR),
    "INVALID_JSON": (False, False, EXIT_ERROR),
    "INVALID_STEPS_JSON": (False, False, EXIT_ERROR),
    "INVALID_ACTION": (False, False, EXIT_ERROR),
    "INVALID_ELEMENT": (False, False, EXIT_ERROR),
    "INVALID_SHORTCUT": (False, False, EXIT_ERROR),
    "INVALID_PATH": (False, False, EXIT_ERROR),
    "INVALID_STATE_ID": (False, False, EXIT_ERROR),
    "MISSING_TARGET": (False, False, EXIT_ERROR),
    "MISSING_KEY": (False, False, EXIT_ERROR),
    "MISSING_EXPRESSION": (False, False, EXIT_ERROR),
    "MISSING_OPTION": (False, False, EXIT_ERROR),
    "MISSING_STEPS": (False, False, EXIT_ERROR),
    "MISSING_URL": (False, False, EXIT_ERROR),
    "REF_NOT_FOUND": (False, False, EXIT_ERROR),
    "WINDOW_NOT_FOUND": (False, False, EXIT_ERROR),
    "ELEMENT_NOT_FOUND": (False, False, EXIT_ERROR),
    "ELEMENT_NOT_EDITABLE": (False, False, EXIT_ERROR),
    "OPTION_NOT_FOUND": (False, False, EXIT_ERROR),
    "TAB_NOT_FOUND": (False, False, EXIT_ERROR),
    "DIALOG_EDIT_NOT_FOUND": (False, False, EXIT_ERROR),
    "STEPS_FILE_NOT_FOUND": (False, False, EXIT_ERROR),
    "ARCHIVE_NOT_FOUND": (False, False, EXIT_ERROR),
    "FILE_NOT_FOUND": (False, False, EXIT_ERROR),
    "OCR_TEXT_NOT_FOUND": (False, False, EXIT_ERROR),
    "NO_BROWSER_FOUND": (False, False, EXIT_ERROR),
    "NO_CDP_ENDPOINT": (False, False, EXIT_ERROR),
    "LAUNCH_FAILED": (True, False, EXIT_ERROR),
    "NAVIGATION_FAILED": (True, False, EXIT_ERROR),
    "NEW_TAB_FAILED": (True, False, EXIT_ERROR),
    "CLOSE_TAB_FAILED": (True, False, EXIT_ERROR),
    "SCREENSHOT_FAILED": (True, False, EXIT_ERROR),
    "JS_EVAL_ERROR": (False, False, EXIT_ERROR),
    "PROTECTED_PROCESS": (False, False, EXIT_ERROR),
    "BLOCKED_SHORTCUT": (False, False, EXIT_ERROR),
    "DESKTOP_CAPTURE_UNAVAILABLE": (True, False, EXIT_ERROR),
    "AUTH_FAILED": (False, False, EXIT_ERROR),
    "UIA_VALUE_UNSUPPORTED": (False, False, EXIT_ERROR),
    "UIA_NO_WINDOW": (False, False, EXIT_ERROR),
    "UIA_NO_ROOT": (False, False, EXIT_ERROR),
    "UIA_NO_BOUNDS": (False, False, EXIT_ERROR),
    "UIA_NO_PATTERN_HAS_BOUNDS": (False, False, EXIT_ERROR),
    "UIA_NOT_FOUND": (False, False, EXIT_ERROR),
    "UIA_EMPTY_TREE": (True, False, EXIT_ERROR),
    "UIA_ERROR": (True, False, EXIT_ERROR),
    "OCR_UNAVAILABLE": (False, False, EXIT_ERROR),
    "OCR_WORKER_CRASH": (True, False, EXIT_ERROR),
    "CLIPBOARD_LOCKED": (True, False, EXIT_ERROR),
    "UNKNOWN_KEY": (False, False, EXIT_ERROR),
    "CDP_ERROR": (True, False, EXIT_ERROR),
    "CDP_CONNECTION_ERROR": (True, False, EXIT_ERROR),
    "CDP_START_TIMEOUT": (True, False, EXIT_ERROR),
    "DAEMON_START_FAILED": (True, False, EXIT_ERROR),
    "DAEMON_UNAVAILABLE": (True, False, EXIT_ERROR),
    "HUD_START_TIMEOUT": (True, False, EXIT_ERROR),
    "COMMAND_FAILED": (False, False, EXIT_ERROR),
    "COMMAND_TIMEOUT": (True, False, EXIT_ERROR),
    "FILE_EXISTS_OVERWRITE_REQUIRED": (False, False, EXIT_ERROR),
    "PATH_TRAVERSAL_BLOCKED": (False, False, EXIT_ERROR),
    "SYMLINK_BLOCKED": (False, False, EXIT_ERROR),
    "OPERATION_NOT_FOUND": (False, False, EXIT_ERROR),
    "IDEMPOTENCY_CONFLICT": (False, False, EXIT_ERROR),
    "WAIT_TIMEOUT": (True, False, EXIT_ERROR),
    "WAIT_TEXT_TIMEOUT": (True, False, EXIT_ERROR),
    "WAIT_WINDOW_TIMEOUT": (True, False, EXIT_ERROR),
    # Exit 2: human handoff / UAC elevation / policy denial / user interrupt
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

_ALWAYS_READ_ONLY_CMDS = frozenset(
    {
        "doctor",
        "ping",
        "windows",
        "snapshot",
        "extract",
        "wait",
        "browser_screenshot",
        "events",
        "trace",
        "stats",
        "list_archives",
        "op_status",
        "operation_status",
        "op_list",
        "operation_list",
        "file_read",
        "file_list",
    }
)

_UNCERTAIN_CMDS = frozenset(
    {
        "eval",
        "batch",
        "run_command",
        "terminal",
        "shell",
        "exec",
    }
)

_OVERWRITE_CMDS = frozenset({"file_write", "file_copy", "file_move"})

_OK_ENVELOPE_KEYS = frozenset({"ok", "request_id", "data", "warnings"})
_ERR_ENVELOPE_KEYS = frozenset({"ok", "request_id", "error", "warnings"})
_ERR_BODY_REQUIRED_KEYS = frozenset(
    {"code", "message", "retryable", "uncertain", "details"}
)


def new_request_id() -> str:
    """Return a fresh unique request identifier (32-char lowercase hex UUID4)."""
    return uuid.uuid4().hex


def warning(
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct a structured v3.0.0 warning entry."""
    return {
        "code": str(code),
        "message": str(message),
        "details": dict(details) if details else {},
    }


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
    rid = request_id if request_id else new_request_id()
    return {
        "ok": True,
        "request_id": rid,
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
    default_retryable, default_uncertain, _ = error_meta(code)
    rid = request_id if request_id else new_request_id()
    env: dict[str, Any] = {
        "ok": False,
        "request_id": rid,
        "error": {
            "code": str(code),
            "message": str(message),
            "retryable": default_retryable if retryable is None else bool(retryable),
            "uncertain": default_uncertain if uncertain is None else bool(uncertain),
            "details": dict(details) if details else {},
        },
    }
    if warnings:
        env["warnings"] = list(warnings)
    return env


def _is_warning_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _merge_warnings(
    existing: list[dict[str, Any]],
    extra: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    merged = list(existing)
    if extra:
        for item in extra:
            if item not in merged:
                merged.append(item)
    return merged


def is_v3_envelope(obj: Any) -> bool:
    """Return True if obj already conforms strictly to the v3.0.0 envelope schema."""
    if not isinstance(obj, dict):
        return False
    rid = obj.get("request_id")
    if not isinstance(rid, str) or not rid:
        return False
    ok_val = obj.get("ok")
    if ok_val is True:
        return (
            set(obj.keys()) <= _OK_ENVELOPE_KEYS
            and isinstance(obj.get("data"), dict)
            and _is_warning_list(obj.get("warnings"))
        )
    if ok_val is False:
        err = obj.get("error")
        if not (
            set(obj.keys()) <= _ERR_ENVELOPE_KEYS
            and isinstance(err, dict)
            and _ERR_BODY_REQUIRED_KEYS.issubset(err.keys())
            and isinstance(err.get("code"), str)
            and isinstance(err.get("message"), str)
            and isinstance(err.get("retryable"), bool)
            and isinstance(err.get("uncertain"), bool)
            and isinstance(err.get("details"), dict)
        ):
            return False
        if "warnings" in obj and not _is_warning_list(obj["warnings"]):
            return False
        return True
    return False


def normalize_to_v3(
    legacy: dict[str, Any],
    *,
    request_id: str | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Convert a legacy internal engine dict into a strict v3.0.0 envelope.

    Idempotent when passed a payload that already satisfies the v3.0.0 schema.
    """
    if not isinstance(legacy, dict):
        return err_envelope(
            "INTERNAL_ERROR",
            f"Invalid response payload type: {type(legacy).__name__}",
            request_id=request_id,
            warnings=warnings,
        )

    if is_v3_envelope(legacy):
        if legacy["ok"] is True:
            existing_w = legacy["warnings"]
            merged_w = _merge_warnings(existing_w, warnings)
            if merged_w == existing_w:
                return legacy
            return {
                "ok": True,
                "request_id": legacy["request_id"],
                "data": dict(legacy["data"]),
                "warnings": merged_w,
            }
        existing_w = legacy.get("warnings", [])
        merged_w = _merge_warnings(existing_w, warnings)
        if merged_w == existing_w:
            return legacy
        out = {
            "ok": False,
            "request_id": legacy["request_id"],
            "error": dict(legacy["error"]),
        }
        if merged_w:
            out["warnings"] = merged_w
        return out

    raw_rid = legacy.get("request_id")
    rid = raw_rid if isinstance(raw_rid, str) and raw_rid else (request_id or new_request_id())
    existing_w = legacy["warnings"] if _is_warning_list(legacy.get("warnings")) else []
    merged_w = _merge_warnings(existing_w, warnings)

    ok_val = legacy.get("ok")
    if ok_val is True:
        skip_keys = {"ok", "request_id"}
        if _is_warning_list(legacy.get("warnings")):
            skip_keys.add("warnings")
        payload_keys = {k: v for k, v in legacy.items() if k not in skip_keys}
        if set(payload_keys.keys()) == {"data"} and isinstance(payload_keys["data"], dict):
            data = dict(payload_keys["data"])
        else:
            data = payload_keys
        return ok_envelope(data, request_id=rid, warnings=merged_w)

    if ok_val is False or "error" in legacy or "code" in legacy:
        raw_err = legacy.get("error")
        if isinstance(raw_err, dict):
            code = str(raw_err.get("code") or legacy.get("code") or "INTERNAL_ERROR")
            msg_src = raw_err.get("message")
            if msg_src is None:
                msg_src = legacy.get("message")
            message = str(msg_src) if msg_src is not None else code
            retryable = (
                raw_err["retryable"] if isinstance(raw_err.get("retryable"), bool) else None
            )
            uncertain = (
                raw_err["uncertain"] if isinstance(raw_err.get("uncertain"), bool) else None
            )
            details = (
                dict(raw_err["details"])
                if isinstance(raw_err.get("details"), dict)
                else {}
            )
            reserved = {"ok", "request_id", "error", "code", "message", "retryable", "uncertain", "details"}
            if _is_warning_list(legacy.get("warnings")):
                reserved.add("warnings")
            for k, v in legacy.items():
                if k not in reserved and k not in details:
                    details[k] = v
        else:
            code = str(legacy.get("code") or "INTERNAL_ERROR")
            msg_src = raw_err if raw_err is not None else legacy.get("message")
            message = str(msg_src) if msg_src is not None else code
            retryable = (
                legacy["retryable"] if isinstance(legacy.get("retryable"), bool) else None
            )
            uncertain = (
                legacy["uncertain"] if isinstance(legacy.get("uncertain"), bool) else None
            )
            details = (
                dict(legacy["details"])
                if isinstance(legacy.get("details"), dict)
                else {}
            )
            reserved = {"ok", "request_id", "error", "code", "message", "retryable", "uncertain", "details"}
            if _is_warning_list(legacy.get("warnings")):
                reserved.add("warnings")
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
    if isinstance(err, dict):
        code = str(err.get("code") or "INTERNAL_ERROR")
        explicit_uncertain = err.get("uncertain") is True
    else:
        code = str(envelope.get("code") or "INTERNAL_ERROR")
        explicit_uncertain = envelope.get("uncertain") is True

    _, _, mapped_exit = error_meta(code)
    if mapped_exit == EXIT_HUMAN_OR_POLICY:
        return EXIT_HUMAN_OR_POLICY
    if mapped_exit == EXIT_STALE_OR_UNCERTAIN:
        return EXIT_STALE_OR_UNCERTAIN
    if explicit_uncertain:
        return EXIT_STALE_OR_UNCERTAIN
    return mapped_exit


def is_overwrite_action(cmd: str, args: dict[str, Any] | None = None) -> bool:
    """Return True if command is a file write/copy/move requesting overwrite=True."""
    c = (cmd or "").strip().lower()
    a = args or {}
    return c in _OVERWRITE_CMDS and bool(a.get("overwrite"))


def classify_action(cmd: str, args: dict[str, Any] | None = None) -> str:
    """Classify a command as 'read-only', 'mutating', or 'uncertain'.

    Unknown commands and actions default to 'mutating' (fail-closed NOCA rule).
    """
    c = (cmd or "").strip().lower()
    a = args or {}

    if c in _ALWAYS_READ_ONLY_CMDS:
        return RISK_READ_ONLY

    if c in _UNCERTAIN_CMDS:
        return RISK_UNCERTAIN

    if c == "tabs":
        if a.get("new") is not None or a.get("switch") is not None or a.get("close") is not None:
            return RISK_MUTATING
        action = str(a.get("action") or "list").strip().lower()
        return RISK_READ_ONLY if action == "list" else RISK_MUTATING

    if c in {"clipboard", "cdp_clipboard"}:
        action = str(a.get("action") or "").strip().lower()
        return RISK_READ_ONLY if action == "get" else RISK_MUTATING

    if c == "terminal_run":
        action = str(a.get("action") or "run").strip().lower()
        return RISK_READ_ONLY if action in {"status", "list"} else RISK_MUTATING

    if c == "recall_context":
        action = str(a.get("action") or "recall").strip().lower()
        return RISK_READ_ONLY if action in {"recall", "list", "status"} else RISK_MUTATING

    if c in {"daemon", "tray", "hud"}:
        action = str(a.get("action") or "").strip().lower()
        return RISK_READ_ONLY if action == "status" else RISK_MUTATING

    if c == "downloads":
        action = str(a.get("action") or "list").strip().lower()
        return RISK_READ_ONLY if action in {"list", "status", "progress"} else RISK_MUTATING

    if c == "context":
        action = str(a.get("action") or "list").strip().lower()
        return RISK_READ_ONLY if action == "list" else RISK_MUTATING

    if c == "compact":
        return RISK_READ_ONLY if bool(a.get("dry_run")) else RISK_MUTATING

    return RISK_MUTATING


def check_policy(
    cmd: str,
    args: dict[str, Any] | None = None,
    *,
    policy: str = "auto",
    approve_tools: bool = False,
    request_id: str | None = None,
) -> dict[str, Any] | None:
    """Evaluate execution policy; return None when allowed or a POLICY_DENIED envelope.

    Under 'strict' policy, mutating/uncertain commands (including file overwrites)
    require approve_tools=True. No pending approval queue is used.
    """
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
            details={
                "cmd": cmd,
                "risk": risk,
                "policy": p,
                "overwrite": overwrite,
                "approve_tools_required": True,
            },
        )

    return None


def fingerprint_request(cmd: str, args: dict[str, Any] | None = None) -> str:
    """Compute canonical JSON SHA-256 fingerprint, ignoring transient transport keys."""
    cleaned_args = {
        k: v for k, v in (args or {}).items() if k not in TRANSIENT_FINGERPRINT_KEYS
    }
    canonical = json.dumps(
        {"cmd": str(cmd), "args": cleaned_args},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IdempotencyStore:
    """Thread-safe SQLite-backed idempotency ledger with integrity verification.

    Pass db_path=None or ':memory:' for an in-memory store suitable for tests.
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        ttl_s: float = 86_400.0,
    ) -> None:
        self._lock = threading.RLock()
        self._ttl_s = float(ttl_s)
        if db_path is None or str(db_path) == ":memory:":
            target = ":memory:"
            self._is_memory = True
        else:
            p = Path(db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            target = str(p)
            self._is_memory = False

        # isolation_level=None lets us manage BEGIN IMMEDIATE / COMMIT explicitly.
        self._conn = sqlite3.connect(
            target,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        with self._lock:
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS idempotency (
                    key TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT,
                    byte_length INTEGER,
                    response_sha256 TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )

    @staticmethod
    def fingerprint_request(cmd: str, args: dict[str, Any] | None = None) -> str:
        """Compute canonical request SHA-256 fingerprint."""
        return fingerprint_request(cmd, args)

    def _prune_locked(self, now: float) -> None:
        if self._ttl_s > 0:
            cutoff = now - self._ttl_s
            self._conn.execute(
                "DELETE FROM idempotency WHERE status = 'completed' AND updated_at < ?",
                (cutoff,),
            )

    def reserve(self, key: str, fingerprint: str) -> tuple[str, dict[str, Any] | None]:
        """Reserve an idempotency key for execution.

        Returns one of:
        - ("new", None): key reserved; caller should execute and call complete() or fail_release().
        - ("replay", stored_envelope): previously completed with matching fingerprint and verified hash.
        - ("in_progress", None): another request with the same key and fingerprint is running.
        - ("conflict", err_envelope): fingerprint mismatch or stored response integrity failure.
        """
        if not isinstance(key, str) or not key.strip():
            raise ValueError("idempotency key must be a non-empty string")
        if not isinstance(fingerprint, str) or not fingerprint.strip():
            raise ValueError("fingerprint must be a non-empty string")

        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._prune_locked(now)
                row = self._conn.execute(
                    """
                    SELECT fingerprint, status, response_json, byte_length, response_sha256
                    FROM idempotency
                    WHERE key = ?
                    """,
                    (key,),
                ).fetchone()

                if row is None:
                    self._conn.execute(
                        """
                        INSERT INTO idempotency (
                            key, fingerprint, status, response_json,
                            byte_length, response_sha256, created_at, updated_at
                        ) VALUES (?, ?, 'in_progress', NULL, NULL, NULL, ?, ?)
                        """,
                        (key, fingerprint, now, now),
                    )
                    self._conn.execute("COMMIT")
                    return ("new", None)

                stored_fp, status, response_json, byte_length, response_sha256 = row
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

        if stored_fp != fingerprint:
            return (
                "conflict",
                err_envelope(
                    "IDEMPOTENCY_CONFLICT",
                    f"Idempotency key '{key}' was already used with a different request payload.",
                    details={
                        "idempotency_key": key,
                        "expected_fingerprint": stored_fp,
                        "actual_fingerprint": fingerprint,
                    },
                ),
            )

        if status == "in_progress":
            return ("in_progress", None)

        if status == "completed" and response_json is not None:
            raw_bytes = response_json.encode("utf-8")
            actual_bytes = len(raw_bytes)
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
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
        canonical = json.dumps(
            envelope,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        raw_bytes = canonical.encode("utf-8")
        byte_length = len(raw_bytes)
        digest = hashlib.sha256(raw_bytes).hexdigest()
        now = time.time()

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cur = self._conn.execute(
                    """
                    UPDATE idempotency
                    SET status = 'completed',
                        response_json = ?,
                        byte_length = ?,
                        response_sha256 = ?,
                        updated_at = ?
                    WHERE key = ?
                    """,
                    (canonical, byte_length, digest, now, key),
                )
                if cur.rowcount == 0:
                    raise KeyError(f"Idempotency key not reserved: {key}")
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def fail_release(self, key: str) -> None:
        """Release an in-progress reservation rejected prior to any side effect.

        Completed entries are never removed by this method.
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "DELETE FROM idempotency WHERE key = ? AND status = 'in_progress'",
                    (key,),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def stats(self) -> dict[str, Any]:
        """Return lightweight counts for diagnostics."""
        with self._lock:
            self._prune_locked(time.time())
            rows = self._conn.execute(
                "SELECT status, COUNT(*) FROM idempotency GROUP BY status"
            ).fetchall()
        counts = {str(status): int(cnt) for status, cnt in rows}
        completed = counts.get("completed", 0)
        in_progress = counts.get("in_progress", 0)
        return {
            "total": completed + in_progress,
            "completed": completed,
            "in_progress": in_progress,
        }

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> IdempotencyStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
