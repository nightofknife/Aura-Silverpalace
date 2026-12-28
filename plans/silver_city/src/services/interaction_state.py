"""Interpret one read-only PC interaction observation, never a previous target."""
from __future__ import annotations

import re

_FLAGS = frozenset("""
normal blocked hidden cache tick busy has listed ascent descent spline
menu leaving shown bound created up_event down_event
""".split())
_NUMBERS = frozenset("current count unique state ui_type instance rows setup template runtime event matches x y z x1000 y1000".split())
_KNOWN = _FLAGS | _NUMBERS
_REQUIRED = frozenset("normal blocked hidden current cache tick busy has menu instance".split())
_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]{0,18})")
# UI states in s_CSM_UIC_SpecialMove. Executed/unsearched can outlive the prompt.
_SEARCHED, _LEFT, _VALID, _INVALID, _EXECUTED = range(5)


def parse_interaction(text):
    """Ignore the other pose rows, but reject partial, duplicate or malformed I records."""
    rows = [s.split("\t") for s in text.splitlines() if s.startswith("I\t")] if isinstance(text, str) else []
    if len(rows) != 1 or rows[0][:2] != ["I", "1"] or rows[0][-1] != "end":
        return None
    out = {}
    for item in rows[0][2:-1]:
        key, _, token = item.partition("=")
        if key in out or key not in _KNOWN:
            return None
        if token == "-":
            value = None
        elif key in _FLAGS and token in ("t", "f"):
            value = token == "t"
        elif key in _NUMBERS and _INTEGER.fullmatch(token) and -(2**63) <= int(token) < 2**63:
            value = int(token)
        else:
            return None
        out[key] = value
    if not _REQUIRED.issubset(out) or out["cache"] is None or out["menu"] is None:
        return None
    # Avoid quantizing both axes before applying a radial tolerance.
    # Preserve integer-only historical observations.
    if "x1000" in out or "y1000" in out:
        for axis in ("x", "y"):
            fine = out.pop(axis+"1000", None)
            if fine is None or out.get(axis) is None or abs(fine - 1000*out[axis]) > 500:
                return None
            out[axis] = fine / 1000
    if out["cache"]:
        count = out.get("count")
        if count not in (0, 1, 2) or (count == 1) != (_positive(out.get("unique")) is not None):
            return None
    if out["menu"] and out["instance"] is not None and out.get("rows") not in range(-1, 33):
        return None
    if "matches" in out and out["matches"] not in (-1, 0, 1, 2):
        return None
    if any(out.get(k) is not None and out[k] < -1 for k in ("instance", "current", "setup", "runtime")):
        return None
    return out


def _positive(value):
    return value if type(value) is int and value > 0 else None


def unavailable(reason):
    return dict(selection="unknown", selected_id=None, id_type=None, usable=None, kind=None,
                source=None, setup_id=None, runtime_id=None, point_id=None, reason=reason, evidence=None)


def _kind(raw):
    if raw.get("ascent") or raw.get("up_event"):
        return "rapid_ascent"
    if raw.get("descent") or raw.get("down_event"):
        return "rapid_descent"
    if raw.get("spline"):
        return "spline_hook"
    return "hook" if raw.get("ui_type") == 0 or _positive(raw["current"]) else "special_move"


def _confirmed_prompt(raw):
    """Idle PC hooks give -1 in GetCurrentHookID even while the aimed prompt changes."""
    if (raw["current"] not in (-1, 0) or raw.get("count") != 1 or raw.get("state") != _VALID
            or raw.get("has") is not True or raw.get("listed") is not True or raw["tick"] is not True
            or not raw["menu"] or raw["instance"] is not None
            or any(raw.get(k) is None for k in ("x", "y", "z"))
            or raw.get("ascent") is not False or raw.get("descent") is not False):
        return False
    # Validated against fixed and sliding prompts in an A/B/empty camera sweep.
    return ((raw.get("ui_type") == 0 and raw.get("spline") is False)
            or (raw.get("ui_type") == 3 and raw.get("spline") is True))


def _menu_access(raw):
    # Mirror the visible row, active handle and registered action checks, without
    # calling the game's click routine. A missing binding is never positive.
    if raw.get("rows") != 1:
        return None, "menu_row_ambiguous"
    if raw.get("leaving") is True:
        return False, "menu_leaving"
    if raw.get("shown") is not True or raw.get("bound") is not True:
        return None, "menu_binding_unknown"
    return True, None


def _special_access(raw):
    if raw.get("busy") is True or raw.get("blocked") is True or raw.get("hidden") is True:
        return False, "special_move_blocked"
    if raw.get("created") is False:
        return False, "object_not_ready"
    if raw.get("tick") is not True:
        return None, "special_move_not_updating"
    state = raw.get("state")
    if state in (_SEARCHED, _INVALID) and raw.get("listed") is False:
        return False, "point_not_valid"
    if state != _VALID or raw.get("listed") is not True or raw.get("has") is not True:
        return None, "validity_not_confirmed"
    if any(raw.get(name) is not False for name in ("busy", "blocked", "hidden")):
        return None, "special_move_gate_unknown"
    return True, None


def interaction_state(state, raw):
    """ID and usability belong to the same sample. Never substitute a template ID."""
    sample = state["sample"]
    if sample["source"] != "live":
        return unavailable("not_live")
    if sample.get("error") or sample.get("reset") or state["quality"] == "invalid":
        return unavailable(sample.get("error") or sample.get("reset") or "invalid_pose")
    if sample.get("duplicate") or sample.get("game_time_s") is None or sample["read_ms"] > 150:
        return unavailable("stale")
    if raw is None:
        return unavailable("interaction_read_failed")
    result = unavailable(None)
    result["evidence"] = raw

    def unknown(reason, *, ambiguous=False):
        result.update(selection="ambiguous" if ambiguous else "unknown", reason=reason)
        return result

    control = state.get("control") or {}
    if (state.get("world") or {}).get("map_id") != "SP_OW_Main" or raw["normal"] is not True:
        return unknown("not_normal_world" if raw["normal"] is False else "world_unknown")
    if (sample.get("center_source") != "player" or control.get("local_pawn") is not True
            or control.get("player_controlled") is not True or control.get("context") != "world"):
        return unknown("player_context_unknown")

    direct = _positive(raw["current"])
    selected = _positive(raw["instance"])
    point = _positive(raw.get("unique")) or direct
    setup, runtime = _positive(raw.get("setup")), _positive(raw.get("runtime"))
    menu_match = selected is not None and runtime == selected
    count = raw.get("count")
    result["point_id"] = point
    if raw.get("matches") in (-1, 2):
        return unknown("object_ambiguous", ambiguous=True)
    if point and raw.get("state") in (_LEFT, _EXECUTED):
        return unknown("point_no_longer_current")
    if direct and count and (point != direct or raw.get("listed") is not True):
        return unknown("point_conflict", ambiguous=True)
    if not direct and count == 2:
        return unknown("multiple_valid_points", ambiguous=True)
    rapid = raw.get("ascent") or raw.get("descent")
    if point and selected and not (rapid and menu_match):
        return unknown("different_selections", ambiguous=True)
    if point:
        if not raw["cache"] or raw.get("state") not in (_SEARCHED, _VALID, _INVALID):
            return unknown("point_not_observed")
        if sum(bool(raw.get(k)) for k in ("ascent", "descent", "spline")) > 1 or (
                raw.get("ascent") and raw.get("down_event") or raw.get("descent") and raw.get("up_event")):
            return unknown("point_kind_conflict", ambiguous=True)
        usable, reason = _special_access(raw)
        if selected and usable is True:
            usable, reason = _menu_access(raw)
        if usable is True and control.get("can_move") is not True:
            usable, reason = None, "control_unconfirmed"
        result["kind"] = _kind(raw)
        # PC 1.0.0.33 uses separate namespaces for a prompt, a device setup
        # and a spawned interaction. Never join them by equal numeric IDs.
        valid_event = ((raw.get("ascent") and raw.get("up_event"))
                       or (raw.get("descent") and raw.get("down_event")))
        if (valid_event and raw.get("matches") == 1 and setup and runtime and count == 1
                and raw.get("created") is True and raw.get("state") == _VALID
                and raw.get("listed") is True and raw.get("has") is True):
            result.update(selection="selected", selected_id=runtime, id_type="interaction_instance",
                          source="special_event", setup_id=setup, runtime_id=runtime)
        elif direct and not rapid:
            result.update(selection="selected", selected_id=point, id_type="move_point",
                          source="current_hook")
        elif _confirmed_prompt(raw):
            result.update(selection="selected", selected_id=point, id_type="move_point",
                          source="valid_prompt")
        else:
            # A list entry without independent validity and navigation evidence
            # is just a candidate. It does not prove selection.
            result.update(selection="unique_valid" if count == 1 else "unknown", source="valid_list")
            result.update(usable=None, reason="selection_unconfirmed",
                          candidate_id=point, candidate_usable=usable)
            return result
    elif selected:
        if not raw["menu"]:
            return unknown("menu_unavailable")
        usable, reason = _menu_access(raw)
        if raw["busy"] is True:
            usable, reason = False, "special_move_active"
        elif menu_match and usable is True:
            # A registered row alone cannot confirm special-move eligibility.
            usable, reason = None, "special_condition_unknown"
        elif usable is True and control.get("can_move") is not True:
            usable, reason = None, "control_unconfirmed"
        result.update(selection="selected", selected_id=selected, id_type="interaction_instance", source="menu",
                      kind=_kind(raw) if menu_match else "interaction",
                      setup_id=setup if menu_match else None, runtime_id=selected)
    elif raw["busy"] is True:
        result.update(selection="none", usable=False, reason="special_move_active")
        return result
    elif (raw["cache"] and raw["tick"] is True and count == 0 and raw["has"] is False
          and raw["menu"] and raw["current"] in (0, -1) and raw["busy"] is False):
        result.update(selection="none", usable=False, reason="no_selection")
        return result
    else:
        return unknown("selection_unavailable")
    result.update(usable=usable, reason=reason)
    return result
