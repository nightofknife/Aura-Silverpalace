// Static road occupancy costs in world XYZ centimetres. The source is the
// same directed lane bundle used by TrafficPredictor, including junctions.
// Lanes are centre lines, not the measured boundary of a street.
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { unzipSync } from 'fflate';

const ROAD_FILE = new URL('../../data/traffic/sp_ow_main.npz', import.meta.url);
const CELL = 500;
const REACH = 410;
const LANE = 200;
const FLOOR = 100;
const key = (x,y) => x * 1048576 + y;

// Only the three numeric arrays emitted by export_pc_traffic.py are allowed.
// Decode the header as data, never execute the Python representation.
function array(bytes, type, dimensions, size) {
  if (!bytes || bytes.length < 10 || bytes[0] !== 147 ||
      new TextDecoder().decode(bytes.subarray(1,6)) !== 'NUMPY' || bytes[6] !== 1)
    throw Error('Invalid road array');
  const offset = 10 + bytes[8] + bytes[9]*256;
  const header = new TextDecoder().decode(bytes.subarray(10,offset));
  const shape = header.match(/'shape':\s*\(([\d, ]+)\)/)?.[1].split(',').map(s=>s.trim()).filter(Boolean).map(Number);
  const layout = header.match(/'fortran_order':\s*(True|False)/)?.[1];
  if (!shape || !layout || shape.length !== dimensions ||
      !header.includes("'descr': '"+type+"'") || !shape.every(Number.isSafeInteger) ||
      offset + size*shape.reduce((a,b)=>a*b,1) !== bytes.length) throw Error('Road array layout');
  return {data:new DataView(bytes.buffer,bytes.byteOffset+offset,bytes.length-offset), shape, column:layout==='True'};
}

export function decodeRoads(bytes, meta) {
  const zip = unzipSync(bytes, {filter:entry=>['manifest.npy','origins.npy','steps.npy'].includes(entry.name)
      && entry.originalSize < 16*1024*1024});
  const {data} = array(zip['manifest.npy'],'|u1',1,1);
  const source = JSON.parse(new TextDecoder().decode(data));
  if (source.schema !== 1 || source.map_id !== meta.map_id ||
      source.input_mesh_set !== 'PC '+meta.map_version) throw Error('Incompatible road map');
  const origins = array(zip['origins.npy'],'<i4',2,4);
  const steps = array(zip['steps.npy'],'<i2',2,2);
  const rows = Object.entries(source.lines);
  if (origins.shape[0] !== rows.length || origins.shape[1] !== 3 || steps.shape[0] !== 3)
    throw Error('Road array dimensions');
  let index = 0;
  const lines = [];
  for (const [k,[id,spec]] of rows.entries()) {
    const count = spec[1];
    if (!Number.isSafeInteger(count) || count<1 || index+count>steps.shape[1]) throw Error('Road point count');
    if (id.startsWith('tram:')) { index+=count; continue; }
    const p = [0,1,2].map(i=>origins.data.getInt32((origins.column ? k+i*rows.length : k*3+i)*4,true));
    const xyz = [p.map(v=>v*.1)];
    for (let n=0;n<count;n++,index++) {
      for(let i=0;i<3;i++)
        p[i] += steps.data.getInt16((steps.column ? index*3+i : i*steps.shape[1]+index)*2,true);
      xyz.push(p.map(v=>v*.1));
    }
    lines.push(xyz);
  }
  if (index!==steps.shape[1] || !lines.length) throw Error('Incomplete road geometry');
  return new RoadField(lines);
}

// Coalesce straight runs, bounding the 3D error of every original knot.
// Short segments limit the size of each indexed rectangle at intersections.
function segments(line, visit) {
  function split(first,last) {
    const a=line[first], b=line[last];
    let error=9, cut=-1;
    for(let i=first+1;i<last;i++){
      const t=(i-first)/(last-first), p=line[i];
      const dx=p[0]-a[0]-(b[0]-a[0])*t, dy=p[1]-a[1]-(b[1]-a[1])*t, dz=p[2]-a[2]-(b[2]-a[2])*t;
      const d=dx*dx+dy*dy+dz*dz;
      if(d>error){error=d;cut=i;}
    }
    if(cut<0)visit(a,b);
    else {split(first,cut);split(cut,last);}
  }
  for(let i=0;i+1<line.length;i+=12)split(i,Math.min(i+12,line.length-1));
}

export class RoadField {
  constructor(lines) {
    this.cells=new Map();
    this.count=lines.length;
    for(const line of lines) segments(line, (a,b)=>{
      const [x,y,z]=a, dx=b[0]-x, dy=b[1]-y, dz=b[2]-z;
      const length=dx*dx+dy*dy;
      if(length<1e-6)return;
      const edge={x,y,z,dx,dy,dz,inv:1/length};
      const x1=Math.floor((Math.max(x,b[0])+REACH)/CELL), y1=Math.floor((Math.max(y,b[1])+REACH)/CELL);
      for(let i=Math.floor((Math.min(x,b[0])-REACH)/CELL);i<=x1;i++)
        for(let j=Math.floor((Math.min(y,b[1])-REACH)/CELL);j<=y1;j++){
          const bin=key(i,j);
          if(!this.cells.has(bin))this.cells.set(bin,[]);
          this.cells.get(bin).push(edge);
        }
    });
  }

  distance(p) {
    const edges=this.cells.get(key(Math.floor(p[0]/CELL),Math.floor(p[1]/CELL)));
    if(!edges)return REACH;
    let best=REACH*REACH;
    for(const e of edges){
      const x=p[0]-e.x, y=p[1]-e.y;
      const t=Math.max(0,Math.min(1,(x*e.dx+y*e.dy)*e.inv));
      const u=x-e.dx*t, v=y-e.dy*t, d=u*u+v*v;
      if(d<best && Math.abs(p[2]-e.z-e.dz*t)<=FLOOR)best=d;
    }
    return Math.sqrt(best);
  }

  penalty(p) {
    return weight(this.distance(p));
  }

  // Length-weighted integration charges long travel along lanes more than
  // crossing them promptly. Multiple overlapping turns count only once.
  measure(points, step=60, limit=Infinity) {
    let inside=0, weighted=0;
    for(let i=1;i<points.length;i++){
      const a=points[i-1], b=points[i], x=b[0]-a[0], y=b[1]-a[1], z=b[2]-a[2];
      const full=Math.hypot(x,y);
      if (!full) continue;
      const length=Math.min(full,limit), n=Math.max(1,Math.ceil(length/step));
      for(let j=0;j<n;j++){
        const t=(j+.5)/n*length/full;
        const d=this.distance([a[0]+x*t,a[1]+y*t,a[2]+z*t]);
        if(d<=LANE)inside+=length/n;
        weighted+=weight(d)*length/n;
      }
      limit-=length;
      if(limit<=0)break;
    }
    return {lane_cm:Math.round(inside),road_cost_cm:Math.round(weighted)};
  }

  // Local candidates are already collision screened. Prefer the shoulder
  // in a near tie, measuring only the same forward range for all choices.
  // Turning out of contact and holding for a vehicle never use this order.
  rank(start, traces, costs) {
    const paths=traces.map(t=>[start,...Array.from({length:t.length/3},(_,i)=>t.slice(3*i,3*i+3))]);
    const prefix=Math.min(1200,...paths.map(points=>points.slice(1).reduce((sum,p,i)=>
      sum+Math.hypot(p[0]-points[i][0],p[1]-points[i][1]),0)));
    return paths.map((p,i)=>({i,score:costs[i]+.035*this.measure(p,60,prefix).road_cost_cm}))
      .sort((a,b)=>a.score-b.score).map(x=>x.i);
  }
}

function weight(distance) {
  const x=Math.max(0,1-distance/REACH);
  return 2.4*x*x*(3-2*x);
}

export function attachRoads(mesh, file=ROAD_FILE) {
  delete mesh.roads;
  delete mesh.roadInfo;
  if(mesh.meta.map_id!=='SP_OW_Main')return;
  try {
    const bytes=readFileSync(file);
    mesh.roads=decodeRoads(bytes,mesh.meta);
    mesh.roadInfo={available:true,lanes:mesh.roads.count,band_cm:LANE,reach_cm:REACH,
      vertical_cm:FLOOR,sha256:createHash('sha256').update(bytes).digest('hex')};
  } catch(error) {
    // A missing or mismatched optional map must never block a legal walk.
    mesh.roadInfo={available:false,reason:error.code==='ENOENT'?'missing':error.message};
  }
}
