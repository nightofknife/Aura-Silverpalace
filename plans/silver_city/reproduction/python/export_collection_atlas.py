"""Export world pickups, observation targets and separate exploration overlays."""
import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from export_chest_atlas import (
    EXTENT, LANG, PLAN, extract, fields, index, memberships, point, records, terrain,
)

OUT = PLAN.parents[1] / 'dist/silver_city/collection-atlas'
LANDMARKS = Path(__file__).with_name('collection_landmarks_pc_1_0_0_33.csv')
TASK_TYPES = {1, 4, 5, 8, 13, 14}
COLORS = {
    '迷失包裹': '#f6c874', '书信文献': '#80e9d5', '磁声素': '#b6a0ff', '画作': '#ff92ac',
    '特殊物品': '#a7e56a', '坊间流言': '#6abfff', '采集材料': '#9fe887', '翻找箱': '#cc996f',
    '木箱': '#f59b68', '食品饮品': '#f6dca8', '花束': '#ff7bbc', '液银恢复': '#83e4fa',
    '公告与留言': '#dac7a0', '思维图钉': '#96d4ff', '采集区中心': '#86df91',
    '临时委托': '#8fd3ff', '高危人员': '#ff795f', '微型谜题': '#f9d879',
    '街区清剿': '#ffab91', '危机平定': '#cda7ff', '集群噩梦': '#ff8bd4', '补充锁箱': '#e2bd82',
}


def progress():
    for suffix in ('four', 'morgue', 'dayfair'):
        sequences = {dict(r)[1]: r for r in records('p_regionsequencetable_' + suffix)}
        for row in records('p_regionprogresstable_' + suffix):
            for k, sid in row:
                if k == 2 and sid in sequences:
                    data = sequences[sid]
                    s = dict(data)
                    yield dict(row)[1], s[4], [v for f, v in data if f == 5], sid, s[6]


def pickup_type(t):
    if t == 3002:
        return '迷失包裹'
    if t in (40125, 40126) or 50001 <= t <= 50003:
        return '特殊物品'
    if 40000 <= t <= 40141:
        return '书信文献'
    if 1010100 <= t < 1010500:
        return '采集材料'
    if 2010200 <= t < 2010300:
        return '磁声素'
    if 2010300 <= t < 2010400:
        return '画作'
    if 2020011 <= t <= 2020015:
        return '翻找箱'
    if 2020016 <= t <= 2020020:
        return '木箱'
    if t in (2020021, 2020028):
        return '液银恢复'
    if t in (2020023, 2020024):
        return '花束'
    if 2020001 <= t <= 2020027:
        return '食品饮品'
    raise ValueError(f'未归类的采集模板 {t}')


def build():
    names = {r[1]: r[2].decode() for r in map(dict, records('c_zh', LANG)) if 2 in r}
    districts = {i: names[r[2]] for i, r in index('p_regiontable').items()}
    zones = {i: names[r[2]] for i, r in index('p_subregiontable').items()}
    by_name = {v: i for i, v in zones.items()}
    sub = index('c_subregiondata')
    sequences = list(progress())
    rumors = {i: (b, sid) for b, y, ids, sid, _ in sequences if y == 11 for i in ids}
    related = {(b, t): sid for b, y, ids, sid, _ in sequences if y in (3, 7) for t in ids}
    picks, sightings, extra, tasks, areas, omitted = [], [], [], [], [], []

    def location(i, block, raw, xyz, source, mode, kind, detail, note='', **kw):
        return dict(id=i, source=source, mode=mode, kind=kind, detail=detail, note=note,
                    world_id=raw // 10**9, block_id=block, client_block_id=raw,
                    district=districts[block//1000], zone=zones[block], xyz_cm=xyz, **kw)

    member = memberships('CollectionObject', 'MetaData.json')
    templates = index('p_collectiontable')
    refresh = index('p_refreshconfigtable')
    items = index('c_itemuitable')
    books = {v: dict(row)[1] for row in records('p_compendiumcontenttable')
             if dict(row)[4] == 2 for k, v in row if k == 5}
    drops = {dict(row)[1]: [tuple(map(int, v.split(b'='))) for k, v in row if k == 4]
             for row in records('p_droptable_system')}
    area_points = defaultdict(list)
    for r in map(dict, records('p_worldcollectobjtable')):
        i, b, t, raw = r[1], r[2], r[3], r[14]
        if r[4] != 0 or b not in zones:
            continue
        if i not in member or t == 6203:
            omitted.append(dict(id=i, template_id=t, reason='开锁门' if t == 6203 else '场景未列出'))
            continue
        meta = templates[t]
        mode = pickup_type(t)
        rewards = [dict(item_id=item, name=names[items[item][3]], quantity=n)
                   for item, n in drops.get(meta.get(4), [])]
        kind = mode if mode in ('木箱', '翻找箱', '液银恢复') else rewards[0]['name']
        note = '、'.join(f"{a['name']} × {a['quantity']}" for a in rewards)
        if note:
            note = '配置掉落　' + note
        area = r.get(13) or None
        xyz = [int(r[k]) if float(r[k]).is_integer() else r[k] for k in (5, 6, 7)]
        p = location(i, b, raw, xyz, '采集物', mode, kind, mode + ' · 实物位置', note,
                     template_id=t, scene_block_id=member[i], direction_deg=r[8],
                     pitch_deg=r[9], roll_deg=r[10], area_id=area, drop_id=meta.get(4),
                     rewards=rewards, refresh_id=meta[5], refresh_type=refresh[meta[5]][2],
                     sequence_id=related.get((b, t)), unlock_type=r.get(11),
                     compendium_id=next((books[v['item_id']] for v in rewards if v['item_id'] in books), None))
        picks.append(p)
        if area:
            area_points[area].append(p)

    index_areas = index('c_collectionenrichmentarea')
    for i, group in area_points.items():
        a = index_areas[i]
        xyz = [float(v) for _, v in list(fields(a[6]))[1:4]]
        areas.append(location(i, group[0]['block_id'], group[0]['client_block_id'], xyz,
                              '采集区', '采集区中心', names[a[2]], f"直径 {a[5]/100:g} 米",
                              f'关联 {len(group)} 处材料。中心仅供定位范围。', area_id=i,
                              diameter_cm=a[5], member_ids=[p['id'] for p in group]))

    boards, posters = index('c_observeboardtable'), index('c_billboardtable')
    with LANDMARKS.open(encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            i, ty, t, raw = (int(row[k]) for k in ('instance_id','npc_type','template_id','client_block_id'))
            xyz = [float(row[k + '_cm']) for k in 'xyz']
            b = by_name[names[sub[raw][2]]]
            sid = None
            if ty == 108:
                b, sid = rumors[t]
                obj = boards[t]
                mode, source = '坊间流言', '观察点'
                name = names.get(obj.get(6)) or names.get(obj.get(7))
                hint = names.get(obj.get(9))
                note = hint or '观察场景中的文字或物件。'
            elif ty == 105:
                obj = posters.get(t, {})
                mode, source = '公告与留言', '公告'
                name = names.get(obj.get(4)) or names.get(obj.get(5))
                note = '普通公告板实例，单列供探索参考。'
            else:
                mode, source, name = '思维图钉', '传送点', '思维图钉'
                sid = related.get((b, t)) if raw == b else None
                note = '主场景区域探索传送点。' if sid else '子场景传送点，独立列出。'
            dest = sightings if ty == 108 else extra
            dest.append(location(i, b, raw, xyz, source, mode, name or mode, mode + ' · 场景实例',
                                 note, template_id=t, npc_type=ty, sequence_id=sid,
                                 observe_id=t if ty == 108 else None))


    tasks_ui = index('c_tasktaskuitable_poi')
    types = index('p_regionprogresstyperegisttable')
    for b, y, ids, sid, target in sequences:
        if y not in TASK_TYPES:
            continue
        for i in ids:
            task = tasks_ui[i]
            mode = names[types[y][2]]
            tasks.append(location(i, b, task[11], point(task[18]), '任务标记', mode,
                                  names.get(task.get(4)) or mode, mode + ' · 任务标记',
                                  '供寻找任务入口参考，互动位置以现场为准。', task_id=i,
                                  sequence_id=sid, sequence_target=target, nav_cm=point(task.get(19))))

    old, _, _, xy = extract()
    linked = {p['id'] for p in tasks}
    chests = []
    for p in old:
        if p['source'] != '任务标记':
            chests.append(p)
        elif p['id'] not in linked:
            p.update(mode='补充锁箱', note='只在场景配置里找到此标记，未关联区域进度。')
            tasks.append(p)
    groups = {'pickups': picks, 'rumors': sightings, 'landmarks': extra, 'tasks': tasks,
              'areas': areas, 'treasures': chests}
    for layer, data in groups.items():
        for p in data:
            p['uid'] = f"{layer}/{p['world_id']}/{p['id']}"
            p['layer'] = layer
            p['focus'] = layer == 'rumors' or (layer == 'pickups' and p['template_id'] < 2020000
                                               and p['mode'] != '采集材料')
        data.sort(key=lambda p: (not p['focus'], p['world_id'], p['block_id'], p['id']))
    missing_books = [dict(compendium_id=cid, item_id=i, name=names[items[i][3]])
                     for i, cid in books.items() if cid not in {p['compendium_id'] for p in picks}]
    return groups, xy, dict(excluded=omitted, books_without_world_pickup=missing_books)


def write_table(name, data):
    keys = ['uid', 'id', 'source', 'mode', 'kind', 'district', 'zone', 'world_id', 'x_cm', 'y_cm',
            'z_cm', 'template_id', 'block_id', 'client_block_id', 'scene_block_id', 'direction_deg',
            'refresh_id', 'refresh_type', 'area_id', 'diameter_cm', 'observe_id', 'compendium_id',
            'sequence_id', 'task_id', 'nav_x_cm', 'nav_y_cm', 'nav_z_cm', 'detail', 'note']
    with (OUT / (name + '.csv')).open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, keys, extrasaction='ignore')
        writer.writeheader()
        for p in data:
            writer.writerow(dict(p, **dict(zip(keys[8:11], p['xyz_cm'])),
                                 **dict(zip(keys[24:27], p.get('nav_cm') or []))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coordinates-only', action='store_true',
                        help='Update the versioned static coordinate file without rendering terrain.')
    args = parser.parse_args()
    groups, zone_xy, report = build()
    points = [p for data in groups.values() for p in data]
    payload = dict(zoneXY=zone_xy, bounds=EXTENT, collection=COLORS)
    if args.coordinates_only:
        # One point per line keeps coordinate changes readable in Git.
        target = PLAN / 'data/collection-atlas/coordinates.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        header = json.dumps(payload, ensure_ascii=False, indent=2).removesuffix('\n}')
        rows = (json.dumps(p, ensure_ascii=False, separators=(',', ':')) for p in points)
        target.write_text(header + ',\n  "points": [\n    ' + ',\n    '.join(rows) + '\n  ]\n}\n',
                          encoding='utf8', newline='\n')
        print(target)
        return
    OUT.mkdir(parents=True, exist_ok=True)
    main_points = groups['pickups'] + groups['rumors']
    focus = [p for p in main_points if p['focus']]
    report.update(layers={k: len(v) for k, v in groups.items()},
                  collection_counts=Counter(p['mode'] for p in main_points),
                  focus=len(focus), unit='cm', up='Z', account_filter=False,
                  sources={'static': 'PC 1.0.0.17', 'landmarks': 'PC 1.0.0.33',
                           'terrain': 'PC 1.0.0.25'})
    tables = dict(groups, collections=main_points, focus=focus)
    for name, data in tables.items():
        write_table(name, data)
    payloads = dict(collections=main_points, focus=focus, all_layers=points, coverage=report)
    for name, data in payloads.items():
        (OUT / (name + '.json')).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')
    page = (PLAN/'map-viewer/src/chest-atlas.html').read_text(encoding='utf8')
    payload['points'] = points
    packed = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')
    page = page.replace('%%ATLAS%%', packed).replace('%%TERRAIN%%', terrain())
    (OUT/'index.html').write_text(page, encoding='utf8')
    guide = PLAN / 'reproduction/collection-atlas.md'
    with ZipFile(OUT.with_suffix('.zip'), 'w', ZIP_DEFLATED) as archive:
        archive.write(guide, 'README.md')
        for name in ['index.html', *[k+'.csv' for k in tables], *[k+'.json' for k in payloads]]:
            archive.write(OUT/name, name)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(OUT/'index.html')


if __name__ == '__main__':
    main()
