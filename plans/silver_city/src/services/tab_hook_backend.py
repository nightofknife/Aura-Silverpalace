"""Windows 进程内 Hook 后端的 Python 客户端。

真实后端由 native/tab_hook/auratab.dll 提供：DLL 被注入到目标进程后，
以内联 Hook 截获 Lua 5.4 的 lua_pcallk 入口，在游戏线程上执行单次查询或
SimulateClickTab。此文件只负责目标绑定、注入和本地命名管道通信；不发系统
键鼠事件，也不切换前台窗口。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import os
import time
from pathlib import Path
from typing import Any

from . import tab_controller as core

PIPE_PREFIX = r"\\.\pipe\aura_tab_bridge_"
DEFAULT_PROCESS_NAME = "SilverPalaceClient-Win64-Shipping.exe"
_MAIN_ROOT = Path(__file__).resolve().parents[4]
_TOOL_ROOT = Path(os.environ.get("AURA_TOOL_ROOT", _MAIN_ROOT.parent / "Aura_script_byzc_tool"))
DEFAULT_DLL = _TOOL_ROOT / "native" / "tab_hook" / "build" / "auratab.dll"


class BridgeUnavailable(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


class _PipeClient:
    @staticmethod
    def request(pid: int, line: str) -> dict[str, Any]:
        name = f"{PIPE_PREFIX}{pid}"
        # The bridge serves one pipe instance and disconnects/relistens after
        # each request. A client that opens in that short transition window
        # can get a transient Win32 error; retry only the open, never the
        # request itself, so a command is never sent twice.
        pipe = None
        deadline = time.monotonic() + 1.0
        while True:
            try:
                pipe = open(name, "r+b", buffering=0)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    # Only a missing endpoint means "not loaded". The server
                    # can exist even when this Windows session cannot open it.
                    if isinstance(exc, FileNotFoundError):
                        code = "pipe_unavailable"
                    elif getattr(exc, "winerror", None) == 231:  # ERROR_PIPE_BUSY
                        code = "bridge_busy"
                    elif isinstance(exc, PermissionError):
                        code = "bridge_access_denied"
                    else:
                        code = "bridge_io_error"
                    raise BridgeUnavailable(code, str(exc)) from exc
                time.sleep(0.005)
        try:
            with pipe:
                pipe.write((line.rstrip("\n") + "\n").encode("utf-8"))
                chunks = bytearray()
                while not chunks.endswith(b"\n"):
                    if len(chunks) >= 65536:
                        raise BridgeUnavailable("pipe_protocol_error", "oversize bridge response")
                    block = pipe.read(min(16384, 65536 - len(chunks)))
                    if not block or b"\n" in block[:-1]:
                        raise BridgeUnavailable("pipe_protocol_error", "incomplete or multiple bridge responses")
                    chunks.extend(block)
        except OSError as exc:
            code = "bridge_access_denied" if isinstance(exc, PermissionError) else "bridge_io_error"
            raise BridgeUnavailable(code, str(exc)) from exc
        try:
            payload = json.loads(chunks.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BridgeUnavailable("pipe_protocol_error", str(exc)) from exc
        if not isinstance(payload, dict):
            raise BridgeUnavailable("pipe_protocol_error", "response is not a JSON object")
        return payload


class _Win32:
    PROCESS_CREATE_THREAD = 0x0002
    PROCESS_VM_OPERATION = 0x0008
    PROCESS_VM_WRITE = 0x0020
    PROCESS_VM_READ = 0x0010
    PROCESS_QUERY_INFORMATION = 0x0400
    MEM_COMMIT = 0x1000
    MEM_RESERVE = 0x2000
    PAGE_READWRITE = 0x04
    WAIT_OBJECT_0 = 0
    INFINITE = 0xFFFFFFFF

    def __init__(self) -> None:
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32 = self.kernel32
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.VirtualAllocEx.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t,
            wintypes.DWORD, wintypes.DWORD,
        ]
        k32.VirtualAllocEx.restype = wintypes.LPVOID
        k32.VirtualFreeEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD]
        k32.VirtualFreeEx.restype = wintypes.BOOL
        k32.WriteProcessMemory.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.LPCVOID,
            ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.WriteProcessMemory.restype = wintypes.BOOL
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        k32.GetProcAddress.argtypes = [wintypes.HMODULE, wintypes.LPCSTR]
        k32.GetProcAddress.restype = ctypes.c_void_p
        k32.CreateRemoteThread.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t,
            ctypes.c_void_p, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        k32.CreateRemoteThread.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetExitCodeThread.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeThread.restype = wintypes.BOOL

    def inject(self, pid: int, dll_path: Path) -> None:
        resolved = dll_path.resolve()
        if not resolved.is_file():
            raise BridgeUnavailable("bridge_dll_missing", str(resolved))
        access = (self.PROCESS_CREATE_THREAD | self.PROCESS_VM_OPERATION
                  | self.PROCESS_VM_WRITE | self.PROCESS_VM_READ
                  | self.PROCESS_QUERY_INFORMATION)
        process = self.kernel32.OpenProcess(access, False, pid)
        if not process:
            raise BridgeUnavailable("inject_open_process_failed",
                                    f"OpenProcess error {ctypes.get_last_error()}")
        remote = None
        try:
            path_bytes = (str(resolved) + "\0").encode("utf-16-le")
            remote = self.kernel32.VirtualAllocEx(
                process, None, len(path_bytes), self.MEM_COMMIT | self.MEM_RESERVE,
                self.PAGE_READWRITE,
            )
            if not remote:
                raise BridgeUnavailable("inject_alloc_failed",
                                        f"VirtualAllocEx error {ctypes.get_last_error()}")
            written = ctypes.c_size_t(0)
            if not self.kernel32.WriteProcessMemory(
                process, remote, path_bytes, len(path_bytes), ctypes.byref(written)
            ) or written.value != len(path_bytes):
                raise BridgeUnavailable("inject_write_failed",
                                        f"WriteProcessMemory error {ctypes.get_last_error()}")
            kernel = self.kernel32.GetModuleHandleW("kernel32.dll")
            load_library = self.kernel32.GetProcAddress(kernel, b"LoadLibraryW")
            if not load_library:
                raise BridgeUnavailable("inject_resolve_failed",
                                        "LoadLibraryW was not found in kernel32")
            thread_id = wintypes.DWORD(0)
            thread = self.kernel32.CreateRemoteThread(
                process, None, 0, load_library, remote, 0, ctypes.byref(thread_id)
            )
            if not thread:
                raise BridgeUnavailable("inject_thread_failed",
                                        f"CreateRemoteThread error {ctypes.get_last_error()}")
            try:
                wait = self.kernel32.WaitForSingleObject(thread, 5000)
                if wait != self.WAIT_OBJECT_0:
                    raise BridgeUnavailable("inject_timeout", "LoadLibraryW did not return in 5s")
                exit_code = wintypes.DWORD(0)
                self.kernel32.GetExitCodeThread(thread, ctypes.byref(exit_code))
                if exit_code.value == 0:
                    raise BridgeUnavailable("inject_rejected",
                                            "LoadLibraryW returned 0 in the target process")
            finally:
                self.kernel32.CloseHandle(thread)
        finally:
            if remote:
                self.kernel32.VirtualFreeEx(process, remote, 0, 0x8000)
            self.kernel32.CloseHandle(process)


def _psutil_processes():
    try:
        import psutil
    except ImportError:
        return []
    return list(psutil.process_iter(["pid", "name", "exe"]))


def find_game_pids() -> list[int]:
    candidates: list[int] = []
    for proc in _psutil_processes():
        info = proc.info
        if info.get("name") != DEFAULT_PROCESS_NAME:
            continue
        exe = (info.get("exe") or "").lower()
        if "\\silverpalace\\binaries\\win64\\" in exe:
            candidates.append(int(info["pid"]))
    return sorted(set(candidates))


def find_game_pid() -> int | None:
    candidates = find_game_pids()
    if len(candidates) == 1:
        return candidates[0]
    return None


class HookTabController:
    """注入并连接 aura_tab_bridge，向模拟或真实客户端发出单次请求。"""

    backend_name = "hook"

    def __init__(
        self,
        *,
        pid: int | None = None,
        dll_path: str | os.PathLike[str] | None = None,
        timeout_ms: int = 1500,
        auto_inject: bool = True,
        pipe_check_timeout_ms: int = 5000,
    ) -> None:
        if not (100 <= timeout_ms <= 30000):
            raise ValueError("timeout_ms must be between 100 and 30000")
        self._explicit_pid = pid
        self._pid: int | None = pid
        self._dll_path = Path(dll_path) if dll_path else DEFAULT_DLL
        self.timeout_ms = timeout_ms
        self.auto_inject = auto_inject
        self.pipe_check_timeout_ms = pipe_check_timeout_ms
        self._win32 = _Win32()
        self._last_error: tuple[str, str] | None = None
        self._injection_attempted = False

    def _target_pid(self) -> int | None:
        if self._pid is not None:
            return self._pid
        if self._explicit_pid is None:
            self._pid = find_game_pid()
        return self._pid

    def ping(self) -> dict[str, Any] | None:
        """Read-only bridge heartbeat. Never injects or sends a Lua command."""
        pid = self._pid if self._pid is not None else self._explicit_pid
        if pid is None:
            pid = find_game_pid()
            self._pid = pid
        if pid is None:
            return None
        try:
            payload = _PipeClient.request(pid, f"PING {min(self.timeout_ms, 500)}")
        except BridgeUnavailable:
            return None
        return payload if payload.get("bridge") is True else None

    def _pipe_ready(self, pid: int) -> bool:
        try:
            payload = _PipeClient.request(pid, f"PING {min(self.timeout_ms, 500)}")
        except BridgeUnavailable:
            return False
        return payload.get("bridge") is True

    def _ensure_transport(self) -> tuple[int | None, str | None, str | None]:
        """Return (pid, error_code, detail) after optionally injecting once."""
        pid = self._target_pid()
        if pid is None:
            return None, "target_not_running", "未找到唯一的 SilverPalaceClient-Win64-Shipping.exe 进程。"
        if self._pipe_ready(pid):
            return pid, None, None
        if not self.auto_inject:
            return pid, "bridge_not_loaded", "目标进程中没有已运行的 Aura Tab Hook。"
        if not self._injection_attempted:
            self._injection_attempted = True
            try:
                self._win32.inject(pid, self._dll_path)
            except BridgeUnavailable as exc:
                self._last_error = (exc.code, exc.detail)
                return pid, exc.code, exc.detail
        deadline = time.monotonic() + self.pipe_check_timeout_ms / 1000.0
        while time.monotonic() < deadline:
            if self._pipe_ready(pid):
                return pid, None, None
            time.sleep(0.025)
        code = self._last_error[0] if self._last_error else "bridge_initialize_timeout"
        detail = self._last_error[1] if self._last_error else "Hook 初始化后未创建命名管道。"
        return pid, code, detail

    def _request(self, line: str) -> dict[str, Any] | None:
        pid, error, detail = self._ensure_transport()
        if error is not None or pid is None:
            self._last_error = (error or "bridge_unavailable", detail or "")
            return None
        try:
            return _PipeClient.request(pid, line)
        except BridgeUnavailable as exc:
            self._last_error = (exc.code, exc.detail)
            return None

    def _unavailable_probe(self, code: str, detail: str | None, *, state: str) -> dict[str, Any]:
        return {
            "connection_state": state,
            "available": False,
            "current_page": "unknown",
            "tab_count": None,
            "selected_index": None,
            "reason": code,
            "detail": detail,
            "tabs": [],
        }

    def probe(self, *, include_tabs: bool = False) -> dict[str, Any]:
        try:
            line = f"{'T' if include_tabs else 'Q'} {self.timeout_ms}\n"
            payload = self._request(line)
        except Exception as exc:  # noqa: BLE001
            return self._unavailable_probe("bridge_error", f"{type(exc).__name__}: {exc}",
                                           state="unavailable")
        if payload is None:
            code, detail = self._last_error or ("bridge_unavailable", "")
            state = "disconnected" if code == "target_not_running" else "unavailable"
            return self._unavailable_probe(code, detail, state=state)
        if not payload.get("ok"):
            reason = payload.get("reason") or "bridge_unavailable"
            detail = payload.get("detail")
            if reason == "target_not_running":
                state = "disconnected"
            elif reason in {"lua_runtime_unavailable", "hook_install_failed",
                            "bridge_not_loaded"}:
                state = "unavailable"
            else:
                # The pipe and hook are alive; this request (for example a
                # timeout) simply produced no page observation.
                state = "connected"
            return self._unavailable_probe(reason, detail, state=state)
        reason = payload.get("reason")
        tabs = payload.get("tabs") if isinstance(payload.get("tabs"), list) else []
        return {
            "connection_state": "connected",
            "available": bool(payload.get("available")),
            "current_page": payload.get("page") or "unknown",
            "tab_count": payload.get("tab_count"),
            "selected_index": payload.get("selected_index"),
            "reason": reason,
            "detail": payload.get("detail"),
            "tabs": tabs,
        }

    def click_tab(self, index: int) -> dict[str, Any]:
        try:
            payload = self._request(f"C {int(index)} {self.timeout_ms}\n")
        except Exception as exc:  # noqa: BLE001
            return {
                "connection_state": "unavailable", "available": False,
                "current_page": "unknown", "error_reason": "bridge_error",
                "detail": f"{type(exc).__name__}: {exc}", "before_index": None,
                "after_index": None, "invoked": None, "tab_count": None,
            }
        if payload is None:
            code, detail = self._last_error or ("bridge_unavailable", "")
            state = "disconnected" if code == "target_not_running" else "unavailable"
            if code == "inject_rejected":
                # The target may still have created the pipe just after the
                # injection timeout.  No click was sent in this branch.
                state = "unavailable"
            return {
                "connection_state": state, "available": False,
                "current_page": "unknown", "error_reason": code, "detail": detail,
                "before_index": None, "after_index": None, "invoked": False,
                "tab_count": None,
            }
        reason = payload.get("reason")
        if reason in {"lua_runtime_unavailable", "hook_install_failed"}:
            connection = "unavailable"
        elif reason == "target_not_running" or payload.get("error_reason") == "target_not_running":
            connection = "disconnected"
        else:
            connection = "connected"
        return {
            "connection_state": connection,
            "available": bool(payload.get("available")) if "available" in payload else False,
            "current_page": payload.get("page") or "unknown",
            "error_reason": payload.get("error_reason"),
            "detail": payload.get("detail"),
            "before_index": payload.get("before_index"),
            "after_index": payload.get("after_index"),
            "invoked": payload.get("invoked"),
            "tab_count": payload.get("tab_count"),
        }
