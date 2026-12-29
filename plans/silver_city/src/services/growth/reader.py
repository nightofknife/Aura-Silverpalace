"""Read the current account through the project's local game bridge only."""
from dataclasses import dataclass, replace
from hashlib import sha256

from .planner import Catalog, Role, Snapshot
from .skills import SKILL_ITEMS


MODEL = """
local sp=_SP
local modules=sp.ModuleManager.CurrentModule.SubModules
local bag=modules.PlayerDetailDataModule
local net=sp.NetWork
local uid=net:GetPlayerUID()
local dt=sp.DataManager.DataTableMap
local currency=sp.DataManager.ConstDataTableMap.P_CharacterConstConfig.CurrencyID
if not uid or uid<=0 or currency~=1 or bag:IsTempTeam()~=false or bag:IsClientCharacterTeam()~=false
 then return 'X/account' end
local chars=bag:GetCharacterDataMap()
local function hex(s)
 return (s:gsub('.',function(x) return string.format('%02x',x:byte()) end))
end
local out={}
local function add(...) out[#out+1]=table.concat({...},',') end
"""

LEVELS = MODEL + """
add('C',currency)
for _,v in ipairs(bag:GetCharacterExpItemList()) do add('E',v.item_id,v.exp) end
for _,v in pairs(dt.P_LevelUpCostTable) do add('L',v.Rare,v.Level,v.MaxExp,v.Money) end
local caps={}
for _,v in pairs(dt.P_LevelUpTemplateTable) do
 caps[v.BreakLevel]=math.max(caps[v.BreakLevel] or 0,v.Level)
end
for _,v in pairs(dt.P_BreakLimitTable) do
 add('G',v.BreakLevel,caps[v.BreakLevel],v.NeedWorldLevel or 0)
end
return table.concat(out,'|')
"""

RECIPES = MODEL + """
for _,r in pairs(dt.P_BreakTemplateTable) do
 if r.CostCurrency then
  local row={r.Template_Id,r.BreakLevel,r.CostCurrency}
  if #r.CostItemID~=#r.CostItemCount then return 'X/recipe' end
  for i,id in ipairs(r.CostItemID) do
   row[#row+1]=id
   row[#row+1]=r.CostItemCount[i]
  end
  out[#out+1]=table.concat(row,',')
 end
end
return table.concat(out,'|')
"""

SNAPSHOT = MODEL + """
local count=bag:GetCharacterUnlockCount()
add('A',uid,net:GetWorldLevelMax(),count)
for inst,r in pairs(chars) do
 if r.data_source~=1 or r.inst_id~=inst then return 'X/roster' end
 add('R',r.character_id,hex(tostring(bag:GetCharacterNameFromTable(r.character_id))),
  r.level,r.exp,r.break_level,bag:GetCharacterCurrentMaxLevel(inst),r.Rare_Type,r.Break_Up_TemplateID,
  bag:GetCharacterMaxExp(inst))
 SKILL_RANKS
end
for _,id in ipairs(ids) do
 local item=bag.ItemTableReader:GetReadonlyItemInfoById(id)
 local name=names and hex(tostring(sp.LocalizeUtil.GetLocalizeText(item.Name))) or ''
 add('I',id,bag:GetItemCount(id),name)
end
return table.concat(out,'|')
"""


def check(condition, message="养成表不完整或游戏数据已变化"):
    if not condition:
        raise ValueError(message)


def parse_catalog(levels, recipes, *, auxiliary=()):
    books, costs, gates, caps, rules = {}, {}, {}, {}, {}
    currency = None
    for row in levels.split("|"):
        tag, *values = row.split(",")
        args = list(map(int, values))
        if tag == "C":
            currency, = args
        elif tag == "E":
            key, value = args
            check(key > 0 and value > 0 and key not in books)
            books[key] = value
        elif tag == "G":
            stage, cap, gate = args
            check(stage not in caps)
            gates[stage], caps[stage] = gate, cap
        elif tag == "L":
            rarity, lv, xp, money = args
            check((rarity, lv) not in costs)
            costs[rarity, lv] = xp, money
        else:
            raise ValueError("未知养成字段")
    check(currency == 1 and len(books) == 4 and currency not in books)
    check(set(caps) == set(range(7)) and [caps[i] for i in range(7)] == [20, 30, 40, 50, 60, 70, 80])
    check(all(gates[i] > 0 for i in range(6)))
    for rarity in (4, 5):
        for lv in range(1, 80):
            xp, money = costs[rarity, lv]
            check(xp > 0 and money > 0)
    for row in recipes.split("|"):
        template, stage, price, *items = map(int, row.split(","))
        check(price > 0 and items and len(items) % 2 == 0 and (template, stage) not in rules)
        rule = {currency: price}
        for key, n in zip(items[::2], items[1::2]):
            check(key > 0 and n > 0 and key not in rule and key not in books)
            rule[key] = n
        rules[template, stage] = rule
    return Catalog(currency, books, {}, costs, tuple(map(caps.get, range(7))),
                   tuple(map(gates.get, range(6))), rules, auxiliary)


def item_ids(cat):
    return sorted({cat.currency, *cat.books, *cat.auxiliary}.union(*cat.recipes.values()))


def parse_snapshot(raw, cat):
    header, *rows = raw.split("|")
    tag, uid, world, count = header.split(",")
    check(tag == "A" and uid.isdecimal() and int(uid) > 0 and int(world) > 0)
    roles, stock, names = {}, {}, {}
    for row in rows:
        tag, key, *values = row.split(",")
        key = int(key)
        if tag == "R":
            name, *nums = values
            *fields, max_xp = map(int, nums)
            role = Role(key, bytes.fromhex(name).decode(), *fields)
            check(key > 0 and key not in roles and role.name and 0 <= role.stage < len(cat.caps))
            check(role.cap == cat.caps[role.stage] and
                  (cat.caps[role.stage-1] if role.stage else 1) <= role.level <= role.cap)
            check(cat.levels[role.rarity, role.level][0] == max_xp and 0 <= role.xp < max(max_xp, 1))
            check(all((role.template, s) in cat.recipes for s in range(len(cat.gates))))
            roles[key] = role
        elif tag == "S":
            check(key in cat.skills and key in roles and not roles[key].skill_levels and len(values) == 10)
            nums = list(map(int, values))
            nodes = cat.skills[key]
            levels = tuple(s.initial + v for s, v in zip(nodes, nums[::2]))
            check(all(n >= 0 for n in nums) and all(l <= s.maximum for s, l in zip(nodes, levels)),
                  "技能等级与模板不匹配")
            roles[key] = replace(roles[key], skill_levels=levels, skill_bonus=tuple(nums[1::2]))
        elif tag == "I":
            n, name = values
            check(key not in stock and int(n) >= 0)
            stock[key] = int(n)
            if name:
                names[key] = bytes.fromhex(name).decode()
        else:
            raise ValueError("未知账号字段")
    check(len(roles) == int(count) > 0 and sorted(stock) == item_ids(cat), "角色或库存快照不完整")
    check({cid for cid, role in roles.items() if role.skill_levels} == set(cat.skills), "角色技能快照不完整")
    if not cat.names:
        check(names.keys() == stock.keys() and all(names.values()))
        cat.names.update(names)
    return uid, Snapshot(sha256(uid.encode()).hexdigest()[:20], int(world), roles, stock)


class ReadUnavailable(ValueError):
    """Read response missing during a transition. Never a write or identity error."""


@dataclass
class Reader:
    target: object
    uid: str = ""
    generation: int | None = None
    catalog: Catalog | None = None

    def __post_init__(self):
        self.pid = self.target.binding.pid
        self.hwnd = self.target.binding.hwnd
        self.verify()

    def verify(self):
        from .. import bridge_io
        self.target.ensure_alive()
        check((self.target.binding.pid, self.target.binding.hwnd) == (self.pid, self.hwnd), "游戏窗口发生变化")
        r = bridge_io.exchange(self.pid, b"STATUS\n", operation="status", kind="growth",
                               timeout_ms=900, mutating=False)
        check(r.get("ok") is True and r.get("pid") == self.pid and r.get("lua_ready") is True
              and (r.get("payload") or {}).get("id") == "silver_city"
              and type(r.get("generation")) is int and self.generation in (None, r["generation"]),
              "桥接尚未就绪或已切换")
        self.generation = r["generation"]

    def request(self, script, *, write=False, transition=None):
        from packages.aura_core.scheduler.operation_scope import current_operation_scope
        from .. import bridge_io, dungeon_query, menu_cursor
        check(transition is None or (write and transition in ("menu", "world")), "菜单切换参数无效")
        scope = current_operation_scope()
        if scope:
            scope.checkpoint()
            control = scope.run_control
            check(not control or not (control.paused or control.epoch != scope.input_epoch), "养成已中断")
        if write:
            self.verify()
            self.target.ensure_available()
            script = menu_cursor.protected(script)
        result = bridge_io.exchange(self.pid, dungeon_query._line(script), operation="growth", kind="growth",
                                    timeout_ms=1600, mutating=write)
        raw = result.get("result")
        check(result.get("generation", self.generation) == self.generation
              and result.get("pid", self.pid) == self.pid, "游戏进程或桥接会话发生变化")
        if result.get("ok") is not True or not isinstance(raw, str) or not raw:
            error = ValueError if write else ReadUnavailable
            raise error("桥接未返回完整养成数据，请核对游戏状态")
        check(not raw.startswith("X/"), f"游戏状态不符合养成要求 {raw[:54]}")
        if transition and raw == "sent":
            menu_cursor.settle(self, transition)
        return raw

    def snapshot(self):
        if not self.catalog:
            self.catalog = parse_catalog(self.request(LEVELS), self.request(RECIPES),
                                         auxiliary=(14300001, 21100008, *sorted(SKILL_ITEMS)))
        ids = ",".join(map(str, item_ids(self.catalog)))
        names = "false" if self.catalog.names else "true"
        from .skill_reader import RANKS
        roles = ",".join(f"[{cid}]=true" for cid in self.catalog.skills)
        raw = self.request(f"local ids={{{ids}}} local names={names} local skillRoles={{{roles}}} "
                           + SNAPSHOT.replace("SKILL_RANKS", RANKS if roles else ""))
        uid, state = parse_snapshot(raw, self.catalog)
        check(not self.uid or self.uid == uid, "游戏账号发生变化")
        self.uid = uid
        self.verify()
        return state
