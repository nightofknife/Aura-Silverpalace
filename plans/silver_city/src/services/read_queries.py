"""Fixed read-only PC query catalog. Callers can choose IDs, never supply source text."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from math import isfinite
import re

from .environment_query import NearbyQuery
from .info_hook_backend import _OBJECTS_LUA, _build_pose_lua, _flatten_lua
from .motion_reader import FIELDS

PLAYER, ENVIRONMENT, COMBAT, INTERACTION, MATERIALS, UI = range(1, 7)
HOST_PLAYER = 127
# Leave space for escaped JSON, pose, combat and the integrity trailer.
SCENE_QUERY = NearbyQuery(6000, height_pad_cm=1000, include_intents=True,
                          obstacle_width_cm=2500, reply_budget_bytes=48 * 1024)
LEGACY_SCENE = replace(SCENE_QUERY, reply_budget_bytes=7000)
MAX_REQUEST = 32768
# The old transport can evaluate one bounded read. Each fixed selector runs
# on the same game tick. A failed selector invalidates only its own record.
# Lengths are UTF-8 byte lengths, never character counts or delimiter splits.
_PREFIX = (
    b"E 250 local r={'SR2'} local function a(i,f) local ok,v=pcall(f) "
    b"if not ok or type(v)~='string' then v='' end "
    b"r[#r+1]=i..','..#v..':'..v end "
    b"a(0,function() local c=_SP.CameraSystem.cppCameraSystem local g=UE.UGameplayStatics "
    b"return g.GetTimeSeconds(c)..','..g.GetCurrentLevelName(c,true) end) "
)
_SUFFIX = b"return table.concat(r)\n"


@lru_cache(maxsize=1)
def material_points():
    from .material_collection import catalog
    return tuple(catalog())


def registered(number, extended=True):
    """Static reads only. IDs belong to this build and are never user-provided Lua."""
    if type(number) is not int or not PLAYER <= number <= UI or type(extended) is not bool:
        raise ValueError("Invalid observation selector.")
    return _registered(number, extended)


@lru_cache(maxsize=12)
def _registered(number, extended):
    if number in (PLAYER, INTERACTION):
        return ("E 250 " + _build_pose_lua(list(FIELDS), motion=True, interaction=number == INTERACTION)
                + "\n").encode("ascii")
    if number == ENVIRONMENT:
        return (SCENE_QUERY if extended else LEGACY_SCENE).command()
    if number == COMBAT:
        from .combat.query import READ_SOLO
        return READ_SOLO
    if number == MATERIALS:
        from .material_collection import query
        return query(material_points())
    if number == UI:
        from .umg_query import command
        return command()
    raise KeyError(number)


def selectors(numbers):
    # The interaction observation already contains the entire motion record.
    ids = set()
    for number in numbers:
        if type(number) is not int or not PLAYER <= number <= UI:
            raise ValueError("Invalid observation selector.")
        ids.add(number)
    if INTERACTION in ids:
        ids.discard(PLAYER)
    return tuple(sorted(ids))


def query_id(ids, extended=True):
    """Six selector bits and one budget-profile bit. Never accept an arbitrary script."""
    if len(batch(ids, extended)) > MAX_REQUEST:
        raise ValueError("Observation group too large.")
    return _number(ids, extended)


def _number(ids, extended):
    return sum(1 << (i-1) for i in ids) | (64 if extended and ENVIRONMENT in ids else 0)


def batch(ids, extended=True):
    if (type(ids) is not tuple or type(extended) is not bool or not ids or ids != selectors(ids)
            or UI in ids and len(ids) > 1):
        raise ValueError("Invalid selector group.")
    return _batch(ids, extended)


@lru_cache(maxsize=128)
def _batch(ids, extended):
    chunks = [_PREFIX]
    for i in ids:
        src = registered(i, extended)
        verb, _, script = src[:-1].split(b" ", 2)
        if verb != b"E" or not src.endswith(b"\n") or b"\n" in script or b"\r" in script:
            raise ValueError("Invalid registered observation.")
        chunks.extend((b"a(" + str(i).encode("ascii") + b",function() ", script, b" end) "))
    chunks.append(_SUFFIX)
    return b"".join(chunks)


@lru_cache(maxsize=1)
def host_player():
    """Single-frame host observation with player, resources and object candidates."""
    script = _build_pose_lua(list(FIELDS), motion=True, resources=True)
    marker = 'return table.concat(lines, "\\n")'
    end = script.rfind(marker)
    if end < 0:
        raise ValueError("Missing host observation return point.")
    script = _flatten_lua(script[:end] + " " + _OBJECTS_LUA + " " + script[end:])
    source = script.encode("ascii")
    if not source or b"\n" in source or b"\r" in source:
        raise ValueError("Invalid host observation.")
    data = b"".join((_PREFIX, b"a(1,function() ", source, b" end) ", _SUFFIX))
    if len(data) > MAX_REQUEST:
        raise ValueError("Host observation too large.")
    return data


def select(due, topics, extended=True):
    # Only compare reviewed IDs while holding the scheduler condition. Do not
    # load the atlas or build a large request until collection begins.
    from .read_catalog_id import REGISTERED
    group = []
    for name in due:
        ids = selectors(topics[k].number for k in (*group, name))
        if _number(ids, extended) in REGISTERED:
            group.append(name)
    return tuple(group)


def pace(ready, due, periods, now, topics, extended=True):
    """Fit periodic V1 groups to the fastest consumer's interval.

    PC .41 byte-at-a-time receiver, measured planning allowance of 11 ms per
    game tick plus 1.1 us per request byte. This estimate ranks work only.
    Real acquisition time, expiry and game-clock checks remain independent.
    """
    from .read_catalog_id import REQUEST_BYTES
    if not periods:
        return ready, 0
    fast = min(periods, key=lambda k: (periods[k], topics[k].priority, topics[k].number))
    budget = periods[fast]
    def cost(names):
        ids = selectors(topics[k].number for k in names)
        length = REQUEST_BYTES.get(_number(ids, extended))
        return 11_000_000 + length*1100 if length else float("inf")

    if budget >= 11_000_000 + max(REQUEST_BYTES.values())*1100 or cost([fast]) > budget:
        return ready, 0
    # Deadline order prevents a large, infrequent request from pre-empting
    # every near-due tick. Once urgent it must get a turn even when oversized.
    def deadline(k):
        return due[k] + min(periods[k], topics[k].max_age_ms*1_000_000)

    ordered = sorted(ready, key=lambda k: (deadline(k) - cost((k,)), topics[k].priority, topics[k].number))
    first = ordered[0]
    if fast not in ready and now < due[fast]:
        joint = cost((fast, first))
        if (joint <= budget and due[fast]+joint <= deadline(first)
                and due[fast]-now < cost([first])):
            return (), due[fast]-now
    selected = [first]
    for name in ordered[1:]:
        combined = cost((*selected, name))
        if combined <= budget or (name == fast and combined < float("inf")):
            selected.append(name)
    return selected, 0


def split_reply(text, ids):
    if not isinstance(text, str) or not text.startswith("SR2"):
        raise ValueError("Invalid read envelope.")
    frame = text.encode("utf-8")
    pos, result = 3, {}
    for number in (0, *ids):
        stop = frame.index(b":", pos, pos + 12)
        tag, size = frame[pos:stop].split(b",")
        if tag != str(number).encode() or not size.isdigit() or len(size) > 5:
            raise ValueError("Invalid selector or size.")
        pos = stop + 1 + int(size)
        if pos > len(frame):
            raise ValueError("Short observation.")
        result[number] = frame[stop + 1:pos].decode("utf-8")
    if pos != len(frame):
        raise ValueError("Unexpected trailing records.")
    ts, level = result.pop(0).split(",", 1)
    ts = float(ts)
    if not isfinite(ts) or not 0 <= ts < 1e12 or level == "-" or not re.fullmatch(r"[\w./-]{1,160}", level):
        raise ValueError("Bad observation context.")
    return ts, level, result
