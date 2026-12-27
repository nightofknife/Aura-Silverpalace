// Directed, finite costs on the same floor as reconstructed collision lips.
// Keep walk topology, arrival time, and the actor's choice of gait independent.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { gunzipSync } from 'node:zlib';

const cell = 480;
const key = (i,j) => i*1048576+j;
const xyz = p => Array.isArray(p) && p.length===3 && p.every(v=>Number.isFinite(v) && Math.abs(v)<1e6);

// Price the strongest overlapping strip, once. Adjacent raw triangles or a
// subdivided walking trace must not multiply the exposure at a single point.
function weight(intervals) {
  if (intervals.length===1) {
    const {lo,hi,density} = intervals[0];
    return (hi-lo)*density;
  }
  let total=0, left=1;
  for (const q of intervals) left=Math.min(left,q.lo);
  while (left<1) {
    let next=1, strongest=0;
    for (const {lo,hi,density} of intervals) {
      if (lo>left) next=Math.min(next,lo);
      else if (hi>left) {
        strongest=Math.max(strongest,density);
        next=Math.min(next,hi);
      }
    }
    total+=(next-left)*strongest;
    left=next;
  }
  return total;
}

export class TerrainField {
  constructor(rows, options) {
    const {radius,sprint_cm_s} = options;
    // One capsule radius plus one 20 Hz sprint frame of tracking room.
    this.pad = radius + sprint_cm_s/20;
    this.cells = new Map();
    this.count = rows.length;
    const pad = Math.SQRT2*this.pad+cell/2;
    for (const [a,b,kind,first,total,face] of rows) {
      if (!xyz(a) || !xyz(b) || !['strip','compound'].includes(kind) ||
          !Number.isSafeInteger(face) || face<0 || !Number.isFinite(first) || !Number.isFinite(total) ||
          first<=0 || total<first || total>110) throw Error('Invalid terrain interval');
      const [x,y,z]=a, length=Math.hypot(b[0]-x,b[1]-y);
      if (length<.1 || length>10000 || Math.abs(b[2]-z)>length*.004+.2)
        throw Error('Invalid terrain edge');
      const edge={x,y,z,tx:(b[0]-x)/length,ty:(b[1]-y)/length,
        slope:(b[2]-z)/length,length,compound:kind==='compound',total,face};
      // Each query chunk occupies at most one cell-width on either axis.
      // Index by its midpoint with half that width of additional broad phase.
      const x1=Math.floor((Math.max(x,b[0])+pad)/cell), y1=Math.floor((Math.max(y,b[1])+pad)/cell);
      for (let i=Math.floor((Math.min(x,b[0])-pad)/cell);i<=x1;i++) {
        for (let j=Math.floor((Math.min(y,b[1])-pad)/cell);j<=y1;j++) {
          const bin=key(i,j);
          if (!this.cells.has(bin)) this.cells.set(bin,[]);
          this.cells.get(bin).push(edge);
        }
      }
    }
  }

  cost(a,b,hits=null) {
    const dx=b[0]-a[0], dy=b[1]-a[1], dz=b[2]-a[2];
    const n=Math.ceil(Math.max(Math.abs(dx),Math.abs(dy))/cell);
    if (!n) return 0;
    const length=Math.hypot(dx,dy), pad=this.pad;
    let sum=0;
    for (let j=0;j<n;j++) {
      const mid=(j+.5)/n;
      const near=this.cells.get(key(Math.floor((a[0]+dx*mid)/cell),Math.floor((a[1]+dy*mid)/cell)));
      if (!near) continue;
      let intervals=null;
      for (const e of near) {
        const x=a[0]-e.x, y=a[1]-e.y;
        const s=x*e.tx+y*e.ty, ds=dx*e.tx+dy*e.ty;
        const u=x*e.ty-y*e.tx, du=dx*e.ty-dy*e.tx;
        const h=a[2]-e.z-s*e.slope, dh=dz-ds*e.slope;
        // Clip XYZ exactly in the local frame of the lip. The support may
        // be smoothed to either level by Detour; do not price another floor.
        let lo=j/n, hi=(j+1)/n;
        if (Math.abs(du)<1e-9) {
          if (Math.abs(u)>pad) continue;
        } else {
          const p=(-pad-u)/du, q=(pad-u)/du;
          lo=Math.max(lo,Math.min(p,q)); hi=Math.min(hi,Math.max(p,q));
          if (lo>=hi) continue;
        }
        if (Math.abs(ds)<1e-9) {
          if (s < -pad || s > e.length+pad) continue;
        } else {
          const p=(-pad-s)/ds, q=(e.length+pad-s)/ds;
          lo=Math.max(lo,Math.min(p,q)); hi=Math.min(hi,Math.max(p,q));
          if (lo>=hi) continue;
        }
        if (Math.abs(dh)<1e-9) {
          if (h < -e.total-30 || h>30) continue;
        } else {
          const p=(-e.total-30-h)/dh, q=(30-h)/dh;
          lo=Math.max(lo,Math.min(p,q)); hi=Math.min(hi,Math.max(p,q));
          if (lo>=hi) continue;
        }
        // A near-limit ascent is legal. Running down two close lips is
        // riskier. Parallel travel near the edge keeps a smaller buffer.
        const outward=Math.max(0,-du/length);
        const density=e.compound ? 4+9*outward : 2+2*outward;
        (intervals ??= []).push({lo,hi,density});
        if (hits) hits.set(e.face,Math.max(e.total,hits.get(e.face)??0));
      }
      if (intervals) sum+=weight(intervals);
    }
    return sum*length;
  }

  measure(points) {
    const hits=new Map();
    let cost=0, peak=0;
    for (let i=1;i<points.length;i++) cost+=this.cost(points[i-1],points[i],hits);
    for (const drop of hits.values()) peak=Math.max(peak,drop);
    return {terrain_cost_cm:Math.round(cost),drops:hits.size,max_drop_cm:peak};
  }
}

export function decodeTerrain(bytes, meta, stage) {
  const data=JSON.parse(gunzipSync(bytes,{maxOutputLength:16*1024*1024}));
  const {options,counts,edges}=data;
  if (data.schema!=='silver_terrain.v1' || ['map_id','map_version','mesh_revision'].some(k=>data[k]!==meta[k]) ||
      !stage || data.stage_sha256!==stage || !['radius','height','step'].every((k,i)=>
        Math.abs(options[k]-meta.agent[['radius_m','height_m','max_step_m'][i]]*100)<.01))
    throw Error('Terrain map, stage or capsule mismatch');
  if (!Array.isArray(edges) || !(options.sprint_cm_s>0 && options.sprint_cm_s<2000) ||
      counts.strip+counts.compound!==edges.length ||
      counts.compound!==edges.filter(e=>e[2]==='compound').length) throw Error('Invalid terrain survey');
  return {field:new TerrainField(edges,options),info:{available:true,
    sha256:createHash('sha256').update(bytes).digest('hex'),compound:counts.compound,strip:counts.strip}};
}

export function attachTerrain(mesh, stage, file=process.env.SILVER_NAV_TERRAIN) {
  delete mesh.terrain;
  delete mesh.terrainInfo;
  delete mesh.meta.terrain;
  const revision=mesh.meta.mesh_revision;
  if (!stage || !revision || file===false) return;
  try {
    const path=file || new URL('../../data/terrain/'+revision+'.json.gz', import.meta.url);
    const {field,info}=decodeTerrain(readFileSync(path),mesh.meta,stage);
    mesh.terrain=field;
    mesh.terrainInfo=info;
  } catch (error) {
    mesh.terrainInfo={available:false,reason:error.code==='ENOENT'?'missing':error.message};
  }
  mesh.meta.terrain=mesh.terrainInfo;
}
