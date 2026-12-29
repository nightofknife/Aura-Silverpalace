"""Compare paired, interleaved density sweeps on independent endpoint sets."""
import csv
import json
from pathlib import Path
import sys
from statistics import fmean

from plot import plt, text, box, read, INK, MUTED, DARK, TEAL, WARM, BG, WHITE

SERIES = ("A","B","C","D")
MODES = ("direct","access20","visible40","visible20","visible10","visible5","visible2.5")
NAMES = ("全程重算","20 米，直接尝试","40 米","20 米","10 米","5 米","2.5 米")


def collect(folder):
    sets = {}
    known = set()
    distinct = set()
    revision = None
    failed = []
    for letter in SERIES:
        root = folder / letter
        meta = read(root / "sample.json")
        if revision is None:
            revision = meta["mesh_revision"]
        assert meta["mesh_revision"] == revision
        points = set(map(tuple, meta["side_points"]))
        assert len(points) == 13 and not known.intersection(points)
        known.update(points)
        assert meta["holdout"] == (letter in "BD")
        assert meta["street"] == (3 if letter in "AB" else 4)
        if letter in "BD":
            assert sets[chr(ord(letter)-1)]["spec"]["spine"] == meta["spine"]
        raw = [json.loads(line) for line in (root/"queries.jsonl").read_bytes().splitlines()]
        test = read(root/"summary.json")
        rows = {m["mode"]:m for m in test["modes"]}
        assert set(rows) == set(MODES)
        cases = {(x["mode"], x["round"], x["n"]): x for x in raw}
        assert len(raw) == len(cases) == len(rows)*test["rounds"]*12
        for name in MODES:
            for n in range(1,13):
                a = cases[name,0,n]
                distinct.add(json.dumps(a["walk"],sort_keys=True))
                if not a["joined"]:
                    assert a["walk"] == cases["direct",0,n]["walk"]
                    assert a["corridor"] == cases["direct",0,n]["corridor"]
        failed.extend(dict(series=letter, **a) for a in test["failures"])
        sets[letter] = dict(spec=meta, data=rows, cases=cases,
                            occupancy=read(root/"replay.road.json")["totals"])
    totals = []
    for name in MODES:
        group = [v["data"][name] for v in sets.values()]
        def column(k):
            return sum(r[k] for r in group)
        wall = column("mean_ms")
        if name == "direct":
            base = wall
        # One bake per street, not per query or every new set of endpoints.
        expense = sum(fmean(sets[i]["spec"]["bake_ms"]+
                            sets[i]["spec"]["anchor_build_ms"][name] for i in pair)
                      for pair in ("AB","CD")) if name != "direct" else 0.
        round_ms = [sum(v) for v in zip(*(r["rounds_ms"] for r in group), strict=True)]
        assert abs(fmean(round_ms)-wall)<.001
        total_m = sum(g["cases"][name,0,n]["length_cm"] for g in sets.values() for n in range(1,13))/100
        episode = []
        for letter, content in sets.items():
            cases = content["cases"]
            indices = range(len(content["data"][name]["rounds_ms"]))
            for n in range(1,13):
                q = cases[name,0,n]
                paired = fmean(cases["direct",r,n]["ms"] - cases[name,r,n]["ms"] for r in indices)
                episode.append((paired,q["joined"],q["motion_review"],cases["direct",0,n]["motion_review"]))
        denom=column("n")
        savings=base-wall
        row = dict(mode=name, requests=denom, joined=column("joins"), verified=column("verified"),
                   wall_ms=wall, ms_per_request=wall/denom, saved_pct=100*savings/base,
                   normalized_pct=100*(1-column("normalized_ms")/base),
                   rounds_ms=round_ms, spent_on_misses_ms=column("fallback_ms"),
                   saved_on_hits_ms=sum(d for d,j,*_ in episode if j),
                   hits_with_gain=sum(d>0 and j for d,j,*_ in episode),
                   route_m=total_m, reused_m=column("reused_m"),
                   reused_pct=100*column("reused_m")/total_m,
                   elapsed_s=column("elapsed_s"), lane_s=column("lane_s"), lane_m=column("lane_m"),
                   along_m=column("along_m"), drops=column("drops"),
                   needs_review=sum(v for _,_,v,_ in episode),
                   flagged_hits=sum(j and v for _,j,v,_ in episode),
                   changed_review_count=sum(v!=b for _,_,v,b in episode),
                   min_clearance=min(r["min_clearance"] for r in group),
                   fast_pct=100*sum(v['occupancy'][name]['fast_s'] for v in sets.values())/column("elapsed_s"),
                   avg_bake_ms_two_streets=expense,
                   payback_requests=denom*expense/savings if savings>0 else None,
                   savings_by_set={k:s["data"][name]["percent_saved"] for k,s in sets.items()},
                   hits_by_set={k:s["data"][name]["joins"] for k,s in sets.items()})
        totals.append(row)
    report=dict(mesh=revision, n_streets=2, n_points=len(known), n_unique_walks=len(distinct),
                n_pairs=48, tested=sum(t["requests"] for t in totals), failures=failed,
                lengths_m=[sets[i]["spec"]["length_cm"]/100 for i in ("A","C")], modes=totals)
    (folder/"comparison.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    with (folder/"comparison.csv").open("w",newline="",encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f,fieldnames=totals[0])
        writer.writeheader()
        writer.writerows(totals)
    return report


def chart(folder, report):
    fig=plt.figure(figsize=(14,8.2),dpi=160,facecolor=BG)
    text(fig,.037,.946,"主干接入间距  /  两条街、四组独立端点",21,INK,True)
    text(fig,.96,.944,"PC 主城  ·  V9  /  48 段  ·  4 轮交错计时",11,MUTED,False,"right")
    box(fig,.035,.322,.93,.553,WHITE)
    items=report["modes"]
    best=max((q for q in items if q["verified"]==q["requests"]),key=lambda r:r["saved_pct"],default=None)
    positions=(.052,.271,.356,.44,.524,.626,.727,.833,.937)
    for x, label in zip(positions,("接入间距","A","B","C","D","合计节省","复用段数","规划用时","回放通过")):
        text(fig,x,.829,label,11,MUTED,True,"left" if x==positions[0] else "right")
    for i,(q,label) in enumerate(zip(items,NAMES,strict=True)):
        y=.771-.063*i
        selected=(q==best)
        if selected:
            box(fig,.043,y-.028,.908,.056,'#e8f6f1')
        if i==2:
            box(fig,.046,y+.033,.902,.0012,"#d9e3ed")
        text(fig,positions[0],y,label,11.3,INK,selected)
        for x,percent in zip(positions[1:6],[*q['savings_by_set'].values(),q['saved_pct']]):
            c=TEAL if percent>0 else WARM if percent<0 else MUTED
            text(fig,x,y,f"{percent:+.1f}%" if i else "—",11.2,c,selected or x==positions[5],"right")
        for x,value in zip(positions[6:],(str(q["joined"])+"/48",f"{q['wall_ms']/1000:.2f} 秒",
                                          str(q["verified"])+"/48")):
            text(fig,x,y,value,11.1,INK if x<positions[8] or q["verified"]==48 else WARM,selected,"right")
    text(fig,.052,.35,"横线以下均先在地面网格上检查两端能否直连，再尝试接入。正值表示节省时间，负值表示更慢。",10.2,MUTED)
    text(fig,.039,.267,"同一条主干换一组起终点，收益也会变化",14,INK,True)
    a,b=report["lengths_m"]
    text(fig,.04,.207,f"A、B 组共用 {a:.0f} 米主干，C、D 组共用另一条 {b:.0f} 米主干。每组 13 个支路站位，连接成 12 段。",11,INK)
    text(fig,.04,.154,"合计按 48 段实际规划总耗时计算，含失败尝试、回退和静态扫掠。建图和独立回放另计。",11,INK)
    text(fig,.04,.098,"每段从既定脚底 XYZ 和朝向独立起步。回放通过要求走廊、地面高度、停止位置和碰撞复核均通过。",10.4,MUTED)
    text(fig,.04,.05,"这组数字仅衡量 C++ 原生静态规划。实际任务还需要耗时不一的按需精确模拟，现场车辆另由局部规划处理。",10.4,MUTED)
    fig.savefig(folder/"density.png")
    plt.close(fig)


if __name__=="__main__":
    folder=Path(sys.argv[1])
    report=collect(folder)
    chart(folder, report)
    for m in report["modes"]:
        print(m["mode"],m["joined"],m["verified"],round(m["saved_pct"],1),round(m["normalized_pct"],1),
              round(m["elapsed_s"],2),round(m["lane_s"],2),round(m["spent_on_misses_ms"]))
