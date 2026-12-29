"""Compact report for the frozen junction cohorts."""
from pathlib import Path
import sys
from junction import read
from plots import text, box, plt, INK, MUTED, DARK, TEAL, WHITE, BG, WARM, GRID


def table(fig,y,h,headline,side,rows):
    box(fig,.032,y,.936,h,WHITE)
    text(fig,.05,y+h-.046,headline,14,INK,True)
    text(fig,.95,y+h-.047,side,10.5,MUTED,False,"right")
    x=[.052,.321,.465,.578,.706,.834,.945]
    titles=["选路方式","复用段数","规划合计","规划节省","通行合计","车道内","明显降速"]
    for i,key in enumerate(titles):
        text(fig,x[i],y+h-.107,key,10.3,MUTED,True,"left" if i==0 else "right")
    for n,(label,row,bold) in enumerate(rows):
        py=y+h-.166-.052*n
        if bold:
            box(fig,.043,py-.023,.914,.046,'#e8f6f1')
        q=row['all']
        numbers=[label,f"{row['accepted']} / 96",f"{row['wall_ms']/1000:.2f} 秒",
                 f"{row['saved_pct']:.1f}%" if row['mode']!='direct' else "—",
                 f"{q['elapsed_s']:.2f} 秒",f"{q['lane_s']:.2f} 秒",f"{q['drops']} 次"]
        for i,value in enumerate(numbers):
            text(fig,x[i],py,value,11.3,TEAL if bold else INK,bold,"left" if i==0 else "right")


def chart(root):
    first=read(root/'static/summary.json')
    end=read(root/'crossing/summary.json')
    a,z=[{x['mode']:x for x in c['modes']} for c in (first,end)]
    assert len(first['all_verified'])==95 and len(end['all_verified'])==96
    fig=plt.figure(figsize=(14,10),dpi=160,facecolor=BG)
    text(fig,.034,.955,'三岔口该烘焙多少条转向曲线？',21,INK,True)
    text(fig,.965,.951,'4 个路口   /   96 段双向离线请求   /   PC 主城 V9',11,MUTED,False,"right")
    table(fig,.505,.394,'只改变路口分流方式','4 轮均值  ·  静态规划计 96 段，通行指标计共同通过的 95 段',[
        ('每次全程重算',a['direct'],False),('绿线，共用分叉点',a['hub'],False),
        ('优先烘焙 3 对',a['three'],False),('优先烘焙 6 对',a['six'],False),
        ('黄线，最多 12 对',a['all'],True)])
    table(fig,.179,.30,'计入实际回退与按需精确复核','3 轮均值  ·  每种方案全部 96 段均通过独立检查',[
        ('每次全程重算',z['direct'],False),('可提前 4 米分流',z['advance'],True),
        ('再限制斜穿车道',z['crossing'],False)])
    text(fig,.04,.133,'每条道路两侧各一个步行入口。三条道路两两相连，每对道路有 4 种左右侧组合，合计最多 12 对。',11.2,INK,True)
    text(fig,.04,.082,'上表用于比较几何。下表统一加入路线准入和失败回退，包含必要模拟的计算耗时。两组各有自己的重算基准。',10.4,MUTED)
    text(fig,.04,.039,'通行时间来自同一行走器回放。明显降速指中途由高速降至低速后恢复。车道按同层车道中心两侧各 2 米统计，不含动态车辆。',10.1,MUTED)
    fig.savefig(root/'comparison.png')
    plt.close(fig)


if __name__=='__main__':
    chart(Path(sys.argv[1]))
