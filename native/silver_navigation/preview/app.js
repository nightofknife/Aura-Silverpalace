'use strict';
// The page is self-contained: all distances, point data and graph records use game centimetres.
const $ = id => document.getElementById(id);
const meta = JSON.parse($('meta').textContent);
let study=null;
$('edition').textContent=meta.edition;
document.title+=' '+meta.edition;
const format = n => n.toLocaleString('en-US');
const clamp = (n,a,b) => Math.min(b, Math.max(a,n));
const meters = n => (n/100).toFixed(2)+' m';
const icon = name => '<svg><use href="#'+name+'"/></svg>';
const canvas = $('map'), overlay = $('ink');
const ctx = canvas.getContext('2d',{alpha:false}), ink = overlay.getContext('2d');
const widthLimit = 0.55;
const media = matchMedia('(max-width:780px)');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const colors = {main:'#007a6b', turn:'#c87000', cross:'#4b78bb', tight:'#c83c52',
    access:'#698390', plaza:'#91a0ad', gap:'#8656ce', focus:'#5f30ba'};
const visible = {main:true,turn:true,cross:true,tight:false,access:false,plaza:false,
    land:true,other:false,blocks:!!meta.buildings,lanes:true,label:true,pins:false,gap:false,prior:false};
const defaults = {...visible};
const layerOf = ['main','turn','turn','cross','plaza','access'];
const kinds = ['沿街步道','路口转向','提前分流','横穿连接','广场连接','路外接驳'];
const tiles=[], backbone=[], hints=[], roadList=new Map(), roadByPair=new Map(), edgeByPair=new Map();
const items = {main:[],turn:[],cross:[],tight:[],access:[],plaza:[]};
const cache = {}, priorTurns = new Path2D();
let W=0,H=0,dpr=1,minScale=0,scale=0,cx=0,cy=0,animation=0,redrawTicket=0;
let nodes, edges, stats, knots, lanes, relief, extent, allBounds;
let ready=false, boxMode=false, pointer=null, hover=-1, selection=null, selectedRoad=null, cursor=null;
let timer, currentResults=[], focusIndex=-1;
const watchKey='silver-street-marks/'+meta.revision;
let marks=[];
const worldX = x => cx+(x-W/2)/scale;
const worldY = y => cy-(y-H/2)/scale;
const screenX = x => W/2+(x-cx)*scale;
const screenY = y => H/2-(y-cy)*scale;
function atWorld(context) {
    context.setTransform(dpr*scale,0,0,-dpr*scale,dpr*screenX(0),dpr*screenY(0));
}
function atScreen(context) { context.setTransform(dpr,0,0,dpr,0,0); }
function bounds(points) {
    const result=[Infinity,Infinity,-Infinity,-Infinity];
    for(const p of points){
        result[0]=Math.min(result[0],p[0]);result[1]=Math.min(result[1],p[1]);
        result[2]=Math.max(result[2],p[0]);result[3]=Math.max(result[3],p[1]);
    }
    return result;
}
function showStatus(s,ms=2300) {
    clearTimeout(timer); $('status').textContent=s; $('status').hidden=!s;
    if(ms) timer=setTimeout(()=>{$('status').hidden=true},ms);
}
function loadBytes(key){
    const el=$(key), raw=atob(el.textContent.trim()), out=new Uint8Array(raw.length);
    for(let i=0;i<raw.length;++i) out[i]=raw.charCodeAt(i);
    el.remove();
    return out;
}
function inflate(key){
    const stream=new Blob([loadBytes(key)]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).arrayBuffer();
}
function unpackGround(buf){
    const dv=new DataView(buf);
    const count=dv.getUint32(0,true);let offset=8, total=0;
    for(let i=0;i<count;i++){
        const id=dv.getUint32(offset,true), nv=dv.getUint32(offset+4,true), n=dv.getUint32(offset+8,true);
        const x=dv.getInt32(offset+12,true),y=dv.getInt32(offset+16,true),z=dv.getInt32(offset+20,true);
        offset+=24;
        const p=new Uint16Array(buf,offset,3*nv);offset+=6*nv;
        const poly=new Uint16Array(buf,offset,n*6);offset+=12*n;
        const bits=new Uint8Array(buf,offset,Math.ceil(n/8));offset+=bits.length;offset+=offset%2;
        let right=0,top=0;
        for(let j=0;j<p.length;j+=3){right=Math.max(right,p[j]);top=Math.max(top,p[j+1])}
        tiles.push({id,n,x,y,z,p,poly,bits,right:x+right,top:y+top,paths:{}});
        total+=n;
    }
    if(offset!==buf.byteLength||total!==meta.polys||count!==meta.tiles) throw Error('地面索引不完整');
}
const nodePoint = id => [nodes[id*3],nodes[id*3+1],nodes[id*3+2]];
const type = i => edges[6*i+4];
const code = (a,b) => a*meta.nodes+b;
function traceEdge(i,path){
    const at=6*i, start=3*edges[at], end=3*edges[at+1];
    const first=3*edges[at+2], stop=first+3*edges[at+3];
    path.moveTo(nodes[start],nodes[start+1]);
    for(let j=first;j<stop;j+=3)path.lineTo(knots[j],knots[j+1]);
    path.lineTo(nodes[end],nodes[end+1]);
}
function unpackRoads(buf) {
    let offset=0;
    function take(kind,count){
        const a=new kind(buf,offset,count);offset+=a.byteLength;return a;
    }
    nodes=take(Int32Array,meta.nodes*3);edges=take(Uint32Array,meta.arcs*6);
    stats=take(Float32Array,meta.arcs*4);knots=take(Int32Array,meta.interior_knots*3);
    lanes=take(Int32Array,meta.lanes*6);
    if(offset!==buf.byteLength) throw Error('主干索引不完整');
    for(const [road,side,ids,strip] of meta.sides){
        if(!roadList.has(road)) roadList.set(road,{points:[],ids:new Set(),strips:new Set()});
        const r=roadList.get(road);
        r.strips.add(strip);
        for(let j=0;j<ids.length;j++){
            const a=ids[j],b=ids[j+1];
            r.points.push(nodePoint(a));
            if(j===ids.length-1) continue;
            for(const k of [code(a,b),code(b,a)]){
                if(!roadByPair.has(k)) roadByPair.set(k,[]);
                roadByPair.get(k).push([road,side,strip]);
            }
        }
    }
    for(let i=0;i<meta.arcs;i++){
        const a=edges[6*i], b=edges[6*i+1], k=type(i);
        items[layerOf[k]].push(i);
        if(k<4) {
            const key=code(a,b);
            edgeByPair.set(key,i);
            if(k<3){
                backbone.push(i);
                if(stats[i*4+1]<56.7)items.tight.push(i);
                for(const [name]of roadByPair.get(key)||[]) roadList.get(name).ids.add(i);
            }
        }
    }
    const base=Array.from(new Set(backbone.map(i=>edges[i*6])),nodePoint);
    extent=bounds(base);
    const [lo,hi]=meta.extent;
    allBounds=[lo[0],lo[1],hi[0],hi[1]];
    cache.motor=pathGroups(Array.from({length:meta.lanes},(_,i)=>6*i),true);
    for(const key in items)cache[key]=pathGroups(items[key]);
    if(backbone.length!==meta.arc_counts.slice(0,3).reduce((a,b)=>a+b,0)||
       items.tight.length!==meta.narrow_arcs) throw Error('主干边数量不一致');
}
function tilePath(t,linked){
    if(t.paths[linked])return t.paths[linked];
    const path=new Path2D(),{p,poly,x,y}=t;
    for(let f=0;f<t.n;f++){
        if(((t.bits[f>>3]>>(f&7))&1)!==linked)continue;
        const start=6*f;
        let k=3*poly[start];path.moveTo(x+p[k],y+p[k+1]);
        for(let j=start+1;j<start+6 && poly[j]!==65535;j++){
            k=3*poly[j];path.lineTo(x+p[k],y+p[k+1]);
        }
        path.closePath();
    }
    return t.paths[linked]=path;
}
function land(context,linked,color,box){
    const [l,b,r,u]=box;
    context.fillStyle=color;
    for(const t of tiles){
        if(t.x>r||t.y>u||t.right<l||t.top<b)continue;
        context.fill(tilePath(t,linked));
    }
}
// Hit testing retains coincident XY surfaces; heights interpolate display vertices only.
function levels(x,y){
    const out=[];
    for(const t of tiles){
        if(x<t.x||x>t.right||y<t.y||y>t.top)continue;
        const {p,poly}=t;
        for(let i=0;i<t.n;i++){
            const a=3*poly[i*6],qx=x-t.x-p[a],qy=y-t.y-p[a+1];
            let b=3*poly[i*6+1];
            for(let j=i*6+2;j<i*6+6&&poly[j]!==65535;j++){
                const c=3*poly[j],bx=p[b]-p[a], by=p[b+1]-p[a+1],dx=p[c]-p[a],dy=p[c+1]-p[a+1];
                const det=bx*dy-by*dx, u=(qx*dy-qy*dx)/det,v=(qy*bx-qx*by)/det;
                if(det && u>=-1e-7 && v>=-1e-7 && u+v<=1.0000001){
                    const z=t.z+p[a+2]+u*(p[b+2]-p[a+2])+v*(p[c+2]-p[a+2]);
                    out.push({id:t.id+i,z:Math.round(z),linked:!!(t.bits[i>>3]&(1<<(i&7)))});
                    break;
                }
                b=c;
            }
        }
    }
    out.sort((a,b)=>(b.linked-a.linked)||(b.z-a.z));
    return out.filter((a,i)=>!out.slice(0,i).some(q=>Math.abs(a.z-q.z)<5&&a.linked===q.linked));
}
function nearEdge(x,y,limit,onlyMain=false){
    let best=null, sq=limit*limit;
    function check(i){
        const off=i*6,s=3*edges[off],e=3*edges[off+1],first=3*edges[off+2],stop=first+3*edges[off+3];
        let ax=nodes[s],ay=nodes[s+1],az=nodes[s+2];
        const reach=stats[4*i]+limit+3;
        if(Math.abs(ax-x)>reach||Math.abs(ay-y)>reach)return;
        for(let j=first;j<=stop;j+=3){
            const bx=j===stop?nodes[e]:knots[j],by=j===stop?nodes[e+1]:knots[j+1],bz=j===stop?nodes[e+2]:knots[j+2];
            const dx=bx-ax,dy=by-ay;
            const t=clamp(((x-ax)*dx+(y-ay)*dy)/(dx*dx+dy*dy||1),0,1);
            const px=ax+t*dx,py=ay+t*dy,ds=(px-x)**2+(py-y)**2;
            if(ds<sq){sq=ds;best={i,x:px,y:py,z:az+t*(bz-az),d:Math.sqrt(ds)}}
            ax=bx;ay=by;az=bz;
        }
    }
    if(onlyMain) { for(const i of backbone)check(i); }
    else for(const key of ['main','turn','cross','tight','access','plaza']){
        if(!visible[key]||(key==='tight'&&visible.main&&visible.turn))continue;
        if((key==='access'||key==='plaza')&&scale<.018)continue;
        for(const i of items[key])check(i);
    }
    return best;
}


// Keep the static city on its own canvas; picking or editing a box repaints only the foreground.
// Group paths by neighbourhood. Clip on the entire curve, not just its endpoints.
function pathGroups(ids, motor=false){
    const groups=new Map();
    for(const i of ids){
        let x,y,reach;
        if(motor){
            x=lanes[i];y=lanes[i+1];
            reach=Math.hypot(lanes[i+3]-x,lanes[i+4]-y);
        }else{
            const a=edges[i*6],b=edges[i*6+1];
            // Shared backbone geometry and straight crossings only need one stroke.
            const rev=edgeByPair.get(code(b,a));
            if(a>b && rev!=null && (type(i)<3 || (type(i)===3&&type(rev)===3)))continue;
            x=nodes[3*a];y=nodes[3*a+1];reach=stats[i*4]+4;
        }
        const bin=Math.floor(x/5500)*1024+Math.floor(y/5500);
        let group=groups.get(bin);
        if(!group){group={path:new Path2D(),l:x,r:x,b:y,t:y};groups.set(bin,group)}
        group.l=Math.min(group.l,x-reach);group.r=Math.max(group.r,x+reach);
        group.b=Math.min(group.b,y-reach);group.t=Math.max(group.t,y+reach);
        if(motor){group.path.moveTo(x,y);group.path.lineTo(lanes[i+3],lanes[i+4])}
        else traceEdge(i,group.path);
    }
    return Array.from(groups.values());
}
function drawPath(c,path,color,width){
    c.strokeStyle=color;c.lineWidth=width/scale;c.lineCap=c.lineJoin='round';c.stroke(path);
}
function paintPaths(c,key,box,color,width,dash=[],alpha=1){
    c.lineWidth=width;c.lineCap=c.lineJoin='round';c.strokeStyle=color;c.setLineDash(dash);c.globalAlpha=alpha;
    const [l,b,r,t]=box;
    // Composite translucent segments together, so overlapping caps stay one shade.
    const merged=alpha<1?new Path2D():null;
    for(const g of cache[key])if(g.r+width>=l&&g.l-width<=r&&g.t+width>=b&&g.b-width<=t){
        if(merged)merged.addPath(g.path);else c.stroke(g.path);
    }
    if(merged)c.stroke(merged);
    c.setLineDash([]);c.globalAlpha=1;
}
const mask=document.createElement('canvas'), overview=document.createElement('canvas');
const baseColor='#e3e9e9', density=.0105;
let atlasKey='';
function paintBase(c,box,s){
    const [l,b,r,t]=box;
    if(visible.blocks && relief){
        const [x0,y0,x1,y1]=meta.buildings.box,dx=x1-x0,dy=y1-y0;
        const x=Math.max(x0,l),y=Math.max(y0,b),w=Math.min(x1,r)-x,h=Math.min(y1,t)-y;
        if(w>0 && h>0){
            const im=s<.012&&cache.blocks ? cache.blocks : relief;
            c.save();c.scale(1,-1);
            c.drawImage(im,(x-x0)*im.width/dx,(y1-y-h)*im.height/dy,w*im.width/dx,h*im.height/dy,x,-y-h,w,h);
            c.restore();
        }
    }
    if(visible.other)land(c,0,'#cde0e5',box);
    if(visible.land)land(c,1,'#fffef9',box);
    if(visible.lanes)paintPaths(c,'motor',box,'#9fb1bf',Math.max(.68/s,395),[],.42);
    if(visible.gap){
        if(mask.width!==c.canvas.width||mask.height!==c.canvas.height){
            mask.width=c.canvas.width;mask.height=c.canvas.height;
        }
        const m=mask.getContext('2d');
        m.resetTransform();m.clearRect(0,0,mask.width,mask.height);
        m.setTransform(c.getTransform());land(m,1,'#9667d2',box);
        m.globalCompositeOperation='destination-out';
        // One stroke per path keeps sharp intersections free of synthetic gaps.
        for(const key of ['main','turn'])paintPaths(m,key,box,'black',2*Number($('range').value)*100);
        m.globalCompositeOperation='source-over';
        c.save();c.resetTransform();c.globalAlpha=.54;c.drawImage(mask,0,0);c.restore();
    }
    if(visible.plaza)paintPaths(c,'plaza',box,colors.plaza,clamp(s*13,.5,1.5)/s,[],s<.018?.36:.74);
    if(visible.access)paintPaths(c,'access',box,colors.access,clamp(s*18,.75,2.3)/s,[],s<.018?.45:.7);
    const w=clamp(1.05+s*128,1.5,5.4),dash=(w>2.7?[6,5]:[2.6,2.9]).map(q=>q/s);
    for(const k of ['main','turn'])if(visible[k])paintPaths(c,k,box,'#fffefd',(w+1.65)/s);
    if(visible.cross)paintPaths(c,'cross',box,colors.cross,Math.max(1.1,w*.75)/s,dash,.92);
    for(const k of ['main','turn'])if(visible[k])paintPaths(c,k,box,colors[k],w/s);
    if(visible.tight){
        paintPaths(c,'tight',box,'#fff',(w+3.2)/s);
        paintPaths(c,'tight',box,colors.tight,(w+1.5)/s);
    }
}
function draw(){
    redrawTicket=0;
    if(!ready||W<1||H<1)return;
    atScreen(ctx);
    ctx.fillStyle=baseColor;ctx.fillRect(0,0,W,H);
    atWorld(ctx);
    const box=[worldX(0),worldY(H),worldX(W),worldY(0)];
    const w=clamp(1.05+scale*128,1.5,5.4);
    if(scale<.0105){
        // Low zoom: rasterize the whole fixed plan once. Panning needs one blit.
        const key=Object.keys(visible).filter(k=>k!=='pins'&&k!=='label'&&visible[k]).join(',')+$('range').value;
        const [l,b,r,t]=allBounds;
        if(key!==atlasKey){
            overview.width=Math.ceil((r-l)*density);overview.height=Math.ceil((t-b)*density);
            const c=overview.getContext('2d',{alpha:false});
            c.fillStyle=baseColor;c.fillRect(0,0,overview.width,overview.height);
            c.setTransform(density,0,0,-density,-l*density,t*density);
            paintBase(c,allBounds,.0051);
            atlasKey=key;
        }
        ctx.save();ctx.scale(1,-1);
        ctx.drawImage(overview,l,-t,overview.width/density,overview.height/density);ctx.restore();
    }else paintBase(ctx,box,scale);
    study?.paint(box);
    if(selectedRoad){
        drawPath(ctx,selectedRoad.path,'#fff',w+6);
        drawPath(ctx,selectedRoad.path,colors.focus,w+2.5);
    }
    if(visible.prior){
        ctx.save();ctx.setLineDash([6/scale,5/scale]);ctx.globalAlpha=.92;
        drawPath(ctx,priorTurns,'#fff',3.7);drawPath(ctx,priorTurns,'#773e82',2.2);
        ctx.restore();
    }
    atScreen(ctx);
    ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineJoin='round';
    if(visible.label){
        ctx.font='600 '+(scale<.0042?12:scale<.01?14:16)+'px "Microsoft YaHei UI",sans-serif';
        const used=[];
        for(const [name,[x,y]]of Object.entries(meta.zones)){
            const u=screenX(x),v=screenY(y);
            if(u<20||u>W-20||v<20||v>H-20||used.some(([a,b])=>Math.abs(a-u)<83&&Math.abs(b-v)<24))continue;
            used.push([u,v]);
            ctx.lineWidth=4.5;ctx.strokeStyle='#fffef9ee';ctx.fillStyle='#364a54';
            ctx.strokeText(name,u,v);ctx.fillText(name,u,v);
        }
    }
    if(visible.pins){
        for(const [id,,,x,y] of meta.pins){
            const u=screenX(x),v=screenY(y);if(u<-40||v<-10||u>W+40||v>H+10)continue;
            ctx.fillStyle='#214c87';ctx.strokeStyle='#fff';ctx.lineWidth=2.3;
            ctx.beginPath();ctx.moveTo(u,v-8);ctx.lineTo(u+6,v);ctx.lineTo(u,v+8);
            ctx.lineTo(u-6,v);ctx.closePath();ctx.fill();ctx.stroke();
            if(scale>.012){
                ctx.font='bold 12px Consolas,monospace';ctx.lineWidth=3.5;
                ctx.strokeText(id,u,v-17);ctx.fillText(id,u,v-17);
            }
        }
    }
    const len=[.25,.5,1,2,5,10,20,25,50,100,200,500,1000].filter(q=>q*100*scale<=Math.min(110,W*.23)).pop()||.25;
    $('ruler').firstElementChild.textContent=len+' m';
    $('ruler').lastElementChild.style.width=len*100*scale+'px';
    drawFront();
    readout();
}
function redraw(){if(!redrawTicket)redrawTicket=requestAnimationFrame(draw)}
function drawFront(){
    if(!ready)return;
    atScreen(ink);ink.clearRect(0,0,W,H);
    function dot(x,y,number){
        ink.fillStyle='#fff';ink.strokeStyle=colors.focus;ink.lineWidth=2.5;
        ink.beginPath();ink.arc(x,y,number?10:6,0,2*Math.PI);ink.fill();ink.stroke();
        if(number){ink.font='bold 11px "Segoe UI",sans-serif';ink.fillStyle=colors.focus;ink.textAlign='center';ink.textBaseline='middle';ink.fillText(number,x,y)}
    }
    function rect([x1,y1,x2,y2],emphasize){
        const x=screenX(x1),y=screenY(y2),dx=(x2-x1)*scale,dy=(y2-y1)*scale;
        ink.lineWidth=emphasize?2.4:1.7;ink.setLineDash(emphasize?[]:[6,3]);
        ink.fillStyle=emphasize?'#6e43bc27':'#7746b918';ink.strokeStyle=colors.focus;
        ink.fillRect(x,y,dx,dy);ink.strokeRect(x,y,dx,dy);ink.setLineDash([]);
    }
    marks.forEach((m,i)=>{
        if(m.box)rect(m.box,selection?.mark===m);
        dot(screenX(m.x),screenY(m.y),String(i+1));
    });
    for(const id of new Set([hover,selection?.edge])){
        if(id==null||id<0)continue;
        const path=new Path2D();traceEdge(id,path);atWorld(ink);
        drawPath(ink,path,'#fff',8);drawPath(ink,path,colors.focus,4.5);
        atScreen(ink);
    }
    if(selection&&!selection.mark){
        if(selection.box)rect(selection.box,true);
        dot(screenX(selection.x),screenY(selection.y));
    }
    if(pointer?.box)rect(boxAt(pointer.start,pointer.end),true);
}
function readout(){
    const [x,y]=cursor||[cx,cy];
    const level=levels(x,y)[0];
    $('pos').textContent='X '+Math.round(x)+'   Y '+Math.round(y)+'   Z '+(level?'≈'+level.z:'—');
}
function fit(box,instant=false,pad=40,maximum=widthLimit){
    const [a,b,c,d]=box;
    const r=Math.min(Math.max(W-2*pad,W*.7)/Math.max(c-a,1),Math.max(H-2*pad,H*.7)/Math.max(d-b,1),maximum);
    move((a+c)/2,(b+d)/2,r,instant);
}
function move(x,y,s,instant=false){
    cancelAnimationFrame(animation);
    const a=cx,b=cy,r=scale;
    x=clamp(x,allBounds[0],allBounds[2]);y=clamp(y,allBounds[1],allBounds[3]);
    s=clamp(s,minScale,widthLimit);
    if(reduced.matches||instant||!r){
        cx=x;cy=y;scale=s;redraw();return;
    }
    const t0=performance.now();
    const tick=t=>{
        const u=1-Math.pow(1-clamp((t-t0)/240,0,1),3);
        cx=a+u*(x-a);cy=b+u*(y-b);scale=r*Math.pow(s/r,u);
        redraw();
        if(u<1)animation=requestAnimationFrame(tick);
    };
    animation=requestAnimationFrame(tick);
}
function resize(){
    const r=$('stage').getBoundingClientRect();W=r.width;H=r.height;dpr=Math.min(devicePixelRatio||1,2);
    for(const c of [canvas,overlay]){c.width=Math.round(W*dpr);c.height=Math.round(H*dpr)}
    if(!ready)return;
    minScale=Math.min(W/(allBounds[2]-allBounds[0]),H/(allBounds[3]-allBounds[1]))*.86;
    if(!scale)fit(extent,true,39);
    else{scale=Math.max(scale,minScale);redraw()}
}
function zoomAt(x,y,factor){
    const s=clamp(scale*factor,minScale,widthLimit);
    move(worldX(x)-(x-W/2)/s,worldY(y)+(y-H/2)/s,s,true);
}
function togglePanel(hide){document.body.classList.toggle('folded',hide);$('toggle').setAttribute('aria-expanded',String(!hide))}
function home(){
    clearSelection();selectedRoad=null;hover=-1;cursor=null;
    study?.overview();
    focusButton(null);
    for(const b of $('districts').children)b.classList.remove('active');
    fit(extent,false,39);
}
function focusButton(id){
    for(const b of $('focus').children)b.setAttribute('aria-pressed',String(b.dataset.id===String(id)));
}
function jumpHub(id,instant=false){
    const p=meta.junctions.find(a=>a[0]===id);
    if(!p)return;
    selectionMode(false);clearSelection();focusButton(id);
    for(const b of $('districts').children)b.classList.remove('active');
    if(media.matches)togglePanel(true);
    const span=Math.min(W/12200,H/9400);
    move(p[1],p[2],Math.min(.105,span),instant);
}
function reviewTools(){
    if(!meta.review.length)return;
    $('review').hidden=false;
    $('overview').onclick=home;
    meta.review.forEach(({hub,prior},i)=>{
        const el=button('',()=>jumpHub(hub));
        el.append(textNode('small',String(i+1).padStart(2,'0')),document.createTextNode(hub+'号'));
        el.title='标注 '+(i+1)+' · 路口 '+hub;el.setAttribute('aria-label',el.title);
        el.dataset.id=hub;el.setAttribute('aria-pressed','false');$('focus').append(el);
        for(const line of prior){
            priorTurns.moveTo(...line[0]);
            for(let k=1;k<line.length;k++)priorTurns.lineTo(...line[k]);
        }
    });
}
function goZone(zone){
    clearSelection();selectedRoad=null;focusButton(null);
    study?.overview();
    const [x,y]=meta.zones[zone];
    move(x,y,Math.min(W,H)/33500);
    for(const b of $('districts').children)b.classList.toggle('active',b.textContent===zone);
    if(media.matches)togglePanel(true);
}
function toggleLayer(key,on,jump=true){
    visible[key]=on;
    $('layer-'+key).checked=on;
    if(key==='gap')$('gapRange').hidden=!on;
    if(!on&&key==='main')selectedRoad=null;
    if(jump&&on&&(key==='plaza'||key==='access')&&scale<.018)move(cx,cy,.025);
    hover=-1;redraw();
}
function layers(){
    const a=meta.arc_counts;
    const count=key=>key===null?'':format(key);
    for(const [id,defs] of [
        ['priorLayer',meta.previous_sha?[
            ['prior','叠加改前路口曲线','dash',null,'只显示复查路口的原始转向曲线，点击仍查询新版','#773e82']
        ]:[]],
        ['roadLayers',[
            ['main','沿街主干','',a[0],'主干道两侧的步行曲线'],
            ['turn','路口转向','',a[1]+a[2],'路口转向与提前分流'],
            ['cross','过街连接','dash',a[3],'独立横穿连接'],
            ['tight','窄道高亮','ring',meta.narrow_arcs,'额外净空小于 56.7 厘米的沿街和转向边'],
            ['access','路外接驳','thin',a[5],'普通接驳边，放大后查看'],
            ['plaza','广场连接','thin',a[4],'开阔地可视连接，放大后查看']
        ]],
        ['baseLayers',[
            ['land','主干可达面','fill',null,'沿地面可往返主干的导航面','#fffef9'],
            ['other','其他导航面','fill',null,'未证实能经地面双向接入主干的区域','#b5d3db'],
            ['blocks','建筑投影','fill',null,'建筑类碰撞构件的俯视轮廓','#aab6bd'],
            ['lanes','机动车道带','fill',null,'参考中心线两侧各 2 米','#c3d0d8'],
            ['label','区域名称','txt',null,'区域名称和快速定位','#435564'],
            ['pins','传送点','dot',meta.pins.length,'仅显示主场景图钉位置','#214c87']
        ]],
        ['gapLayer',[['gap','主干空白','fill',null,'按平面距离突出可能需要补路的可达面','#bc9ee6']]]
    ]){
        for(const [key,label,shape,num,tip,c] of defs){
            if((key==='blocks'&&!meta.buildings)||(key==='pins'&&!meta.pins.length)||(key==='label'&&!Object.keys(meta.zones).length))continue;
            const row=document.createElement('label');row.className='layer';row.title=tip+(num!==null&&id==='roadLayers'?'，按有向边计数':'');
            row.innerHTML='<i class="swatch '+shape+'" style="--sw:'+(c||colors[key])+'"></i><span>'+label+'</span><small>'+count(num)+'</small>';
            const box=document.createElement('input');box.type='checkbox';box.id='layer-'+key;box.setAttribute('aria-label',label);
            box.checked=visible[key];box.addEventListener('change',()=>toggleLayer(key,box.checked));
            row.append(box);$(id).append(row);
        }
    }
    for(const zone of Object.keys(meta.zones)){
        const button=document.createElement('button');button.textContent=zone;
        button.onclick=()=>goZone(zone);$('districts').append(button);
    }
    $('range').oninput=()=>{$('distance').value=$('range').value+' 米';redraw()};
    $('reset').onclick=()=>{
        study?.reset();
        for(const [key,value] of Object.entries(defaults))if($('layer-'+key))toggleLayer(key,value,false);
        $('range').value=25;$('distance').value='25 米';clearSelection();
    };
}


function textNode(tag,s,cls){
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    node.textContent=s;return node;
}
function button(label,fn,cls='',symbol){
    const el=textNode('button',label,cls);el.type='button';el.onclick=fn;
    if(symbol)el.insertAdjacentHTML('afterbegin',icon(symbol));
    return el;
}
function tab(marksTab){
    $('tabLayers').setAttribute('aria-pressed',String(!marksTab));
    $('tabMarks').setAttribute('aria-pressed',String(marksTab));
    $('marksPage').hidden=!marksTab;$('layersPage').hidden=marksTab;
}
function clearSelection(){
    $('detail').hidden=true;selection=null;selectedRoad=null;hover=-1;
    redraw();
}
function selectionMode(enabled){
    boxMode=enabled;overlay.classList.toggle('select',enabled);
    $('boxMode').setAttribute('aria-pressed',String(enabled));
    $('boxMode').lastElementChild.textContent=enabled?'取消框选':'框选区域';
    if(enabled){clearSelection();if(media.matches)togglePanel(true)}
    showStatus(enabled?'在地图上拖出待补区域 · Esc 取消':'',0);
}
function boxAt(a,b){
    return [Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])].map(Math.round);
}
function validMark(m){
    if(!m || !Number.isSafeInteger(m.x)||!Number.isSafeInteger(m.y)||typeof m.name!=='string'||m.name.length>60||!m.name.trim())return false;
    const [l,b,r,t]=allBounds;
    if(m.x<l||m.x>r||m.y<b||m.y>t||(m.z!==null&&(!Number.isFinite(m.z)||Math.abs(m.z)>1e6)))return false;
    if(!m.box)return true;
    if(!Array.isArray(m.box)||m.box.length!==4||!m.box.every(Number.isSafeInteger))return false;
    const [x,y,X,Y]=m.box;
    return x<X&&y<Y&&x>=l&&X<=r&&y>=b&&Y<=t&&m.x>=x&&m.x<=X&&m.y>=y&&m.y<=Y;
}
function normalize(m){
    if(!validMark(m))throw Error('标记坐标或名称无效');
    return {name:m.name.trim(),x:m.x,y:m.y,z:m.z,box:m.box||null};
}
function boxText(m){
    return m.box?Math.round((m.box[2]-m.box[0])/100)+' × '+Math.round((m.box[3]-m.box[1])/100)+' m':m.x+', '+m.y;
}
function updateMarks(persist=true){
    $('marks').replaceChildren();$('badge').textContent=marks.length;$('save').disabled=!marks.length;
    if(persist)try{localStorage.setItem(watchKey,JSON.stringify(marks))}
    catch{$('localNote').textContent='浏览器不支持本地保存，关闭前请导出标记。'}
    if(!marks.length)$('marks').append(textNode('p','点击道路或地面添加位置，也可以框选一片建筑群。'));
    marks.forEach((m,i)=>{
        const line=document.createElement('div');
        const open=button((i+1)+'. '+m.name,()=>visitMark(m),'visit');
        open.append(textNode('small',boxText(m)));
        const del=button('',()=>removeMark(m),'remove','trash');del.title='删除标记';del.setAttribute('aria-label','删除 '+m.name);
        line.append(open,del);$('marks').append(line);
    });
    redraw();
}
function removeMark(m){
    marks=marks.filter(x=>x!==m);if(selection?.mark===m)clearSelection();
    updateMarks();showStatus('已删除标记');
}
function visitMark(m){
    if(media.matches)togglePanel(true);
    inspect({...m,mark:m});
    if(m.box)fit(m.box,false,100,.12);
    else move(m.x,m.y,.04);
}
function storeMark(chosen,name){
    try{
        const m=normalize({name,x:Math.round(chosen.x),y:Math.round(chosen.y),
                           z:chosen.z==null?null:Math.round(chosen.z),box:chosen.box});
        if(chosen.mark)Object.assign(chosen.mark,m);
        else{
            if(marks.length>=500)throw Error('已达到 500 个标记上限');
            marks.push(m);
        }
        tab(true);updateMarks();clearSelection();showStatus('已保存 · '+m.name);
    }catch(e){showStatus(e.message)}
}
function exportMarks(){
    const obj={schema:'silver-street-review/1',mesh_revision:meta.revision,street_sha256:meta.street_sha,
        units:'cm',axis:'Z up',box_order:['min_x','min_y','max_x','max_y'],marks};
    if(study)obj.block_review=study.snapshot();
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([JSON.stringify(obj,null,2)],{type:'application/json'}));
    a.download='白银之城-'+meta.edition+'-待补区域.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
async function importMarks(){
    const f=$('file').files[0];if(!f)return;
    try{
        if(f.size>1024*1024)throw Error('标记文件过大');
        const obj=JSON.parse(await f.text());
        if(obj.schema!=='silver-street-review/1'||obj.units!=='cm'||obj.mesh_revision!==meta.revision||
           !Array.isArray(obj.marks)||obj.marks.length>500)throw Error('请使用同版 V9 地图导出的标记');
        const unique=new Map();
        for(const m of [...marks,...obj.marks.map(normalize)])unique.set(JSON.stringify(m),m);
        if(unique.size>500)throw Error('合并后超过 500 个标记');
        const diff=unique.size-marks.length;marks=[...unique.values()];updateMarks();clearSelection();
        showStatus('已新增 '+diff+' 个标记'+(obj.street_sha256!==meta.street_sha?' · 主干版本不同，请核对':''));
    }catch(e){showStatus('导入失败 · '+e.message)}
    finally{$('file').value=''}
}
async function copyXYZ(text){
    try{await navigator.clipboard.writeText(text);showStatus('坐标已复制')}
    catch{
        const area=document.createElement('textarea');area.value=text;document.body.append(area);
        area.select();const ok=document.execCommand('copy');area.remove();showStatus(ok?'坐标已复制':text,5500);
    }
}
function inspect(s){
    selection=s;hover=-1;selectedRoad=null;
    const panel=$('content');panel.replaceChildren();
    const isEdge=s.edge!=null;
    const name=s.title||(s.box?'待补区域':isEdge?kinds[type(s.edge)]:'地面位置');
    panel.append(textNode('h2',name));
    const values=[];
    if(s.block){
        values.push(...study.details(s.block));
    }else if(isEdge){
        const i=s.edge,a=edges[i*6],b=edges[i*6+1],k=type(i);
        const roads=roadByPair.get(code(a,b));
        const reverse=edgeByPair.get(code(b,a));
        const hub=edges[6*i+5];
        if(roads)values.push(['道路编号',Array.from(new Set(roads.map(r=>r[0]))).join(' · ')]);
        if(hub<meta.hubs.length)values.push(['路口索引',String(hub)+'  /  '+meta.hubs[hub]]);
        values.push([reverse==null?'有向边':'正反向边',reverse==null?String(i):i+' / '+reverse],
                    ['曲线长度',meters(stats[4*i])],['额外净空',stats[4*i+1].toFixed(1)+' cm'],
                    ['最小半径',stats[4*i+2]>=999990?'直线':meters(stats[4*i+2])]);
        if(stats[4*i+3]>0)values.push(['车道内长度',meters(stats[4*i+3])]);
    }else if(s.box){
        values.push(['范围尺寸',boxText(s)],['X 范围',s.box[0]+' – '+s.box[2]],['Y 范围',s.box[1]+' – '+s.box[3]]);
    }else{
        const near=nearEdge(s.x,s.y,Infinity,true);
        if(near)values.push(['距最近主干 · 平面',meters(near.d)]);
    }
    const surfaces=levels(s.x,s.y);
    if(s.z==null&&!s.mark)s.z=surfaces[0]?.z??null;
    const formatXYZ=()=>[s.x,s.y,s.z].map(q=>q==null?'—':Math.round(q)).join(', ');
    const dl=document.createElement('dl');
    for(const [k,v]of values)dl.append(textNode('dt',k),textNode('dd',v));
    const xyz=textNode('dd',formatXYZ());
    dl.append(textNode('dt',s.box?'中心 XYZ · cm':'XYZ · cm'),xyz);
    panel.append(dl);
    if(surfaces.length){
        const select=document.createElement('select');select.setAttribute('aria-label','选择参考高度');
        const cur=s.z;
        if(cur!=null && (isEdge||s.mark||s.title))select.add(new Option('Z '+Math.round(cur)+' · '+(isEdge?'烘焙曲线':'参考位置'),String(cur)));
        surfaces.forEach(a=>select.add(new Option('Z ≈ '+a.z+' · '+(a.linked?'可达面':'其他面')+' '+a.id,String(a.z))));
        select.onchange=()=>{s.z=Number(select.value);xyz.textContent=formatXYZ()};
        panel.append(select);
    }else panel.append(textNode('p',s.z==null?'此处没有导航面，保留平面坐标。':'该位置未命中投影导航面。'));
    if(s.box)panel.append(textNode('p','仅记录矩形范围，中心高度供选层参考。'));
    panel.append(textNode('div','','line'));
    const input=document.createElement('input');input.id='name';input.maxLength=60;input.autocomplete='off';
    input.placeholder='标记名称';input.setAttribute('aria-label','标记名称');
    input.value=s.mark?.name||s.title||(s.box?'待补区域 ':isEdge?'路段 ':'位置 ')+(marks.length+1);
    input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)storeMark(s,input.value)};
    const actions=textNode('div','','actions');
    actions.append(button('复制坐标',()=>copyXYZ('['+[s.x,s.y,...(s.z==null?[]:[s.z])].map(Math.round).join(', ')+']'),'border','copy'),
                   button(s.mark?'保存修改':'保存标记',()=>storeMark(s,input.value),'primary','bookmark'));
    panel.append(input,actions);
    $('detail').hidden=false;
    $('detail').scrollTop=0;redraw();
}
function inspectAt(x,y){
    if(study?.pick(x,y))return;
    for(const m of marks)if(Math.hypot(m.x-x,m.y-y)*scale<13){inspect({...m,mark:m});return}
    if(visible.pins){
        const p=meta.pins.find(q=>Math.hypot(q[3]-x,q[4]-y)*scale<11);
        if(p){inspect({title:p[1]+' · '+p[0],x:p[3],y:p[4],z:p[5]});return}
    }
    const secondary=study?.hit(x,y);
    if(secondary){inspect(secondary);return}
    const hit=nearEdge(x,y,Math.max(4,Math.min(850,7/scale)));
    if(hit)inspect({edge:hit.i,x:hit.x,y:hit.y,z:hit.z});
    else inspect({x,y});
}
function jumpRoad(id){
    study?.unfocus?.();
    clearSelection();focusButton(null);
    const r=roadList.get(id), path=new Path2D();
    for(const i of r.ids)traceEdge(i,path);
    selectedRoad={id,path};
    const coords=r.points.slice();
    for(const i of r.ids){
        const o=6*i,first=3*edges[o+2],last=first+3*edges[o+3];
        for(let j=first;j<last;j+=3)coords.push([knots[j],knots[j+1]]);
    }
    fit(bounds(coords),false,70,.08);
    showStatus('道路 '+id+' · '+r.strips.size+' 个路段 · '+r.ids.size+' 条有向边',3400);
}
function gotoPoint(x,y,z,title){
    focusButton(null);inspect({x,y,z,title});move(x,y,.042);
}
function search(){
    const raw=$('query').value.trim(), q=raw.toLowerCase();
    currentResults=[];focusIndex=-1;
    const add=(title,note,fn)=>currentResults.push({title,note,fn});
    study?.search?.(q,add);
    const nums=raw.replace(/[\[\]（）()]/g,'').split(/[,，\s]+/).filter(Boolean).map(Number);
    if(nums.length>=2&&nums.length<=3&&nums.every(Number.isFinite)){
        const [x,y,z]=nums;
        if(x>=allBounds[0]&&x<=allBounds[2]&&y>=allBounds[1]&&y<=allBounds[3]){
            add(nums.join(', '),'世界坐标 · cm',()=>gotoPoint(x,y,z,'坐标定位'));
        }
    }
    const key=q.replace(/^(道路|路段|路|#|r)\s*/,'');
    if(roadList.has(key))add('道路 '+key,'定位整条道路',()=>jumpRoad(key));
    const hub=q.match(/^(?:路口|j)\s*#?(\d+)$/);
    if(hub){
        const p=meta.junctions.find(a=>a[0]===+hub[1]);
        if(p)add('路口 '+p[0],meta.hubs[p[0]],()=>gotoPoint(p[1],p[2],p[3],'路口 '+p[0]));
    }
    const edge=q.match(/^(?:边|e)\s*#?(\d+)$/);
    if(edge&&+edge[1]<meta.arcs){
        const i=+edge[1],k=type(i),p=nodePoint(edges[i*6]);
        add('有向边 '+i,kinds[k],()=>{
            toggleLayer(layerOf[k],true,false);inspect({x:p[0],y:p[1],z:p[2],edge:i});
            move(p[0],p[1],.05);
        });
    }
    for(const zone of Object.keys(meta.zones))if(zone.includes(q))add(zone,'区域',()=>goZone(zone));
    if(q){
        for(const m of marks)if(m.name.toLowerCase().includes(q))add(m.name,'我的标记',()=>visitMark(m));
        for(const p of meta.pins)if(p.slice(0,3).join(' ').toLowerCase().includes(q))
            add(p[1]+' · '+p[0],p[2],()=>{toggleLayer('pins',true);gotoPoint(p[3],p[4],p[5],p[1]+' · '+p[0])});
        for(const id of roadList.keys())if(id!==key&&id.startsWith(key))add('道路 '+id,'道路编号',()=>jumpRoad(id));
    }
    const list=$('results');list.replaceChildren();list.hidden=false;
    for(const [i,item]of currentResults.entries()){
        const el=button(item.title,()=>choose(i));el.append(textNode('small',item.note));list.append(el);
    }
    if(!currentResults.length)list.append(textNode('p','未找到结果。可输入 325、路口 59、边 11076 或 X, Y。'));
}
function choose(index){
    const item=currentResults[index];if(!item)return;
    $('results').hidden=true;$('query').blur();$('query').value='';
    if(media.matches)togglePanel(true);
    selectionMode(false);item.fn();
}


function wire(){
    $('home').onclick=home;
    $('zoomIn').onclick=()=>move(cx,cy,scale*1.65);
    $('zoomOut').onclick=()=>move(cx,cy,scale/1.65);
    $('toggle').onclick=()=>togglePanel(!document.body.classList.contains('folded'));
    $('tabLayers').onclick=()=>tab(false);
    $('tabMarks').onclick=()=>tab(true);
    $('boxMode').onclick=()=>selectionMode(!boxMode);
    $('dismiss').onclick=clearSelection;
    $('save').onclick=exportMarks;
    $('loadMarks').onclick=()=>$('file').click();
    $('file').onchange=importMarks;
    $('query').oninput=search;$('query').onfocus=search;
    $('finder').onsubmit=e=>{e.preventDefault();choose(Math.max(0,focusIndex))};
    $('query').onkeydown=e=>{
        if(!['ArrowDown','ArrowUp'].includes(e.key)||!currentResults.length)return;
        e.preventDefault();
        if(focusIndex>=0)$('results').children[focusIndex].classList.remove('focus');
        const n=currentResults.length;
        focusIndex=focusIndex<0?(e.key==='ArrowDown'?0:n-1):(focusIndex+(e.key==='ArrowDown'?1:-1)+n)%n;
        const item=$('results').children[focusIndex];
        item.classList.add('focus');item.scrollIntoView({block:'nearest'});
    };
    document.addEventListener('pointerdown',e=>{if(!$('finder').contains(e.target))$('results').hidden=true});
    $('help').querySelector('button').onclick=()=>$('help').close();
    $('infoButton').onclick=()=>$('help').showModal();
    window.addEventListener('keydown',e=>{
        if($('help').open||e.isComposing)return;
        if(e.key==='Escape'){
            $('results').hidden=true;$('query').blur();selectionMode(false);
            pointer=null;overlay.classList.remove('moving');clearSelection();return;
        }
        if(e.target.closest('input,select,button,textarea')||e.altKey||e.ctrlKey||e.metaKey)return;
        if(e.key==='/'){e.preventDefault();$('query').focus()}
        if(e.key==='+'||e.key==='=')$('zoomIn').click();
        if(e.key==='-')$('zoomOut').click();
        if(e.key==='Home')home();
        if(e.key.startsWith('Arrow')){
            const dx=Number(e.key==='ArrowRight')-Number(e.key==='ArrowLeft');
            const dy=Number(e.key==='ArrowUp')-Number(e.key==='ArrowDown');
            move(cx+dx*100/scale,cy+dy*100/scale,scale);
        }
    });
    const local=e=>{const r=overlay.getBoundingClientRect();return [e.clientX-r.left,e.clientY-r.top]};
    const fingers=new Map();
    let pinch;
    function span(){
        const [[x,y],[u,v]]=fingers.values();
        return [(u+x)*.5,(v+y)*.5,Math.max(1,Math.hypot(u-x,v-y))];
    }
    overlay.onpointerdown=e=>{
        if(e.button!==0)return;
        cancelAnimationFrame(animation);
        const [x,y]=local(e);
        fingers.set(e.pointerId,[x,y]);overlay.setPointerCapture(e.pointerId);
        if(fingers.size>1){
            pointer=null;pinch=span();overlay.classList.remove('moving');drawFront();return;
        }
        const start=[worldX(x),worldY(y)];
        pointer={id:e.pointerId,x,y,cx,cy,start,end:start,box:boxMode,drag:false};
        hover=-1;if(!boxMode)overlay.classList.add('moving');
    };
    overlay.onpointermove=e=>{
        const [x,y]=local(e);
        if(fingers.has(e.pointerId))fingers.set(e.pointerId,[x,y]);
        if(fingers.size>1){
            const now=span(),s=clamp(scale*now[2]/pinch[2],minScale,widthLimit);
            move(worldX(pinch[0])-(now[0]-W/2)/s,worldY(pinch[1])+(now[1]-H/2)/s,s,true);
            pinch=now;return;
        }
        cursor=[worldX(x),worldY(y)];
        if(pointer){
            const dx=x-pointer.x,dy=y-pointer.y;
            if(Math.hypot(dx,dy)>3)pointer.drag=true;
            if(pointer.box){pointer.end=cursor;drawFront()}
            else if(pointer.drag)move(pointer.cx-dx/scale,pointer.cy+dy/scale,scale,true);
        }else{
            const i=boxMode||e.pointerType==='touch'||study?.hit(...cursor)?-1:nearEdge(...cursor,Math.min(850,7/scale))?.i??-1;
            if(i!==hover){hover=i;drawFront()}
        }
        readout();
    };
    overlay.onpointerup=e=>{
        fingers.delete(e.pointerId);
        if(!pointer||pointer.id!==e.pointerId)return;
        const p=pointer;pointer=null;overlay.classList.remove('moving');
        const [x,y]=local(e), end=[worldX(x),worldY(y)];
        if(p.box){
            const box=boxAt(p.start,end);
            box[0]=Math.max(box[0],allBounds[0]);box[1]=Math.max(box[1],allBounds[1]);
            box[2]=Math.min(box[2],allBounds[2]);box[3]=Math.min(box[3],allBounds[3]);
            if((box[2]-box[0])*scale<6||(box[3]-box[1])*scale<6){
                showStatus('请在地图范围内拖出一个更大的矩形');drawFront();return;
            }
            selectionMode(false);
            inspect({box,x:(box[0]+box[2])/2,y:(box[1]+box[3])/2});
            $('name').focus();$('name').select();
        }else if(!p.drag)inspectAt(...end);
        drawFront();
    };
    overlay.onpointercancel=e=>{
        fingers.delete(e.pointerId);pointer=null;overlay.classList.remove('moving');drawFront();
    };
    overlay.onpointerleave=()=>{if(!pointer){cursor=null;hover=-1;drawFront();readout()}};
    overlay.onwheel=e=>{
        e.preventDefault();
        if(pointer)return;
        const [x,y]=local(e);
        const dy=e.deltaY*(e.deltaMode===1?18:e.deltaMode===2?H:1);
        zoomAt(x,y,Math.exp(clamp(-dy*.0028,-1.1,1.1)));
        cursor=[worldX(x),worldY(y)];hover=-1;
    };
    overlay.ondblclick=e=>{if(!boxMode){clearSelection();zoomAt(...local(e),2)}};
    media.addEventListener('change',()=>togglePanel(media.matches));
    new ResizeObserver(resize).observe($('stage'));
}
async function start(){
    togglePanel(media.matches);
    const [g,r]=await Promise.all([inflate('ground'),inflate('roads')]);
    unpackGround(g);unpackRoads(r);
    if(meta.buildings)relief=await createImageBitmap(new Blob([loadBytes('relief')],{type:'image/png'}));
    if(relief) cache.blocks=await createImageBitmap(relief,{resizeWidth:Math.ceil(relief.width*.42),resizeQuality:'medium'});
    $('buildLabel').textContent=meta.build+'  ·  V9';
    const notes=[
        meta.build+' · SP_OW_Main · V9 '+meta.revision.slice(0,10)+' · '+meta.edition+' '+meta.street_sha.slice(0,10),
        meta.sides.length+' 条同侧步道，'+meta.hubs.length+' 处路口。图层数字按有向边计，双向重合的曲线只画一条。窄道是额外净空小于 56.7 cm 的沿街及转向边。',
        '共 '+format(meta.polys)+' 个地面导航面，其中 '+format(meta.connected)+' 个可沿地面连接往返主干。其他导航面可能是屋顶、孤立地块或不同楼层。',
        '滚轮或双指缩放，拖动平移，点击检查，Home 回到主干全图。可搜索区域、图钉编号、道路编号、路口 59、边 11076 或 X, Y, Z。',
        '世界坐标单位为厘米，+Y 朝上显示，Z 表示高度。地面 Z 为导航多边形顶点插值。区域名和图钉仅辅助定位。',
        meta.buildings?'建筑为同版 FastGeo 建筑构件的俯视投影，多层结构会重叠。此层不能用于判断可通行性。':'当前未附带建筑投影。',
        '主干空白按二维距离着色，不代表已验证的通路。框选只记录候选范围，不生成新边。'
    ];
    for(const note of notes)$('notes').append(textNode('p',note));
    try{marks=JSON.parse(localStorage.getItem(watchKey)||'[]').map(normalize)}
    catch{$('localNote').textContent='浏览器无法读取已有标记，请导出本次标记以便保留。'}
    reviewTools();layers();wire();updateMarks(false);
    if(meta.blocks)study=blockStudy();
    if(meta.city)study=cityStudy(JSON.parse(new TextDecoder().decode(await inflate('city'))));
    ready=true;resize();draw();
    function anchor(){
        const hash=location.hash.match(/^#junction=(\d+)$/);
        if(hash)jumpHub(Number(hash[1]),true);
        else study?.open(location.hash);
    }
    window.addEventListener('hashchange',anchor);anchor();
    $('loading').hidden=true;
}
start().catch(e=>{console.error(e);$('loading').textContent='地图载入失败 · '+e.message});
