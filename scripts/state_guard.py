"""Agent-Eye v3.0.0 state freshness guard and process generation tracker.

Prevents stale-ref / recycled-HWND / cross-navigation side effects using bounded
process-generation digests and TTL-scoped surface records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import threading
import time
from typing import Any, Callable
import uuid

from scripts.contracts import err_envelope, warning

VALID_SURFACES = frozenset({"dom", "uia", "vision"})
_MAX_RUNTIME_ID_CHARS = 512


def make_process_generation(
    hwnd: int,
    pid: int,
    creation_filetime: int,
    runtime_id: str | list[int] | None = None,
) -> str:
    """Return a bounded 64-char SHA-256 hex digest identifying a window/process lifetime."""
    if runtime_id is None:
        norm_rid = ""
    elif isinstance(runtime_id, str):
        norm_rid = runtime_id[:_MAX_RUNTIME_ID_CHARS]
    else:
        norm_rid = ",".join(str(int(part)) for part in runtime_id)[:_MAX_RUNTIME_ID_CHARS]
    payload = json.dumps(
        {
            "hwnd": int(hwnd or 0),
            "pid": int(pid or 0),
            "creation_filetime": int(creation_filetime or 0),
            "runtime_id": norm_rid,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class StateRecord:
    """Snapshot state token bound to a surface and optional window/process anchors."""

    state_id: str
    surface: str
    window_hwnd: int | None = None
    pid: int | None = None
    process_generation: str | None = None
    url: str | None = None
    screen_hash: str | None = None
    created_at: float = 0.0
    ttl_s: float = 120.0
    meta: dict[str, Any] = field(default_factory=dict)

    def is_expired(self, now: float | None = None) -> bool:
        """Return True if this state record has exceeded its TTL."""
        current = time.time() if now is None else now
        return self.ttl_s <= 0 or (current - self.created_at) >= self.ttl_s


class StateGuard:
    """Thread-safe registry for surface state tokens and ref-to-state bindings."""

    def __init__(
        self,
        *,
        max_records: int = 512,
        default_ttl_s: float = 120.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_records < 1:
            raise ValueError("max_records must be >= 1")
        self._lock = threading.RLock()
        self._max_records = int(max_records)
        self._default_ttl_s = float(default_ttl_s)
        self._clock = clock or time.time
        self._records: dict[str, StateRecord] = {}
        self._refs: dict[str, str] = {}
        self._latest_by_surface: dict[str, str] = {}
        self._issued_total = 0
        self._invalidated_total = 0
        self._expired_total = 0

    def _normalize_surface(self, surface: str) -> str:
        surf = (surface or "").strip().lower()
        if surf not in VALID_SURFACES:
            raise ValueError(f"Invalid surface {surface!r}; expected one of {sorted(VALID_SURFACES)}")
        return surf

    def _drop_ids_locked(self, ids_to_drop: set[str]) -> None:
        if not ids_to_drop:
            return
        for sid in ids_to_drop:
            self._records.pop(sid, None)
        for ref in [r for r, sid in self._refs.items() if sid in ids_to_drop]:
            self._refs.pop(ref, None)
        for surf, latest_id in list(self._latest_by_surface.items()):
            if latest_id in ids_to_drop:
                replacement = next((sid for sid in reversed(self._records) if self._records[sid].surface == surf), None)
                if replacement is None:
                    self._latest_by_surface.pop(surf, None)
                else:
                    self._latest_by_surface[surf] = replacement

    def _prune_locked(self, now: float) -> int:
        expired = {sid for sid, rec in self._records.items() if rec.is_expired(now)}
        if expired:
            self._expired_total += len(expired)
            self._drop_ids_locked(expired)
        if len(self._records) > self._max_records:
            self._drop_ids_locked(set(list(self._records)[: len(self._records) - self._max_records]))
        for ref in [r for r, sid in self._refs.items() if sid not in self._records]:
            self._refs.pop(ref, None)
        return len(expired)

    def issue(
        self,
        surface: str,
        *,
        window_hwnd: int | None = None,
        pid: int | None = None,
        process_generation: str | None = None,
        url: str | None = None,
        screen_hash: str | None = None,
        ttl_s: float = 120.0,
        meta: dict[str, Any] | None = None,
    ) -> StateRecord:
        """Issue and store a fresh StateRecord for a snapshot surface."""
        surf = self._normalize_surface(surface)
        effective_ttl = self._default_ttl_s if ttl_s is None else float(ttl_s)
        now = self._clock()
        rec = StateRecord(
            state_id=f"st_{surf}_{uuid.uuid4().hex[:16]}",
            surface=surf,
            window_hwnd=int(window_hwnd) if window_hwnd is not None else None,
            pid=int(pid) if pid is not None else None,
            process_generation=process_generation,
            url=url,
            screen_hash=screen_hash,
            created_at=now,
            ttl_s=effective_ttl,
            meta=dict(meta) if meta else {},
        )
        with self._lock:
            self._records[rec.state_id] = rec
            self._latest_by_surface[surf] = rec.state_id
            self._issued_total += 1
            self._prune_locked(now)
        return rec

    def get(self, state_id: str) -> StateRecord | None:
        """Return a non-expired StateRecord, pruning expired entries on access."""
        if not state_id:
            return None
        with self._lock:
            self._prune_locked(self._clock())
            return self._records.get(state_id)

    def bind_ref(self, ref: str, state_id: str) -> None:
        """Associate a snapshot element ref (e.g. 'b1', 'e3') with a state_id."""
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError("ref must be a non-empty string")
        with self._lock:
            self._prune_locked(self._clock())
            self._refs[ref] = state_id

    def get_ref_state(self, ref: str) -> StateRecord | None:
        """Return the active StateRecord bound to ref, or None if missing/expired."""
        if not ref:
            return None
        with self._lock:
            self._prune_locked(self._clock())
            state_id = self._refs.get(ref)
            if state_id is None:
                return None
            rec = self._records.get(state_id)
            if rec is None:
                self._refs.pop(ref, None)
            return rec

    def verify(
        self,
        state_id: str | None,
        *,
        current_hwnd: int | None = None,
        current_pid: int | None = None,
        current_process_generation: str | None = None,
        current_url: str | None = None,
        current_screen_hash: str | None = None,
        request_id: str | None = None,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Verify an action precondition against a stored state_id."""
        if state_id is None:
            return (True, None)
        rec = self.get(state_id)
        if rec is None:
            return (
                False,
                err_envelope(
                    "STALE_STATE",
                    f"State '{state_id}' is unknown, expired, or invalidated.",
                    request_id=request_id,
                    details={"state_id": state_id, "reason": "missing_or_expired"},
                ),
            )

        checks = (
            ("PROCESS_GENERATION_MISMATCH", "generation", rec.process_generation, current_process_generation,
             f"Process generation changed for state '{state_id}'."),
            ("PROCESS_GENERATION_MISMATCH", "pid", rec.pid, int(current_pid) if current_pid is not None else None,
             f"Process PID changed for state '{state_id}' (expected {rec.pid}, got {current_pid})."),
            ("STALE_STATE", "hwnd", rec.window_hwnd, int(current_hwnd) if current_hwnd is not None else None,
             f"Window HWND changed for state '{state_id}' (expected {rec.window_hwnd}, got {current_hwnd})."),
            ("STALE_STATE", "url", rec.url, current_url,
             f"URL changed for state '{state_id}'."),
            ("STALE_STATE", "screen_hash", rec.screen_hash, current_screen_hash,
             f"Screen hash changed for state '{state_id}'."),
        )
        for code, key, expected, actual, msg in checks:
            if actual is not None and expected is not None and actual != expected:
                return (
                    False,
                    err_envelope(
                        code,
                        msg,
                        request_id=request_id,
                        details={"state_id": state_id, "surface": rec.surface, f"expected_{key}": expected, f"current_{key}": actual},
                    ),
                )
        return (True, None)

    def invalidate_surface(self, surface: str, *, window_hwnd: int | None = None) -> int:
        """Invalidate active records for a surface (optionally filtered by window_hwnd)."""
        surf = self._normalize_surface(surface)
        target_hwnd = int(window_hwnd) if window_hwnd is not None else None
        with self._lock:
            to_drop = {
                sid for sid, rec in self._records.items()
                if rec.surface == surf and (target_hwnd is None or rec.window_hwnd == target_hwnd)
            }
            self._invalidated_total += len(to_drop)
            self._drop_ids_locked(to_drop)
            return len(to_drop)

    def check_raw_coord_warning(
        self,
        surface: str,
        *,
        current_screen_hash: str | None = None,
        current_hwnd: int | None = None,
        current_process_generation: str | None = None,
    ) -> dict[str, Any] | None:
        """Return a SCREEN_CHANGED warning if the latest snapshot for surface differs."""
        surf = self._normalize_surface(surface)
        with self._lock:
            self._prune_locked(self._clock())
            latest_id = self._latest_by_surface.get(surf)
            rec = self._records.get(latest_id) if latest_id else None
        if rec is None:
            return None

        reasons: list[str] = []
        details: dict[str, Any] = {"surface": surf, "state_id": rec.state_id}
        for reason, key, expected, actual in (
            ("process_generation_changed", "generation", rec.process_generation, current_process_generation),
            ("window_hwnd_changed", "hwnd", rec.window_hwnd, int(current_hwnd) if current_hwnd is not None else None),
            ("screen_hash_changed", "screen_hash", rec.screen_hash, current_screen_hash),
        ):
            if actual is not None and expected is not None and actual != expected:
                reasons.append(reason)
                details[f"expected_{key}"] = expected
                details[f"current_{key}"] = actual
        if not reasons:
            return None
        details["reasons"] = reasons
        return warning(
            "SCREEN_CHANGED",
            f"Latest '{surf}' state differs from current desktop/window before raw-coordinate action.",
            details=details,
        )

    def stats(self) -> dict[str, Any]:
        """Return active counts and lifecycle totals for diagnostics."""
        with self._lock:
            self._prune_locked(self._clock())
            by_surface = {surf: 0 for surf in sorted(VALID_SURFACES)}
            for rec in self._records.values():
                by_surface[rec.surface] = by_surface.get(rec.surface, 0) + 1
            return {
                "active_states": len(self._records),
                "bound_refs": len(self._refs),
                "by_surface": by_surface,
                "issued_total": self._issued_total,
                "invalidated_total": self._invalidated_total,
                "expired_total": self._expired_total,
            }
