"""Only open the registered, signed launcher and invoke its own Start button."""
import ctypes as ct
from ctypes import wintypes as wt
from pathlib import Path
import subprocess
import uuid
import winreg

import psutil
import win32api
import win32con
import win32file
import win32gui
import win32process

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.windows.dpi import physical_client_rect, native_client_rect
from .accessible_button import _apartment


REGISTRATION = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\SilverPalaceLauncherCN"
PUBLISHER = "上海乐元素世界科技有限公司"


def locate():
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REGISTRATION, 0, winreg.KEY_READ | view) as key:
                root, _ = winreg.QueryValueEx(key, "InstallLocation")
        except FileNotFoundError:
            continue
        if isinstance(root, str) and Path(root).is_absolute():
            path = Path(root) / "Launcher.exe"
            if path.is_file():
                return path
    raise TargetRuntimeError("launcher_missing", "未找到已安装的官方启动器，请检查白银之城的安装。")


class _TrustFile(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("path", wt.LPCWSTR), ("file", wt.HANDLE), ("subject", ct.c_void_p)]


class _TrustData(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("policy", ct.c_void_p), ("client", ct.c_void_p),
                ("ui", wt.DWORD), ("revocation", wt.DWORD), ("choice", wt.DWORD),
                ("file", ct.POINTER(_TrustFile)), ("action", wt.DWORD), ("state", wt.HANDLE),
                ("url", wt.LPWSTR), ("flags", wt.DWORD), ("context", wt.DWORD), ("settings", ct.c_void_p)]


class _ProviderCert(ct.Structure):
    # Only the first two fields of CRYPT_PROVIDER_CERT are needed.
    _fields_ = [("size", wt.DWORD), ("cert", ct.c_void_p)]


def _signed_by_publisher(path):
    # Use the leaf of the chain verified by WinVerifyTrust, not a certificate
    # chosen by enumerating the executable's embedded certificate store.
    trust = ct.WinDLL("wintrust")
    data_from_state = trust.WTHelperProvDataFromStateData
    data_from_state.restype = ct.c_void_p
    signer_from_chain = trust.WTHelperGetProvSignerFromChain
    signer_from_chain.restype = ct.c_void_p
    cert_from_chain = trust.WTHelperGetProvCertFromChain
    cert_from_chain.restype = ct.POINTER(_ProviderCert)
    policy = ct.create_string_buffer(uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
    file = _TrustFile(ct.sizeof(_TrustFile), str(path))
    data = _TrustData(size=ct.sizeof(_TrustData), ui=2, choice=1, file=ct.pointer(file), action=1, flags=0x1000)
    try:
        if trust.WinVerifyTrust(wt.HWND(-1), policy, ct.byref(data)):
            return False
        provider = data_from_state(wt.HANDLE(data.state))
        signer = provider and signer_from_chain(ct.c_void_p(provider), 0, False, 0)
        leaf = signer and cert_from_chain(ct.c_void_p(signer), 0)
        if not leaf:
            return False
        name = ct.create_unicode_buffer(256)
        ct.WinDLL("crypt32").CertGetNameStringW(ct.c_void_p(leaf.contents.cert), 3, 0, b"2.5.4.3", name, len(name))
        return name.value == PUBLISHER
    finally:
        data.action = 2  # WTD_STATEACTION_CLOSE
        trust.WinVerifyTrust(wt.HWND(-1), policy, ct.byref(data))


def _verify(path):
    translations = win32api.GetFileVersionInfo(str(path), r"\VarFileInfo\Translation")
    if not any(win32api.GetFileVersionInfo(str(path), fr"\StringFileInfo\{lang:04x}{page:04x}\ProductName")
               == "SilverPalace Launcher" for lang, page in translations) or not _signed_by_publisher(path):
        raise TargetRuntimeError("launcher_invalid", "无法确认官方启动器的产品信息或签名，已停止。")


def background(hwnd, pid, *, opened=False):
    """Lower only the verified target. Never select a foreground window."""
    if win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        raise TargetRuntimeError("game_changed", "目标窗口已变化，已停止。")
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_ASYNCWINDOWPOS
    if win32gui.IsIconic(hwnd):
        ct.windll.user32.ShowWindowAsync(wt.HWND(hwnd), win32con.SW_SHOWNOACTIVATE)
    elif opened and win32gui.GetForegroundWindow() == hwnd:
        # Some launcher builds ignore STARTUPINFO. Withdraw only the window
        # created by this run and show it behind the user's apps, unactivated.
        ct.windll.user32.ShowWindowAsync(wt.HWND(hwnd), win32con.SW_HIDE)
        flags |= win32con.SWP_SHOWWINDOW
    win32gui.SetWindowPos(hwnd, win32con.HWND_BOTTOM, 0, 0, 0, 0, flags)


def open_launcher(can_launch):
    path = locate()
    # Keep the checked image locked against replacement until CreateProcess.
    guard = win32file.CreateFile(str(path), win32con.GENERIC_READ, win32con.FILE_SHARE_READ, None,
                                 win32con.OPEN_EXISTING, 0, None)
    try:
        _verify(path)
        launcher = Launcher(path)
        if not launcher.windows() and can_launch():
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = win32con.SW_SHOWNOACTIVATE
            subprocess.Popen([str(path)], cwd=path.parent, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, startupinfo=startup)
            launcher.opened = True
    finally:
        guard.Close()
    return launcher


def _windows(pid):
    handles = []

    def collect(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd) and win32gui.IsWindowEnabled(hwnd)
                and not win32gui.GetParent(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
            handles.append(hwnd)
        return True

    win32gui.EnumWindows(collect, None)
    return handles


def _client_center(hwnd, bounds):
    left, top, width, height = physical_client_rect(hwnd)
    _, _, w, h = native_client_rect(hwnd)
    x, y = bounds.left-left, bounds.top-top
    bw, bh = bounds.right-bounds.left, bounds.bottom-bounds.top
    if (x < 0 or y < 0 or bw < 80 or bh < 25 or x+bw > width or y+bh > height
            or bw > width/2 or bh > height/4 or not (0 < w < 32768 and 0 < h < 32768)):
        return None
    return int((x+bw/2)*w/width), int((y+bh/2)*h/height)


def _status(hwnd, pid):
    import comtypes.client as client

    api = client.GetModule(str(Path(win32api.GetSystemDirectory()) / "UIAutomationCore.dll"))
    ui = client.CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
    root = ui.ElementFromHandle(hwnd)
    if not root or root.CurrentProcessId != pid or root.CurrentClassName != "SilverPlaceLauncher":
        return None
    condition = ui.CreatePropertyCondition(api.UIA_ClassNamePropertyId, "GameStatusButton")
    buttons = root.FindAll(api.TreeScope_Descendants, condition)
    matches = []
    for i in range(buttons.Length):
        item = buttons.GetElement(i)
        if (item.CurrentProcessId == pid and item.CurrentIsEnabled and not item.CurrentIsOffscreen
                and (item.CurrentAutomationId or "").endswith(".m_gameControllerWidget.m_btnsFrame.m_statusBtn")):
            matches.append(item)
    if len(matches) != 1:
        return None
    # This Qt control is a custom pane, with the actual caption on a child.
    item = matches[0]
    labels = item.FindAll(api.TreeScope_Descendants,
                          ui.CreatePropertyCondition(api.UIA_ControlTypePropertyId, api.UIA_TextControlTypeId))
    names = {item.CurrentName or ""}
    for i in range(labels.Length):
        label = labels.GetElement(i)
        if label.CurrentProcessId == pid and not label.CurrentIsOffscreen:
            names.add(label.CurrentName or "")
    names = {"".join(name.split()) for name in names if name.strip()}
    point = _client_center(hwnd, item.CurrentBoundingRectangle)
    if len(names) == 1 and point is not None:
        return names.pop(), point
    return None


class Launcher:
    def __init__(self, path):
        self.path = path
        self.verified = set()
        self.opened = False
        self.prepared = None
        self.waiting = False

    def windows(self):
        # Launcher.exe hands off to a versioned Qt process. No desktop-wide
        # input, fixed coordinates, or automatic dialog confirmation.
        candidates = []
        for item in psutil.process_iter(["name"]):
            if (item.info["name"] or "").casefold() not in ("launcher.exe", "silverpalacelaunchercn.exe"):
                continue
            try:
                p = psutil.Process(item.pid)
                image = Path(p.exe())
                if image != self.path and not (image.name.casefold() == "silverpalacelaunchercn.exe"
                                               and image.parent.parent == self.path.parent):
                    continue
                if p not in self.verified:
                    _verify(image)
                    self.verified.add(p)
                candidates.extend((p, hwnd) for hwnd in _windows(p.pid))
            except psutil.NoSuchProcess:
                continue
        return candidates

    def close_stalled(self, can_launch):
        """Request exit only for the same idle launcher observed throughout the wait."""
        if not self.waiting or not self.prepared or self.windows() != [self.prepared]:
            return None
        proc, hwnd = self.prepared
        with _apartment():
            status = _status(hwnd, proc.pid)
        if (not status or status[0] != "等待中" or not can_launch() or not proc.is_running()
                or win32gui.GetForegroundWindow() == hwnd or _windows(proc.pid) != [hwnd]):
            return None
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        return proc

    def invoke_start(self, can_launch):
        self.waiting = False
        candidates = self.windows()
        if len(candidates) != 1:
            return False
        proc, hwnd = candidates[0]
        if self.prepared != (proc, hwnd):
            background(hwnd, proc.pid, opened=self.opened)
            self.prepared = proc, hwnd
        if win32gui.GetForegroundWindow() == hwnd:
            return False
        try:
            with _apartment():
                status = _status(hwnd, proc.pid)
                self.waiting = bool(status and status[0] == "等待中")
                if not status or status[0] != "开始游戏":
                    return False
                if (_status(hwnd, proc.pid) != status or not can_launch()
                        or not proc.is_running() or _windows(proc.pid) != [hwnd]
                        or win32gui.GetForegroundWindow() == hwnd):
                    return False
                # Only the validated launcher's own event queue. Qt's custom
                # GameStatusButton has no native button action.
                point = win32api.MAKELONG(*status[1])
                win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, point)
                win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, point)
                return True
        except TargetRuntimeError as exc:
            if exc.code != "bridge_accessibility_failed":
                raise
            return False  # Qt may still be initializing its accessibility provider.
