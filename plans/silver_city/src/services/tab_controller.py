"""单次 SimulateClickTab 调用工具的核心逻辑。

该模块不依赖游戏进程，负责请求校验、回执字段和离线模拟控制器。
真实后端必须实现 ``probe()`` / ``click_tab()``，并按同一套字段返回结果。
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from time import perf_counter
from typing import Any, Protocol

CLIENT_VERSION = "1.0.0.25"
GUIDE_PAGE = "detective_guide"
TOOLBAR_PAGE = "general_toolbar"
SUPPORTED_PAGES: dict[str, dict[str, str]] = {
    GUIDE_PAGE: {
        "label": "侦探指南",
        "method": "SimulateClickTab",
        "selected_field": "TabSelectIndex",
    },
    TOOLBAR_PAGE: {
        "label": "通用工具栏",
        "method": "SimulateClickTab",
        "selected_field": "SelectIndex",
    },
}

_QUERY_CHOICES = ("status", "tabs", "click-tab")


class TabBackend(Protocol):
    backend_name: str

    def probe(self, *, include_tabs: bool = False) -> dict[str, Any]:
        ...

    def click_tab(self, index: int) -> dict[str, Any]:
        ...


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _page_meta(page: Any) -> dict[str, str | None]:
    meta = SUPPORTED_PAGES.get(page) if isinstance(page, str) else None
    return {
        "method": meta["method"] if meta else None,
        "selected_field": meta["selected_field"] if meta else None,
    }


def _empty_probe(reason: str, detail: str | None = None) -> dict[str, Any]:
    return {
        "connection_state": "unavailable",
        "available": False,
        "current_page": "unknown",
        "tab_count": None,
        "selected_index": None,
        "reason": reason,
        "detail": detail,
        "tabs": [],
    }


def _precheck_result(
    *,
    error_reason: str,
    before: int | None,
    tab_count: int | None,
    page: str = GUIDE_PAGE,
) -> dict[str, Any]:
    return {
        "connection_state": "connected",
        "available": page in SUPPORTED_PAGES and before is not None,
        "current_page": page,
        "error_reason": error_reason,
        "detail": None,
        "before_index": before,
        "after_index": before,
        "invoked": False,
        "tab_count": tab_count,
    }


class MockTabController:
    """独立于游戏和客户端的模拟控制器，用于工具与离线测试。"""

    backend_name = "mock"

    def __init__(
        self,
        *,
        page: str = GUIDE_PAGE,
        tab_count: int = 2,
        selected_index: int = 1,
        connected: bool = True,
        missing_indices: set[int] | list[int] | tuple[int, ...] = (),
        handle_events: bool = True,
        click_timeout: bool = False,
    ) -> None:
        self.page = page
        self.tab_count = tab_count
        self.selected_index = selected_index
        self.connected = connected
        self.missing_indices = set(missing_indices)
        self.handle_events = handle_events
        self.click_timeout = click_timeout
        self.invocation_count = 0
        self.click_request_count = 0
        self._lock = RLock()

    def _tab_rows(self) -> list[dict[str, Any]]:
        if not self.connected or self.page not in SUPPORTED_PAGES:
            return []
        return [
            {
                "index": index,
                "selected": index == self.selected_index,
                "visible": index not in self.missing_indices,
            }
            for index in range(1, self.tab_count + 1)
        ]

    def probe(self, *, include_tabs: bool = False) -> dict[str, Any]:
        with self._lock:
            if not self.connected:
                result = _empty_probe("mock_disconnected")
                result["connection_state"] = "disconnected"
                return result
            if self.page not in SUPPORTED_PAGES:
                result = _empty_probe("page_unavailable")
                result["current_page"] = self.page or "unknown"
                return result
            selected = self.selected_index
            if not (isinstance(self.tab_count, int) and self.tab_count > 0):
                return _empty_probe("tab_list_unavailable")
            if not (isinstance(selected, int) and 1 <= selected <= self.tab_count):
                result = _empty_probe("selection_unreadable")
                result.update(connection_state="connected", current_page=self.page,
                              tab_count=self.tab_count)
                return result
            result = {
                "connection_state": "connected",
                "available": True,
                "current_page": self.page,
                "tab_count": self.tab_count,
                "selected_index": selected,
                "reason": None,
                "detail": None,
                "tabs": self._tab_rows() if include_tabs else [],
            }
            return result

    def click_tab(self, index: int) -> dict[str, Any]:
        with self._lock:
            self.click_request_count += 1
            if not self.connected:
                result = _empty_probe("mock_disconnected")
                result.update(connection_state="disconnected", before_index=None,
                              after_index=None, invoked=None, error_reason="mock_disconnected")
                return result
            if self.click_timeout:
                return {
                    "connection_state": "unavailable",
                    "available": False,
                    "current_page": self.page if self.page in SUPPORTED_PAGES else "unknown",
                    "error_reason": "timeout",
                    "detail": "模拟控制器未在期限内处理请求；未重试。",
                    "before_index": None,
                    "after_index": None,
                    "invoked": None,
                    "tab_count": None,
                }
            if self.page not in SUPPORTED_PAGES:
                result = _empty_probe("page_unavailable")
                result.update(before_index=None, after_index=None, invoked=False,
                              error_reason="page_unavailable")
                return result
            before = self.selected_index if isinstance(self.selected_index, int) else None
            count = self.tab_count
            if before is None:
                result = _empty_probe("selection_unreadable")
                result.update(connection_state="connected", current_page=self.page,
                              tab_count=count, before_index=None, after_index=None,
                              invoked=False, error_reason="selection_unreadable")
                return result
            if not isinstance(index, int) or isinstance(index, bool) or index < 1 or index > count:
                return _precheck_result(error_reason="out_of_range", before=before,
                                        tab_count=count, page=self.page)
            if index == before:
                return _precheck_result(error_reason="same_item", before=before,
                                        tab_count=count, page=self.page)
            if index in self.missing_indices:
                return _precheck_result(error_reason="entry_missing", before=before,
                                        tab_count=count, page=self.page)
            self.invocation_count += 1
            if self.handle_events:
                self.selected_index = index
            after = self.selected_index
            return {
                "connection_state": "connected",
                "available": True,
                "current_page": self.page,
                "error_reason": None,
                "detail": None,
                "before_index": before,
                "after_index": after,
                "invoked": True,
                "tab_count": count,
            }


class SilverTabService:
    """把后端原始结果整理为稳定的 CLI / Aura JSON 契约。"""

    def __init__(self, backend: TabBackend, *, version: str = CLIENT_VERSION,
                 clock=perf_counter) -> None:
        self.backend = backend
        self.version = version
        self.clock = clock

    def _connection_fields(self) -> dict[str, Any]:
        return {"version": self.version, "backend": getattr(self.backend, "backend_name", "unknown")}

    def _service_probe(self, *, include_tabs: bool) -> dict[str, Any]:
        try:
            raw = self.backend.probe(include_tabs=include_tabs)
            if not isinstance(raw, dict):
                raise TypeError("backend probe must return a dict")
        except Exception as exc:  # noqa: BLE001 - report a stable contract to Aura
            raw = _empty_probe("backend_error", f"{type(exc).__name__}: {exc}")
        connection = raw.get("connection_state") or "unavailable"
        tab_count = _optional_int(raw.get("tab_count"))
        selected = _optional_int(raw.get("selected_index"))
        available = bool(raw.get("available")) and connection == "connected"
        page = raw.get("current_page") or "unknown"
        result = {
            "ok": True,
            "available": available,
            **self._connection_fields(),
            "connection_state": connection,
            "current_page": page,
            **_page_meta(page),
            "tab_count": tab_count,
            "selected_index": selected,
            "reason": raw.get("reason"),
            "detail": raw.get("detail"),
        }
        if include_tabs:
            rows = raw.get("tabs") if isinstance(raw.get("tabs"), list) else []
            normalized: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                row_index = _optional_int(row.get("index"))
                if row_index is None:
                    continue
                normalized.append({
                    "index": row_index,
                    "selected": bool(row.get("selected")),
                    "visible": _optional_bool(row.get("visible")),
                })
            result["tabs"] = normalized
        return result

    def status(self) -> dict[str, Any]:
        result = self._service_probe(include_tabs=False)
        result["command"] = "status"
        return result

    def tabs(self) -> dict[str, Any]:
        result = self._service_probe(include_tabs=True)
        result["command"] = "tabs"
        return result

    def click_tab(self, index: Any) -> dict[str, Any]:
        start = self.clock()
        connection = "unavailable"
        page = "unknown"
        available: bool | None = None
        detail = None
        error_reason = None
        before = after = invoked = None
        if not isinstance(index, int) or isinstance(index, bool) or index < 1:
            error_reason = "invalid_index"
            invoked = False
            detail = "index 必须是从 1 开始的整数。"
        else:
            try:
                raw = self.backend.click_tab(index)
                if not isinstance(raw, dict):
                    raise TypeError("backend click_tab must return a dict")
                connection = raw.get("connection_state") or "unavailable"
                page = raw.get("current_page") or "unknown"
                available = raw.get("available") if isinstance(raw.get("available"), bool) else None
                detail = raw.get("detail")
                error_reason = raw.get("error_reason")
                before = _optional_int(raw.get("before_index"))
                after = _optional_int(raw.get("after_index"))
                invoked = _optional_bool(raw.get("invoked"))
            except Exception as exc:  # noqa: BLE001
                error_reason = "backend_error"
                detail = f"{type(exc).__name__}: {exc}"
                invoked = None

        elapsed_ms = round(max(0.0, self.clock() - start) * 1000.0, 3)
        selection_changed: bool | None = None
        if before is not None and after is not None:
            selection_changed = before != after
        event_triggered: bool | None = None
        if invoked is True and after is not None:
            event_triggered = after == index and before is not None and after != before
        elif invoked is False and before is not None and after is not None:
            event_triggered = False

        if error_reason is None:
            if invoked is not True:
                error_reason = "not_invoked"
            elif after is None:
                error_reason = "after_state_unavailable"
            elif after != index:
                error_reason = "selection_unchanged" if after == before else "selection_unexpected"
        ok = error_reason is None
        if ok:
            available = True

        return {
            "ok": ok,
            "command": "click-tab",
            **self._connection_fields(),
            "connection_state": connection,
            "current_page": page,
            **_page_meta(page),
            "available": available,
            "requested_index": index,
            "before_index": before,
            "after_index": after,
            "invoked": invoked,
            "event_triggered": event_triggered,
            "selection_changed": selection_changed,
            "elapsed_ms": elapsed_ms,
            "error_reason": error_reason,
            "detail": _text(detail),
        }


@dataclass(frozen=True)
class JsonRequest:
    command: str
    index: Any = None


def parse_json_request(payload: Any) -> JsonRequest:
    """解析 Aura 的 JSON 请求对象（command / index）。"""
    if not isinstance(payload, dict):
        raise ValueError("JSON 请求必须是对象。")
    command = payload.get("command")
    if command not in _QUERY_CHOICES:
        raise ValueError("command 必须是 status、tabs 或 click-tab。")
    if command == "click-tab" and "index" not in payload:
        raise ValueError("click-tab 需要 index。")
    return JsonRequest(command=command, index=payload.get("index"))
