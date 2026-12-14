"""统一角色/镜头信息查询接口的核心逻辑。

该模块提供稳定的 ``status`` / ``pose`` 契约，不依赖游戏进程。真实后端和
模拟后端都返回相同形状的原始字段，由 :class:`SilverInfoService` 统一整理：

* 默认请求全部字段；
* ``fields`` 支持列表或逗号分隔字符串，按需只返回指定字段；
* 每个字段独立报告可用性、数值、单位、基准、原因和详情；
* 角色坐标使用 UE 世界坐标，位置单位为厘米，旋转单位为度。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from threading import RLock
from time import perf_counter
from typing import Any, Protocol

SCHEMA = "silver_pose.v1"
ROTATION_ORDER = ("pitch", "yaw", "roll")
UNITS = {
    "position": "cm",
    "rotation": "deg",
    "direction": "unit_vector",
}

FIELD_ORDER = (
    "character_location",
    "feet_location",
    "character_rotation",
    "character_direction",
    "camera_location",
    "camera_rotation",
)

FIELD_META: dict[str, dict[str, Any]] = {
    "character_location": {
        "label": "玩家角色位置（胶囊中心）",
        "shape": "vector",
        "keys": ("x", "y", "z"),
        "unit": "cm",
        "reference": "character_capsule_center",
        "description": "RoleManager:GetCharacterLocation()",
    },
    "feet_location": {
        "label": "玩家脚底位置",
        "shape": "vector",
        "keys": ("x", "y", "z"),
        "unit": "cm",
        "reference": "feet",
        "description": "RoleManager:GetCurrentCharacterFeetLocation()",
    },
    "character_rotation": {
        "label": "角色旋转",
        "shape": "rotation",
        "keys": ROTATION_ORDER,
        "unit": "deg",
        "reference": "character_rotation",
        "description": "RoleManager:GetCharacterRotation()",
    },
    "character_direction": {
        "label": "角色前向单位向量",
        "shape": "vector",
        "keys": ("x", "y", "z"),
        "unit": "unit_vector",
        "reference": "character_forward",
        "description": "RoleManager:GetCharacterDirection()",
    },
    "camera_location": {
        "label": "镜头位置",
        "shape": "vector",
        "keys": ("x", "y", "z"),
        "unit": "cm",
        "reference": "camera",
        "description": "RoleManager:GetCameraLocationRotation() 的第 1-3 个返回值",
    },
    "camera_rotation": {
        "label": "镜头旋转",
        "shape": "rotation",
        "keys": ROTATION_ORDER,
        "unit": "deg",
        "reference": "camera_view_rotation",
        "description": "RoleManager:GetCameraLocationRotation() 的第 4-6 个返回值",
    },
}

DEFAULT_FIELDS = FIELD_ORDER
_QUERY_CHOICES = ("status", "pose")
_REASON_MAP = {
    "pipe_unavailable": "bridge_not_loaded",
}


class InfoBackend(Protocol):
    backend_name: str
    version: str | None

    def probe(self) -> dict[str, Any]:
        ...

    def pose(self, fields: list[str]) -> dict[str, Any]:
        ...


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _error_parts(exc: Exception) -> tuple[str, str]:
    code = _text(getattr(exc, "code", None)) or "backend_error"
    code = _REASON_MAP.get(code, code)
    detail = _text(getattr(exc, "detail", None)) or f"{type(exc).__name__}: {exc}"
    return code, detail


def normalize_fields(fields: Any) -> tuple[list[str], str | None]:
    """把用户在接口层提供的字段选择规范化为有序、去重的字段列表。"""
    if fields is None:
        return list(DEFAULT_FIELDS), None

    raw: list[Any]
    if isinstance(fields, str):
        text = fields.strip()
        if not text:
            return [], "fields is empty; omit fields to request all fields"
        if text.lower() == "all":
            return list(DEFAULT_FIELDS), None
        raw = [piece.strip() for piece in text.split(",")]
    elif isinstance(fields, (list, tuple)):
        if not fields:
            return [], "fields is empty; omit fields to request all fields"
        raw = list(fields)
    else:
        return [], "fields must be a comma-separated string or a list of field names"

    if len(raw) == 1 and isinstance(raw[0], str) and raw[0].strip().lower() == "all":
        return list(DEFAULT_FIELDS), None

    normalized: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            return [], "field names must be strings"
        name = item.strip().lower()
        if not name:
            return [], "field list contains an empty name"
        if name == "all":
            return [], "'all' must be the only requested field"
        if name not in FIELD_META:
            return [], (
                f"unknown field: {name}; supported fields: " + ", ".join(FIELD_ORDER)
            )
        if name not in normalized:
            normalized.append(name)

    if not normalized:
        return [], "no fields requested"
    return normalized, None


def _metadata_snapshot() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for name in FIELD_ORDER:
        meta = FIELD_META[name]
        result[name] = {
            "label": meta["label"],
            "shape": meta["shape"],
            "keys": list(meta["keys"]),
            "unit": meta["unit"],
            "reference": meta["reference"],
            "description": meta["description"],
        }
    return result


def _valid_triplet(values: Any, meta: dict[str, Any]) -> list[float] | None:
    if not isinstance(values, (list, tuple)) or len(values) != len(meta["keys"]):
        return None
    result: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if not math.isfinite(number):
            return None
        result.append(number)
    return result


def _field_entry(
    name: str,
    *,
    available: bool,
    values: list[float] | None,
    reason: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    meta = FIELD_META[name]
    if available and values is not None:
        value = {key: values[index] for index, key in enumerate(meta["keys"])}
        return {
            "available": True,
            "value": value,
            "unit": meta["unit"],
            "reference": meta["reference"],
            "reason": None,
            "detail": None,
        }
    return {
        "available": False,
        "value": None,
        "unit": meta["unit"],
        "reference": meta["reference"],
        "reason": reason or "field_unavailable",
        "detail": _text(detail),
    }


class MockInfoController:
    """独立于游戏客户端的模拟后端，用于离线测试和 CLI mock 模式。"""

    backend_name = "mock"
    version = "1.0.0.26"

    def __init__(
        self,
        *,
        connected: bool = True,
        bridge_ready: bool = True,
        lua_ready: bool = True,
        eval_supported: bool = True,
        role_manager_available: bool = True,
        missing_fields: set[str] | list[str] | tuple[str, ...] = (),
        timeout: bool = False,
        values: dict[str, list[float]] | None = None,
    ) -> None:
        self.connected = connected
        self.bridge_ready = bridge_ready
        self.lua_ready = lua_ready
        self.eval_supported = eval_supported
        self.role_manager_available = role_manager_available
        self.missing_fields = set(missing_fields)
        self.timeout = timeout
        self._values: dict[str, list[float]] = {
            "character_location": [1000.0, 2000.0, 300.0],
            "feet_location": [1000.0, 2000.0, 204.0],
            "character_rotation": [0.0, 90.0, 0.0],
            "character_direction": [0.0, 1.0, 0.0],
            "camera_location": [900.0, 1900.0, 320.0],
            "camera_rotation": [5.0, 90.5, 0.0],
        }
        if values:
            self._values.update(values)
        self.requested: list[list[str]] = []
        self.pose_calls = 0
        self._lock = RLock()

    def probe(self) -> dict[str, Any]:
        with self._lock:
            if not self.connected:
                return {
                    "connection_state": "unavailable",
                    "bridge_ready": False,
                    "lua_ready": False,
                    "eval": False,
                    "protocol": None,
                    "target_pid": None,
                    "reason": "mock_disconnected",
                    "detail": None,
                }
            return {
                "connection_state": "connected",
                "bridge_ready": self.bridge_ready,
                "lua_ready": self.lua_ready,
                "eval": self.eval_supported,
                "protocol": 2,
                "target_pid": 12345,
                "reason": None if self.eval_supported else "bridge_incompatible",
                "detail": None,
            }

    def pose(self, fields: list[str]) -> dict[str, Any]:
        with self._lock:
            self.pose_calls += 1
            self.requested.append(list(fields))
            if self.timeout:
                return {
                    "ok": False,
                    "connection_state": "connected",
                    "reason": "timeout",
                    "detail": "mock timeout",
                    "fields": {},
                }
            if not self.connected or not self.bridge_ready:
                return {
                    "ok": False,
                    "connection_state": "unavailable",
                    "reason": "mock_disconnected",
                    "detail": None,
                    "fields": {},
                }
            if not self.role_manager_available:
                raw_fields = {
                    name: {
                        "available": False,
                        "reason": "role_manager_unavailable",
                        "detail": "mock",
                    }
                    for name in fields
                }
                return {
                    "ok": True,
                    "connection_state": "connected",
                    "reason": "role_manager_unavailable",
                    "detail": "mock",
                    "fields": raw_fields,
                }
            raw_fields: dict[str, dict[str, Any]] = {}
            for name in fields:
                if name in self.missing_fields:
                    raw_fields[name] = {
                        "available": False,
                        "reason": "field_unavailable",
                        "detail": "mock missing",
                    }
                else:
                    raw_fields[name] = {
                        "available": True,
                        "values": list(self._values[name]),
                        "reason": None,
                        "detail": None,
                    }
            return {
                "ok": True,
                "connection_state": "connected",
                "reason": None,
                "detail": None,
                "fields": raw_fields,
            }


class SilverInfoService:
    """把后端原始结果整理为稳定的 CLI / Aura JSON 契约。"""

    def __init__(self, backend: InfoBackend, *, version: str | None = None,
                 clock=perf_counter) -> None:
        self.backend = backend
        self._version = version
        self.clock = clock

    def _connection_fields(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "version": self.version,
            "backend": getattr(self.backend, "backend_name", "unknown"),
        }

    @property
    def version(self) -> str | None:
        if self._version is not None:
            return self._version
        value = getattr(self.backend, "version", None)
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    def _pose_payload(
        self,
        *,
        requested: list[str],
        fields: dict[str, Any],
        missing: list[str],
        ok: bool,
        connection_state: str,
        reason: str | None,
        detail: str | None,
        target_pid: Any,
        elapsed_ms: float,
    ) -> dict[str, Any]:
        return {
            "ok": ok,
            "command": "pose",
            **self._connection_fields(),
            "connection_state": connection_state,
            "available": ok,
            "requested_fields": requested,
            "fields": fields,
            "missing_fields": missing,
            "target_pid": target_pid,
            "units": UNITS,
            "coordinate_space": "unreal_world",
            "rotation_order": list(ROTATION_ORDER),
            "reason": reason,
            "detail": detail,
            "elapsed_ms": elapsed_ms,
        }

    def _failure_pose(
        self,
        *,
        requested: list[str],
        connection_state: str,
        reason: str,
        detail: str | None,
        target_pid: Any = None,
        clock_start: float,
    ) -> dict[str, Any]:
        fields = {
            name: _field_entry(
                name,
                available=False,
                values=None,
                reason=reason,
                detail=detail,
            )
            for name in requested
        }
        return self._pose_payload(
            requested=requested,
            fields=fields,
            missing=list(requested),
            ok=False,
            connection_state=connection_state,
            reason=reason,
            detail=detail,
            target_pid=target_pid,
            elapsed_ms=round(max(0.0, self.clock() - clock_start) * 1000.0, 3),
        )

    def status(self) -> dict[str, Any]:
        raw: dict[str, Any]
        try:
            value = self.backend.probe()
            raw = value if isinstance(value, dict) else {
                "connection_state": "unavailable",
                "bridge_ready": False,
                "lua_ready": None,
                "eval": False,
                "reason": "backend_error",
                "detail": "backend probe must return a dict",
            }
        except Exception as exc:  # noqa: BLE001 - keep a stable contract to Aura
            reason, detail = _error_parts(exc)
            raw = {
                "connection_state": "unavailable",
                "bridge_ready": False,
                "lua_ready": None,
                "eval": False,
                "reason": reason,
                "detail": detail,
            }

        bridge_ready = bool(raw.get("bridge_ready"))
        eval_supported = bool(raw.get("eval"))
        connection = raw.get("connection_state") or "unavailable"
        available = bridge_ready and eval_supported
        reason = raw.get("reason")
        detail = raw.get("detail")
        if bridge_ready and not eval_supported and not reason:
            reason = "bridge_incompatible"
            detail = "bridge does not expose the eval transport required by this interface"

        return {
            "ok": True,
            "command": "status",
            **self._connection_fields(),
            "connection_state": connection,
            "available": available,
            "bridge_ready": bridge_ready,
            "lua_ready": _optional_bool(raw.get("lua_ready")),
            "eval_supported": eval_supported,
            "bridge_protocol": raw.get("protocol"),
            "target_pid": raw.get("target_pid"),
            "supported_fields": list(FIELD_ORDER),
            "default_fields": list(DEFAULT_FIELDS),
            "field_metadata": _metadata_snapshot(),
            "units": UNITS,
            "coordinate_space": "unreal_world",
            "rotation_order": list(ROTATION_ORDER),
            "reason": None if available else (reason or "bridge_unavailable"),
            "detail": None if available else _text(detail),
        }

    def pose(self, fields: Any = None) -> dict[str, Any]:
        start = self.clock()
        requested, invalid = normalize_fields(fields)
        if invalid is not None:
            return self._failure_pose(
                requested=[],
                connection_state="unknown",
                reason="invalid_fields",
                detail=invalid,
                clock_start=start,
            )

        try:
            value = self.backend.pose(requested)
            if not isinstance(value, dict):
                raise TypeError("backend pose must return a dict")
            raw: dict[str, Any] = value
        except Exception as exc:  # noqa: BLE001
            reason, detail = _error_parts(exc)
            return self._failure_pose(
                requested=requested,
                connection_state="unavailable",
                reason=reason,
                detail=detail,
                clock_start=start,
            )

        raw_ok = raw.get("ok") is not False
        connection = raw.get("connection_state") or ("connected" if raw_ok else "unavailable")
        raw_fields = raw.get("fields")
        raw_fields = raw_fields if isinstance(raw_fields, dict) else {}
        raw_reason = _text(raw.get("reason"))
        raw_detail = _text(raw.get("detail"))
        target_pid = raw.get("target_pid")

        if not raw_ok:
            result = self._failure_pose(
                requested=requested,
                connection_state=connection,
                reason=raw_reason or "backend_error",
                detail=raw_detail,
                target_pid=target_pid,
                clock_start=start,
            )
            return result

        fields: dict[str, Any] = {}
        missing: list[str] = []
        first_missing_reason: str | None = None
        first_missing_detail: str | None = None

        for name in requested:
            entry = raw_fields.get(name)
            if not isinstance(entry, dict):
                reason = raw_reason or "field_unavailable"
                detail = raw_detail or "backend did not return this field"
                fields[name] = _field_entry(
                    name,
                    available=False,
                    values=None,
                    reason=reason,
                    detail=detail,
                )
                missing.append(name)
                if first_missing_reason is None:
                    first_missing_reason = reason
                    first_missing_detail = detail
                continue

            available = entry.get("available") is True
            values = _valid_triplet(entry.get("values"), FIELD_META[name])
            if available and values is None:
                available = False
                fallback_reason = "invalid_field_value"
                fallback_detail = "field values are not a finite three-number vector"
            else:
                fallback_reason = "field_unavailable"
                fallback_detail = None

            if available:
                fields[name] = _field_entry(name, available=True, values=values)
                continue

            reason = _text(entry.get("reason")) or raw_reason or fallback_reason
            detail = _text(entry.get("detail")) or raw_detail or fallback_detail
            fields[name] = _field_entry(
                name,
                available=False,
                values=None,
                reason=reason,
                detail=detail,
            )
            missing.append(name)
            if first_missing_reason is None:
                first_missing_reason = reason
                first_missing_detail = detail

        ok = not missing
        reason = None if ok else (raw_reason or first_missing_reason or "field_unavailable")
        detail = None if ok else (raw_detail or first_missing_detail)
        return self._pose_payload(
            requested=requested,
            fields=fields,
            missing=missing,
            ok=ok,
            connection_state=connection,
            reason=reason,
            detail=detail,
            target_pid=target_pid,
            elapsed_ms=round(max(0.0, self.clock() - start) * 1000.0, 3),
        )


@dataclass(frozen=True)
class JsonRequest:
    command: str
    fields: Any = None


def parse_json_request(payload: Any) -> JsonRequest:
    """解析统一 JSON 请求对象（command / fields）。"""
    if not isinstance(payload, dict):
        raise ValueError("JSON request must be an object.")
    command = payload.get("command")
    if command not in _QUERY_CHOICES:
        raise ValueError("command must be status or pose.")
    return JsonRequest(command=command, fields=payload.get("fields"))
