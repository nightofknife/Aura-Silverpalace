"""Submit the original PC solo combat actions through the typed host."""
from __future__ import annotations

from .....aura_base.src.platform.contracts import TargetRuntimeError

from .bindings import KEYS
from .defense import DefenseOptions

ACTIONS = {name: (index, KEYS[name][0]) for index, name in
           enumerate(("attack", "parry", "dodge", "skill", "ultimate"), start=2)}
SOLO_ACTIONS = frozenset(ACTIONS)
ACTIONS["interrupt"] = (8, KEYS["interrupt"][0])


def enabled_taps(options):
    """Use the same permission set at admission and immediately before input."""
    if options is None or options is True:
        return SOLO_ACTIONS
    taps = {name for name in ("parry", "dodge", "interrupt") if getattr(options, "auto_" + name)}
    if not isinstance(options, DefenseOptions):
        taps.add("attack")
        taps.update(name for name in ("skill", "ultimate") if getattr(options, "auto_" + name))
    return frozenset(taps)


def require_combat_actions(host, options=None):
    """Defense-only sessions never depend on locomotion or offensive controls."""
    required = enabled_taps(options)
    _require(host, required)
    if not isinstance(options, DefenseOptions):
        capability = host.info.get("continuous_move")
        if not ({"control.start", "control.update", "control.stop"} <= set(host.info["write_methods"])
                and isinstance(capability, dict) and capability.get("version") == 1
                and capability.get("mode") == "continuous_move" and capability.get("supported") is True
                and capability.get("unchanged") == "renew_only" and capability.get("owns_sprint") is False
                and capability.get("min_lease_ms") == 20 and capability.get("max_lease_ms") == 150):
            raise TargetRuntimeError("combat_movement_unsupported", "请使用支持持续方向移动的新版宿主。")


def _require(host, required):
    info = getattr(host, "info", None)
    if isinstance(info, dict) and info.get("schema_version") == "2026-12-27.22":
        raise TargetRuntimeError("combat_host_outdated", "当前宿主缺少战斗辅助开关读数，请使用支持战斗状态的新版宿主。")
    methods = info.get("write_methods") if isinstance(info, dict) else None
    caps = info.get("input_tap") if isinstance(info, dict) else None
    ids = caps.get("action_ids") if isinstance(caps, dict) else None
    if not (isinstance(methods, (list, tuple)) and "input.tap" in methods
            and isinstance(ids, list) and all(type(i) is int for i in ids)
            and type(caps.get("version")) is int and caps["version"] == 1
            and caps.get("supported") is True and all(ACTIONS[name][0] in ids for name in required)
            and ("interrupt" not in required or caps.get("interrupt_hold_ms") == KEYS["interrupt"][1])):
        raise TargetRuntimeError("public_attack_unsupported", "当前宿主不支持所需战斗动作。",
                                 {"required": sorted(required)})


def tap_action(host, action):
    """Submit once from an idle, bound session. The result only confirms input.

    The caller checks combat state and the live binding before submission, then
    observes the game separately. Never replay or substitute a window click.
    """
    _require(host, (action,))
    action_id, key = ACTIONS[action]
    hold = KEYS[action][1]
    receipt = host.request("input.tap", {"action_id": action_id, "hold_ms": hold},
                           timeout=1.2 if action == "interrupt" else .6)
    if not (isinstance(receipt, dict)
            and type(receipt.get("action_id")) is int and receipt["action_id"] == action_id
            and receipt.get("key") == key
            and type(receipt.get("hold_ms")) is int and receipt["hold_ms"] == hold
            and receipt.get("pressed") is True and receipt.get("released") is True
            and receipt.get("active") is False and receipt.get("held_actions") == []
            and type(receipt.get("seq")) is int and 0 < receipt["seq"] < 2**32):
        raise TargetRuntimeError("input_result_unknown", "战斗输入或释放未确认，停止且不补按。",
                                 {"operation": "input.tap", "action": action})
    return receipt


def tap_attack(host):
    return tap_action(host, "attack")
