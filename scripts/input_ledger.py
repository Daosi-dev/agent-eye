"""Agent-Eye v3.0.0 held-input ledger for crash/cancel-safe keyboard and mouse cleanup.

Tracks held virtual-key/scan codes and mouse buttons per owner and guarantees LIFO
release via context manager or explicit owner/global sweeps.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import threading
import time
from typing import Any, Callable, Iterator

VALID_MOUSE_BUTTONS = frozenset({"left", "right", "middle", "x1", "x2"})

ReleaseFn = Callable[[str, int | str], Any]


@dataclass
class _HeldEntry:
    seq: int
    owner: str
    kind: str  # "key" | "mouse"
    item: int | str
    held_at: float
    last_error: str | None = None


class HeldInputLedger:
    """Thread-safe LIFO ledger of currently held keyboard keys and mouse buttons."""

    def __init__(self, *, default_release_fn: ReleaseFn | None = None) -> None:
        self._lock = threading.RLock()
        self._default_release_fn = default_release_fn
        self._seq = 0
        self._entries: dict[str, list[_HeldEntry]] = {}

    @staticmethod
    def _normalize_owner(owner: str) -> str:
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError("owner must be a non-empty string")
        return owner

    @staticmethod
    def _normalize_key(vk_or_key: int | str) -> int | str:
        if isinstance(vk_or_key, bool):
            raise ValueError("vk_or_key must be an int code or non-empty str")
        if isinstance(vk_or_key, int):
            return vk_or_key
        if isinstance(vk_or_key, str) and vk_or_key.strip():
            return vk_or_key.strip()
        raise ValueError("vk_or_key must be an int code or non-empty str")

    @staticmethod
    def _normalize_button(button: str) -> str:
        if not isinstance(button, str):
            raise ValueError(f"Invalid mouse button: {button!r}")
        norm = button.strip().lower()
        if norm not in VALID_MOUSE_BUTTONS:
            raise ValueError(
                f"Invalid mouse button {button!r}; expected one of {sorted(VALID_MOUSE_BUTTONS)}"
            )
        return norm

    def _record_down(self, owner: str, kind: str, item: int | str) -> None:
        norm_owner = self._normalize_owner(owner)
        now = time.time()
        with self._lock:
            self._seq += 1
            bucket = self._entries.setdefault(norm_owner, [])
            # Deduplicate re-presses so one key_up/mouse_up clears OS binary down state
            # and refreshes LIFO ordering.
            bucket[:] = [e for e in bucket if not (e.kind == kind and e.item == item)]
            bucket.append(
                _HeldEntry(
                    seq=self._seq,
                    owner=norm_owner,
                    kind=kind,
                    item=item,
                    held_at=now,
                )
            )

    def _record_up(self, owner: str, kind: str, item: int | str) -> bool:
        norm_owner = self._normalize_owner(owner)
        with self._lock:
            bucket = self._entries.get(norm_owner)
            if not bucket:
                return False
            before = len(bucket)
            bucket[:] = [e for e in bucket if not (e.kind == kind and e.item == item)]
            if not bucket:
                self._entries.pop(norm_owner, None)
            return len(bucket) < before

    def key_down(self, owner: str, vk_or_key: int | str) -> None:
        """Record a keyboard virtual-key/scan code or key name as held by owner."""
        self._record_down(owner, "key", self._normalize_key(vk_or_key))

    def key_up(self, owner: str, vk_or_key: int | str) -> bool:
        """Record a keyboard key as released by owner. Returns True if it was held."""
        return self._record_up(owner, "key", self._normalize_key(vk_or_key))

    def mouse_down(self, owner: str, button: str) -> None:
        """Record a mouse button ('left'|'right'|'middle'|'x1'|'x2') as held by owner."""
        self._record_down(owner, "mouse", self._normalize_button(button))

    def mouse_up(self, owner: str, button: str) -> bool:
        """Record a mouse button as released by owner. Returns True if it was held."""
        return self._record_up(owner, "mouse", self._normalize_button(button))

    def _execute_releases(
        self,
        entries: list[_HeldEntry],
        release_fn: ReleaseFn | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        fn = release_fn if release_fn is not None else self._default_release_fn
        released: list[dict[str, Any]] = []
        unconfirmed: list[dict[str, Any]] = []
        failed_entries: list[_HeldEntry] = []

        for entry in entries:
            if fn is None:
                released.append(
                    {"owner": entry.owner, "kind": entry.kind, "item": entry.item}
                )
                continue

            try:
                result = fn(entry.kind, entry.item)
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                entry.last_error = err_msg
                failed_entries.append(entry)
                unconfirmed.append(
                    {
                        "owner": entry.owner,
                        "kind": entry.kind,
                        "item": entry.item,
                        "error": err_msg,
                    }
                )
                continue

            if result is False:
                err_msg = "release_fn returned False"
                entry.last_error = err_msg
                failed_entries.append(entry)
                unconfirmed.append(
                    {
                        "owner": entry.owner,
                        "kind": entry.kind,
                        "item": entry.item,
                        "error": err_msg,
                    }
                )
                continue

            released.append(
                {"owner": entry.owner, "kind": entry.kind, "item": entry.item}
            )

        if failed_entries:
            # Retain unconfirmed entries so snapshot() surfaces stuck inputs and
            # subsequent release sweeps can retry them.
            with self._lock:
                for entry in reversed(failed_entries):
                    bucket = self._entries.setdefault(entry.owner, [])
                    if not any(e.kind == entry.kind and e.item == entry.item for e in bucket):
                        bucket.append(entry)
                        bucket.sort(key=lambda e: e.seq)

        return released, unconfirmed

    def release_owner(
        self,
        owner: str,
        release_fn: ReleaseFn | None = None,
    ) -> dict[str, Any]:
        """Release all inputs held by owner in LIFO order."""
        norm_owner = self._normalize_owner(owner)
        with self._lock:
            bucket = self._entries.pop(norm_owner, [])
            to_release = sorted(bucket, key=lambda e: e.seq, reverse=True)

        released, unconfirmed = self._execute_releases(to_release, release_fn)
        return {
            "owner": norm_owner,
            "ok": len(unconfirmed) == 0,
            "released": released,
            "unconfirmed": unconfirmed,
        }

    def release_all(self, release_fn: ReleaseFn | None = None) -> dict[str, Any]:
        """Release all inputs held by every owner in global LIFO order."""
        with self._lock:
            all_entries: list[_HeldEntry] = []
            owners_affected = sorted(self._entries.keys())
            for bucket in self._entries.values():
                all_entries.extend(bucket)
            self._entries.clear()
            to_release = sorted(all_entries, key=lambda e: e.seq, reverse=True)

        released, unconfirmed = self._execute_releases(to_release, release_fn)
        return {
            "ok": len(unconfirmed) == 0,
            "owners_affected": owners_affected,
            "released": released,
            "unconfirmed": unconfirmed,
        }

    @contextmanager
    def guard_owner(
        self,
        owner: str,
        release_fn: ReleaseFn | None = None,
    ) -> Iterator[HeldInputLedger]:
        """Context manager guaranteeing LIFO release of owner's held inputs on exit."""
        norm_owner = self._normalize_owner(owner)
        try:
            yield self
        finally:
            self.release_owner(norm_owner, release_fn=release_fn)

    def snapshot(self) -> dict[str, Any]:
        """Return currently held inputs across all owners for diagnostics."""
        now = time.time()
        with self._lock:
            owners_view: dict[str, list[dict[str, Any]]] = {}
            total = 0
            unconfirmed_count = 0
            for owner in sorted(self._entries.keys()):
                bucket = self._entries[owner]
                if not bucket:
                    continue
                items: list[dict[str, Any]] = []
                for entry in sorted(bucket, key=lambda e: e.seq, reverse=True):
                    total += 1
                    if entry.last_error is not None:
                        unconfirmed_count += 1
                    items.append(
                        {
                            "kind": entry.kind,
                            "item": entry.item,
                            "seq": entry.seq,
                            "held_ms": round(max(0.0, (now - entry.held_at) * 1000.0), 2),
                            "last_error": entry.last_error,
                        }
                    )
                owners_view[owner] = items
        return {
            "total_held": total,
            "unconfirmed_count": unconfirmed_count,
            "owners": owners_view,
        }
