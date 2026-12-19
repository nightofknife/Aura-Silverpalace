"""Build the offline treasure atlas from existing PC table and scene exports."""
import base64
import csv
import gzip
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

from wire_format import fields

PLAN = Path(__file__).resolve().parents[2]
OUT = PLAN.parents[1] / 'dist/silver_city/chest-atlas'
ROOT = PLAN / 'data/extracted/1.0.0.17/packages'
if os.name == 'nt':
    ROOT = Path('\\\\?\\' + str(ROOT))
PAKS = ROOT / 'Saved/PersistentDownloadDir/Paks'
CLIENT = 'pak/SilverPalace/Content/TableData/Binary/Client'
TABLES = PAKS / 'BaseSpecial-1.0.0.17-Base1-001/pakchunk1-BaseTable-WindowsClient_7_P' / CLIENT
LANG = PAKS / 'BaseSpecial-1.0.0.17-001/pakchunk0-Base-Ini-WindowsClient_8_P' / CLIENT
WORLDS = {100, 103, 104, 105, 106}
EXTENT = [24500, -4000, 208500, 140000]  # left, bottom, right, top, cm


def records(name, directory=TABLES):
    raw = (directory / (name + '.data')).read_bytes()
    for _, message in fields(dict(fields(raw))[2]):
        yield list(fields(message))


def index(name):
    return {r[1]: r for r in map(dict, records(name))}


def memberships(mode, pattern):
    # Later project patches replace files at the same virtual path.
    files = {}
    for prefix in ['Content/Paks', 'Saved/PersistentDownloadDir/Paks/*']:
        for p in sorted(ROOT.glob(prefix + '/pakchunk0-Project-WindowsClient*/pak/SilverPalace/'
                                  f'Content/SceneManagement/Static/*/{mode}EditMode/*/{pattern}')):
            if int(p.parents[2].name) in WORLDS:
                files[p.as_posix().split('/pak/')[1]] = p
    result = {}
    for p in files.values():
        obj = json.loads(p.read_text(encoding='utf-8-sig'))
        ids = obj.get('instanceIds', []) if mode == 'PuzzleInstance' else [
            a['InstanceId'] for a in obj.get('MetaData', [])]
        for ident in ids:
            result[ident] = int(p.parent.name)
    return result


def categories(names):
    # Only referenced sequences count. Some older sequence rows are still present.
    mapping, target = {}, Counter()
    for suffix in ['four', 'morgue', 'dayfair']:
        seq = {dict(r)[1]: r for r in records('p_regionsequencetable_' + suffix)}
        labels = index('c_regionsequenceuitable_' + suffix)
        for row in records('p_regionprogresstable_' + suffix):
            zone = dict(row)[1]
            for key, ident in row:
                if key != 2 or ident not in seq:
                    continue
                detail = dict(seq[ident])
                if detail.get(4) != 2:
                    continue
                kind = names[labels[ident][2]]
                target[zone, kind] += detail[6]
                for field, template in seq[ident]:
                    if field == 5:
                        mapping[zone, template] = kind
    return mapping, target


def point(s):
    return list(map(float, s.split(b','))) if s else None


def extract():
    names = {r[1]: r[2].decode() for r in map(dict, records('c_zh', LANG)) if 2 in r}
    district = {i: names[r[2]] for i, r in index('p_regiontable').items()}
    zone = {i: names[r[2]] for i, r in index('p_subregiontable').items()}
    zone_by_name = {v: k for k, v in zone.items()}
    sub = index('c_subregiondata')
    groups, targets = categories(names)
    member = memberships('CollectionObject', 'MetaData.json')
    puzzles = memberships('PuzzleInstance', '*_WB.json')
    states = index('c_worldcollectclientdata')
    unlocked = index('c_collectsystemconst')[1][4]
    templates = index('p_collectiontable')
    entries = index('c_interactingobjectentrytable')
    actors = index('c_interactingactortypetable')
    loaders = index('c_interactingobjecttypetable')
    steps = index('p_tasksteps_poiquest')
    acts = index('p_taskactions_poiquest')
    tasks = index('c_tasktaskuitable_poi')
    guards = index('p_patrolmonsterclustertable')
    battles = index('p_battlefieldrewardtable')
    locks = index('p_lockinstancetable')
    out, excluded = [], []
    for raw in records('p_worldcollectobjtable'):
        r = dict(raw)
        if r[4] != 1:
            continue
        ident, block, template, original = r[1], r[2], r[3], r[14]
        xyz = [int(r[k]) if float(r[k]).is_integer() else r[k] for k in (5, 6, 7)]
        world = original // 10**9
        if block not in zone or ident not in member:
            excluded.append(dict(id=ident, block_id=block, client_block_id=original,
                                 template_id=template, xyz_cm=xyz, unlock_param=r.get(12),
                                 reason='其他世界' if block not in zone else '未列入场景分区'))
            continue
        kind = groups[block, template]
        entry = entries[templates[template][3]]
        actor = actors[entry[3]][2].decode().split('/')[-1].split('.')[0]
        loader = loaders[entry[2]][2].decode().split('/')[-1].split('.')[0]
        state = states[ident][2]
        code, ref = r.get(11), r.get(12)
        task = battle = guard = lock = None
        mode, detail, note = '待确认', '资料不足', ''
        if template == 301:
            mode, detail = '邮筒', '邮筒互动'
        elif template == 302:
            mode, detail, note = '空中采集', '空中节庆宝箱', '配置指向空中接触采集，触发方式待实机确认。'
        elif code == 1:
            guard, battle = ref, guards[ref][5]
            task = tasks.get(ref)
            mode, detail = '战斗', '巡逻怪组'
            note = names.get((task or {}).get(4), '关联巡逻怪组') + '，先处理守卫。'
        elif code == 2:
            step = steps[ref]
            action = acts[step[5]]
            task = tasks.get(step[3])
            if action[5] == 33 and task:
                mode, detail = '解谜', names[task[4]]
                note = names.get(task.get(6), '')
            elif action[5] == 1013 and int(action[7]) in battles:
                battle = int(action[7])
                mode, detail = '战斗', '战斗任务'
                task = tasks.get(int(acts[step[8]][7]))
                note = ('联合巡戒，战胜窝点敌人。' if task and task.get(4) == 1831400001
                        else '根据任务目标与战斗关卡关联推断。')
        elif code == 3:
            lock = locks[ref]
            mode, detail = '开锁', '锁针开锁'
            note = f'锁难度 {lock[2]}，' + ('消耗锁针。' if lock[3] else '不消耗锁针。')
        elif not code and state == unlocked:
            if template == 304:
                mode, detail = '保险箱外观', '初始可交互 · 保险箱外观'
                note = '与基础箱共用交互逻辑，未配开锁条件，实机方式待确认。'
            else:
                mode, detail = '直接互动', '初始已解锁'
                note = '初始可交互，仍需确认现场可到达、未开箱且未处于战斗中。'
        out.append(dict(id=ident, kind=kind, mode=mode, detail=detail, note=note,
                        district=district[block//1000], zone=zone[block], world_id=world,
                        xyz_cm=xyz, source='箱体' if template != 301 else '邮筒',
                        block_id=block, client_block_id=original, scene_block_id=member[ident],
                        direction_deg=r[8], pitch_deg=r[9], roll_deg=r[10], template_id=template,
                        initial_state=state, unlock_type=code, unlock_params=[v for k,v in raw if k==12],
                        guard_id=guard, battle_id=battle, task_id=steps[ref][3] if code==2 else None,
                        poi_id=(task or {}).get(1), poi_cm=point((task or {}).get(18)),
                        nav_cm=point((task or {}).get(19)), lock_id=(lock or {}).get(1),
                        actor=actor, loader=loader))
    actual = Counter((r['block_id'], r['kind']) for r in out)
    report = [dict(block_id=b, zone=zone[b], kind=k, target=targets[b,k], placed=actual[b,k])
              for b,k in sorted(targets.keys() | actual.keys())]
    for ident, task in tasks.items():
        if task.get(4) != 1831300008 or task.get(10) not in WORLDS or ident not in puzzles:
            continue
        block = zone_by_name[names[sub[task[11]][2]]]
        out.append(dict(id=ident, kind=names[task[4]], mode='密码解谜', detail='寻找银锁密码',
                        note='任务地图标记，非箱体实测坐标。' + names[task[6]] + '。',
                        district=district[block//1000], zone=zone[block], world_id=task[10],
                        xyz_cm=point(task[18]), source='任务标记', block_id=block,
                        client_block_id=task[11], scene_block_id=puzzles[ident],
                        task_id=ident, poi_id=ident, poi_cm=point(task[18]), nav_cm=point(task.get(19))))
    out.sort(key=lambda r: (r['source'] != '箱体', r['mode'] != '直接互动', r['world_id'], r['block_id'], r['id']))
    zone_xy = {zone[block]: [float(v) for _, v in list(fields(sub[block][3]))[1:3]]
               for block in zone}
    return out, report, excluded, zone_xy


def terrain():
    """Render the project's existing walk triangles at 0.50 m per pixel."""
    import cv2
    import numpy as np
    model = (PLAN/'map-viewer/dist/pc/index.html').read_bytes()

    def array(key, fmt):
        token = b'"' + key + b'":"'
        start = model.index(token) + len(token)
        compressed = base64.b64decode(model[start:model.index(b'"', start)])
        return np.frombuffer(gzip.decompress(compressed), fmt).reshape(-1, 3)

    pos = array(b'navPositions', '<f4')
    faces = array(b'navIndices', '<u4')
    xmin, ymin, xmax, ymax = EXTENT
    height = np.zeros(((ymax-ymin)//50, (xmax-xmin)//50), dtype=np.uint8)
    xy = np.round(np.column_stack((pos[:,0]*2-xmin/50, ymax/50+pos[:,2]*2))).astype(np.int32)
    tri = xy[faces]
    z = np.clip((pos[:,1][faces].mean(axis=1)-285)*1.7+28, 1, 248).astype(np.uint8)
    for ix in np.argsort(z):
        cv2.fillConvexPoly(height, tri[ix], int(z[ix]))
    soft = cv2.GaussianBlur(height, (0,0), 2.8)
    shade = np.clip(height.astype(np.int16)-soft, -48, 36)
    brightness = np.clip(height.astype(np.float32)*.38+shade*.63+29, 8, 139)
    brightness[height==0] = 0
    rgb = np.array([14,25,34]) + brightness[:,:,None]*np.array([.56,.8,.87])
    return base64.b64encode(cv2.imencode('.webp', rgb[:,:,::-1].astype('uint8'),
                                          [cv2.IMWRITE_WEBP_QUALITY, 88])[1]).decode()


def write_csv(name, rows):
    with (OUT/name).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['ID','大区','分区','场景ID','类别','获取方式','细分','X_cm','Y_cm','Z_cm',
                    '坐标来源','朝向_deg','模板ID','初始状态','解锁类型','解锁参数','怪组ID','战斗关卡ID',
                    '任务ID','关联POI','锁ID','原始区块ID','探索区块ID','场景分区ID',
                    'POI_X_cm','POI_Y_cm','POI_Z_cm','导航中心X_cm','导航中心Y_cm','导航中心Z_cm','说明'])
        for r in rows:
            w.writerow([r['id'],r['district'],r['zone'],r['world_id'],r['kind'],r['mode'],r['detail'],
                        *r['xyz_cm'],r['source'],r.get('direction_deg'),r.get('template_id'),
                        r.get('initial_state'),r.get('unlock_type'),','.join(map(str,r.get('unlock_params',[]))),
                        r.get('guard_id'),r.get('battle_id'),r.get('task_id'),r.get('poi_id'),r.get('lock_id'),
                        r['client_block_id'],r['block_id'],r['scene_block_id'],*(r.get('poi_cm') or ['']*3),
                        *(r.get('nav_cm') or ['']*3),r['note']])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    data, report, excluded, zone_xy = extract()
    chests = [r for r in data if r['source']=='箱体']
    starter = [r for r in chests if r['mode']=='直接互动' and r['world_id']==100]
    write_csv('chests.csv', chests)
    write_csv('direct-main.csv', starter)
    write_csv('supplement.csv', [r for r in data if r['source']!='箱体'])
    for name, payload in [('chests',chests), ('direct-main',starter),
                          ('supplement',[r for r in data if r['source']!='箱体']),
                          ('coverage',dict(progress=report,excluded=excluded))]:
        (OUT/(name+'.json')).write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf8')
    print('类别',Counter(r['kind'] for r in data),'获取方式',Counter(r['detail'] for r in data),flush=True)
    print('分区与进度',sum(r['placed'] for r in report),sum(r['target'] for r in report),
          '有差异的区类', [r for r in report if r['placed']!=r['target']],flush=True)
    print('主图直接互动',len(starter),'排除',Counter(r['reason'] for r in excluded),flush=True)
    page = (PLAN/'map-viewer/src/chest-atlas.html').read_text(encoding='utf8')
    packed = json.dumps(dict(bounds=EXTENT, points=data, zoneXY=zone_xy),ensure_ascii=False,separators=(',',':'))
    page = page.replace('%%ATLAS%%',packed.replace('<',r'\u003c')).replace('%%TERRAIN%%',terrain())
    (OUT/'index.html').write_text(page,encoding='utf8')
    print(OUT/'index.html')


if __name__ == '__main__':
    main()
