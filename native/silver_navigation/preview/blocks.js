// Geometry and coverage are frozen offline. This view never runs a route search.
function blockStudy(){
    const {sites}=meta.blocks, mode=['原图','疏','中','密'];
    const purple='#7341c2', rose='#e55342', bright='#d44082';
    let current=0,grade=2,deck=0,extra=false,blind=false,dots=true;
    const groups=[],switches=[];
    $('blockStudy').hidden=$('trialDensity').hidden=false;
    document.querySelector('#brand span').textContent='二级主干道';
    document.title='白银之城 · 二级主干道试烘焙';
    visible.label=defaults.label=false;
    $('trialDensity').append(textNode('span','路网密度'));
    const opts=['隐藏二级通路','贯通优先','补齐主要支路','补充深巷与次要分流'];
    const labels=mode.map((name,i)=>{
        const b=button(name,()=>change(i));
        b.title=opts[i];$('trialDensity').append(b);return b;
    });
    const deckButtons=[];
    function band(site,z){
        if(!site.overlap)return 0;
        return z<site.low?1:z<site.high?2:3;
    }
    function addPath(parent,q,turn){
        const p=q.line, path=new Path2D(), split=[];
        path.moveTo(p[0][0],p[0][1]);
        let last=-1;
        for(let j=1;j<p.length;j++){
            const a=p[j-1],b=p[j],level=band(parent.site,(a[2]+b[2])/2);
            path.lineTo(b[0],b[1]);
            if(!split[level])split[level]=new Path2D();
            if(last!==level)split[level].moveTo(a[0],a[1]);
            split[level].lineTo(b[0],b[1]);
            last=level;
        }
        parent.lines.push({q,turn,path,split,box:bounds(p)});
    }
    const areas=sites.map((s,i)=>{
        const choose=button('',()=>jump(i));
        choose.append(textNode('b','0'+(i+1)),textNode('span',s.name),textNode('small',s.zone));
        $('trialSites').append(choose);
        const [lo,hi]=s.heights;
        s.low=Math.round((lo+.27*(hi-lo))/100)*100;
        s.high=Math.round((lo+.63*(hi-lo))/100)*100;
        s.shades=s.gaps.map(gap=>{
            const layer=new Path2D(),u=s.sampleStep;
            for(const [x,y,n]of gap)layer.rect((x-.127)*u,(y-.083)*u,n*u,u);
            return layer;
        });
        for(const rec of s.paths){
            const parent={rec,site:s,lines:[],idx:i};
            addPath(parent,rec.stem,false);
            for(const q of rec.turns)addPath(parent,q,true);
            groups.push(parent);
        }
        return choose;
    });
    const filters=[
        ['一级接入口','dot',purple,true,v=>dots=v,'空心圆标在一级路与二级路实际相接的位置。每个入口通常有两个方向。'],
        ['突出本档新增','',bright,false,v=>extra=v,'粉色表示相对上一档新增加的曲线。'],
        ['距路网超过 10 米','fill','#f2a398',false,v=>blind=v,'按半米采样网格上的可通行距离估算。同一平面位置有一层未覆盖就标记。']
    ];
    for(const [label,shape,color,initial,fn,tip] of filters){
        const el=textNode('label','','layer'),swatch=textNode('i','','swatch '+shape);
        el.title=tip;swatch.style.setProperty('--sw',color);
        const input=document.createElement('input');input.type='checkbox';input.checked=initial;
        input.setAttribute('aria-label',label);input.onchange=()=>{fn(input.checked);redraw()};
        el.append(swatch,textNode('span',label),input);
        $('trialLayers').append(el);switches.push(input);
    }
    const key=textNode('div','','layer'), swatch=textNode('i','','swatch');
    swatch.style.setProperty('--sw',purple);key.append(swatch,textNode('span','二级通路'),textNode('small',''));
    key.title='同一条曲线双向共用，长度含所有分流与转向。';
    $('trialLayers').prepend(key);
    $('trialDecks').append(textNode('span','标高'));
    for(const [i,text]of ['全部','低','中','高'].entries()){
        const el=button(text,()=>{deck=i;clearSelection();refresh()});
        deckButtons.push(el);$('trialDecks').append(el);
    }
    function refresh(){
        areas.forEach((b,i)=>b.setAttribute('aria-pressed',String(i===current)));
        labels.forEach((b,i)=>b.setAttribute('aria-pressed',String(i===grade)));
        switches[0].disabled=switches[1].disabled=!grade;
        const s=sites[current],stats=$('trialStats');
        stats.replaceChildren();
        if(s){
            const t=s.levels[grade];
            stats.title='从样区内 '+format(s.cells)+' 个地面采样点出发，沿同层可通行网格到一级或二级道路不超过 10 米的比例。';
            const headline=textNode('div','10 米内可接入');
            headline.append(textNode('b',t.coverage.toFixed(1)+'%'));
            const bar=textNode('div','','track'),fill=textNode('i','');
            fill.style.width=t.coverage+'%';bar.append(fill);
            const total=textNode('div','');
            total.append(textNode('small',t.branches+' 条通路 · '+t.entrances+' 个入口'),textNode('small',Math.round(t.length/100)+' 米'));
            stats.append(headline,bar,total);
        }else stats.append(textNode('p','选择街区查看各档路网覆盖率。'));
        key.lastElementChild.textContent=grade?['','疏 · 贯通','中 · 支路','密 · 加密'][grade]:'已隐藏';
        $('trialDecks').hidden=!s?.overlap || !grade;
        if(s?.overlap){
            const ranges=['所有标高','低于 '+s.low/100+' m',s.low/100+' 至 '+s.high/100+' m','不低于 '+s.high/100+' m'];
            deckButtons.forEach((b,i)=>{
                b.title=ranges[i];b.setAttribute('aria-pressed',String(deck===i));
                b.textContent=deck===i&&i?ranges[i]:['全部','低','中','高'][i];
            });
        }
        redraw();
    }
    function change(i){
        grade=i;clearSelection();refresh();
    }
    function jump(i,instant=false){
        current=i;deck=0;selectionMode(false);clearSelection();
        for(const b of $('districts').children)b.classList.remove('active');
        if(media.matches)togglePanel(true);
        refresh();
        fit(sites[i].box,instant,Math.min(83,H*.16,W*.14));
    }
    function overview(){current=-1;deck=0;refresh()}
    function open(hash){
        const m=hash.match(/^#block=([123])(?:&density=([0-3]))?$/);
        if(m)grade=Number(m[2]??2);
        if(!hash||m)jump(m?Number(m[1])-1:0,true);
    }
    function reset(){
        switches.forEach((el,i)=>{el.checked=filters[i][3];filters[i][4](el.checked)});
        grade=2;deck=0;refresh();
    }
    $('trialOverview').onclick=home;
    function intersects(a,b){return a[0]<=b[2]&&a[1]<=b[3]&&a[2]>=b[0]&&a[3]>=b[1]}
    function paint(box){
        const width=clamp(1+scale*82,1.65,4.2);
        ctx.save();ctx.lineJoin=ctx.lineCap='round';
        if(blind){
            ctx.fillStyle=rose;ctx.globalAlpha=.4;
            for(const s of sites)if(intersects(s.box,box))ctx.fill(s.shades[grade]);
            ctx.globalAlpha=1;
        }
        const active=groups.filter(g=>g.rec.level<=grade && intersects(g.site.box,box));
        for(const pass of [0,1]){
            for(const g of active){
                const tint=extra&&g.rec.level===grade?bright:purple;
                ctx.globalAlpha=pass && extra && g.rec.level<grade ? .43 : 1;
                for(const obj of g.lines){
                    const mask=deck&&current===g.idx;
                    if(!pass)drawPath(ctx,obj.path,'#fff',width+1.8);
                    else if(mask){
                        ctx.globalAlpha=.16;drawPath(ctx,obj.path,purple,width);
                        ctx.globalAlpha=1;if(obj.split[deck])drawPath(ctx,obj.split[deck],tint,width);
                    }else drawPath(ctx,obj.path,tint,width);
                }
            }
        }
        ctx.globalAlpha=1;
        if(dots&&scale>.011){
            for(const g of active)for(const {q} of g.lines){
                if(!q.tie||q.tie.edge==null)continue;
                const [x,y,z]=q.line[q.line.length-1];
                if(deck&&current===g.idx&&band(g.site,z)!==deck)continue;
                ctx.beginPath();ctx.arc(x,y,clamp(width+.6,2.5,4.7)/scale,0,Math.PI*2);
                ctx.fillStyle='#fff';ctx.fill();ctx.strokeStyle=purple;ctx.lineWidth=1.9/scale;ctx.stroke();
            }
        }
        if(selection?.block){
            const g=selection.block.group;
            for(const o of g.lines)drawPath(ctx,o.path,'#fff',width+4.5);
            for(const o of g.lines)drawPath(ctx,o.path,'#c22d75',width+1.5);
        }
        if(scale<.014){
            atScreen(ctx);
            for(const [i,s]of sites.entries()){
                const [x,y,r,t]=s.box,u=screenX((r+x)/2),v=screenY((t+y)/2);
                ctx.fillStyle='#392362';ctx.beginPath();ctx.roundRect(u-44,v-14,88,28,7);ctx.fill();
                ctx.fillStyle='white';ctx.textAlign='center';ctx.textBaseline='middle';
                ctx.font='600 12px "Microsoft YaHei UI",sans-serif';ctx.fillText((i+1)+'  '+s.name,u,v);
            }
        }
        ctx.restore();
    }
    function hit(x,y){
        if(scale<.014||!grade)return null;
        let limit=8/scale, found=null;
        const box=[x-limit,y-limit,x+limit,y+limit];
        for(const g of groups){
            if(g.rec.level>grade||!intersects(g.site.box,box))continue;
            for(const obj of g.lines){
                if(!intersects(obj.box,box))continue;
                const p=obj.q.line;
                for(let j=1;j<p.length;j++){
                    const [a,b,z]=p[j-1],dx=p[j][0]-a,dy=p[j][1]-b;
                    const t=clamp(((x-a)*dx+(y-b)*dy)/(dx*dx+dy*dy||1),0,1);
                    const u=a+dx*t,v=b+dy*t,h=z+(p[j][2]-z)*t,d=Math.hypot(u-x,v-y);
                    if(d>limit||(deck&&current===g.idx&&band(g.site,h)!==deck))continue;
                    limit=d;found={x:u,y:v,z:h,title:g.site.name+' · '+g.rec.id,block:{group:g,obj}};
                }
            }
        }
        return found;
    }
    function details({group:g,obj}){
        const q=obj.q,all=g.lines.map(o=>o.q);
        const joins=g.rec.turns.filter(t=>t.tie.edge!=null).length/2;
        return [['路网',g.site.zone+' · '+mode[g.rec.level]+'档起'],
            ['连接类型',g.rec.through?'两端接通':'末端支路'],
            ['一级接入口',joins+' 个'],['含转向总长',meters(all.reduce((s,t)=>s+t.length,0))],
            ['选中部分',!obj.turn?'通路中心线':q.tie.edge!=null?'接一级边 '+q.tie.edge:'接二级 '+q.tie.host],
            ['该段净空',q.clearance.toFixed(1)+' cm'],['该段最小半径',q.radius>=999990?'直线':meters(q.radius)],
            ['静态地面检查','双向通过']];
    }
    function pick(x,y){
        if(scale>=.014)return false;
        const i=sites.findIndex(s=>Math.abs((s.box[0]+s.box[2])/2-x)*scale<45&&Math.abs((s.box[1]+s.box[3])/2-y)*scale<15);
        if(i<0)return false;
        jump(i);return true;
    }
    $('notes').prepend(textNode('p','试烘焙只覆盖三个样区。紫线表示二级通路，空心圆表示并入一级步道的切点。点选曲线可查看编号与标高。'),
        textNode('p','覆盖率按样区内距一级主干超过 4.2 米的连通核心采样，间距 50 厘米，按实际可通行网格估算到路网的距离。红色表示至少一层超过 10 米。标高筛选只淡化曲线，统计仍含各层。'));
    refresh();
    return {paint,hit,pick,details,overview,open,reset,snapshot:()=>({sha256:meta.block_sha,site:sites[current]?.name,mode:mode[grade]})};
}
