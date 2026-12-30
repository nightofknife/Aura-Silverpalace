// Frozen city-wide layer. All coordinates use the same world space as R3.1.
function cityStudy(layer){
    const {sites,totals}=layer, byID=new Map(), groups=[], byRoute=new Map();
    const hue={2:'#6945ba',3:'#bf376f'}, red='#e86245', slate='#936125';
    const cityBox=extent.slice(), label=['','','中档','密档'];
    let mode=0, current=null, band=0, gap=false, mouths=false, misses=false, minor=false;
    let gapIndex=-1;
    const inView=(a,b)=>a[0]<=b[2]&&a[1]<=b[3]&&a[2]>=b[0]&&a[3]>=b[1];
    const atGrade=(s,z)=>z<s.lo?1:z<s.hi?2:3;
    const nearZone=(x,y)=>Object.entries(meta.zones).map(([name,[u,v]])=>[Math.hypot(u-x,v-y),name])
        .sort((a,b)=>a[0]-b[0])[0];
    const scope=s=>s.grade===3?'多层 · 密':'普通 · 中';
    const classify={linked:'已接入',road:'近车道',small:'零散地面',local:'短途接驳',gap:'待补连接'};
    const tools=$('blockStudy'), locators=$('trialSites'),floating=$('trialDensity'),stats=$('trialStats');
    tools.hidden=floating.hidden=false;
    document.querySelector('#brand span').textContent='步行路网';
    document.title='白银之城 · 全城二级主干道';
    $('query').placeholder='街区编号、区域、道路或坐标';
    $('coverageTools').hidden=true;
    floating.setAttribute('aria-label','二级路网显示');
    tools.querySelector('.heading').firstChild.nodeValue='二级主干道';
    $('trialOverview').onclick=home;
    $('trialOverview').textContent='全图';
    const showSite=s=>!!s.branches && (!mode||mode===s.grade);
    function create(q){
        const packed=q.line, line=[], path=new Path2D();
        let x=0,y=0,z=0;
        for(let k=0;k<packed.length;k+=3){
            x+=packed[k];y+=packed[k+1];z+=packed[k+2];
            line.push([x,y,z]);
            if(k)path.lineTo(x,y);else path.moveTo(x,y);
        }
        q.line=line;
        return {q,path,box:bounds(line)};
    }
    const actual=[];
    for(const site of sites){
        const [x,y,r,t]=site.box;
        const [dist,name]=nearZone((x+r)/2,(y+t)/2);
        site.zone=dist>41000?'城郊':name+'附近';
        site.lo=Math.round((site.heights[0]+.3*(site.heights[1]-site.heights[0]))/100)*100;
        site.hi=Math.round((site.heights[0]+.65*(site.heights[1]-site.heights[0]))/100)*100;
        byID.set(site.id,site);
        site.groups=[];
        for(const rec of site.paths){
            const lines=[rec.stem,...rec.turns].map(create);
            const group={site,rec,lines,path:new Path2D(),key:site.id+'-'+rec.id};
            for(const o of lines){
                group.path.addPath(o.path);
                actual.push(o.box.slice(0,2),o.box.slice(2));
            }
            group.box=bounds(lines.flatMap(o=>[o.box.slice(0,2),o.box.slice(2)]));
            groups.push(group);site.groups.push(group);byRoute.set(group.key,group);
        }
    }
    extent=bounds([cityBox.slice(0,2),cityBox.slice(2),...actual]);
    const ordered=sites.filter(s=>s.branches).sort((a,b)=>a.id-b.id);
    const holes=sites.filter(s=>s.kind==='gap').sort((a,b)=>(b.cells-b.covered)-(a.cells-a.covered));
    const nearby=sites.filter(s=>s.kind!=='linked'&&s.kind!=='gap');
    const countAt=g=>ordered.filter(s=>s.grade===g).length;
    const modes=['全部','仅一级','中档','密档'];
    floating.append(textNode('span','路网'));
    const choices=modes.map((v,i)=>{
        const btn=button(v,()=>switchMode(i));
        btn.dataset.mode=i;
        btn.title=['一级和二级路网','仅保留原有路网','一级与普通街区','一级与多层复杂街区'][i];
        floating.append(btn);return btn;
    });
    const heading=textNode('div','快速定位','heading');
    const chooser=textNode('select','');chooser.id='cityDistrict';
    chooser.setAttribute('aria-label','选择街区');
    chooser.add(new Option('按编号定位街区',''));
    for(const s of [...ordered,...holes,...nearby]){
        const title='街区 '+s.id+'  ·  '+s.zone+'  ·  '+(s.branches?label[s.grade]:classify[s.kind]);
        chooser.add(new Option(title,String(s.id)));
    }
    chooser.onchange=()=>{if(chooser.value)jump(byID.get(+chooser.value));else home()};
    const shortcuts=[];
    // Landmarks are only preview shortcuts. All routing is generated from the ground.
    for(const [title,id,x,y] of [['临河区 · 密巷',42,149800,30100],['布客区北 · 庭院',33,126000,101000],
                              ['首冠区 · 环廊',16,41500,97000],['西侧建筑群',1,15200,43400]]){
        const s=byID.get(id);
        if(!s?.branches||!inView(s.box,[x,y,x,y]))continue;
        const el=button('',()=>jump(s,false,[x,y]));
        el.append(textNode('b',s.grade===3?'密':'中',s.grade===3?'dense':''),textNode('span',title),textNode('small','#'+s.id));
        el.title='定位街区 '+s.id;
        shortcuts.push([el,s]);locators.append(el);
    }
    const nav=textNode('div','');nav.id='cityLocators';
    nav.append(button('主城区',()=>{overview();clearSelection();fit(cityBox,false,45)}),
        button('下一处待补',()=>{
            if(!holes.length)return;
            gapIndex=(gapIndex+1)%holes.length;jump(holes[gapIndex]);
        }));
    const extra=$('trialLayers'), decks=$('trialDecks');
    tools.append(stats,extra,decks,heading,locators,chooser,nav);
    const switches=[];
    function addKey(name,color,kind,n,tip,initial,fn){
        const row=textNode(fn?'label':'div','','layer'), sw=textNode('i','','swatch '+kind);
        sw.style.setProperty('--sw',color);row.title=tip;row.append(sw,textNode('span',name),textNode('small',format(n)));
        if(fn){
            const input=document.createElement('input');input.type='checkbox';input.checked=initial;
            input.setAttribute('aria-label',name);
            input.onchange=()=>{fn(input.checked);redraw()};row.append(input);
            switches.push(input);
        }
        extra.append(row);
        return row;
    }
    const medium=addKey('普通街区 · 中档',hue[2],'',countAt(2),'按接入路网的连通地块计数');
    const dense=addKey('多层街区 · 密档',hue[3],'',countAt(3),'同一平面位置存在一定面积的重叠可行走面');
    addKey('一级接入口','#455068','dot',totals.entrances,'按入口计数。放大后显示左右两个方向的切点。',false,v=>mouths=v);
    addKey('10 米覆盖缺口',red,'fill','','按地面路径距离高亮已烘焙街区内的缺口。',false,v=>gap=v);
    addKey('待补地块',slate,'dash',holes.length,'达到支路深度、仍未取得合格双向连接的地块。',false,v=>misses=v);
    addKey('短途及近车道地块','#668598','fill',nearby.length,'未单独铺设二级路的短途、零散地面和邻近车道的区域。仅标出距一级路超过 10 米的部分。',false,v=>minor=v);
    const levels=[];
    decks.append(textNode('span','标高'));
    for(const [i,name]of ['全部','低','中','高'].entries()){
        const el=button(name,()=>{band=i;clearSelection();refresh()});levels.push(el);decks.append(el);
    }
    function showTotal(heading,a,b,c,d){
        const pairs=textNode('div','','counts');
        for(const [value,unit,caption]of [[a,b,'二级通路'],[c,d,'含分流总长']]){
            const el=textNode('div','');el.append(textNode('b',value),textNode('span',unit),textNode('small',caption));pairs.append(el);
        }
        const name=textNode('div',heading,'current');
        if(current)name.append(button('清除定位',()=>{overview();clearSelection()}));
        stats.append(name,pairs);
    }
    function refresh(){
        choices.forEach((b,i)=>b.setAttribute('aria-pressed',String(i===mode)));
        for(const [b,s] of shortcuts)b.setAttribute('aria-pressed',String(s===current));
        medium.style.opacity=mode===1||mode===3 ? .45 : 1;
        dense.style.opacity=mode===1||mode===2 ? .45 : 1;
        chooser.value=current?String(current.id):'';
        decks.hidden=!current||current.grade!==3||!current.branches||mode===1;
        stats.replaceChildren();
        if(current){
            const s=current;
            showTotal('街区 '+s.id+' · '+(s.branches?scope(s):classify[s.kind]),format(s.branches),'条',format(Math.round(s.length/100)),'米');
            const sub=textNode('div','10 米内可接入','coverage');
            sub.title='原一级路网 '+s.before.coverage.toFixed(1)+'%。按半米分层网格测量，未计特殊通行。';
            sub.append(textNode('small',s.after.coverage.toFixed(1)+'%'));stats.append(sub);
            const range=['全部标高','低于 '+s.lo/100+' m',s.lo/100+' 至 '+s.hi/100+' m','至少 '+s.hi/100+' m'];
            levels.forEach((b,i)=>{b.title=range[i];b.setAttribute('aria-pressed',String(band===i))});
        }else{
            const items=ordered.filter(showSite);
            const n=items.reduce((v,s)=>v+s.branches,0),km=items.reduce((v,s)=>v+s.length/1e5,0);
            showTotal(mode===1?'原一级路网':items.length+' 个地块 · '+(mode?label[mode]:'全图'),format(n),'条',km.toFixed(1),'km');
        }
        redraw();
    }
    function overview(){current=null;band=0;refresh()}
    function reset(){mode=0;gap=mouths=misses=minor=false;for(const b of switches)b.checked=false;overview()}
    function switchMode(v){
        mode=v;clearSelection();
        if(current&&!showSite(current)){current=null;band=0}
        refresh();
    }
    function jump(s,instant=false,point=null){
        selectionMode(false);clearSelection();
        current=s;band=0;
        if(!showSite(s))mode=0;
        if(s.kind==='gap'){misses=true;switches[2].checked=true;gapIndex=holes.indexOf(s)}
        else if(!s.branches){minor=true;switches[3].checked=true}
        if(media.matches)togglePanel(true);
        for(const b of $('districts').children)b.classList.remove('active');
        refresh();
        if(point&&s.cells>100000)move(...point,Math.min(W/33000,H/25500),instant);
        else fit(s.box,instant,Math.min(74,H*.15,W*.13),.13);
    }
    function paint(box){
        const width=clamp(.53+scale*94,1.05,4.1);
        ctx.save();ctx.lineCap=ctx.lineJoin='round';
        if(gap||misses||minor){
            for(const s of sites){
                if(!inView(s.box,box))continue;
                if(s.kind==='linked'?(!gap||!showSite(s)):s.kind==='gap'?!misses:!minor)continue;
                if(!s.heat){
                    s.heat=new Path2D();
                    for(const [x,y,n] of s.gaps)s.heat.rect((x-.127)*50,(y-.083)*50,n*50,50);
                }
                ctx.globalAlpha=.44;ctx.fillStyle=s.branches?red:s.kind==='gap'?'#d59426':'#668598';ctx.fill(s.heat);
                if(s.kind==='gap'){
                    const [x,y,r,t]=s.box;
                    ctx.globalAlpha=.85;ctx.strokeStyle=slate;ctx.lineWidth=1.4/scale;
                    if(scale>.014){
                        ctx.setLineDash([5/scale,4/scale]);ctx.strokeRect(x-85,y-85,r-x+170,t-y+170);ctx.setLineDash([]);
                    }else{
                        ctx.beginPath();ctx.arc((x+r)/2,(y+t)/2,3.6/scale,0,7);ctx.fill();ctx.stroke();
                    }
                }
            }
        }
        ctx.globalAlpha=1;
        const active=groups.filter(g=>showSite(g.site)&&inView(g.box,box));
        if(scale>=.013)for(const g of active)drawPath(ctx,g.path,'#fff',width+1.55);
        for(const g of active){
            const color=hue[g.site.grade];
            if(band&&g.site===current){
                ctx.globalAlpha=.15;drawPath(ctx,g.path,color,width);ctx.globalAlpha=1;
                for(const o of g.lines){
                    if(!o.split){
                        const p=o.q.line;o.split=[null,new Path2D(),new Path2D(),new Path2D()];
                        for(let i=1;i<p.length;i++){
                            const a=p[i-1],b=p[i],d=atGrade(g.site,(a[2]+b[2])*.5);
                            o.split[d].moveTo(a[0],a[1]);o.split[d].lineTo(b[0],b[1]);
                        }
                    }
                    drawPath(ctx,o.split[band],color,width);
                }
            }else drawPath(ctx,g.path,color,width);
        }
        if(mouths&&scale>.008){
            for(const g of active)for(const o of g.lines){
                if(o.q.tie?.edge==null)continue;
                const [x,y,z]=o.q.line.at(-1);
                if(band&&current===g.site&&atGrade(g.site,z)!==band)continue;
                ctx.beginPath();ctx.arc(x,y,clamp(width+.6,2.2,4.8)/scale,0,Math.PI*2);
                ctx.fillStyle='#fff';ctx.fill();ctx.strokeStyle=hue[g.site.grade];ctx.lineWidth=1.6/scale;ctx.stroke();
            }
        }
        if(selection?.block){
            const {group:g}=selection.block;
            drawPath(ctx,g.path,'#fff',width+5);drawPath(ctx,g.path,'#273763',width+2.2);
        }
        ctx.restore();
    }
    function result(g,o,x,y,z){
        return {title:'街区 '+g.site.id+' · '+g.rec.id,x,y,z,block:{group:g,obj:o}};
    }
    function hit(x,y){
        if(mode===1)return;
        let radius=Math.min(380,7/scale),best=null;
        const zone=[x-radius,y-radius,x+radius,y+radius];
        for(const g of groups){
            if(!showSite(g.site)||!inView(g.box,zone))continue;
            for(const o of g.lines){
                if(!inView(o.box,zone))continue;
                const p=o.q.line;
                for(let j=1;j<p.length;j++){
                    const [a,b,z]=p[j-1],dx=p[j][0]-a,dy=p[j][1]-b;
                    const t=clamp(((x-a)*dx+(y-b)*dy)/(dx*dx+dy*dy||1),0,1);
                    const u=a+t*dx,v=b+t*dy,h=z+(p[j][2]-z)*t,dist=Math.hypot(u-x,v-y);
                    if(dist>=radius||(band&&current===g.site&&atGrade(g.site,h)!==band))continue;
                    radius=dist;best=result(g,o,u,v,h);
                }
            }
        }
        return best;
    }
    function details({group:g,obj}){
        const s=g.site,t=obj.q.tie;
        if(s!==current){current=s;band=0;refresh()}
        return [['烘焙密度',scope(s)],['通路类型',g.rec.through?'两端接通':'末端支路'],
            ['连接位置',!t?'二级中心线':t.edge!=null?'一级边 '+t.edge:'二级 '+t.host],
            ['含转向长度',meters(g.lines.reduce((a,o)=>a+o.q.length,0))],
            ['所选段额外净空',obj.q.clearance.toFixed(1)+' cm'],
            ['所选段最小半径',obj.q.radius>=999990?'直线':meters(obj.q.radius)],['静态校验','双向通过']];
    }
    function pick(x,y){
        if(!misses&&!minor)return false;
        const s=sites.find(s=>{
            if(s.branches||(s.kind==='gap'?!misses:!minor))return false;
            const [l,b,r,t]=s.box;
            if(scale<.014)return s.kind==='gap'&&Math.hypot((l+r)/2-x,(b+t)/2-y)*scale<7;
            if(!inView(s.box,[x,y,x,y])||!s.heat)return false;
            const col=Math.floor(x/50+.127),row=Math.floor(y/50+.083);
            return s.gaps.some(([a,b,n])=>b===row&&a<=col&&col<a+n);
        });
        if(s){jump(s);return true}
        return false;
    }
    function focusRoute(g){
        jump(g.site,true);
        const o=g.lines[0],xyz=o.q.line[Math.floor(o.q.line.length/2)];
        fit(g.box,false,95,.14);inspect(result(g,o,...xyz));
    }
    function search(q,add){
        const match=q.match(/^(?:街区|地块|区块|b)\s*#?(\d+)(?:[\s-]*b(\d+))?$/);
        if(!match)return;
        const s=byID.get(+match[1]);if(!s)return;
        const g=byRoute.get(s.id+'-B'+match[2]);
        if(g)add('街区 '+s.id+' · '+g.rec.id,'二级通路',()=>focusRoute(g));
        add('街区 '+s.id+' · '+s.zone,s.branches?scope(s):classify[s.kind],()=>jump(s));
    }
    function open(hash){
        const m=hash.match(/^#block=(\d+)(?:-B(\d+))?$/i);
        if(!m)return;
        const s=byID.get(+m[1]),g=byRoute.get(+m[1]+'-B'+m[2]);
        if(g)focusRoute(g);else if(s)jump(s,true);
    }
    $('notes').prepend(textNode('p','全城二级主干道 · 中档用于普通街区，密档用于有实际上下层重叠的复杂街区。颜色按采用的密度区分。'),
        textNode('p','紫色为中档，玫红为密档。点击通路可查到所属地块和连接。搜索“街区 16”或“街区 16-B2”定位。街区编号是本次烘焙的连通地块编号。'),
        textNode('p','接入点按出口计数，放大后展示左右两个切点。通路长度包含各自的转向，正反向只计一次。地名只供方位参考。'),
        textNode('p','10 米覆盖缺口以分层地面网格测距。橙框标出未取得合格连接的地块，贴近车道和零散小面另列。楼层投影可能重叠，标高筛选仅改变曲线显示。'));
    refresh();
    return {overview,unfocus:overview,paint,hit,pick,details,search,open,reset,
        snapshot:()=>({sha256:meta.city,region:current?.id,mode:modes[mode]})};
}
