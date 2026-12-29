"""Convert a single public data.batch sample into the original combat policy frame."""
from dataclasses import replace
from math import atan2, degrees, hypot, isfinite

from .....aura_base.src.platform.contracts import TargetRuntimeError
from .defense import Enemy, Frame
from .projectiles import flight_sample
from .crossfire import secondary_actors
from .public_attack import ACTIONS
from .timeline import match_actors

COMBAT_CONTEXTS = ("fighting", "new_player_guide_in_fight")
BASE = [{"method": name, "args": {}} for name in ("scene.get", "player.get", "camera.get", "player.resources")]
FULL = BASE + [
    {"method": "entity.nearby", "args": dict(kind="enemy", scope="battle", radius_cm=2500, max_dz_cm=1000, limit=64)},
    {"method": "input.bindings", "args": {}},
]
WITH_TIMELINE = FULL + [{"method": "combat.timeline", "args": {}}]


def _check(value, reason, code="navigation_combat_stopped"):
    if not value:
        raise TargetRuntimeError(code, reason, {"reason": reason})


def _finite(n):
    return type(n) in (float, int) and isfinite(n)


def _vec(p):
    return isinstance(p, (tuple, list)) and len(p) == 3 and all(_finite(x) for x in p)


def _world(rows):
    scene, player, cam, res = rows[:4]
    _check(isinstance(scene.get("map"), str) and scene["map"].strip() and scene.get("paused") is False
           and type(scene.get("in_combat")) is bool and _finite(scene.get("time_s")), "scene_changed")
    _check(player.get("local_pawn") is True and player.get("player_controlled") is True
           and _vec(player.get("center_cm")) and _vec(player.get("feet_cm")) and _vec(cam.get("rotation_deg")),
           "lost_pawn")
    _check(player.get("cursor_visible") is False, "manual_takeover", "movement_interrupted")
    _check(res.get("health_valid") is True and _finite(res.get("health")) and res["health"] > 0,
           "health_missing_or_zero")
    _check(res.get("pawn_id_valid") is True and str(res.get("pawn_id", "")).isdecimal()
           and int(res["pawn_id"]) > 0, "invalid_pawn")
    return scene, player, cam, res


def assists_off(state):
    return (isinstance(state, dict) and state.get("assist_attack") is False
            and state.get("assist_defense") is False)


def _decode(rows, world=None):
    scene, pl, _, res = world if world is not None else _world(rows)
    near, bound = rows[4:]
    gs = bound.get("game_state") or {}
    if (not assists_off(gs) or not scene["in_combat"] or scene.get("world_state") != 7
            or gs.get("available") is not True or gs.get("in_combat") is not True
            or gs.get("context") not in COMBAT_CONTEXTS or gs.get("paused") is not False
            or gs.get("battle_active") is not True):
        return None
    if not (near.get("source_available") is True and near.get("complete") is True
            and near.get("kind") == "enemy" and near.get("scope") == "battle"
            and near.get("failed") == near.get("omitted") == near.get("source_omitted") == 0
            and type(near.get("rows")) is list):
        return None
    if not (res.get("stamina_valid") is True and _finite(res.get("stamina")) and res["stamina"] >= 0):
        return None
    pawn = int(res["pawn_id"])
    if gs.get("skill_pawn_id") not in (pawn, str(pawn)):
        return None
    bindings = bound.get("bindings")
    if not isinstance(bindings, list) or not all(isinstance(v, dict) for v in bindings):
        return None

    def ready(action):
        index, key = ACTIONS[action]
        found = [v for v in bindings if v.get("action_id") == index]
        return (len(found) == 1 and found[0].get("key") == key and found[0].get("name") == action
                and found[0].get("game_binding_matches") is True
                and found[0].get("game_available") is True)

    center = pl["center_cm"]
    yaw = gs.get("control_yaw_deg")
    if not _finite(yaw):
        yaw = None
    hits = gs.get("hit_count")
    if hits is not None and (type(hits) is not int or hits < 0):
        return None
    enemies = []
    seen = set()
    for v in near["rows"]:
        if not isinstance(v, dict):
            return None
        if v.get("alive") is False or v.get("health") == 0:
            continue
        position = v.get("position_cm")
        if (v.get("live_position") is not True or v.get("alive") is not True or not _vec(position)
                or not _finite(v.get("health")) or v["health"] <= 0
                or not str(v.get("battle_uid", "")).isdecimal() or not str(v.get("instance_id", "")).isdecimal()):
            return None
        uid, instance = int(v["battle_uid"]), int(v["instance_id"])
        if not uid or not instance or uid in seen:
            return None
        seen.add(uid)
        if type(v.get("warning")) is not int:
            return None
        warning = {0: "none", 1: "yellow", 2: "red", 3: "blue"}.get(v["warning"])
        if warning is None:
            return None
        dx, dy = position[0] - center[0], position[1] - center[1]
        bearing = None if yaw is None else (degrees(atan2(dy, dx)) - yaw + 180.) % 360. - 180.
        enemies.append(Enemy(uid, instance, warning, hypot(dx, dy), v["health"], bearing,
                             position[2]-center[2], tuple(position[:2])))
    timeline = near.get("timeline")
    poses, cue = match_actors(timeline, enemies, center)
    distant_target = None
    if not enemies and scene["map"].startswith("Dun_") and isinstance(timeline, dict):
        # The nearby list stops at 25 m. A fresh singleton in the battle
        # list can identify an actor farther away, but cannot prove health.
        hints = timeline.get("hints")
        if isinstance(hints, list) and len(hints) == 1 and isinstance(hints[0], dict):
            key = hints[0].get("uid"), hints[0].get("instance_id")
            if all(isinstance(x, str) and x.isascii() and x.isdecimal() and 0 < len(x) <= 10
                   and 0 < int(x) < 2**32 for x in key):
                distant_target = int(key[0]), int(key[1])
    if poses:
        enemies = [replace(e, pose=poses.get(e.uid)) for e in enemies]
    # Match the original solo reader. An active animation can accept
    # another attack, while an execution lock or an ultimate cannot.
    allowed = (gs.get("can_act") is True and gs.get("ultimate_sequence") is False
               and gs.get("in_execute_skill") is False and pl.get("move_input_ignored") is False
               and gs.get("move_input_ignored", False) is False)
    stamina = res["stamina"]
    return Frame(scene["time_s"] * 1000., scene["map"], pawn, tuple(enemies),
                 ready("parry") and stamina >= 5, ready("dodge") and stamina >= 20,
                 ready("interrupt") and ready("attack"), None if allowed else "action_locked",
                 stamina=stamina, health=int(res["health"]), hits=hits, skill=gs.get("running_skill"),
                 position=tuple(center[:2]), control_yaw_deg=yaw, defense_cue=cue, can_attack=ready("attack"),
                 distant_target=distant_target,
                 flight=flight_sample(near.get("timeline"), center),
                 secondary=(secondary_actors(near.get("timeline"), enemies, center)
                            if scene["map"].startswith("Dun_") else ()),
                 can_skill=ready("skill") and gs.get("skill_ready") is True,
                 can_ultimate=ready("ultimate") and gs.get("ultimate_ready") is True,
                 can_move=(gs.get("move_binding_matches") is True and pl.get("move_input_ignored") is False
                           and pl.get("look_input_ignored") is False and pl.get("grounded") is True))


def motion_evidence(rows):
    """Optional diagnostics from the same batch. Never query the host while deciding."""
    def vector(item, field):
        v = item.get(field)
        if _vec(v):
            return [round(x, 3) for x in v]

    gs = rows[5]["game_state"]
    enemies = {}
    for row in rows[4]["rows"]:
        if row.get("alive") is True and row.get("health"):
            rotation = vector(row, "rotation_deg")
            enemies[str(row["battle_uid"])] = {
                "velocity": vector(row, "velocity_cm_s"), "yaw": rotation[1] if rotation else None,
            }
    charge = gs.get("ultimate_current")
    result = dict(player_velocity=vector(rows[1], "velocity_cm_s"), enemies=enemies,
                ultimate=charge if _finite(charge) else None, executing=gs.get("in_execute_skill") is True,
                ultimate_sequence=gs.get("ultimate_sequence") is True)
    if "timeline" in rows[4]:
        result["timeline"] = rows[4]["timeline"]
        result["player_center_cm"] = vector(rows[1], "center_cm")
    return result


def _observe(host, *, include_timeline=False):
    try:
        info = getattr(host, "info", None) or {}
        items = WITH_TIMELINE if include_timeline or info.get("schema_version") in (
            "2026-12-27.26", "2026-12-27.27", "2026-12-27.28", "2026-12-27.29", "2026-12-27.30",
            "2026-12-28.31") else FULL
        sample, rows = host.request("data.batch", {"items": items}, timeout=.38)
        if items is WITH_TIMELINE and len(rows) == len(items):
            # Keep one frame and one sample_seq. Old hosts retain the six-item contract.
            rows = [*rows[:4], dict(rows[4], timeline=rows[6]), rows[5]]
        return sample, rows
    except TargetRuntimeError as exc:
        if exc.code != "public_sample_incomplete":
            raise
    # Battle entities may legitimately become unavailable on world exit.
    # This second, read-only observation can confirm an exit, never an action.
    return host.request("data.batch", {"items":BASE}, timeout=.38)
