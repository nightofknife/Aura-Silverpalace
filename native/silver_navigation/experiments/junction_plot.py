"""Plots use the measured XY routes for the same six directions on both sides."""
import sys
from pathlib import Path
from itertools import product
import json
import math
import numpy as np
from junction import REV, Surface, survey, read, HERE
from plots import plt, box, text, font, INK, MUTED, GRID, BG, TEAL, WHITE, DARK, WARM
from matplotlib.colors import to_rgb
from matplotlib.lines import Line2D

GREEN='#057853'
AMBER='#ffc329'
GOLD='#92550b'
LANE='#e2d7ce'
WALL='#526576'


def map_data(folder,lab,bundle):
    f=folder/'survey.npz'
    if not f.exists():
        rows={}
        with Surface(lab,bundle/'map',REV) as s:
            for site in read(folder/'network.json')['sites']:
                x,y,z=site['centre']
                u,v=np.meshgrid(np.arange(-4500,4501,32.),np.arange(-4500,4501,32.))
                xyz=np.column_stack([u.ravel()+x,v.ravel()+y,np.full(v.size,z)])
                field=survey(s,xyz)
                for dz in (285,-285,355,-355,425,-425):
                    mask=field[:,0]<0
                    if not mask.any():
                        break
                    field[mask]=s.survey(xyz[mask]+[0,0,dz])
                rows[site['name']]=np.stack((field[:,0],field[:,3],field[:,1]),axis=1).reshape(*u.shape,3)
        np.savez_compressed(f,**rows)
    return np.load(f)


def background(ax,data,site):
    a=data[site['name']]
    x,y,z=site['centre']
    rgb=np.zeros(a.shape)
    rgb[:]=to_rgb('#fcfefd')
    rgb[(a[:,:,2]>=0)&(a[:,:,2]<100)]=to_rgb('#e5ecef')
    rgb[a[:,:,0]<0]=to_rgb(WALL)
    rgb[a[:,:,1]>0]=to_rgb(LANE)
    ax.imshow(rgb,origin='lower',extent=[x-4516,x+4508,y-4516,y+4508],interpolation='nearest',aspect='equal')
    ax.set_xticks([]);ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_color(GRID)


def sample(folder):
    src=folder/'static'
    cases=read(src/'sample.json')['cases']
    rows=read(src/'replay.road.json')['rows']
    samples={}
    for line in (src/'queries.jsonl').read_bytes().splitlines()[:len(cases)*6]:
        q=json.loads(line)
        assert q['round']==0
        samples[q['mode'],q['n']]=q
    assert len(samples)==576
    return cases,rows,samples


def draw(ax,site,data,keys,mode,cases,samples,labels=True,compare=False):
    ink=GREEN if mode=='hub' else AMBER
    background(ax,data,site)
    paths=[case for case in cases if case['site']==site['name'] and case['i'] in keys and case['j'] in keys]
    assert len(paths)==6
    endpoints={r['i']:np.array(r['start'])for r in paths}
    ids=[r['n']for r in paths]
    for key in (['hub','all'] if compare else [mode]):
        for c in paths:
            if c['i']>=c['j']:
                continue
            row=samples[key,c['n']]
            ink=GREEN if key=='hub' else AMBER
            x=np.array(row['walk']['points'])
            if not row['joined']:
                ink='#ce6e5b'
            ax.plot(*x[:,:2].T,color='#80511d' if ink==AMBER else 'white',lw=4.35,zorder=3)
            ax.plot(*x[:,:2].T,color=ink,lw=2.95,zorder=4)
    if mode=='hub':
        ax.scatter(*site['hub'][:2],s=38,c=WHITE,edgecolors=GREEN,linewidths=1.3,zorder=6)
    for i,k in enumerate(keys):
        x,y=endpoints[k][:2]
        ax.scatter(x,y,c=INK,s=205 if labels else 45,edgecolors=WHITE,linewidths=.95,zorder=6)
        if labels:
            ax.annotate("ABC"[i],(x,y),ha='center',va='center',color='white',fontproperties=font(9,True),zorder=7)
    coords=np.vstack([list(endpoints.values()),site['hub']])
    x0,y0=np.min(coords,axis=0)[:2]-460
    x1,y1=np.max(coords,axis=0)[:2]+460
    w=max(x1-x0,(y1-y0)*1.34)
    x,y=(x0+x1)*.5,(y0+y1)*.5
    ax.set_xlim(x-.5*w,x+.5*w)
    ax.set_ylim(y-.5*w/1.34,y+.5*w/1.34)
    return ids


def proof(folder,data):
    cases,rows,samples=sample(folder)
    for site in read(folder/'network.json')['sites']:
        fig=plt.figure(figsize=(13.5,8),dpi=110,facecolor=BG)
        for n,keys in enumerate(product((0,1),(2,3),(4,5))):
            x,y=.015+n%4*.249,.505-(n//4)*.472
            draw(fig.add_axes([x,y,.231,.402]),site,data,keys,'all',cases,samples,False,True)
            text(fig,x,y+.44,str(keys),11,INK)
        fig.savefig(folder/(site['name']+'-choices.png'))
        plt.close(fig)


def diagram(folder,data,name,keys,out):
    cases,rows,samples=sample(folder)
    site=next(r for r in read(folder/'network.json')['sites']if r['name']==name)
    fig=plt.figure(figsize=(14,8.45),dpi=158,facecolor=BG)
    text(fig,.041,.94,'同一个三岔口，两种分流方式',22,INK,True)
    text(fig,.96,.938,'PC  ·  V9 实际地面    /    3 对入口，双向各测一次',11,MUTED,False,'right')
    for col,(mode,title,c) in enumerate([('hub','共享分叉点',GREEN),('all','按进出方向分别烘焙',GOLD)]):
        x=.035+.473*col
        box(fig,x,.194,.456,.68,WHITE)
        text(fig,x+.018,.83,title,15,c,True)
        ax=fig.add_axes([x+.014,.281,.428,.502])
        ids=draw(ax,site,data,keys,mode,cases,samples)
        assert all(samples[mode,n]['joined'] for n in ids)
        r=[v for v in rows if v['suite']==mode and v['n']in ids]
        assert len(r)==6
        duration=sum(v['elapsed_s']for v in r)
        inside=sum(v['lane_s']for v in r)
        drops=sum(v['drops']for v in r)
        text(fig,x+.019,.236,f'通行  {duration:.2f} 秒',11.3,INK,True)
        text(fig,x+.221,.236,f'车道内  {inside:.2f} 秒',10.4,MUTED,False,'center')
        text(fig,x+.437,.236,f'中途降速  {drops} 次',10.4,MUTED,False,'right')
    box(fig,.042,.128,.014,.021,WALL)
    box(fig,.268,.128,.014,.021,LANE)
    text(fig,.064,.139,'该高度未找到可走地面',10.4,MUTED)
    text(fig,.29,.139,'同层车道中心线两侧各 2 米',10.4,MUTED)
    text(fig,.96,.139,f'路口 {name}  ·  三个入口编号 '+', '.join(map(str,keys)),10.4,MUTED,False,'right')
    text(fig,.042,.078,'两图使用相同起终点和朝向。线条是重算前的静态候选，时间来自固定行走器离线回放，不含动态车辆。',10.6,INK)
    text(fig,.042,.036,'图中每对画一个方向，指标合计六个方向。公共分叉允许小范围圆滑转弯。总体结果以四个路口的全部请求为准。',9.8,MUTED)
    fig.savefig(out)
    plt.close(fig)


if __name__=='__main__':
    folder,bundle,lab=map(Path,sys.argv[1:4])
    data=map_data(folder,lab,bundle)
    if len(sys.argv)==4:
        proof(folder,data)
    else:
        diagram(folder,data,sys.argv[4],tuple(map(int,sys.argv[5:8])),folder/sys.argv[8])
