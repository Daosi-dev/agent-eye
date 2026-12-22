"""Tier 1 CDP browser command handlers shared by execute() and batch()."""

from __future__ import annotations

from typing import Any, Callable

from scripts.router.helpers import browser_unavailable_error, get_tier1_browser


class RouterBrowserMixin:
    """Browser CDP commands with centralized availability check and HUD notification."""

    def _call_browser(
        self,
        fn_name: str,
        *args: Any,
        hud_label: str | Callable[[dict[str, Any]], str] | None = None,
        debug: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        browser = get_tier1_browser()
        if browser is None:
            return browser_unavailable_error()
        res = getattr(browser, fn_name)(*args, **kwargs)
        if hud_label is not None and res.get("ok"):
            label = hud_label(res) if callable(hud_label) else hud_label
            self._hud(debug, {"tier": label})
        return res

    def open_browser_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser(
            "open_browser",
            url=str(args.get("url", "about:blank")),
            browser=str(args.get("browser", "auto")),
            port=int(args.get("port") or args.get("cdp_port") or 9222),
            headless=bool(args.get("headless", False)),
        )

    def navigate_cmd(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        return self._call_browser(
            "navigate",
            url=str(args.get("url", "")),
            wait_until=str(args.get("wait_until", "load")),
            timeout_ms=int(args.get("timeout_ms", 10000)),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
            hud_label=(lambda r: f"TIER 1: NAVIGATE | {r.get('elapsed_ms', 0)}ms") if debug else None,
            debug=debug,
        )

    def back_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser("back", cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))

    def forward_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser("forward", cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))

    def reload_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser(
            "reload",
            ignore_cache=bool(args.get("ignore_cache", False)),
            wait_until=str(args.get("wait_until", "load")),
            timeout_ms=int(args.get("timeout_ms", 10000)),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
        )

    def new_tab_cmd(self, args: dict[str, Any], *, url_key: str = "url") -> dict[str, Any]:
        return self._call_browser(
            "new_tab",
            url=str(args.get(url_key) or "about:blank"),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
            browser_context_id=args.get("browser_context_id") or args.get("context_id"),
        )

    def switch_tab_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        target = args.get("target") if args.get("target") is not None else args.get("switch", 0)
        return self._call_browser("switch_tab", target, cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))

    def close_tab_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        target = args.get("target") if args.get("target") is not None else args.get("close")
        return self._call_browser(
            "close_tab",
            target if target != "" else None,
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
        )

    def tabs_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        if args.get("new") is not None:
            return self.new_tab_cmd(args, url_key="new")
        if args.get("switch") is not None:
            return self._call_browser("switch_tab", args["switch"], cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        if args.get("close") is not None:
            return self.close_tab_cmd(args)
        return self._call_browser("list_tabs", cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))

    def select_cmd(self, args: dict[str, Any], debug: bool = False) -> dict[str, Any]:
        return self._call_browser(
            "select_option",
            selector=args.get("selector"),
            ref=args.get("ref"),
            value=args.get("value"),
            label=args.get("label"),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
            hud_label=lambda r: f"TIER 1: CDP SELECT | {r.get('elapsed_ms', 0)}ms",
            debug=debug,
        )

    def eval_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser(
            "eval_js",
            expression=str(args.get("expr") or args.get("expression") or ""),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
        )

    def browser_screenshot_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser(
            "screenshot_browser",
            out_path=args.get("out"),
            full_page=bool(args.get("full_page", False)),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
        )

    def wait_selector_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser(
            "wait_for",
            selector=args.get("selector"),
            timeout_ms=int(args.get("timeout_ms", 5000)),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
        )

    def wait_url_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._call_browser(
            "wait_for",
            url_contains=args.get("url") or args.get("url_contains"),
            timeout_ms=int(args.get("timeout_ms", 5000)),
            cdp_port=args.get("cdp_port"),
            cdp_url=args.get("cdp_url"),
        )

    def downloads_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        browser = get_tier1_browser()
        if browser is None:
            return browser_unavailable_error()
        action = str(args.get("action") or "list").strip().lower()
        try:
            pool = getattr(browser, "CDP_POOL", None)
            if pool is not None and hasattr(pool, "pump_events"):
                pool.pump_events(timeout=0.005, max_events=64)
        except Exception:
            pass
        if action == "list":
            return browser.list_downloads()
        if action == "status":
            return browser.download_status(guid=args.get("guid"))
        if action == "progress":
            return browser.download_progress(guid=args.get("guid"))
        if action == "set_dir":
            target_dir = args.get("download_dir") or args.get("dir")
            if not target_dir:
                return {"ok": False, "code": "INVALID_PATH", "error": "Provide --dir / download_dir for downloads set_dir."}
            return browser.set_download_dir(str(target_dir), cdp_port=args.get("cdp_port"), cdp_url=args.get("cdp_url"))
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown downloads action: '{action}'"}

    def context_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        browser = get_tier1_browser()
        if browser is None:
            return browser_unavailable_error()
        action = str(args.get("action") or "list").strip().lower()
        cdp = {"cdp_port": args.get("cdp_port"), "cdp_url": args.get("cdp_url")}
        if action == "create":
            return browser.create_browser_context(
                dispose_on_detach=bool(args.get("dispose_on_detach", False)),
                proxy_server=args.get("proxy") or args.get("proxy_server"),
                url=args.get("url"),
                **cdp,
            )
        if action == "list":
            return browser.list_browser_contexts(**cdp)
        if action == "close":
            ctx_id = str(args.get("context_id") or "").strip()
            if not ctx_id:
                return {"ok": False, "code": "MISSING_TARGET", "error": "Provide --context-id for context close."}
            return browser.close_browser_context(ctx_id, **cdp)
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown context action: '{action}'"}

    def cdp_clipboard_cmd(self, args: dict[str, Any]) -> dict[str, Any]:
        browser = get_tier1_browser()
        if browser is None:
            return browser_unavailable_error()
        action = str(args.get("action") or "get").strip().lower()
        cdp = {"cdp_port": args.get("cdp_port"), "cdp_url": args.get("cdp_url")}
        if action == "get":
            return browser.cdp_clipboard_get(**cdp)
        if action == "set":
            return browser.cdp_clipboard_set(str(args.get("text", "")), **cdp)
        return {"ok": False, "code": "INVALID_ACTION", "error": f"Unknown cdp_clipboard action: '{action}'"}
