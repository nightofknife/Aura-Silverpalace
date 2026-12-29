// Full simulated frames. Assign one closest, same-floor motor lane per sample.
// Reverse travel along the lane is also parallel. The direction comparison is
// undefined at rest, but stopped time inside the lane still counts.
import {readFileSync,writeFileSync} from 'node:fs';
import {decodeRoads} from '../../../plans/silver_city/map-viewer/scripts/navigation-roads.mjs';
const data=new URL('../../../plans/silver_city/data/',import.meta.url);
const meta=JSON.parse(readFileSync(new URL('extracted/pc-1.0.0.28/navigation-walk-v9/navigation-index.json',data)));
const roads=decodeRoads(readFileSync(new URL('traffic/sp_ow_main.npz',data)),meta);
function lane(p){
  const bin=roads.cells.get(Math.floor(p[0]/500)*1048576+Math.floor(p[1]/500));
  let best=200*200+1e-8, nearest;
  for (const l of bin??[]){
    const x=p[0]-l.x,y=p[1]-l.y;
    const t=Math.min(1,Math.max(0,(x*l.dx+y*l.dy)*l.inv));
    if(Math.abs(p[2]-l.z-l.dz*t)>100) continue;
    const d=(x-t*l.dx)**2+(y-t*l.dy)**2;
    if(d<best){nearest=l;best=d;}
  }
  return nearest;
}
function measure({frames,n,suite}){
  const stats={n,suite,elapsed_s:0,fast_s:0,slow_s:0,stop_s:0,fast_m:0,slow_m:0,lane_m:0,lane_s:0,
    lane_slow_s:0,lane_stop_s:0,along_m:0,cross_m:0,oblique_m:0,inside_max_s:0,entries:0,drops:0};
  let active=0,mode=0;
  for(let i=1;i<frames.length;i++){
    const a=frames[i-1],b=frames[i],dt=b[3],x=b[0]-a[0],y=b[1]-a[1],d=Math.hypot(x,y);
    const speed=d/dt;
    stats.elapsed_s+=dt;
    if(speed>=650){stats.fast_s+=dt;stats.fast_m+=d/100;}
    if(speed<2)stats.stop_s+=dt;
    else if(speed<=200){stats.slow_s+=dt;stats.slow_m+=d/100;}
    if(i>40&&i<frames.length-40){
      if(speed>=650){if(mode===2)stats.drops++;mode=1;}
      else if(mode===1&&speed<=200)mode=2;
    }
    const l=lane([(a[0]+b[0])/2,(a[1]+b[1])/2,(a[2]+b[2])/2]);
    if(!l){active=0;continue;}
    if(active===0)stats.entries++;
    active+=dt;stats.lane_s+=dt;stats.lane_m+=d/100;
    stats.inside_max_s=Math.max(stats.inside_max_s,active);
    if(speed<=200)stats.lane_slow_s+=dt;
    if(speed<2)stats.lane_stop_s+=dt;
    if(d===0)continue;
    const cosine=Math.abs(l.dx*x+l.dy*y)*Math.sqrt(l.inv)/d;
    if(cosine>=Math.cos(Math.PI/6))stats.along_m+=d/100;
    else if(cosine<=.5)stats.cross_m+=d/100;
    else stats.oblique_m+=d/100;
  }
  return stats;
}
for(const path of process.argv.slice(2)){
  if(!path.endsWith('.frames.json'))throw Error('Expected a cadence capture');
  const rows=JSON.parse(readFileSync(path)).map(measure);
  const totals={};
  for(const suite of new Set(rows.map(q=>q.suite))){
    const selected=rows.filter(q=>q.suite===suite),t={};
    for(const k of Object.keys(selected[0])){
      if(k==='n'||k==='suite')continue;
      t[k]=k==='inside_max_s'?Math.max(...selected.map(x=>x[k])):selected.reduce((v,r)=>v+r[k],0);
    }
    t.fast_pct=100*t.fast_s/t.elapsed_s;
    t.cross_pct=t.lane_m?100*t.cross_m/t.lane_m:0;
    totals[suite]=t;
    console.log(path,suite,JSON.stringify(t,(k,v)=>typeof v==='number'?+v.toFixed(3):v));
  }
  writeFileSync(path.replace(/\.frames\.json$/,'.road.json'),JSON.stringify({rows,totals},null,2)+'\n');
}
