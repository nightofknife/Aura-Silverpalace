"""Read paid ranks, bonuses and per-character costs from the local client."""
from .reader import MODEL, check
from .skills import Skill, SKILL_BOOKS, SPECIAL


# Read ranks in the same snapshot as roster, level, XP and balances. Enforce the
# instance identity, since the character ID alone does not identify a roster row.
RANKS = """
 if skillRoles and skillRoles[r.character_id] then
  local t=bag.SubSystems.TalentData
  local live=t and t._is_init and t._talent_data[inst]
  if not live or live.ID~=inst or live.CharacterID~=r.character_id then return 'X/talent' end
  local values={'S',r.character_id}
  for i=1,5 do
   local s=live.SkillNodeMap[i]
   if not s or s.ID~=i or type(s.Level)~='number' or type(s.ExtraLevel)~='number' then return 'X/rank' end
   values[#values+1]=s.Level
   values[#values+1]=s.ExtraLevel
  end
  out[#out+1]=table.concat(values,',')
 end
"""


CATALOG = MODEL + """
local t=bag.SubSystems.TalentData
if not t or not t._is_init or tostring(uid)~=account then return 'X/talents' end
for cid in pairs(wanted) do
 local template=t._character_template_map[cid]
 if not template or template.CharacterID~=cid then return 'X/skill_template' end
 for i=1,5 do
  local v=template.SkillNodeTemplateMap[i]
  local row=dt.P_SkillGrowthTable[v.SkillID]
  local ui=dt.C_SkillGrowthUITable[v.SkillID]
  if not ui or not row or row.ID~=v.SkillID or v.BaseData.ID~=i
   or v.SkillInitLevel~=row.InitLevel or row.Type~=v.SkillType or v.SkillType~=(i==5 and 6 or i)
   then return 'X/skill' end
  add('N',cid,i,v.SkillID,hex(tostring(sp.LocalizeUtil.GetLocalizeText(ui.Name))),
      v.SkillInitLevel,v.MaxLevel,v.BaseData.UnlockLevel)
 end
end
for _,r in pairs(dt.P_TalentSkillContentTable) do
 if wanted[r.CharacterID] then
  local v=t._character_template_map[r.CharacterID].SkillNodeTemplateMap[r.NodeID]
  if not v or v.SkillID~=r.SkillID or (v.BreakLevelLimitMap[r.Level] or 0)~=(r.BreakLevel or 0)
   or #r.ItemIDList~=#r.ItemCountList then return 'X/skill_recipe' end
  local line={'K',r.CharacterID,r.NodeID,r.Level,r.BreakLevel or 0,r.MoneyCount}
  for i,id in ipairs(r.ItemIDList) do
   line[#line+1]=id
   line[#line+1]=r.ItemCountList[i]
  end
  out[#out+1]=table.concat(line,',')
 end
end
return table.concat(out,'|')
"""


def parse(raw, ids):
    headers, costs = {}, {}
    for line in raw.split("|"):
        kind, cid, node, *values = line.split(",")
        key = int(cid), int(node)
        check(key[0] in ids and 1 <= key[1] <= 5, "技能角色或节点异常")
        if kind == "N":
            ident, name, initial, maximum, unlock = values
            name = bytes.fromhex(name).decode()
            check(key not in headers and int(ident) > 0 and name and int(unlock) > 0)
            check((int(initial), int(maximum)) == ((0, 1) if key[1] == 5 else (1, 9)))
            headers[key] = (int(ident), name, int(initial), int(unlock))
        else:
            rank, gate, money, *pairs = map(int, values)
            check(kind == "K" and 1 <= rank <= (1 if key[1] == 5 else 9)
                  and 0 <= gate <= 6 and money > 0 and pairs and len(pairs) % 2 == 0)
            spend = {1: money}
            for k, n in zip(pairs[::2], pairs[1::2]):
                check(k in SKILL_BOOKS | SPECIAL and k not in spend and n > 0, "技能材料配置异常")
                spend[k] = n
            check((key, rank) not in costs)
            costs[key, rank] = (gate, spend)
    result = {}
    for cid in ids:
        skills = []
        for i in range(1, 6):
            key = (cid, i)
            check(key in headers, "技能配置缺失")
            ranks = range(1, 2 if i == 5 else 10)
            check(all((key, n) in costs for n in ranks), "技能升级消耗缺失")
            gates, spend = zip(*(costs[key, n] for n in ranks))
            check(gates == tuple(sorted(gates)))
            skills.append(Skill(*headers[key], gates, spend))
        check(len({s.id for s in skills}) == 5)
        result[cid] = tuple(skills)
    return result


def load(reader, ids):
    from .ui import _values
    check(reader.uid.isascii() and reader.uid.isdecimal() and ids)
    for offset in range(0, len(ids), 4):
        chunk = ids[offset:offset+4]
        args = f"local account='{reader.uid}' local wanted={_values(dict.fromkeys(chunk, 1))} "
        reader.catalog.skills.update(parse(reader.request(args + CATALOG), chunk))
