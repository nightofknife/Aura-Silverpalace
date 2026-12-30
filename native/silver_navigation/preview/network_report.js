'use strict';
const $=id=>document.getElementById(id);
const teal='#006d61',warm='#c96721',legend=['#8746ab','#006d61','#2676bf','#cf577b'];
const labels=['接入与离开','一级主干','二级主干','预烘焙联络'];
const canvas=$('surface'),chart=$('chart');
const layers=['old','new','kind','motor','bends'];
let table,all,visible=[],row,tiles=[],lanes,building,pending=false,view=null,drag=null,hover=null;
const fmt=(x,n=1)=>Number.isFinite(x)?x.toLocaleString('zh-CN',{minimumFractionDigits:n,maximumFractionDigits:n}):'—';
const time=n=>fmt(n,n>=100?0:n<1?2:1);
const point=p=>p.map(v=>fmt(v,0).replaceAll(',','')).join(' / ');
const option=(value,text)=>new Option(text,value);
const routeId=r=>r.suite==='validation'?'V'+(r.id-1000):'#'+r.id;
async function read(id) {
  const raw=atob($(id).textContent.trim()),bytes=new Uint8Array(raw.length);
  for(let j=0;j<raw.length;j++)bytes[j]=raw.charCodeAt(j);
  const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  return await new Response(stream).arrayBuffer();
}
function ground(buf){
  const header=new DataView(buf),count=header.getUint32(0,true);
  let ptr=8;
  for(let i=0;i<count;i++){
    const nv=header.getUint32(ptr+4,true),n=header.getUint32(ptr+8,true);
    const x=header.getInt32(ptr+12,true),y=header.getInt32(ptr+16,true);
    ptr+=24;
    const xyz=new Uint16Array(buf,ptr,3*nv);ptr+=6*nv;
    const poly=new Uint16Array(buf,ptr,6*n);ptr+=12*n;
    const live=new Uint8Array(buf,ptr,Math.ceil(n/8));ptr+=live.length;ptr+=ptr%2;
    let r=0,t=0;
    for(let j=0;j<xyz.length;j+=3){ r=Math.max(r,xyz[j]);t=Math.max(t,xyz[j+1]); }
    tiles.push({n,x,y,xyz,poly,live,r:x+r,t:y+t});
  }
  if (ptr!==buf.byteLength)throw new Error('地面数据不完整');
}
function land(tile){
  if(tile.shape)return tile.shape;
  const path=new Path2D(),{x,y,n,xyz,poly,live}=tile;
  for(let f=0;f<n;++f){
    if(!(live[f>>3] & (1<<(f&7))))continue;
    const i=f*6;
    for(let j=i;j<i+6&&poly[j]!==65535;++j){
      const k=poly[j]*3;
      if(j===i)path.moveTo(x+xyz[k],y+xyz[k+1]);else path.lineTo(x+xyz[k],y+xyz[k+1]);
    }
    path.closePath();
  }
  tile.shape=path;
  return path;
}
function surface(el){
  const ratio=Math.min(devicePixelRatio||1,2),w=el.clientWidth,h=el.clientHeight;
  if(el.width!==Math.round(w*ratio))el.width=Math.round(w*ratio);
  if(el.height!==Math.round(h*ratio))el.height=Math.round(h*ratio);
  const c=el.getContext('2d');
  c.setTransform(ratio,0,0,ratio,0,0);
  c.clearRect(0,0,w,h);
  return [c,w,h];
}
function draw(){
  pending=false;
  if(!view||!row)return;
  const [c,w,h]=surface(canvas),{x,y,s}=view;
  const l=x-w/(2*s),r=x+w/(2*s),b=y-h/(2*s),t=y+h/(2*s);
  c.save();c.translate(w/2,h/2);c.scale(s,-s);c.translate(-x,-y);
  const [x0,y0,x1,y1]=table.meta.box;
  const u=Math.max(l,x0),v=Math.max(b,y0),ww=Math.min(r,x1)-u,hh=Math.min(t,y1)-v;
  if(ww>0&&hh>0){
    const fx=building.width/(x1-x0),fy=building.height/(y1-y0);
    c.save();c.scale(1,-1);c.drawImage(building,(u-x0)*fx,(y1-v-hh)*fy,ww*fx,hh*fy,u,-v-hh,ww,hh);c.restore();
  }
  c.fillStyle='#fffefa';
  for(const tile of tiles)if(tile.x<=r&&tile.r>=l&&tile.y<=t&&tile.t>=b)c.fill(land(tile));
  c.lineJoin='round';c.lineCap='round';
  if($('motor').checked){
    c.beginPath();
    for(let i=0;i<lanes.length;i+=6){
      const x=lanes[i],y=lanes[i+1],u=lanes[i+3],v=lanes[i+4];
      if(Math.max(x,u)<l-250||Math.min(x,u)>r+250||Math.max(y,v)<b-250||Math.min(y,v)>t+250)continue;
      c.moveTo(x,y);c.lineTo(u,v);
    }
    c.strokeStyle='rgba(157,174,189,.39)';c.lineWidth=Math.max(1/s,398);c.stroke();
  }
  const stroke=(pts,color,width,start=0,end=pts.length-1,dash=[])=>{
    if(end<=start)return;
    c.beginPath();
    c.moveTo(pts[start][0],pts[start][1]);
    for(let i=start+1;i<=end;i++)c.lineTo(pts[i][0],pts[i][1]);
    c.setLineDash(dash.map(n=>n/s));c.lineWidth=width/s;c.strokeStyle=color;c.stroke();c.setLineDash([]);
  };
  const old=row.before.points,cur=row.after.points,split=$('kind').checked;
  const o=$('old').checked&&!!old,n=$('new').checked&&!!cur;
  if(o)stroke(old,'white',7);
  if(n){
    stroke(cur,'white',7);
    const spans=row.after.spans;
    if(split&&spans.length)for(const [first,last,key] of spans)stroke(cur,legend[key],4.2,first,last);
    else stroke(cur,teal,4.2);
  }
  if(o)stroke(old,warm,n?2.7:3.8,0,old.length-1,[7,6]);
  c.restore();
  const loc=p=>[(p[0]-x)*s+w/2,(y-p[1])*s+h/2];
  if($('bends').checked){
    for(const [show,r,color,radius] of [[o,row.before,warm,7],[n,row.after,teal,4.7]]){
      if(!show)continue;
      for(const pt of r.bends){
        c.beginPath();c.arc(...loc(pt),radius,0,2*Math.PI);
        c.strokeStyle='white';c.lineWidth=4;c.stroke();c.strokeStyle=color;c.lineWidth=2.2;c.stroke();
      }
    }
  }
  const marks=[[row.args.feet_cm,'起',teal],[row.args.goal_cm,'终','#163846']];
  for(const [p,k,ink] of marks){
    const [u,v]=loc(p);
    c.beginPath();c.arc(u,v,12,0,2*Math.PI);c.fillStyle=ink;c.fill();c.lineWidth=2.5;c.strokeStyle='white';c.stroke();
    c.fillStyle='white';c.font='bold 12px "Microsoft YaHei"';c.textAlign='center';c.textBaseline='middle';c.fillText(k,u,v+.4);
  }
  if(hover!==null){
    for(const [data,color] of [[row.after,teal],[row.before,warm]])if(data.profile){
      const p=interpolate(data,hover);
      c.fillStyle=color;c.beginPath();c.arc(...loc(p),5,0,2*Math.PI);c.fill();c.strokeStyle='#fff';c.lineWidth=2;c.stroke();
    }
  }
  const units=[.1,.2,.5,1,2,5,10,20,25,50,100,200,500,1000,2000];
  const m=units.filter(num=>num*100*s<115).pop()||.1;
  $('scale').innerHTML=m+' m<i style="width:'+m*100*s+'px"></i>';
  drawProfile();
}
function schedule(){if(!pending){pending=true;requestAnimationFrame(draw)}}
function fit(){
  if(!row)return;
  const pts=[...(row.before.points||[]),...(row.after.points||[]),row.args.feet_cm,row.args.goal_cm];
  const xs=pts.map(p=>p[0]),ys=pts.map(p=>p[1]);
  const l=Math.min(...xs),r=Math.max(...xs),b=Math.min(...ys),t=Math.max(...ys);
  const w=canvas.clientWidth,h=canvas.clientHeight;
  const top=$('key').hidden?75:Math.max(90,$('key').offsetTop+$('key').offsetHeight+20);
  const bottom=50;
  const s=Math.min(Math.max(70,w-126)/Math.max(1300,r-l),Math.max(60,h-top-bottom)/Math.max(950,t-b));
  view={x:(l+r)*.5+6/s,y:(b+t)*.5+(top-bottom)*.5/s,s};
  schedule();
}
function zoom(f,u=canvas.clientWidth/2,v=canvas.clientHeight/2){
  const s=Math.max(.0007,Math.min(2.,view.s*f));
  view.x+=(u-canvas.clientWidth/2)*(1/view.s-1/s);
  view.y-=(v-canvas.clientHeight/2)*(1/view.s-1/s);
  view.s=s;schedule();
}
function prepare(data){
  if(!data.points||data.profile)return;
  const p=data.points;
  let d=0;
  data.profile=p.map(([x,y],i)=>{
    if(i)d+=Math.hypot(x-p[i-1][0],y-p[i-1][1]);
    return d;
  });
  data.profile=data.profile.map(s=>s/Math.max(d,.001));
}
function interpolate(data,k){
  let i=data.profile.findIndex(q=>q>=k);
  if(i<0)return data.points.at(-1);
  if(i===0)return data.points[0];
  const a=data.points[i-1],b=data.points[i],f=(k-data.profile[i-1])/Math.max(1.e-10,data.profile[i]-data.profile[i-1]);
  return a.map((x,j)=>x+(b[j]-x)*f);
}
function drawProfile(){
  if(!chart.clientWidth)return;
  const [c,w,h]=surface(chart);
  const paths=[[row.before,warm],[row.after,teal]].filter(([r])=>!!r.profile);
  if(!paths.length)return;
  const zs=paths.flatMap(([v])=>v.points.map(p=>p[2]*.01)),high=Math.max(...zs),low=Math.min(...zs);
  const pos=z=>9+(h-24)*(high-z)/Math.max(.2,high-low);
  c.font='11px "Segoe UI"';c.textAlign='right';c.textBaseline='middle';c.fillStyle='#577280';
  for(let j=0;j<3;j++){
    const y=9+(h-24)*j/2;
    c.fillText(fmt(high-j*Math.max(high-low,.2)/2,1),41,y);
    c.beginPath();c.moveTo(47,y);c.lineTo(w-3,y);c.strokeStyle='#e5eced';c.lineWidth=1;c.stroke();
  }
  const fx=q=>47+(w-50)*q;
  for(const [a,color] of paths){
    c.beginPath();a.points.forEach((p,i)=>{const x=fx(a.profile[i]),y=pos(p[2]/100.);if(i)c.lineTo(x,y);else c.moveTo(x,y)});
    c.strokeStyle=color;c.lineWidth=2;c.setLineDash(a===row.before?[5,3]:[]);c.stroke();
  }
  c.setLineDash([]);
  if(hover!==null){
    c.beginPath();c.moveTo(fx(hover),3);c.lineTo(fx(hover),h-7);c.strokeStyle='#758993';c.lineWidth=1;c.stroke();
    $('height').textContent=fmt(hover*100,0)+'%　'+paths.map(([r])=>fmt(interpolate(r,hover)[2]/100,2)).join(' / ')+' m';
  }else $('height').textContent='高差 '+fmt(high-low,2)+' m';
}
function metrics(r,k){
  if(r.status!=='ok')return '<tr><td>'+k+'</td><td>'+time(r.ms)+' ms</td><td colspan="5">未获得连续地面路线</td></tr>';
  return '<tr><td>'+k+'</td><td>'+time(r.ms)+' ms</td><td>'+fmt(r.length_m)+' m</td><td>'+fmt(r.lane_m)+' m</td><td>'+fmt(r.sharp_m)+' m</td><td>'+fmt(r.margin_cm,0)+' cm</td><td>'+fmt(r.seconds)+' s</td></tr>';
}
function choose(id){
  row=visible.find(r=>r.id===id)||visible[0];
  if(!row)return;
  const {before:a,after:b}=row;
  prepare(a);prepare(b);hover=null;
  const i=visible.indexOf(row);
  $('num').textContent=(i+1)+' / '+visible.length;
  $('prev').disabled=i===0;$('next').disabled=i===visible.length-1;
  $('list').querySelectorAll('button').forEach(btn=>btn.classList.toggle('active',+btn.dataset.id===row.id));
  $('list').querySelector('.active')?.scrollIntoView({block:'nearest'});
  const name=table.meta.names[row.group]||'待补区 '+row.blocks[0];
  $('title').textContent=routeId(row)+'　'+name;
  $('method').textContent=b.status==='ok'?table.meta.modes[b.mode]+(b.mode===2?'　复用 '+fmt(b.cached_m)+' m':''):'无连续地面路线';
  $('rate').textContent='直线 '+fmt(row.direct_cm*.01)+' m';
  $('pair').innerHTML=metrics(a,'R3.1')+metrics(b,'新版');
  $('coords').textContent='起 '+point(row.args.feet_cm)+'　→　终 '+point(row.args.goal_cm)+'　cm';
  $('pos').textContent='XY 平面 · Z 轴向上';
  $('key').innerHTML=b.mode===2?labels.map((k,i)=>'<i style="background:'+legend[i]+'"></i>'+k+' '+fmt([b.lead_m+b.tail_m,b.primary_m,b.secondary_m,b.link_m][i])+' m').join(''):'本段无复用主干';
  fit();
}
function filter(id){
  const suite=$('suite').value,regular=suite==='random'||suite==='dev'||suite==='validation',level=$('level').value;
  const range=$('ranges').querySelector('.active').dataset.r;
  $('ranges').hidden=!regular;$('level').hidden=!regular;
  const score=r=>{
    const a=r.before,b=r.after;
    switch($('sort').value){
    case 'delay':return b.ms;
    case 'ratio':return b.length_m/a.length_m||0;
    case 'speed':return a.ms-b.ms;
    case 'lane':return b.lane_m-a.lane_m||0;
    case 'bend':return b.sharp_m-a.sharp_m||0;
    case 'steering':return b.degrees/b.length_m-a.degrees/a.length_m||0;
    case 'gap':return -(b.margin_cm||1e6);
    case 'missing':return (a.status!=='ok'?1:0)+(b.status!=='ok'?2:0);
    default:return -r.id;
    }
  };
  visible=all.filter(r=>r.suite===suite&&(!regular||(r.group.startsWith(range)&&r.group.endsWith(level))));
  visible.sort((a,b)=>score(b)-score(a)||a.id-b.id);
  $('count').textContent=visible.length+' 条路线';
  const list=$('list');list.textContent='';
  for(const r of visible){
    const button=document.createElement('button');
    button.dataset.id=r.id;
    const missing=r.before.status!=='ok'||r.after.status!=='ok';
    button.className=missing?'missing':'';
    const name=missing?(r.after.status!=='ok'?'未通':'新增'):(regular?(r.group.endsWith('simple')?'简单':'复杂'):suite==='gaps'?'区 '+r.blocks[0]:'原线');
    button.innerHTML='<span>'+routeId(r)+'<small>'+name+'</small></span><span>'+fmt(r.direct_cm/100,0)+' m</span><span>'+time(r.after.ms)+' ms</span>';
    button.onclick=()=>choose(r.id);list.append(button);
  }
  if(!visible.length)return;
  const hash=Number(location.hash.slice(1));
  if(!row&&!id)id=hash||representative(visible);
  choose(id);
}
function representative(list){
  const candidates=list.filter(r=>r.group==='long-complex'&&r.after.status==='ok'&&r.before.status==='ok');
  candidates.sort((a,b)=>a.after.length_m/a.before.length_m-b.after.length_m/b.before.length_m);
  return candidates[Math.floor(candidates.length/2)]?.id;
}
function tab(stats){
  $('mapTab').classList.toggle('active',!stats);$('statsTab').classList.toggle('active',stats);
  document.querySelector('main').hidden=stats;$('stats').hidden=!stats;
  if(!stats)fit();
}
function setRange(r){
  document.querySelectorAll('#ranges button').forEach(b=>b.classList.toggle('active',b.dataset.r===r));
}
function summary(){
  const labels=table.meta.names;
  const keys=Object.keys(labels).filter(k=>table.groups[k]&&k!=='dev');
  const sorted=['random',...keys.filter(k=>k.includes('-')),'field','gaps',...keys.filter(k=>k==='validation')];
  const button=k=>'<td><button data-group="'+k+'">'+labels[k]+' ↗</button></td>';
  const sheet=(titles,render)=>'<div class="sheet"><table><thead><tr>'+titles.map(k=>'<th>'+k+'</th>').join('')+'</tr></thead><tbody>'+sorted.map(k=>'<tr>'+button(k)+render(table.groups[k])+'</tr>').join('')+'</tbody></table></div>';
  const cells=values=>values.map(x=>'<td>'+x+'</td>').join('');
  const diff=(a,b,n=1)=>fmt(a,n)+' → '+fmt(b,n);
  const valid=table.groups.validation?'独立抽样单列一轮，不参加主样本汇总。':'';
  $('stats').innerHTML='<h2>静态规划耗时</h2><p>每组先列 R3.1，再列新版。单位为毫秒。每个请求取 '+table.rounds+' 轮中位数，含返回路线和高程的时间。'+valid+'点击组名查看逐条对比。</p>'+
    sheet(['测试集','路线数','出路线数','平均值','中位数','P95','总耗时加速比','新版更快','复用里程占比'],g=>{
      const a=g.before.time,b=g.after.time;
      return cells([a.n,diff(a.ok,b.ok,0),diff(a.mean_ms,b.mean_ms,2),diff(a.median_ms,b.median_ms,2),diff(a.p95_ms,b.p95_ms,2),fmt(g.speedup,2)+'×',g.faster,fmt(g.cache.reused_pct)+'%']);
    })+'<h2>可比路线质量</h2><p>只比较两版都成功的起终点。时间来自静态几何估算。按约 70 厘米间距量取转角，急弯指局部半径小于约 2.58 米的部分。</p>'+
    sheet(['测试集','可比数','总路程 m','估算总时间 s','车道内 m','沿车道 m','急弯长度 m','最小净空中位数 cm'],g=>{
      const a=g.before.quality,b=g.after.quality;
      return a&&b?cells([g.matched,...['length_m','seconds','lane_m','along_m','sharp_m','median_margin_cm'].map(k=>diff(a[k],b[k]))]):cells([0]);
    })+
    '<h2>转弯与通行余量</h2><p>转角按每公里累计绝对值计算，能反映连续的小弯。勾选地图上的“急弯”后，圆圈会标出每处急弯的最小半径位置。</p>'+
    sheet(['测试集','可比数','有急弯的路线','急弯处数','每公里转角 °','净空 P10 cm','横穿占比 %'],g=>{
      const a=g.before.quality,b=g.after.quality;
      return a&&b?cells([g.matched,diff(a.sharp,b.sharp,0),diff(a.tight_runs,b.tight_runs,0),diff(a.degrees_per_km,b.degrees_per_km,0),diff(a.p10_margin_cm,b.p10_margin_cm),diff(a.across_pct,b.across_pct)]):cells([0]);
    })+
    '<h2>取样范围与口径</h2><p>随机样本来自 '+table.blocks+' 个建筑群。短途 5–28 米，中程 40–180 米，长途 300–1,200 米，均按 XY 直线距离分组。复杂组从多层建筑群出发。历史六段、待补区和开发样本单独列出。</p>'+
    '<p>灰蓝车道按 V9 地图投影。线路重叠处可分别关闭两个版本，查看曲线细节。高程图按各自路程的百分比对齐。平面投影重叠的路线可能在不同楼层。</p>'+
    '<p>复用里程包括一级、二级和预烘焙联络段，首尾新生成的接驳不计。净空是已扣除角色体积的导航面上，路线到边界的额外最小距离。没有实机行走或移动模拟。</p>';
  $('stats').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    const [group,type]=b.dataset.group.split('-');
    $('suite').value=type?'random':group;
    $('level').value=type||'';setRange(type?group:'');$('sort').value='id';
    tab(false);filter();
  });
}
function bind(){
  $('mapTab').onclick=()=>tab(false);$('statsTab').onclick=()=>tab(true);
  const step=d=>{const x=visible[visible.indexOf(row)+d];if(x)choose(x.id)};
  $('prev').onclick=()=>step(-1);$('next').onclick=()=>step(1);
  document.addEventListener('keydown',e=>{
    if(!$('stats').hidden||e.target.tagName==='SELECT'||e.ctrlKey||e.metaKey||e.altKey)return;
    if(e.key==='ArrowUp'||e.key==='ArrowDown'){e.preventDefault();step(e.key==='ArrowUp'?-1:1)}
  });
  for(const k of ['suite','level','sort'])$(k).onchange=()=>filter();
  $('ranges').querySelectorAll('button').forEach(b=>b.onclick=()=>{setRange(b.dataset.r);filter()});
  for(const id of layers)$(id).onchange=()=>{
    $('key').hidden=!$('kind').checked||!$('new').checked;if(id==='kind')fit();else schedule();
  };
  $('zin').onclick=()=>zoom(1.55);$('zout').onclick=()=>zoom(1/1.55);$('fit').onclick=fit;
  canvas.addEventListener('wheel',e=>{e.preventDefault();zoom(Math.exp(-.0014*e.deltaY),e.offsetX,e.offsetY)},{passive:false});
  canvas.onpointerdown=e=>{drag=[e.clientX,e.clientY,view.x,view.y];canvas.setPointerCapture(e.pointerId)};
  canvas.onlostpointercapture=()=>drag=null;
  canvas.onpointermove=e=>{
    if(drag){view.x=drag[2]-(e.clientX-drag[0])/view.s;view.y=drag[3]+(e.clientY-drag[1])/view.s;schedule()}
    $('pos').textContent='X '+Math.round(view.x+(e.offsetX-canvas.clientWidth/2)/view.s)+'　Y '+Math.round(view.y-(e.offsetY-canvas.clientHeight/2)/view.s)+'　cm';
  };
  chart.onpointermove=e=>{hover=Math.max(0,Math.min(1,(e.offsetX-47)/(chart.clientWidth-50)));schedule()};
  chart.onpointerleave=()=>{hover=null;schedule()};
  new ResizeObserver(()=>{if($('stats').hidden)fit()}).observe($('map'));
}
(async()=>{
  const [data,surface,roads,pic]=await Promise.all([read('d'),read('g'),read('l'),createImageBitmap($('building'))]);
  table=JSON.parse(new TextDecoder().decode(data));
  ground(surface);lanes=new Int32Array(roads);building=pic;
  all=table.rows;
  for(const key of ['random','validation','field','gaps','dev']){
    const subset=all.filter(r=>r.suite===key);
    if(subset.length)$('suite').append(option(key,table.meta.names[key]+' · '+subset.length+' 条'));
  }
  $('load').hidden=true;
  const hash=location.hash.slice(1).toUpperCase();
  const requested=all.find(r=>r.id===Number(hash)||routeId(r)===hash);
  if(requested)$('suite').value=requested.suite;
  summary();bind();filter(requested?.id);
})().catch(e=>{$('load').textContent='无法载入本地对比数据　'+e.message;console.error(e)});
