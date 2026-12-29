"""Plot two real route sets separately. Percentages use each set's own direct measurement."""
from pathlib import Path
import sys
import numpy as np
import matplotlib
matplotlib.use('Agg')
from matplotlib import pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle

sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'tests'))
from plots import font, text, box, read, INK, MUTED, DARK, TEAL, MINT, WARM, BG, WHITE, GRID


def sketch(fig, folder, panel, name, shade):
    sample=read(folder/'sample.json')
    main=np.array(sample['spine'])[:,:2]/100
    pts=np.array(sample['side_points'])[:,:2]/100
    pts=np.vstack([pts[i] for i in [sample['pairs'][0][0]]+[v for _,v in sample['pairs']]])
    start=main[0];u=main[-1]-start;length=np.linalg.norm(u);u/=length
    m=np.array([[u[0],-u[1]],[u[1],u[0]]])
    main=(main-start)@m;pts=(pts-start)@m
    ax=fig.add_axes(panel)
    ax.set_xlim(-6,length+6)
    ax.set_ylim(-40,40)
    ax.set_aspect('equal',adjustable='box')
    ax.axis('off')
    ax.plot(*main.T,c=GRID,lw=8,zorder=1)
    ax.plot(*main.T,c=DARK,lw=1.5,zorder=2)
    line=np.cumsum([0,*np.linalg.norm(np.diff(main,axis=0),axis=1)])
    sockets=np.arange(0,line[-1],20.)
    xx=np.interp(sockets,line,main[:,0]);yy=np.interp(sockets,line,main[:,1])
    for p in pts:
        idx=np.linalg.norm(main-p,axis=1).argmin()
        ax.plot(*np.vstack((p,main[idx])).T,color='#acbac3',lw=1.,linestyle=':',zorder=1)
    ax.scatter(xx,yy,c=DARK,s=14,edgecolors=WHITE,zorder=3,linewidths=.55)
    ax.scatter(*pts.T,c=shade,s=32,edgecolors='white',zorder=4,linewidths=.7)
    for i,(x,y) in enumerate(pts):
        near=main[np.linalg.norm(main-pts[i],axis=1).argmin()]
        offset=9 if y>near[1] else -11
        ax.annotate(str(i+1),(x,y),ha='center',va='center',xytext=(0,offset),textcoords='offset points',
                    color=shade,fontproperties=font(8,True))
    text(fig,panel[0],panel[1]+panel[3]+.014,name,11.3,shade,True)


def bar(fig, x,y, effect,width, color):
    dx=effect*width/37.
    box(fig,x+min(0,dx),y-.008,abs(dx),.016,color if effect>=0 else WARM)
    text(fig,x+width+.015,y,f'{effect:+.1f}%',10.2,INK,True,'right')


def plot(a,b,destination):
    first,second=read(a/'summary.json'),read(b/'summary.json')
    spec=read(a/'sample.json');other=read(b/'sample.json')
    assert spec['spine']==other['spine']
    assert not set(map(tuple,spec['side_points'])) & set(map(tuple,other['side_points']))
    r,t=({q['mode']:q for q in v['modes']} for v in (first,second))
    fig=plt.figure(figsize=(14,9.25),facecolor=BG,dpi=152)
    text(fig,.035,.953,'步行主干复用  /  接入口多密才有用？',21,INK,True)
    text(fig,.965,.95,'布客区   ·   同一条 328 米主干   ·   两组各 12 段',11,MUTED,False,'right')
    box(fig,.035,.68,.93,.217,WHITE)
    sketch(fig,a,[.05,.695,.425,.14],'A 组     13 个支路站位',TEAL)
    sketch(fig,b,[.523,.695,.425,.14],'B 组     全部换点',WARM)
    text(fig,.95,.87,'深色线为主干，小圆点是每 20 米的入口，彩色数字为测试顺序。',9.8,MUTED,False,'right')
    box(fig,.035,.245,.53,.412,WHITE)
    box(fig,.578,.245,.387,.412,WHITE)
    text(fig,.052,.622,'固定整条街，改变接入口间距',14,INK,True)
    text(fig,.596,.622,'固定 20 米间距，改变覆盖长度',14,INK,True)
    text(fig,.052,.579,'间距',10,MUTED)
    text(fig,.171,.579,'A 组节省',10,TEAL,True)
    text(fig,.329,.579,'B 组节省',10,DARK,True)
    text(fig,.544,.579,'接入段数 A / B',10,MUTED,False,'right')
    for i,size in enumerate(('40','20','10','5')):
        y=.524-i*.059
        k='access'+size
        if size=='20':box(fig,.045,y-.026,.506,.052,'#edf7f4')
        text(fig,.052,y,size+' 米',11,INK,size=='20')
        bar(fig,.171,y,r[k]['percent_saved'],.115,TEAL)
        bar(fig,.329,y,t[k]['percent_saved'],.115,DARK)
        text(fig,.521,y,f"{r[k]['joins']} / {t[k]['joins']}",11,INK,True,'right')
    text(fig,.052,.282,'正值表示节省时间，负值表示更慢。接不上时回退普通规划，耗时计入。',9.7,MUTED)
    text(fig,.596,.579,'A 组覆盖率',10,MUTED)
    text(fig,.761,.579,'规划节省',10,MUTED)
    text(fig,.945,.579,'接入',10,MUTED,False,'right')
    for i,size in enumerate((25,50,75,90,100)):
        y=.529-i*.055
        z=r['coverage'+str(size)] if size<100 else r['access20']
        text(fig,.596,y,f'{size}%',11,INK)
        bar(fig,.758,y,z['percent_saved'],.12,TEAL)
        text(fig,.945,y,str(z['joins'])+'/12',10,INK,True,'right')
    for x in (.171,.329,.758):
        box(fig,x,.29 if x>.7 else .318,.0008,.256 if x>.7 else .228,GRID)
    text(fig,.038,.196,'同样是 20 米入口，结果取决于两端能否顺利接入',14,INK,True)
    aa=r['access20'];bb=t['access20']
    text(fig,.04,.146,
         f"A 组复用 {aa['reused_m']:.0f} 米，未接入的试算用时 {aa['fallback_ms']/1000:.2f} 秒。"
         f"B 组复用 {bb['reused_m']:.0f} 米，未接入的试算用时 {bb['fallback_ms']/1000:.2f} 秒。",11,INK)
    text(fig,.04,.098,'每种方案交错运行 3 轮。这里只比较 C++ 原生计算，含接入、整段静态校验和失败回退。精确模拟与独立验收另计。',10.3,MUTED)
    text(fig,.04,.056,'覆盖率指该街中部允许接入的长度比例。两组分别比较，不能直接推算全城提速。',10.3,MUTED)
    fig.savefig(destination)
    plt.close(fig)


if __name__=='__main__':
    plot(*map(Path,sys.argv[1:4]))
