"""Thread-safe UIA ref TTL cache, COM client singleton pool, and deadline circuit breaker."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import ctypes
import sys
import threading
import time
from typing import Any, Callable

try:
    import comtypes
    import comtypes.client
except ImportError:
    comtypes = None  # type: ignore[assignment]

from scripts.win32_core import _IS_WINDOWS
from scripts.engines.uia.constants import (
    CLSID_CUIAutomation, CLSID_CUIAutomation8,
    DEFAULT_UIA_CONNECTION_TIMEOUT_MS, DEFAULT_UIA_TRANSACTION_TIMEOUT_MS,
)

_THREAD_LOCAL = threading.local()
_UIA_GEN_LOCK = threading.Lock()
_UIA_MOD_CACHE: Any | None = None

_UIA_MAX_WORKERS = 6
_POOL_LOCK = threading.Lock()
_POOL_GENERATION = 0
_STUCK_WORKERS = 0
_UIA_EXECUTOR = ThreadPoolExecutor(max_workers=_UIA_MAX_WORKERS, thread_name_prefix="uia-worker")


def _facade() -> Any | None:
    """Return the tier2_uia facade module if loaded so monkeypatches on it take effect."""
    return sys.modules.get("scripts.engines.tier2_uia")


class UiaRefCache:
    """Thread-safe TTL cache storing snapshot UIA element refs (e1, e2, ...) for fast follow-up actions."""

    def __init__(self, ttl_s: float = 120.0) -> None:
        self.ttl_s = float(ttl_s)
        self._lock = threading.RLock()
        self._meta: dict[str, dict[str, Any]] = {}
        self._elements: dict[str, Any] = {}
        self._expires: dict[str, float] = {}
        self._generation = 0

    def next_generation(self) -> int:
        with self._lock:
            self._generation += 1
            return self._generation

    @staticmethod
    def _norm_ref(ref: str) -> str:
        return str(ref).strip().lower()

    def _evict(self, key: str) -> None:
        self._meta.pop(key, None)
        self._elements.pop(key, None)
        self._expires.pop(key, None)

    def _purge_locked(self, now: float) -> int:
        expired = [k for k, exp in self._expires.items() if exp <= now]
        for k in expired:
            self._evict(k)
        return len(expired)

    def set(self, ref: str, entry: dict[str, Any], element: Any = None, ttl_s: float | None = None) -> None:
        key = self._norm_ref(ref)
        if not key:
            return
        now = time.monotonic()
        exp = now + (self.ttl_s if ttl_s is None else float(ttl_s))
        with self._lock:
            self._generation += 1
            self._purge_locked(now)
            self._meta[key] = dict(entry)
            if element is not None:
                self._elements[key] = element
            else:
                self._elements.pop(key, None)
            self._expires[key] = exp

    def replace_snapshot(
        self, records: list[tuple[dict[str, Any], Any]], ttl_s: float | None = None, generation: int | None = None,
    ) -> bool:
        exp = time.monotonic() + (self.ttl_s if ttl_s is None else float(ttl_s))
        with self._lock:
            if generation is not None and generation < self._generation:
                return False
            if generation is None:
                self._generation += 1
            self._meta.clear()
            self._elements.clear()
            self._expires.clear()
            for entry, element in records:
                key = self._norm_ref(str(entry.get("ref", "")))
                if not key:
                    continue
                self._meta[key] = dict(entry)
                if element is not None:
                    self._elements[key] = element
                self._expires[key] = exp
            return True

    def get_with_element(self, ref: str) -> tuple[dict[str, Any] | None, Any]:
        key = self._norm_ref(ref)
        if not key:
            return None, None
        now = time.monotonic()
        with self._lock:
            exp = self._expires.get(key)
            if exp is None or exp <= now:
                self._evict(key)
                return None, None
            return dict(self._meta[key]), self._elements.get(key)

    def get(self, ref: str) -> dict[str, Any] | None:
        return self.get_with_element(ref)[0]

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._meta.clear()
            self._elements.clear()
            self._expires.clear()

    def prune_expired(self) -> int:
        with self._lock:
            return self._purge_locked(time.monotonic())

    def __len__(self) -> int:
        with self._lock:
            self._purge_locked(time.monotonic())
            return len(self._meta)

    def __contains__(self, ref: object) -> bool:
        return isinstance(ref, str) and self.get(ref) is not None


UIA_REF_CACHE = UiaRefCache(ttl_s=120.0)


def resolve_uia_ref(ref: str) -> dict[str, Any] | None:
    """Resolve a cached UIA snapshot ref (e.g. 'e1') to its metadata dict, or None if expired/missing."""
    return UIA_REF_CACHE.get(ref)


class _InvokeGuard:
    """Atomic cancel-vs-invoke handshake preventing late background UIA invokes after timeout."""

    __slots__ = ("_lock", "cancelled", "invoke_started")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.cancelled = False
        self.invoke_started = False

    def try_start_invoke(self) -> bool:
        with self._lock:
            if self.cancelled:
                return False
            self.invoke_started = True
            return True

    def clear_invoke_on_error(self) -> None:
        with self._lock:
            self.invoke_started = False

    def cancel_on_timeout(self) -> bool:
        """Atomically cancel future invokes; returns True if an invoke already started."""
        with self._lock:
            self.cancelled = True
            return self.invoke_started


def _get_uia_module() -> Any:
    global _UIA_MOD_CACHE
    f = _facade()
    if comtypes is None:
        raise RuntimeError("comtypes is unavailable (Windows UIAutomation required).")
    cached = getattr(f, "_UIA_MOD_CACHE", _UIA_MOD_CACHE) if f is not None else _UIA_MOD_CACHE
    if cached is not None:
        return cached
    with _UIA_GEN_LOCK:
        cached = getattr(f, "_UIA_MOD_CACHE", _UIA_MOD_CACHE) if f is not None else _UIA_MOD_CACHE
        if cached is None:
            cached = comtypes.client.GetModule("UIAutomationCore.dll")
            _UIA_MOD_CACHE = cached
            if f is not None:
                f._UIA_MOD_CACHE = cached
        return cached


def _ensure_uia_client() -> tuple[Any, Any]:
    """Initialize thread-local COM MTA apartment & CUIAutomation8 (IUIAutomation2) singleton."""
    f = _facade()
    tl = getattr(f, "_THREAD_LOCAL", _THREAD_LOCAL) if f is not None else _THREAD_LOCAL
    uia, mod = getattr(tl, "uia", None), getattr(tl, "mod", None)
    if uia is not None and mod is not None:
        return uia, mod

    if not getattr(tl, "com_initialized", False) and _IS_WINDOWS:
        # COINIT_MULTITHREADED = 0
        ctypes.windll.ole32.CoInitializeEx(None, 0)
        tl.com_initialized = True

    mod = _get_uia_module()
    uia, uia_version = None, 1
    # Prefer CUIAutomation8 + IUIAutomation2 so TransactionTimeout/ConnectionTimeout bound stuck apps
    if hasattr(mod, "IUIAutomation2"):
        try:
            uia = comtypes.client.CreateObject(CLSID_CUIAutomation8, interface=mod.IUIAutomation2)
            uia_version = 2
            for attr, val in (
                ("TransactionTimeout", DEFAULT_UIA_TRANSACTION_TIMEOUT_MS),
                ("ConnectionTimeout", DEFAULT_UIA_CONNECTION_TIMEOUT_MS),
            ):
                try:
                    setattr(uia, attr, val)
                except Exception:
                    pass
        except Exception:
            uia = None

    if uia is None:
        uia = comtypes.client.CreateObject(CLSID_CUIAutomation, interface=mod.IUIAutomation)
        uia_version = 1

    tl.uia, tl.mod, tl.uia_version = uia, mod, uia_version
    return uia, mod


def warm_uia_client(timeout_ms: int = 3000) -> bool:
    """Pre-initialize COM MTA + CUIAutomation8 on a UIA worker thread (safe for daemon startup)."""
    f = _facade()
    ensure = getattr(f, "_ensure_uia_client", _ensure_uia_client) if f is not None else _ensure_uia_client
    try:
        return bool(_run_with_deadline(lambda: {"ok": ensure()[0] is not None}, timeout_ms=timeout_ms).get("ok"))
    except Exception:
        return False


def check_uia_available() -> bool:
    f = _facade()
    ensure = getattr(f, "_ensure_uia_client", _ensure_uia_client) if f is not None else _ensure_uia_client
    try:
        return ensure()[0] is not None
    except Exception:
        return False


def _rotate_pool_if_saturated(pool_gen: int) -> None:
    global _UIA_EXECUTOR, _POOL_GENERATION, _STUCK_WORKERS
    with _POOL_LOCK:
        if pool_gen != _POOL_GENERATION:
            return
        _STUCK_WORKERS += 1
        if _STUCK_WORKERS >= max(2, _UIA_MAX_WORKERS - 1):
            old_pool = _UIA_EXECUTOR
            _POOL_GENERATION += 1
            _STUCK_WORKERS = 0
            _UIA_EXECUTOR = ThreadPoolExecutor(max_workers=_UIA_MAX_WORKERS, thread_name_prefix="uia-worker")
            try:
                old_pool.shutdown(wait=False, cancel_futures=False)
            except Exception:
                pass


def _mark_stuck_finished(pool_gen: int) -> None:
    global _STUCK_WORKERS
    with _POOL_LOCK:
        if pool_gen == _POOL_GENERATION and _STUCK_WORKERS > 0:
            _STUCK_WORKERS -= 1


def _run_with_deadline(
    fn: Callable[..., dict[str, Any]],
    *args: Any,
    timeout_ms: int = 80,
    partial_rescue: Callable[[], dict[str, Any] | None] | None = None,
    invoke_guard: _InvokeGuard | None = None,
) -> dict[str, Any]:
    with _POOL_LOCK:
        pool, pool_gen = _UIA_EXECUTOR, _POOL_GENERATION
    fut = pool.submit(fn, *args)
    try:
        return fut.result(timeout=max(0.005, timeout_ms / 1000.0))
    except FutureTimeoutError:
        if not fut.done():
            _rotate_pool_if_saturated(pool_gen)
            fut.add_done_callback(lambda _f, g=pool_gen: _mark_stuck_finished(g))
        if partial_rescue is not None:
            rescued = partial_rescue()
            if rescued is not None:
                return rescued
        payload: dict[str, Any] = {
            "ok": False, "code": "UIA_TIMEOUT", "tier": "tier2_uia",
            "error": f"UIA operation exceeded {timeout_ms}ms circuit breaker.",
        }
        if invoke_guard is not None:
            in_flight = invoke_guard.cancel_on_timeout()
            payload["invoke_in_flight"] = in_flight
            if in_flight:
                payload["error"] = (
                    f"UIA invoke exceeded {timeout_ms}ms circuit breaker while already in flight; "
                    "skipping physical retry to prevent double-click."
                )
        return payload
    except Exception as exc:
        return {"ok": False, "code": "UIA_ERROR", "error": str(exc)}
