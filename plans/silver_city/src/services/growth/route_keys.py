"""Key edges for resource routes, exclusively over the bound game bridge."""
from time import sleep
from threading import RLock

from .. import bridge_io, dungeon_query
from .reader import check


class RouteKeys:
    NAMES = {"w": "W", "s": "S", "a": "A", "d": "D", "f": "F", "m": "M",
             "space": "Space", "esc": "Escape", "left_shift": "LeftShift"}

    def __init__(self, reader):
        self.reader = reader
        self.held = set()
        self.lock = RLock()

    def key_down(self, key):
        with self.lock:
            check(key in self.NAMES and key not in self.held, "无效或重复的移动操作")
            r = self.reader
            r.verify()
            check(not r.target.is_foreground() and not r.target.is_minimized(), "游戏窗口状态变化")
            # The route watchdog also calls key_up on cancellation. Record before dispatch.
            self.held.add(key)
            try:
                data = dungeon_query._line(f"""
if tostring(_SP.NetWork:GetPlayerUID())~='{r.uid}' then return 'changed' end
local k=UE.ELogicKey.LK_Key_{self.NAMES[key]}
if not k or k<1 then return 'invalid' end
_SP.ModuleManager:GetSubModule('InputSystem'):SimulateLogicKeyInput(k,1,1,false,UE.ESPInputTriggerType.Pressed)
return 'sent'
""")
                reply = bridge_io.exchange(r.pid, data, operation="resource_press", kind="growth",
                                           timeout_ms=900, mutating=True)
                check(reply.get("ok") is True and reply.get("result") == "sent"
                      and reply.get("generation", r.generation) == r.generation, "未确认移动操作")
            except BaseException:
                self.key_up(key)
                raise

    def key_up(self, key):
        with self.lock:
            if key not in self.held:
                return
            r = self.reader
            r.target.ensure_alive()
            name = "LK_Key_" + self.NAMES[key]
            reply = bridge_io.exchange(r.pid, f"KEY_RELEASE {name} 600\n".encode("ascii"),
                                       operation="resource_release", kind="growth", timeout_ms=800, mutating=True)
            check(reply.get("ok") is True and reply.get("command") == "key_release"
                  and reply.get("key") == name and reply.get("released") is True, "未确认移动停止")
            self.held.remove(key)

    def press_key(self, key, presses=1, interval=None):
        check(presses == 1)
        self.key_down(key)
        try:
            sleep(.08)
        finally:
            self.key_up(key)

    def release_all(self):
        failed = []
        for key in tuple(self.held):
            try:
                self.key_up(key)
            except Exception:
                failed.append(key)
        check(not failed, f"请核对移动输入释放状态 {failed}")
