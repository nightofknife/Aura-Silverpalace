"""Fixed AuraHost operations. Only typed values cross the public pipe.

The host build calls catalog() to embed exactly the same guards used in
offline Lua tests. No runtime request accepts source text or a widget path.
"""
from dataclasses import dataclass, field
import re


NAV = ("open", "open_saved", "resume", "right", "back", "tab", "start",
       "continue", "skip", "exit", "reduce", "claim")
HAND = ("next", "continue", "pick", "play", "discard", "nightmare")
SHOP = ("refresh", "buy", "joker", "sell", "seal", "use", "sell_seal")
OBJECTS = ("hand", "item", "joker", "seal", "refresh", "next")
PAID = {"nav_claim", "nav_reduce", "check_nav_claim", "check_nav_reduce"}
TRANSITIONS = {"nav_start", "nav_resume", "nav_skip", "nav_exit",
               "hand_next", "hand_nightmare", "hand_continue"}
POLL = {"page", "table"}
CARRIERS = {name + "_transition" for name in POLL}
ACTIONS = ({"nav_" + name for name in NAV} | {"hand_" + name for name in HAND}
           | {"shop_" + name for name in SHOP} | {"move"})
WRITES = ACTIONS | {"speed"} | CARRIERS
READS = {"check_" + name for name in ACTIONS} | POLL | {"report", "market", "scale", "geometry"}


@dataclass(frozen=True)
class Command:
    op: str
    args: dict = field(default_factory=dict)


PAGE = Command("page")
TABLE = Command("table")
MARKET = Command("market")
REPORT = Command("report")
SCALE = Command("scale")


def _expected(raw):
    if type(raw) is not str or not raw or len(raw.encode()) > 8192:
        raise ValueError("Invalid red vine snapshot")
    return raw.encode().hex()


def _number(value, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError("Invalid red vine argument")
    return value


def nav(stamp, action, arg=0, *, check=False):
    if action not in NAV:
        raise ValueError("Unknown navigation action")
    return Command(("check_" if check else "") + "nav_" + action,
                   dict(expected=_expected(stamp), arg=_number(arg, 0, 603)))


def hand(stamp, mask, action, index=0, preview=("", 0, 0), *, check=False):
    if action not in HAND or not re.fullmatch("[01]{0,32}", mask):
        raise ValueError("Invalid hand operation")
    name, chips, mult = preview
    if len(name.encode()) > 128:
        raise ValueError("Invalid hand preview")
    return Command(("check_" if check else "") + "hand_" + action,
                   dict(expected=_expected(stamp), mask=mask, index=_number(index, 0, 32),
                        preview=name.encode().hex(), chips=_number(chips, 0, 2147483647),
                        mult=_number(mult, 0, 2147483647)))


def shop(raw, action, slot, price, *, check=False):
    if action not in SHOP:
        raise ValueError("Unknown shop action")
    return Command(("check_" if check else "") + "shop_" + action,
                   dict(expected=_expected(raw), slot=_number(slot, 0, 15)+1,
                        price=_number(price, 0, 500)))


def move(raw, src, dst, *, send=False):
    if abs(src-dst) != 1:
        raise ValueError("Expected adjacent slots")
    return Command("move" if send else "check_move",
                   dict(expected=_expected(raw), src=_number(src, 0, 15)+1, dst=_number(dst, 0, 15)+1))


def speed(stamp, original):
    return Command("speed", dict(expected=_expected(stamp), original=_number(original, 1, 2)))


def geometry(raw, refs):
    if not 1 <= len(refs) <= 16:
        raise ValueError("Invalid number of targets")
    packed = "".join(f"{OBJECTS.index(kind)+1}{_number(i, 0, 31)+1:02d}" for kind, i in refs)
    return Command("geometry", dict(expected=_expected(raw), refs=packed))


def catalog():
    """Compile a closed set of operations from the existing UI templates."""
    from . import live_market_query as shop_ui, live_query as ui, navigation_query as menu, record_query

    result = {}

    def add(op, source, *markers):
        if "@" in source:
            raise ValueError(f"Unexpected template marker for {op}")
        for needle, replacement in markers:
            if source.count(needle) != 1:
                raise ValueError(f"Missing or ambiguous argument for {op}: {needle}")
            source = source.replace(needle, replacement)
        source = " ".join(source.splitlines())
        if op in result or (op in READS and ("Broadcast(" in source or "bShowMouseCursor=true" in source)):
            raise ValueError(f"Invalid catalog operation {op}")
        result[op] = dict(source=source, write=op in WRITES, paid=op in PAID)

    for op, source in (("page", menu.READ), ("table", ui.READ)):
        add(op, source)
        add(op + "_transition", menu.CURSOR + source)
    add("market", shop_ui.READ)
    add("report", ui.REPORT)
    add("scale", ui.SCALE)

    snapshot = "expected-snapshot"
    expected = (snapshot.encode().hex(), "@expected@")
    add("speed", ui.speed(snapshot, 1), expected, ("local source=1 ", "local source=@original@ "))
    for check in (False, True):
        prefix = "check_" if check else ""
        for action in NAV:
            source = (menu.ready if check else menu.click)(snapshot, action, 603)
            add(prefix + "nav_" + action, source, expected,
                (f"'{action}',603 ", f"'{action}',@arg@ "))
        for action in HAND:
            source = (ui.ready if check else ui.click)(
                snapshot, "selection", action, index=31, preview=("preview", 341, 342))
            add(prefix + "hand_" + action, source, expected,
                (f"hex(mask)~='{b'selection'.hex()}'", "mask~='@mask@'"),
                (f"'{action}',31", f"'{action}',@index@"),
                (f"'{b'preview'.hex()}',341,342", "'@preview@',@chips@,@mult@"))
        for action in SHOP:
            source = (shop_ui.ready if check else shop_ui.click)(snapshot, action, 15, 499)
            add(prefix + "shop_" + action, source, expected,
                (f"'{action}',16,499", f"'{action}',@slot@,@price@"))
        add(prefix + "move", shop_ui.panel_move(snapshot, 0, 1, send=not check), expected,
            ("local src,dst=1,2 ", "local src,dst=@src@,@dst@ "))
    # The client sends only three-digit kind/slot codes, never Lua table literals.
    names = ",".join(f"'{name}'" for name in OBJECTS)
    unpack = ("local refs={} local kinds={" + names + "} "
              "for k,i in ('@refs@'):gmatch('(%d)(%d%d)') do "
              "refs[#refs+1]={kinds[tonumber(k)],tonumber(i)} end ")
    add("geometry", record_query.geometry(snapshot, [("hand", 0)]), expected,
        ("local refs={{'hand',1}} ", unpack))
    if result.keys() != WRITES | READS:
        raise ValueError("Incomplete host catalog")
    return result
