"""Static figures for results.py. No external services, fonts or game access."""
import argparse
import json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties
from matplotlib.collections import LineCollection
from matplotlib.patches import Rectangle
from matplotlib.lines import Line2D

ROOT = Path(__file__).resolve().parents[3]
NAMES = ('临河区','福荣区','布客区','福荣区','教堂南区','哨区')
INK='#122e42'
MUTED='#4e677a'
DARK='#3c5d76'
TEAL='#007563'
MINT='#cae9df'
WARM='#ba6616'
BG='#f5f7fa'
GRID='#dae3e9'
WHITE='#ffffff'
read=lambda p:json.loads(p.read_bytes())


def font(size=12,bold=False):
    path=Path('C:/Windows/Fonts')/('msyhbd.ttc' if bold else 'msyh.ttc')
    return FontProperties(fname=path, size=size)


def text(fig,x,y,value,size=12,color=INK,bold=False,ha='left'):
    fig.text(x,y,value,ha=ha,va='center',fontproperties=font(size,bold),color=color)


def box(fig,x,y,w,h,fill):
    fig.add_artist(Rectangle((x,y),w,h,transform=fig.transFigure,facecolor=fill,edgecolor='none',zorder=-2))


def latency(folder,report):
    t=report['timing']
    a,b=t['current'],t['native']
    n=len(a['rounds_s'])
    fig=plt.figure(figsize=(13.6,7.6),dpi=150,facecolor=BG)
    text(fig,.04,.937,'六站首次路径规划耗时',23,INK,True)
    text(fig,.96,.934,f'PC  ·  V9  /  {n} 轮交替离线回放',12,MUTED,False,'right')
    old,new=a['mean_s'],b['mean_s']
    for k,(name,value,desc,c) in enumerate([
        ('当前版本',f'{old:.2f} 秒','六站合计',DARK),
        ('C++ 规划器',f'{new:.2f} 秒','含按需精确模拟',TEAL),
        ('平均每站',f'{new*1000/6:.0f} 毫秒','按六站等权统计',TEAL),
        ('总等待时间降幅',f'{t["saved_pct"]:.1f}% ',f'约 {t["speedup"]:.1f} 倍加速',TEAL)]):
        x=.04+k*.2325
        box(fig,x,.708,.221,.16,WHITE)
        text(fig,x+.014,.834,name,11,MUTED)
        text(fig,x+.014,.783,value,19,c,True)
        text(fig,x+.014,.735,desc,10,MUTED)
    box(fig,.04,.156,.918,.525,WHITE)
    text(fig,.055,.637,'同一站位和朝向，计时至可返回路线',13,INK,True)
    for x,label,col in [(.397,'当前',DARK),(.481,'C++ 原生',TEAL),(.594,'精确模拟',WARM)]:
        box(fig,x,.629,.011,.017,col)
        text(fig,x+.014,.637,label,10,MUTED)
    for x,name in [(.741,'当前'),(.842,'新版合计'),(.937,'节省')]:
        text(fig,x,.637,name,10,MUTED,True,'right')
    limit=max(max(a['station_ms']),max(b['station_ms']))*1.045
    for i in range(6):
        y=.560-i*.07
        if i%2==1:box(fig,.05,y-.031,.9,.065,'#f7f9fb')
        text(fig,.056,y,f'{i+1:02}  {NAMES[i]}',11,INK,True)
        left=.173;w=.49
        u,v=a['station_ms'][i],b['station_ms'][i]
        core=b['core_ms'][i]
        box(fig,left,y+.002,u/limit*w,.014,DARK)
        box(fig,left,y-.018,core/limit*w,.014,TEAL)
        if v-core>1:box(fig,left+w*core/limit,y-.018,(v-core)/limit*w,.014,WARM)
        for x,value,col in [(.741,u,DARK),(.842,v,TEAL),(.937,u-v,INK)]:
            text(fig,x,y,f'{value/1000:.3f} s',10.7,col,x==.842,'right')
    text(fig,.042,.107,f'新版六站原生计算 {b["core_s"]:.2f} 秒，按需精确模拟与复核 {b["precision_s"]:.2f} 秒。所有最终路线都另做独立模拟与扫掠。',11,INK,True)
    text(fig,.042,.055,'每轮分别启动新会话，先执行同一条非计时转场请求。表中不含进程创建、地图加载、预热和事后验收。',10.5,MUTED)
    fig.savefig(folder/'timing.png')
    plt.close(fig)


def road_segments():
    # Reference backdrop. Exact exposure in the tables comes from the worker's
    # height-filtered integration over the simulated feet, not this rendering.
    with np.load(ROOT/'plans/silver_city/data/traffic/sp_ow_main.npz',allow_pickle=False) as f:
        manifest=json.loads(f['manifest'].tobytes())
        steps=f['steps'].T
        origins=f['origins']
        offset=0
        segments=[]
        for i,(lid,config) in enumerate(manifest['lines'].items()):
            n=config[1]
            if not lid.startswith('tram:'):
                p=np.vstack((origins[i],origins[i]+np.cumsum(steps[offset:offset+n],axis=0)))/1000.
                segments.append(np.stack((p[:-1],p[1:]),axis=1))
            offset+=n
    return np.concatenate(segments)


def routes(folder,report):
    data=[[q for q in read(folder/(k+'1.json'))['rows'] if q['suite']=='field'] for k in ('current','native')]
    cases=read(Path(__file__).with_name('cases.json'))['field']
    q=report['quality']['field']
    roads=road_segments()
    mid=roads.mean(axis=1)
    fig=plt.figure(figsize=(14,10.2),dpi=150,facecolor=BG)
    text(fig,.035,.958,'六站实际起终点  /  离线模拟轨迹',21,INK,True)
    for x,name,col,style in [(.623,'当前版本',DARK,'--'),(.740,'C++ 版本',TEAL,'-'),(.853,'附近车道','#c4cdd5','-')]:
        fig.add_artist(Line2D([x,x+.031],[.956,.956],transform=fig.transFigure,color=col,linestyle=style,linewidth=2.5))
        text(fig,x+.037,.956,name,10.7,MUTED)
    for i in range(6):
        left=.035+(i%2)*.471
        bottom=.655-(i//2)*.284
        box(fig,left,bottom,.457,.267,WHITE)
        text(fig,left+.012,bottom+.241,f'{i+1:02}  {NAMES[i]}',13,INK,True)
        text(fig,left+.443,bottom+.241,str(cases[i]['pin']),10,MUTED,False,'right')
        frame=fig.add_axes((left+.014,bottom+.05,.428,.168))
        a,b=[np.array(x['walk']['points'])/100. for x in (data[0][i],data[1][i])]
        origin=a[0,:2];e=a[-1,:2]-origin;e=e/np.linalg.norm(e)
        rotate=np.array([[e[0],-e[1]],[e[1],e[0]]])
        paths=[np.vstack((d[i]['walk']['points'][0],np.array(d[i]['result']['trace']).reshape(-1,3)))/100 for d in data]
        lines=[(p[:,:2]-origin)@rotate for p in paths]
        lo,hi=np.min(np.vstack(lines),axis=0),np.max(np.vstack(lines),axis=0)
        dx=hi[0]-lo[0]
        frame.set_xlim(lo[0]-dx*.035,hi[0]+dx*.035)
        y=(lo[1]+hi[1])*.5
        bound=max((hi[1]-lo[1])*.64,dx*.152)
        frame.set_ylim(y-bound,y+bound)
        frame.set_aspect('equal',adjustable='box')
        frame.axis('off')
        ref=(mid[:,:2]-origin)@rotate
        ix=(ref[:,0]>-12)&(ref[:,0]<dx+12)&(ref[:,1]>y-bound-12)&(ref[:,1]<y+bound+12)
        x=ref[ix,0]
        order=np.argsort(lines[1][:,0])
        z=np.interp(x,lines[1][order,0],paths[1][order,2])
        visible=roads[ix][np.abs(mid[ix,2]-z)<2.]
        frame.add_collection(LineCollection((visible[:,:,:2]-origin)@rotate,colors='#dce2e8',linewidths=1.55,zorder=1))
        frame.plot(*lines[1].T,color=TEAL,lw=2.9,zorder=3)
        frame.plot(*lines[0].T,color=DARK,ls=(0,(4,2.8)),lw=1.65,zorder=4)
        frame.scatter(*lines[1][0],s=32,color=WHITE,edgecolors=INK,linewidths=1.5,zorder=5)
        frame.scatter(*lines[1][-1],s=35,color=TEAL,edgecolors=WHITE,linewidths=1,zorder=5)
        length=10 if dx<90 else 25 if dx<240 else 50
        h=y-.84*bound
        frame.plot([0,length],[h,h],lw=1.5,color=MUTED)
        frame.annotate(f'{length} m',(length,h),xytext=(4,0),textcoords='offset points',fontsize=8.6,va='center',color=MUTED)
        old,new=[q[k]['stations'][i] for k in ('current','native')]
        text(fig,left+.012,bottom+.024,f'通行  {old["seconds"]:.2f} → {new["seconds"]:.2f} 秒',10.7,INK,True)
        text(fig,left+.442,bottom+.024,f'车道内  {old["lane_m"]:.1f} → {new["lane_m"]:.1f} 米',10.5,MUTED,False,'right')
    text(fig,.036,.055,'每站单独旋转和缩放，空心圆为起点，实心圆为终点，横纵等比例。浅灰为附近车道中心线，仅作位置参考。',10.5,INK)
    text(fig,.036,.024,'车道里程按模拟脚底在相同高度层内的车道带统计。路线相近处两条线会重叠。',10,MUTED)
    fig.savefig(folder/'routes.png')
    plt.close(fig)


def quality_plot(folder,report):
    versions=[report['quality']['field'][k] for k in ('current','native')]
    before,after=[q['traffic']['total']for q in versions]
    a,b=[q['total'] for q in versions]
    fig=plt.figure(figsize=(13.6,8),dpi=142,facecolor=BG)
    text(fig,.04,.935,'转弯与过街  /  六站完整模拟',22,INK,True)
    text(fig,.96,.934,'V9  ·  同一模拟器  ·  每 50 毫秒记录一次脚底位置',11,MUTED,False,'right')
    box(fig,.04,.546,.92,.32,WHITE)
    text(fig,.055,.823,'机动车道内里程',14,INK,True)
    for i,(label,col)in enumerate([('横穿',TEAL),('斜穿','#d4a365'),('沿车道','#995345')]):
        x=.61+i*.11
        box(fig,x,.815,.012,.017,col)
        text(fig,x+.016,.824,label,10.6,MUTED)
    for i,(t,k) in enumerate(zip((before,after),('当前版本','C++ 规划器'))):
        y=.74-.097*i
        text(fig,.055,y,k,11,INK,True)
        x=.16
        for key,col in [('cross_m',TEAL),('oblique_m','#d4a365'),('along_m','#995345')]:
            width=.62*t[key]/max(before['lane_m'],after['lane_m'])
            if width>0:
                box(fig,x,y-.027,width,.054,col)
                if width>.066:text(fig,x+.5*width,y,f'{t[key]:.1f} 米',10.5,WHITE if key!='oblique_m' else INK,True,'center')
            x+=width
        text(fig,.945,y,f"{t['lane_m']:.1f} 米  /  {t['lane_s']:.2f} 秒",11.2,INK,True,'right')
    text(fig,.055,.577,'按同层最近车道中心线计算，夹角 ≥60° 记为横穿，≤30° 记为沿车道，其余为斜穿。',10.5,MUTED)
    tiles=[
       ('模拟通行时间',f'{a["seconds"]:.2f} → {b["seconds"]:.2f} 秒'),
       ('高速时间占比',f'{before["fast_pct"]:.1f}% → {after["fast_pct"]:.1f}%'),
       ('低速移动时间',f'{before["slow_s"]:.2f} → {after["slow_s"]:.2f} 秒'),
       ('单次最长占道',f'{before["inside_max_s"]:.2f} → {after["inside_max_s"]:.2f} 秒'),
       ('单米最大转角',f'{a["peak_deg"]:.1f}° → {b["peak_deg"]:.1f}°'),
       ('高速降至低速再恢复',f'{a["drops"]} → {b["drops"]} 次'),
       ('模拟最小余量',f'{a["clearance_cm"]:.1f} → {b["clearance_cm"]:.1f} 厘米'),
       ('停点最大平面误差',f'{a["end_cm"]:.1f} → {b["end_cm"]:.1f} 厘米'),
    ]
    for i,(label,value) in enumerate(tiles):
        x=.04+.233*(i%4);y=.36-.174*(i//4)
        box(fig,x,y,.221,.15,WHITE)
        text(fig,x+.012,y+.115,label,10.8,MUTED)
        text(fig,x+.012,y+.052,value,13.7,INK,True)
    text(fig,.043,.129,'箭头从当前版本指向 C++ 版本。高速按至少 6.5 米/秒统计，低速移动按 0.02 至 2 米/秒统计，不含静止。',10.7,INK,True)
    text(fig,.043,.081,'中途降速统计剔除首尾各 2 秒。余量从已按角色碰撞半径收缩过的导航边界计算。',10.5,MUTED)
    text(fig,.043,.042,'本次只使用静态道路和地面信息。实际让行、车辆急刹和局部重规划次数需要实机另测。',10.5,MUTED)
    fig.savefig(folder/'quality.png')
    plt.close(fig)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    d=parser.parse_args().folder
    info=read(d/'comparison.json')
    latency(d,info)
    routes(d,info)
    quality_plot(d,info)
