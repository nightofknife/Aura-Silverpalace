"""Export the active character's collectible map through the existing local bridge."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import sys
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / 'plans/silver_city'
OUT = ROOT / 'dist/silver_city/collection-atlas'
sys.path.insert(0, str(ROOT))
from packages.aura_core.scheduler.operation_scope import current_operation_scope
from plans.silver_city.src.services.bridge_io import exchange
from plans.silver_city.src.services.tab_hook_backend import find_game_pids


# Only immutable placement data is read in batches. All character-specific fields,
# including the regional counters, come from the single READ call below.
WORLD = """
local mm=_SP.ModuleManager
local co=mm:GetSubModule('CollectionObjectSystem')
local w=co and co.SubSystems.WorldCollectionSystem
if not w or not next(w.StaticServerItemMap) then return 'not_ready' end
"""
# Unloaded regions can retain the observation's identity without its Position.
# A present position must match. The account key is the observation template.
PLACEMENTS = WORLD + """
local npc=mm.CurrentModule.SubModules.FunctionalNPCModule
local f=npc and npc.SubSystems.FunctionalNPC
local targets=f and f.RawFunctionalNPCTable
local flags={}
for _,v in ipairs({ROWS}) do
 local match=false
 if v[8]==0 then
  local r=targets and targets[v[1]]
  local p=r and r.Position
  if r and r.Type==108 and r.TemplateID==v[2] and r.MapID==v[4] then
   if not p then match='identity'
   else match=math.abs(p.x-v[5])<0.01 and math.abs(p.y-v[6])<0.01 and math.abs(p.z-v[7])<0.01 end
  end
 else
  local r=w.WorldCollectObjTable[v[1]]
  local t=r and w.CollectionObjectTable[r.TemplateID]
  match=t and r.CollectType==0 and r.TemplateID==v[2] and r.BlockID==v[3]
   and r.ClientBlockID==v[4] and r.PosX==v[5] and r.PosY==v[6] and r.PosZ==v[7]
   and t.RefreshConfigID==v[8]
 end
 flags[#flags+1]=match=='identity' and 'I' or match and '1' or '0'
end
return table.concat(flags)
"""

READ = WORLD + """
local map=mm:GetSubModule('MapExplorationManger')
local reg=map and map.SubSystems.RegionalProgressSystem
local urban=mm.CurrentModule.SubModules.UrbanMemory
if not reg or reg.IsDisConnected or not next(reg.RegionalProgressData)
 or not w.CollectionStatisticsStatus then return 'not_ready' end
local codes,watch
for key,v in pairs(package.loaded) do
 if type(key)=='string' and type(v)=='table' then
  if key:match('SMC_BW_CollectionObject$') then codes=v.EnmCollectionStatus end
  if key:match('SMC_BW_UrbanMemory$') then watch=v.ObserveCollectionWatchState end
 end
end
if not codes or not codes.ECS_COLLECTED or not codes.ECS_DESTROYED
 or not codes.ECS_CAN_COLLECT or not codes.ECS_LOCK then return 'unknown_codes' end
local result,progress={},{}
local id=0
for _,delta in ipairs({DELTAS}) do
 id=id+delta
 local cfg=w.WorldCollectObjTable[id]
 local item=w.StaticServerItemMap[id]
 local stat=tonumber(w.CollectionStatisticsStatus[id])
 local s='?'
 if cfg and item and tonumber(item.cfg_id)==cfg.TemplateID and tonumber(item.block_id)==cfg.BlockID
  and (stat==nil or stat==tonumber(item.status)) then
  local status=tonumber(item.status)
  if status==codes.ECS_CAN_COLLECT then s='A'
  elseif status==codes.ECS_LOCK then s='L'
  elseif status==codes.ECS_COLLECTED then
   local exists,completed=w:GetCollectionObjectCompletionState(id)
   if exists and completed then s='C' end
  end
 elseif cfg and not item and stat==codes.ECS_DESTROYED then
  local t=w.CollectionObjectTable[cfg.TemplateID]
  if t and (t.AutoDestroy==true or t.AutoDestroy==1) then s='D' end
 end
 result[#result+1]=s
end
local states=urban and urban:GetAllObserveCollectionsState()
for _,oid in ipairs({RUMORS}) do
 local v=states and states[oid]
 local s='?'
 if v and watch then
  if v==watch.Reach_Observe or v==watch.NotReach_Observe then s='O'
  elseif v==watch.Reach_NotObserve or v==watch.NotReach_NotObserve then s='N' end
 end
 result[#result+1]=s
end
for _,zones in pairs(reg.RegionalProgressData) do
 for block,zone in pairs(zones) do
  for _,group in pairs(zone.SubRegionProgressData) do
   for _,row in pairs(group) do
    local kind=tonumber(row.RegionRegistType)
    if kind==7 or kind==10 then
     progress[#progress+1]=table.concat({block,row.SequenceID,row.ParamNum,row.NeedNum},',')
    end
   end
  end
 end
end
return table.concat(result)..'|'..table.concat(progress,';')
"""


def read(pid, query):
    scope = current_operation_scope()
    if scope is not None:
        scope.checkpoint()
    line = ('E 1500 ' + ' '.join(query.splitlines()) + '\n').encode()
    reply = exchange(pid, line, operation='collection_progress', kind='collection',
                     timeout_ms=2500, mutating=False)
    text = reply.get('result')
    if not reply.get('ok') or not isinstance(text, str) or text in ('not_ready', 'unknown_codes'):
        raise RuntimeError('未取得可判读的采集数据。请在角色进入大世界、现有本地桥接就绪后读取。')
    return text


def numbers(values):
    if not all(type(v) in (int, float) and isfinite(v) for v in values):
        raise ValueError('点位表包含无效数值。')
    return ','.join(map(str, values))


def capture(pid, pickups, rumors):
    points = pickups + rumors
    flags = ''
    for start in range(0, len(points), 360):
        chunk = points[start:start+360]
        rows = []
        for p in chunk:
            refresh = p['refresh_id'] if p['layer'] == 'pickups' else 0
            values = [p['id'], p['template_id'], p['block_id'], p['client_block_id'], *p['xyz_cm'], refresh]
            if len(values) != 8 or (not refresh and p['observe_id'] != p['template_id']):
                raise ValueError('点位表的模板或坐标异常。')
            rows.append('{' + numbers(values) + '}')
        match = read(pid, PLACEMENTS.replace('ROWS', ','.join(rows)))
        if len(match) != len(chunk) or set(match) - set('01I'):
            raise RuntimeError('客户端位置表不可用。')
        flags += match

    # Sorted deltas keep even large instance IDs within the bridge request limit.
    ids = [p['id'] for p in pickups]
    if not ids or len(set(ids)) != len(ids) or any(type(i) is not int for i in ids):
        raise ValueError('采集物实例 ID 缺失或重复。')
    deltas = [i-j for i, j in zip(ids, [0]+ids[:-1])]
    query = READ.replace('DELTAS', numbers(deltas)).replace('RUMORS', numbers([p['observe_id'] for p in rumors]))
    status, sep, counters = read(pid, query).partition('|')
    if not sep or len(status) != len(points) or set(status) - set('ALCDON?'):
        raise RuntimeError('账号快照不完整，保留旧文件。')
    progress = {}
    for row in counters.split(';'):
        if row:
            block, seq, done, total = map(int, row.split(','))
            progress[block, seq] = (done, total)
    for p, flag in zip(points, flags, strict=True):
        p['placement_match'] = {'1':'identity_xyz', 'I':'identity_only', '0':'mismatch'}[flag]
    return [s if flag != '0' else '!' for flag, s in zip(flags, status, strict=True)], progress


EVIDENCE = {'A': 'server_available', 'L': 'server_locked', 'C': 'server_collected',
            'D': 'destroyed_absent_auto_destroy', 'O': 'observed', 'N': 'not_observed',
            '!': 'placement_mismatch', '?': 'unknown_or_conflicting'}


def annotate(points, states, progress):
    groups = defaultdict(list)
    for p, s in zip(points, states, strict=True):
        if p.get('sequence_id'):
            groups[p['block_id'], p['sequence_id']].append((p, s))
    report, conflicts = [], set()
    for key, members in sorted(groups.items()):
        candidates = sum(s in 'CDO' for _, s in members)
        done, total = progress.get(key, (None, None))
        if (candidates or done is not None) and (done, total) != (candidates, len(members)):
            conflicts.add(key)
        report.append(dict(block_id=key[0], sequence_id=key[1], candidates=candidates,
                           atlas_total=len(members), completed=done, required=total,
                           conflict=key in conflicts))

    for p, s in zip(points, states, strict=True):
        evidence = EVIDENCE[s]
        key = p['block_id'], p.get('sequence_id')
        if key in conflicts or (s in 'DO' and not key[1] and p['mode'] in ('坊间流言', '迷失包裹')):
            s, evidence = '?', 'region_conflict'
        if s in 'CD':
            label = '本轮已采' if p['refresh_id'] == 1003 else '已收集'
        else:
            label = {'A': '可收集', 'N': '未观察', 'O': '已观察', 'L': '锁定'}.get(s, '未知')
        p.update(account_state=label, state_evidence=evidence, ready=s in 'AN',
                 collected=None if label == '未知' else s in 'CDO')
    return report


def save_rows(path, rows):
    path.with_suffix('.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf8')
    columns = ['uid','id','account_state','collected','ready','mode','kind','district','zone',
               'world_id','x_cm','y_cm','z_cm','template_id','observe_id','block_id','client_block_id',
               'sequence_id','refresh_id','state_evidence','placement_match']
    with path.with_suffix('.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        for p in rows:
            x, y, z = p['xyz_cm']
            writer.writerow(dict(p, x_cm=x, y_cm=y, z_cm=z))


def publish(pid):
    page_path = OUT/'index.html'
    if page_path.is_file():
        static = page_path.read_text(encoding='utf8')
        data = json.loads(static.split('<script type="application/json" id="data">', 1)[1].split('</script>', 1)[0])
        terrain = static.split('data:image/webp;base64,', 1)[1].split("'", 1)[0]
    else:
        data = json.loads((PLAN/'data/collection-atlas/coordinates.json').read_text(encoding='utf8'))
        terrain = ''
    pickups = sorted((p for p in data['points'] if p['layer']=='pickups'), key=lambda p:p['id'])
    rumors = [p for p in data['points'] if p['layer']=='rumors']
    points = pickups + rumors
    states, progress = capture(pid, pickups, rumors)
    when = datetime.now().astimezone().isoformat(timespec='seconds')
    report = annotate(points, states, progress)
    points.sort(key=lambda p:(not p['focus'], p['world_id'], p['block_id'], p['id']))
    removed = [p for p in points if p['collected'] is True]
    keep = [p for p in points if p['collected'] is not True]
    focus = [p for p in keep if p['focus']]
    ready = [p for p in keep if p['ready']]
    unknown = [p for p in keep if p['collected'] is None]
    if len(unknown) == len(points):
        raise RuntimeError('本次全部状态未知，保留旧快照。')
    summary = dict(captured_at=when, total=len(points), remaining=len(keep), excluded=len(removed),
                   unknown=len(unknown), focus_remaining=len(focus), ready=len(ready),
                   counts=Counter(p['account_state'] for p in points),
                   excluded_by_mode=Counter(p['mode'] for p in removed),
                   evidence=Counter(p['state_evidence'] for p in points), progress=report)
    data['snapshot'] = summary
    template = (PLAN/'map-viewer/src/chest-atlas.html').read_text(encoding='utf8')
    packed = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')
    page = template.replace('%%ATLAS%%', packed).replace('%%TERRAIN%%', terrain)
    dest = OUT/'current'
    dest.mkdir(parents=True, exist_ok=True)
    tmp = OUT/('.snapshot-' + uuid4().hex)
    tmp.mkdir()
    try:
        for name, rows in [('remaining',keep), ('focus',focus), ('collected',removed),
                           ('ready',ready), ('unknown',unknown)]:
            save_rows(tmp/name, rows)
        (tmp/'snapshot.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf8')
        (tmp/'index.html').write_text(page, encoding='utf8')
        files = list(tmp.iterdir())
        with ZipFile(tmp/'current.zip', 'w', ZIP_DEFLATED) as archive:
            for f in files:
                archive.write(f, f.name)
        for f in sorted(files, key=lambda p:p.name=='index.html'):
            f.replace(dest/f.name)
        (tmp/'current.zip').replace(OUT/'current.zip')
    finally:
        for f in tmp.iterdir():
            f.unlink()
        tmp.rmdir()
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pid', type=int)
    args = parser.parse_args()
    ids = [i for i in find_game_pids() if args.pid is None or i == args.pid]
    if len(ids) != 1:
        parser.error('需要一个可访问的客户端。请使用与游戏相同权限的终端，多个客户端用 --pid 指定。')
    result = publish(ids[0])
    print(json.dumps({k:v for k,v in result.items() if k!='progress'}, ensure_ascii=False, indent=2))
    print(OUT/'current/index.html')
