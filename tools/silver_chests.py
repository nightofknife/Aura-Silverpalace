"""Read the current local world collection snapshot and publish an offline account atlas."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PLAN = ROOT / 'plans/silver_city'
OUT = ROOT / 'dist/silver_city/chest-atlas'
from plans.silver_city.src.services.bridge_io import exchange
from plans.silver_city.src.services.tab_hook_backend import find_game_pids

# All three views are read in a single frame. No requests for fresh server data,
# no access to player identifiers, no gameplay operations or UI changes.
READ = """
local mm=_SP.ModuleManager
local co=mm:GetSubModule('CollectionObjectSystem')
local map=mm:GetSubModule('MapExplorationManger')
local w=co and co.SubSystems.WorldCollectionSystem
local reg=map and map.SubSystems.RegionalProgressSystem
if not w or not reg or reg.IsDisConnected or not next(w.StaticServerItemMap)
 or not next(reg.RegionalProgressData) then return 'not_ready' end
local states,progress={},{}
for _,r in ipairs({POINTS}) do
 local id=r[1]
 local cfg=w.WorldCollectObjTable[id]
 local item=w.StaticServerItemMap[id]
 local stat=w.CollectionStatisticsStatus[id]
 local match=cfg and tonumber(cfg.TemplateID)==r[2] and tonumber(cfg.BlockID)==r[3]
  and tonumber(cfg.PosX)==r[4] and tonumber(cfg.PosY)==r[5] and tonumber(cfg.PosZ)==r[6]
 local s='?'
 if match then
  if item and tonumber(item.cfg_id)==r[2] and tonumber(item.block_id)==r[3]
   and (stat==nil or tonumber(stat)==tonumber(item.status)) then
   if tonumber(item.status)==1 then s='1' elseif tonumber(item.status)==0 then s='0' end
  elseif not item and tonumber(stat)==3 then s='3' end
 else s='!' end
 states[#states+1]=s
end
for _,zones in pairs(reg.RegionalProgressData) do
 for id,zone in pairs(zones) do
  for _,group in pairs(zone.SubRegionProgressData) do
   for _,v in pairs(group) do
    if tonumber(v.RegionRegistType)==2 then
     progress[#progress+1]=table.concat({id,v.SequenceID,v.ParamNum,v.NeedNum},',')
    end
   end
  end
 end
end
return table.concat(states)..'|'..table.concat(progress,';')
"""


def read_snapshot(pid, chests):
    args = []
    for p in chests:
        values = [p['id'], p['template_id'], p['block_id'], *p['xyz_cm']]
        if len(values) != 6 or any(type(v) is not int for v in values):
            raise ValueError('地图分布表字段异常。')
        args.append('{' + ','.join(map(str, values)) + '}')
    query = READ.replace('POINTS', ','.join(args))
    line = ('E 1500 ' + ' '.join(query.splitlines()) + '\n').encode()
    reply = exchange(pid, line, operation='chest_progress', kind='chest', timeout_ms=2500, mutating=False)
    if not reply.get('ok') or not isinstance(reply.get('result'), str):
        raise RuntimeError('客户端未返回宝箱数据。请确认角色已进入大世界。')
    states, sep, text = reply['result'].partition('|')
    if not sep or len(states) != len(chests) or set(states) - set('013!?'):
        raise RuntimeError('当前未加载大世界采集或探索进度，保留旧快照。')
    progress = {}
    for line in text.split(';'):
        if line:
            zone, seq, value, total = map(int, line.split(','))
            progress[zone, seq] = (value, total)
    return states, progress


def sequence_ids():
    # The packaged reader uses only read_snapshot and does not ship the extractor.
    sys.path.insert(0, str(PLAN / 'reproduction/python'))
    from export_chest_atlas import records
    groups = {}
    for suffix in ('four', 'morgue', 'dayfair'):
        sequences = {dict(row)[1]: row for row in records('p_regionsequencetable_' + suffix)}
        for row in records('p_regionprogresstable_' + suffix):
            for k, seq in row:
                if k == 2 and seq in sequences and dict(sequences[seq]).get(4) == 2:
                    for field, template in sequences[seq]:
                        if field == 5:
                            groups[dict(row)[1], template] = seq
    return groups


def annotate(chests, states, progress):
    groups = sequence_ids()
    keys = [(p['block_id'], groups[p['block_id'], p['template_id']]) for p in chests]
    totals = Counter(keys)
    candidates = Counter(k for k, s in zip(keys, states) if s == '3')
    evidence = []
    for key in sorted(set(candidates) | (progress.keys() & totals.keys())):
        value, need = progress.get(key, (None, None))
        evidence.append(dict(block_id=key[0], sequence_id=key[1], count=value, total=need,
                             removed=candidates[key], atlas_total=totals[key]))
    for p, key, state in zip(chests, keys, states, strict=True):
        label = '未知'
        if state == '3' and progress.get(key) == (candidates[key], totals[key]):
            label = '已开'
        elif state == '1':
            label = '未开·已解锁'
        elif state == '0':
            label = '未开·锁定'
        p['account_state'] = label
        p['opened'] = None if label == '未知' else label == '已开'
        p['state_evidence'] = {'3': 'stat_3_absent', '1': 'present_1', '0': 'present_0',
                               '?': 'inconclusive', '!': 'config_mismatch'}[state]
        p['sequence_id'] = key[1]
    return evidence


def export_rows(path, rows):
    path.with_suffix('.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf8')
    with path.with_suffix('.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['ID','账号状态','大区','分区','场景ID','类别','原获取方式','细分','X_cm','Y_cm','Z_cm',
                         '朝向_deg','模板ID','解锁参数','战斗关卡ID','任务ID','锁ID','探索序列ID','依据'])
        for p in rows:
            writer.writerow([p['id'],p['account_state'],p['district'],p['zone'],p['world_id'],p['kind'],
                             p['mode'],p['detail'],*p['xyz_cm'],p['direction_deg'],p['template_id'],
                             ','.join(map(str,p['unlock_params'])),p.get('battle_id'),p.get('task_id'),
                             p.get('lock_id'),p['sequence_id'],p['state_evidence']])


def publish(pid):
    static = (OUT / 'index.html').read_text(encoding='utf8')
    payload = static.split('<script type="application/json" id="data">', 1)[1].split('</script>', 1)[0]
    data = json.loads(payload)
    chests = [p for p in data['points'] if p['source'] == '箱体']
    states, progress = read_snapshot(pid, chests)
    when = datetime.now().astimezone().isoformat(timespec='seconds')
    evidence = annotate(chests, states, progress)
    opened = [p for p in chests if p['opened'] is True]
    remaining = [p for p in chests if p['opened'] is not True]
    starter = [p for p in remaining if p['world_id']==100 and p['mode']=='直接互动'
               and p['account_state']=='未开·已解锁']
    counts = Counter(p['account_state'] for p in chests)
    if counts['未知'] == len(chests):
        raise RuntimeError('没有可判读的账号状态，保留旧快照。')
    summary = dict(captured_at=when, counts=dict(counts), opened_ids=[p['id'] for p in opened],
                   remaining=len(remaining), direct_main=len(starter), progress=evidence,
                   unknown_ids=[p['id'] for p in chests if p['opened'] is None])
    data['snapshot'] = summary
    terrain = static.split('data:image/webp;base64,', 1)[1].split("'", 1)[0]
    template = (PLAN / 'map-viewer/src/chest-atlas.html').read_text(encoding='utf8')
    packed = json.dumps(data,ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
    page = template.replace('%%ATLAS%%', packed).replace('%%TERRAIN%%', terrain)
    target = OUT / 'current'
    target.mkdir(exist_ok=True)
    # On Windows a mode-0700 temporary directory gives elevated output files
    # a private ACL. Inherit the atlas directory's access rules instead.
    tmp = OUT / ('.snapshot-' + uuid4().hex)
    tmp.mkdir()
    try:
        for name, rows in [('remaining',remaining),('opened',opened),('direct-main',starter)]:
            export_rows(tmp/name, rows)
        (tmp/'snapshot.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8')
        (tmp/'index.html').write_text(page,encoding='utf8')
        for f in sorted(tmp.iterdir(), key=lambda p:p.name=='index.html'):
            f.replace(target/f.name)
    finally:
        for f in tmp.iterdir():
            f.unlink()
        tmp.rmdir()
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pid', type=int)
    args = parser.parse_args()
    ids = find_game_pids()
    if args.pid is not None:
        ids = [i for i in ids if i == args.pid]
    if len(ids) != 1:
        parser.error('需要一个可访问的白银之城客户端。请使用与游戏相同权限的终端。')
    print(json.dumps(publish(ids[0]), ensure_ascii=False, indent=2))
