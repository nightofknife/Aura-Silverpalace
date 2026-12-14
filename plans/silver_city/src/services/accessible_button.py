"""Invoke a single Slate button through the game's own MSAA client object.

Never walk the accessibility tree. A bulk property query during testing
coincided with a crash in the 1.0.0.17 client. A desktop-wide hit test would
also target the wrong application when another window covers the game.
"""
from __future__ import annotations

import ctypes
from _ctypes import COMError
from contextlib import contextmanager
from ctypes import wintypes
from time import sleep

import pythoncom
import win32con

from ....aura_base.src.platform.contracts import TargetRuntimeError


_PUSHBUTTON = 0x2B  # ROLE_SYSTEM_PUSHBUTTON
_UNAVAILABLE = (win32con.STATE_SYSTEM_UNAVAILABLE | win32con.STATE_SYSTEM_INVISIBLE
                | win32con.STATE_SYSTEM_OFFSCREEN)


def _provider(target):
    import comtypes.client as client

    api = client.GetModule("UIAutomationCore.dll")
    automation = client.CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
    target.ensure_alive()
    root = automation.ElementFromHandle(target.hwnd)
    if not root or root.CurrentProcessId != target.binding.pid:
        raise TargetRuntimeError("window_target_lost", "Accessibility provider does not belong to the game.")
    if root.CurrentFrameworkId != "Slate" or root.CurrentClassName != "SWindow":
        raise TargetRuntimeError(
            "bridge_accessibility_unavailable",
            "No Slate provider. Start the game with Accessibility.Enable=1 and match the game's privilege level.",
        )
    return api, automation, root


def _get_client(api, hwnd):
    client = ctypes.POINTER(api.IAccessible)()
    get_client = ctypes.OleDLL("oleacc").AccessibleObjectFromWindow
    get_client.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    get_client(hwnd, win32con.OBJID_CLIENT, ctypes.byref(api.IAccessible._iid_), ctypes.byref(client))
    if not client:
        raise TargetRuntimeError("bridge_accessibility_unavailable", "Game did not expose its accessibility client.")
    return client


def _hit_test(api, client, x, y):
    hit = client.accHitTest(x, y)
    # MSAA can return either a child ID or a dispatch interface. Never invoke
    # CHILDID_SELF on the client root.
    if isinstance(hit, int) and hit > 0:
        return client, hit
    if hit and hasattr(hit, "QueryInterface"):
        return hit.QueryInterface(api.IAccessible), 0
    return None


def _screen_point(viewport, x, y):
    (_, _, width, height), (left, top, sw, sh) = viewport
    if not (type(x) is int and type(y) is int and 0 <= x < width and 0 <= y < height and sw > 0 and sh > 0):
        raise TargetRuntimeError("bridge_point_invalid", "Expected a point inside the client area.")
    return left + (2 * x + 1) * sw // (2 * width), top + (2 * y + 1) * sh // (2 * height)


def _viewport(target):
    target.ensure_valid()
    return target.get_client_rect(), target.get_client_rect_screen()


@contextmanager
def _apartment():
    # A worker thread may be STA or MTA depending on the calling task.
    initialized = False
    try:
        try:
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            initialized = True
        except pythoncom.com_error as exc:
            if exc.hresult != -2147417850:
                raise
        yield
    except ImportError as exc:
        raise TargetRuntimeError("bridge_dependency_missing", "Install comtypes for button input.") from exc
    except (OSError, pythoncom.com_error, COMError) as exc:
        raise TargetRuntimeError("bridge_accessibility_failed", str(exc)) from exc
    finally:
        if initialized:
            pythoncom.CoUninitialize()


def probe_buttons(target):
    try:
        with _apartment():
            _provider(target)
            return {"ok": True, "backend": "msaa", "operation": "button_default_action"}
    except TargetRuntimeError as exc:
        return {"ok": False, **exc.to_dict()}


def invoke_button(target, x, y, *, poco_guard=False):
    with _apartment():
        _invoke(target, _viewport(target), x, y, poco_guard=poco_guard)


def _invoke(target, viewport, x, y, *, poco_guard=False):
    sx, sy = _screen_point(viewport, x, y)
    api, automation, root = _provider(target)
    # Keep both UIA and the same MSAA client alive. Slate can initially return
    # CHILDID_SELF even while the requested button is visible. Only poll reads.
    client = _get_client(api, target.hwnd)
    for delay in (0, 0.15, 0.35, 0.5, 0.65, 0.75, 0.9):
        if delay:
            sleep(delay)
        if _viewport(target) != viewport:
            raise TargetRuntimeError("bridge_viewport_changed", "Game moved before hit testing.")
        match = _hit_test(api, client, sx, sy)
        if match is not None:
            return _activate(target, viewport, sx, sy, *match, poco_guard=poco_guard)
    raise TargetRuntimeError("bridge_button_not_found", "No accessible control at the selected point.")


def _activate(target, viewport, sx, sy, control, child, *, poco_guard=False):
    if control.accRole[child] != _PUSHBUTTON or not control.accDefaultAction[child]:
        raise TargetRuntimeError("bridge_button_not_found", "The control is not an invokable button.")
    if control.accState[child] & _UNAVAILABLE:
        raise TargetRuntimeError("bridge_button_unavailable", "The button is hidden or disabled.")
    left, top, width, height = control.accLocation(child)
    if not (left <= sx < left + width and top <= sy < top + height):
        raise TargetRuntimeError("bridge_button_moved", "The button no longer contains the requested point.")
    # Slate can report the underlying login surface when an overlay is visible.
    # It has the button role too (measured at 1279 x 720 on a 1280 x 720 client).
    cx, cy, cw, ch = viewport[1]
    if (width * height * 2 >= cw * ch or left < cx or top < cy
            or left + width > cx + cw or top + height > cy + ch):
        raise TargetRuntimeError(
            "bridge_button_ambiguous", "Hit a background or clipped control. No action was sent.",
            {"control_size": [width, height], "client_size": [cw, ch]},
        )
    if poco_guard:
        from .poco_button_guard import verify_button
        bounds = left, top, width, height
        verify_button(target, viewport[1], (sx, sy), bounds)
        if tuple(control.accLocation(child)) != bounds or control.accState[child] & _UNAVAILABLE:
            raise TargetRuntimeError("bridge_button_moved", "Button changed during Poco verification.")
    if _viewport(target) != viewport:
        raise TargetRuntimeError("bridge_viewport_changed", "Game moved or resized during hit testing.")
    try:
        control.accDoDefaultAction(child)
    except (OSError, pythoncom.com_error, COMError) as exc:
        # The game may have processed the action. Never repeat it here.
        raise TargetRuntimeError("input_result_unknown", "Check the game screen before retrying.") from exc
