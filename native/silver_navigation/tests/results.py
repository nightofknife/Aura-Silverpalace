"""Aggregate matched offline benchmark artifacts, with no client dependencies."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from statistics import fmean, median


def read(path):
    return json.loads(path.read_bytes())


def fields(obj, suite='field'):
    return [r for r in obj['rows'] if r['suite'] == suite]


def timed(series):
    seconds = [sum(x['wall_s'] for x in fields(r)) for r in series]
    return dict(rounds_s=seconds, mean_s=fmean(seconds), median_s=median(seconds), per_station_s=fmean(seconds)/6,
                load_s=fmean(r['load_s'] for r in series),
                station_ms=[1000*fmean(x['wall_s'] for x in group) for group in zip(*(fields(r) for r in series))])


def geometry(points):
    # Uniform horizontal stations, independent of the number of curve vertices.
    target = 100.
    xy = [points[0][:2]]
    length = 0.
    for a,b in zip(points,points[1:]):
        d = math.dist(a[:2],b[:2])
        while d>0 and length+d>=target:
            t=(target-length)/d
            xy.append([a[i]+t*(b[i]-a[i]) for i in range(2)])
            target+=100.
        length+=d
    headings = [math.atan2(b[1]-a[1], b[0]-a[0]) for a,b in zip(xy,xy[1:])]
    turns = [abs(math.degrees(math.remainder(b-a,2*math.pi))) for a,b in zip(headings,headings[1:])]
    return dict(line_m=length/100, turn_deg=sum(turns), peak_deg=max(turns,default=0.),
                turn_over_20=sum(v>20. for v in turns))


def quality(row, audit):
    assert audit['ok'] and (row['suite'],row['n']) == (audit['suite'],audit['n'])
    tr=row['result']['trace']
    q=row['walk']['points']
    points=[q[0]]+[tr[i:i+3] for i in range(0,len(tr),3)]
    lengths=[math.dist(a[:2],b[:2]) for a,b in zip(points, points[1:])]
    drops = state = 0
    # Only the constant-period evaluation (50 ms per observation).
    for distance in lengths[40:-40]:
        if distance >= 32.5:
            if state == 2:
                drops+=1
            state=1
        elif state==1 and distance<=10:
            state=2
    return dict(n=row['n'], seconds=row['result']['seconds'], distance_m=sum(lengths)/100.,
                clearance_cm=audit['clearance_cm'], slack_cm=audit['slack_cm'], lane_m=audit['lane_cm']/100.,
                terrain_m=audit['terrain_cost_cm']/100., end_cm=audit['xy'], dz_cm=audit['z'],
                deviation_cm=row['result']['peak_cm'], drops=drops, **geometry(q))


def combined(rows):
    low = {'clearance_cm','slack_cm'}
    high = {'peak_deg','end_cm','dz_cm','deviation_cm'}
    return {k:(min if k in low else max if k in high else sum)(x[k] for x in rows) for k in rows[0] if k!='n'}


def scores(path, name, suite):
    data = fields(read(path/f'{name}.json'),suite)
    proof = [a for a in read(path/f'{name}.audit.json') if a['suite']==suite]
    assert len(data) == len(proof) and len(data)==(6 if suite=='field' else 14)
    rows=[quality(r,a) for r,a in zip(data,proof)]
    road=read(path/f'{name}.road.json')
    occupancy=[r for r in road['rows'] if r['suite']==suite]
    assert len(occupancy)==len(rows)
    for observed,ticks in zip(rows,occupancy):
        assert observed['n']==ticks['n']
        assert abs(observed['seconds']-ticks['elapsed_s'])<.001
        assert abs(observed['lane_m']-ticks['lane_m'])<.04
        observed['drops']=ticks['drops']
    return dict(stations=rows, total=combined(rows), valid=len(rows),
                traffic=dict(stations=occupancy,total=road['totals'][suite]))


def verify(series, reference, tests, digest=None):
    first=fields(series[0])
    for record in series:
        assert record['complete'] and record['source_sha256']==reference
        assert record['mesh_revision']==tests['revision']
        if digest:
            assert record['dll_sha256']==digest
            assert record['warmup']['status']=='ok'
        group=fields(record)
        assert len(group)==6
        for r,b,c in zip(group,first,tests['field']):
            assert r['n']==b['n']==c['n'] and r['status']=='ok'
            assert r['walk']==b['walk'] and r['corridor']==b['corridor']
            assert math.dist(r['walk']['points'][0],c['args']['feet_cm'])<46.
            assert math.dist(r['walk']['points'][-1],c['args']['goal_cm'])<.51
            if digest:
                assert r['checked']==b['checked']
            else:
                assert r['profile']['cached']==0 and r['profile']['geometry_cached']==0


def report(path):
    tests=read(Path(__file__).with_name('cases.json'))
    order=read(path/'order.json')
    series={key:[read(path/(t+'.json')) for t in order if t.startswith(key)] for key in ('current','native')}
    assert len(series['current'])==len(series['native'])>=1
    reference=series['current'][0]['source_sha256']
    verify(series['current'],reference,tests)
    dll=series['native'][0]['dll_sha256']
    verify(series['native'],reference,tests,dll)
    required=read(path/'required.json')
    verify([required],reference,tests,dll)
    timing={key:timed(v) for key,v in series.items()}
    timing['forced_full_replay']=timed([required])
    timing['native']['core_s']=fmean(sum(r['core_s'] for r in fields(v)) for v in series['native'])
    timing['native']['precision_s']=fmean(sum(r['precision_s'] for r in fields(v)) for v in series['native'])
    timing['native']['checked']=[r['n'] for r in fields(series['native'][0]) if r['checked']]
    timing['native']['core_ms']=[1000*fmean(r['core_s'] for r in g) for g in zip(*(fields(v) for v in series['native']))]
    timing['current']['precision_s']=fmean(sum(r['simulation_s'] for r in fields(v)) for v in series['current'])
    timing['speedup']=timing['current']['mean_s']/timing['native']['mean_s']
    timing['saved_pct']=100*(1-1/timing['speedup'])
    quality_rows={suite:{name:scores(path, name+'1',suite) for name in ('current','native')} for suite in ('field','holdout')}
    jitter={}
    for version in ('current','native'):
        name='native1.'+version+'.jitter'
        audits=read(path/(name+'.audit.json'))
        data=read(path/(name+'.json'))['rows']
        assert len(audits)==len(data)==12 and all(q['ok'] for q in audits)
        jitter[version]=dict(verified=len(audits),clearance_cm=min(x['clearance_cm'] for x in audits),
            slack_cm=min(x['slack_cm'] for x in audits), max_end_cm=max(x['xy'] for x in audits),
            totals_s=[sum(r['result']['seconds'] for r in data if r['variant']==v) for v in (-4,4)])
    result=dict(mesh=tests['revision'], dll=dll, order=order, timing=timing, quality=quality_rows,
                required=scores(path,'required','field'), jitter=jitter)
    (path/'comparison.json').write_text(json.dumps(result,indent=2,ensure_ascii=False,allow_nan=False)+'\n',encoding='utf8')
    ref=quality_rows['field']['current']['stations']
    with (path/'stations.csv').open('w',newline='',encoding='utf-8-sig') as stream:
        writer=csv.writer(stream)
        writer.writerow(['测试组','序号','传送点','版本','平均规划毫秒','模拟通行秒','模拟路程米','最小余量厘米',
                         '时序余量厘米','车道米','地形等效米','停点XY厘米','停点Z厘米','最大偏离厘米','高速低速往返次数',
                         '规划曲线米','累计转角度','单米最大转角度','每米转角超过20度的样本数'])
        for suite in ('field','holdout'):
            for i,case in enumerate(tests[suite]):
                for key in ('current','native'):
                    row=quality_rows[suite][key]['stations'][i]
                    assert set(row)==set(ref[0])
                    writer.writerow([suite,row['n'],case.get('pin',''),key,
                        round(timing[key]['station_ms'][i],3) if suite=='field' else '',
                        *(round(row[k],3) for k in ref[0] if k!='n')])
    with (path/'roads.csv').open('w',newline='',encoding='utf-8-sig') as stream:
        writer=csv.writer(stream)
        writer.writerow(['测试组','序号','传送点','版本','高速秒','低速移动秒','静止秒','车道内秒','车道内低速含静止秒',
                         '车道内静止秒','顺逆车道米','横穿米','斜穿米','最长连续占道秒','进车道次数'])
        for suite in ('field','holdout'):
            for i,case in enumerate(tests[suite]):
                for key in ('current','native'):
                    r=quality_rows[suite][key]['traffic']['stations'][i]
                    writer.writerow([suite,r['n'],case.get('pin',''),key,
                        *(round(r[k],3) for k in ('fast_s','slow_s','stop_s','lane_s','lane_slow_s',
                            'lane_stop_s','along_m','cross_m','oblique_m','inside_max_s','entries'))])
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('output',type=Path)
    result=report(p.parse_args().output)
    print(json.dumps(result['timing'],indent=1))
    for suite,versions in result['quality'].items():
        for k,v in versions.items():
            print(suite,k,{key:round(x,3)for key,x in v['total'].items()})
    print('jitter',result['jitter'])
