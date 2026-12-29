// One-time adapter for the V9 offline bake. The runtime has no JS dependency.
// Retain the same seam proof, directed portal intervals, terrain and road data as V9.
import {createHash} from 'node:crypto';
import {existsSync, mkdirSync, readFileSync, writeFileSync, renameSync, openSync, closeSync, writeSync} from 'node:fs';
import {join, resolve} from 'node:path';
import {gunzipSync} from 'node:zlib';
import {endianness} from 'node:os';
import {fileURLToPath} from 'node:url';
import {partition} from '../../../plans/silver_city/map-viewer/scripts/portal-graph.mjs';
import {filterCrossFloorSeams} from '../../../plans/silver_city/map-viewer/scripts/navigation-seams.mjs';
import {checkedContacts} from '../../../plans/silver_city/map-viewer/scripts/step-contacts.mjs';
import {decodeRoads} from '../../../plans/silver_city/map-viewer/scripts/navigation-roads.mjs';
import {decodeTerrain} from '../../../plans/silver_city/map-viewer/scripts/navigation-terrain.mjs';

const packageUrl = new URL('../../../plans/silver_city/map-viewer/package.json',import.meta.url);
const data = fileURLToPath(new URL('../data/',packageUrl));
const root = resolve(process.argv[3] || join(data,'extracted/pc-1.0.0.28/navigation-walk-v9'));
if (!process.argv[2] || endianness() !== 'LE') throw Error('Expected an output directory on a little endian machine');
const out = resolve(process.argv[2]);
mkdirSync(out,{recursive:true});
const sha = (...parts) => parts.reduce((h,b)=>h.update(b),createHash('sha256')).digest('hex');
const index = JSON.parse(readFileSync(join(root,'navigation-index.json')));
const meshFile = join(root,'walk-main.detour');
const bytes = existsSync(meshFile) ? readFileSync(meshFile) : gunzipSync(readFileSync(meshFile+'.gz'));
const anchors = readFileSync(join(root,'navigation-anchors.json'));
const revision = sha(index.map_version,bytes,anchors);
if (revision !== index.mesh_revision || index.map_id !== 'SP_OW_Main' || index.stable_path_revision < 3 ||
    Math.abs(index.agent.radius_m-.42) > 1e-6 || Math.abs(index.agent.height_m-1.92) > 1e-6 ||
    Math.abs(index.agent.max_step_m-.45) > 1e-6) throw Error('Wrong map or agent');
const contacts = checkedContacts(JSON.parse(anchors).step_contacts,45);
const roads = readFileSync(join(data,'traffic/sp_ow_main.npz'));
const lips = readFileSync(join(data,'terrain',revision+'.json.gz'));
const road = decodeRoads(roads,index);
const {field:terrain} = decodeTerrain(lips,index,index.step_barriers.stage_sha256);
function unique(field) {
  const set = new Set();
  for (const bin of field.cells.values()) for(const e of bin) set.add(e);
  return [...set];
}
const lanes = unique(road), strips = unique(terrain);
// Import the same ESM instance as the existing bake scripts (one WASM heap).
const lib = await import(new URL('node_modules/recast-navigation/index.mjs',packageUrl).href);
await lib.init();
const {navMesh} = lib.importNavMesh(new Uint8Array(bytes));
const audit = filterCrossFloorSeams(navMesh,bytes);
const {polys,regions} = partition(navMesh,4,4.5);
const nf = polys.length, ne = polys.reduce((a,p)=>a+p.outgoing.length,0);
const meta = {schema:1,revision,detour_sha256:sha(bytes),road_sha256:sha(roads),terrain_sha256:sha(lips),
  polys:nf,arcs:ne,regions:regions.size,lanes:lanes.length,strips:strips.length,contacts:contacts.length,audit};
const head = Buffer.alloc(128);
Buffer.from('SCNAVV01').copy(head);
Buffer.from(revision,'hex').copy(head,8);
Buffer.from(sha(bytes,roads,lips,anchors,JSON.stringify(audit)),'hex').copy(head,40);
const counts = [nf,ne,lanes.length,strips.length,contacts.length,bytes.length,regions.size];
counts.forEach((v,i)=>head.writeUInt32LE(v,72+4*i));
head.writeFloatLE(terrain.pad,100);
const faces = new Uint32Array(nf*3);
const arcs = new Uint32Array(ne*2);
let count=0;
for(let i=0;i<nf;i++){
  const p=polys[i];
  faces[3*i]=p.ref; faces[3*i+1]=p.region.id; faces[3*i+2]=count;
  for(const e of p.outgoing){
    arcs[2*count]=e.to;
    arcs[2*count+1]=e.side | Math.round(e.low*255)<<8 | Math.round(e.high*255)<<16;
    count++;
  }
}
navMesh.destroy();
const geo = Float64Array.from([
  ...lanes.flatMap(e=>[e.x,e.y,e.z,e.dx,e.dy,e.dz]),
  ...strips.flatMap(e=>[e.x,e.y,e.z,e.tx,e.ty,e.slope,e.length,e.total,+e.compound,e.face]),
  ...contacts.flatMap(e=>[...e.start_cm,...e.normal,e.length_cm,e.slope,...e.rise_range_cm,e.face])]);
const fd=openSync(join(out,'world.part'),'w');
try{
  for(const v of [head,Buffer.from(faces.buffer),Buffer.from(arcs.buffer),Buffer.alloc(nf%2*4),Buffer.from(geo.buffer),bytes]){
    let i=0;
    while(i<v.length){const n=writeSync(fd,v,i,v.length-i);if(!n)throw Error('Short write');i+=n;}
  }
}finally{closeSync(fd);}
renameSync(join(out,'world.part'),join(out,'world.bin'));
writeFileSync(join(out,'inputs.json'),JSON.stringify(meta,null,2)+'\n');
console.log(meta);
