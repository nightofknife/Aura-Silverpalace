// Offline only. Detect nearby *support* changes before Recast smoothing.
// No asset names, recorded paths or per-location exceptions are inputs.
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync as read, writeFileSync as write } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { gzipSync } from 'node:zlib';
import { candidates, edgeOf, gridFor, readStage } from './step-candidates.mjs';
import { appendTriangles } from './step-barriers.mjs';
import { loadSupports } from './recast-supports.mjs';
import { planeTriangles } from './recast-plane-supports.mjs';

const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const fixed = x => Math.round(x * 10) / 10;

// The nominal PC sprint covers ~105 cm in three 20 Hz control frames.
// This is a survey horizon, never a command to the walking controller.
export function settings(agent) {
  const radius = fixed(agent.radius_m * 100), step = fixed(agent.max_step_m * 100);
  if (!(radius > 0 && step > 0 && agent.height_m > 0)) throw Error('Missing capsule parameters');
  return {
    radius, step, height: agent.height_m * 100,
    sprint_cm_s: 701, horizon_s: .15, tolerance: 3,
    near: Math.round(.28 * radius), minRiser: .60 * step, pitch: radius,
  };
}

// Positive u points off the top edge. Ignore profiles with missing evidence,
// buried lips, merely coplanar joins, or a normal flight of small stairs.
export function classify(support, opts) {
  const {radius, step, near, minRiser, tolerance, sprint_cm_s, horizon_s} = opts;
  const first = -support(near);
  if (!(first >= minRiser && first <= step+tolerance &&
      Math.abs(support(-near)) <= tolerance && Math.abs(support(-radius)) <= tolerance)) return null;
  const reach = sprint_cm_s * horizon_s;
  const n = Math.ceil((reach - near) / (radius / 2));
  let last = first;
  for (let i = 1; i <= n; i++) {
    const next = -support(near + (reach-near)*i/n);
    if (!(next >= last-tolerance && next-last <= step+tolerance)) return null;
    // Require a distinct second descent, not accumulated variation on a slope.
    if (next-last >= step*.3 && next > step+tolerance)
      return {kind: 'compound', first, total: next};
    last = next;
  }
  // A raised strip has another low support behind the lip. A single step onto
  // a terrace without a return to lower ground gets no penalty.
  if (first < step*.86) return null;
  const arc = sprint_cm_s / (100*Math.PI/180);
  for (let u = radius*2; u <= arc; u += radius) {
    const back = -support(-u);
    if (back >= minRiser && back <= 2*step+tolerance) {
      const beyond = -support(-u-radius);
      if (beyond >= back-tolerance && beyond <= back+step+tolerance)
        return {kind: 'strip', first, total: first};
    }
    if (!(Math.abs(back) <= tolerance)) break;
  }
  return null;
}

// Highest near-horizontal supporting triangle at this XY, relative to the
// lip. Inspect the full headroom above it so a buried ledge is not exposed.
function supportAt({v,f}, grid, x, y, z, opts) {
  const {w,h,x0,y0,inv,index,members,span} = grid;
  const i = Math.floor((x-x0)*inv), j = Math.floor((y-y0)*inv);
  if (i<0 || j<0 || i>=w || j>=h) return NaN;
  const cell = j*w+i, ceiling = z+opts.height, bottom = z-2*opts.step-opts.tolerance;
  let top = -Infinity;
  for (let k = cell ? index[cell-1] : 0; k < index[cell]; k++) {
    const face = members[k], packed = span[face];
    if (packed>>>16 > ceiling+500 || (packed&65535) < bottom+500) continue;
    const a = f[3*face]*3, b = f[3*face+1]*3, c = f[3*face+2]*3;
    const ax = 100*v[a], ay = -100*v[a+2];
    const bx = 100*v[b]-ax, by = -100*v[b+2]-ay;
    const cx = 100*v[c]-ax, cy = -100*v[c+2]-ay;
    const u = (x-ax)*cy-(y-ay)*cx, t = (y-ay)*bx-(x-ax)*by;
    const den = bx*cy-by*cx;
    if (u < -1e-5 || t < -1e-5 || u+t > den+1e-5 || den < 1e-6) continue;
    const az = 100*v[a+1];
    const floor = az + ((100*v[b+1]-az)*u + (100*v[c+1]-az)*t) / den;
    if (floor <= ceiling && floor >= bottom && floor > top) top = floor;
  }
  return Number.isFinite(top) ? top-z : NaN;
}

export function survey(stage, opts) {
  // Screen close to the lip. A floor one capsule radius out may already
  // be below a second riser and would miss the first step entirely.
  const list = candidates(stage, {radius: opts.near, threshold: opts.minRiser,
    step: opts.step+opts.tolerance-opts.minRiser, minLength: opts.radius/2});
  const grid = gridFor(stage);
  const edges = [], counts = {candidates: list.candidates.length, profiles: 0, compound: 0, strip: 0};
  for (const [face, corner] of list.candidates) {
    const e = edgeOf(stage.v, stage.f, face, corner);
    const [x,y,z] = e.anchor, [nx,ny] = e.normal;
    const n = Math.ceil(e.length / opts.pitch);
    let prev = null;
    for (let i=0;i<n;i++) {
      const s = e.length*(i+.5)/n, a=x-ny*s, b=y+nx*s, c=z+e.slope*s;
      counts.profiles++;
      const hit = classify(u=>supportAt(stage, grid, a-nx*u, b-ny*u, c, opts), opts);
      if (!hit) { prev=null; continue; }
      const start = e.length*i/n, end = e.length*(i+1)/n;
      const p = s => [fixed(x-ny*s),fixed(y+nx*s),fixed(z+e.slope*s)];
      if (prev && prev[2]===hit.kind && Math.abs(prev[3]-hit.first)<1 && Math.abs(prev[4]-hit.total)<1) {
        prev[1]=p(end);
      } else {
        prev=[p(start),p(end),hit.kind,fixed(hit.first),fixed(hit.total),face];
        edges.push(prev);
        counts[hit.kind]++;
      }
    }
  }
  return {counts, edges};
}

// Reuse only supports that were actually published in this bake. The raw
// vertical face numbers stay unchanged. Never substitute a gap-spanning
// rectangle for an omitted floor or reselect instances on a newer map.
function withSupports(root,stage,build,index) {
  const bake=JSON.parse(read(join(root,'walk-main-build.json')));
  if (bake.detour_sha256!==build.detour_sha256) throw Error('Wrong Detour bake for terrain');
  const support=loadSupports(join(root,'support-survey.json'),stage.v,stage.f,stage.geometry,
    {map_id:index.map_id,map_version:index.map_version,parent_mesh_revision:build.sources.parent_mesh_revision});
  if (support.audit.sha256!==build.sources.support_survey_sha256 ||
      support.audit.binary_sha256!==bake.support_surfaces.binary_sha256)
    throw Error('Published support does not match terrain source');
  const packed=[...support.packed];
  const audit=bake.plane_supports;
  if (audit || build.plane_supports_sha256) {
    const source=read(join(root,'plane-supports.json'));
    const selection=read(join(root,'selected-plane-supports.json'));
    if (!audit || sha(source)!==audit.sha256 || sha(source)!==build.plane_supports_sha256 ||
        sha(selection)!==audit.selection_sha256) throw Error('Terrain plane source mismatch');
    const {instances,shape,stage_sha256}=JSON.parse(source);
    if (stage_sha256!==stage.digest) throw Error('Terrain plane stage mismatch');
    const rows=new Map(instances.map(row=>[[row.cell,row.component_offset,row.instance].join('/'),row]));
    const data=[];
    for (const item of JSON.parse(selection).accepted) {
      const row=rows.get(item.key);
      if (!row || row.pose_sha256!==item.pose_sha256) throw Error('Unknown published plane');
      for (const tri of planeTriangles(row,shape))
        for (const [x,y,z] of tri) data.push(.01*x,.01*z,-.01*y);
    }
    if (sha(Float32Array.from(data))!==audit.binary_sha256) throw Error('Published plane geometry mismatch');
    packed.push(...data);
  }
  const raster=appendTriangles({vertices:stage.v,indices:stage.f},{packed:Float32Array.from(packed)});
  return {...stage,v:raster.vertices,f:raster.indices};
}

export function build(root, stageDir, output) {
  const index = JSON.parse(read(join(root,'navigation-index.json')));
  const build = JSON.parse(read(join(root,'precision-build.json')));
  const {map_id,map_version,mesh_revision,agent} = index;
  let stage = readStage(stageDir);
  const hashes = {positions_sha256:sha(stage.v),triangles_sha256:sha(stage.f),
    geometry_sha256:sha(read(join(stageDir,'geometry-info.json')))};
  if (mesh_revision!==build.mesh_revision || stage.digest!==index.step_barriers.stage_sha256 ||
      Object.keys(hashes).some(k=>hashes[k]!==build.sources.bake[k]))
    throw Error('Terrain source does not match precision bake');
  stage=withSupports(root,stage,build,index);
  if (build.plane_supports_sha256) hashes.plane_supports_sha256=build.plane_supports_sha256;
  const options = settings(agent);
  const {counts,edges} = survey(stage,options);
  const data = {schema:'silver_terrain.v1',map_id,map_version,mesh_revision,stage_sha256:stage.digest,
    source:hashes,options,counts,edges};
  const bytes = gzipSync(JSON.stringify(data),{level:9});
  const file = output || join(root,'..','..','..','terrain',mesh_revision+'.json.gz');
  mkdirSync(dirname(file),{recursive:true});
  write(file,bytes);
  return {file,mesh_revision,counts,bytes:bytes.length,sha256:sha(bytes)};
}

if (import.meta.url===pathToFileURL(resolve(process.argv[1] || '.')).href) {
  const [root,stage,output] = process.argv.slice(2);
  if (!root || !stage) throw Error('Expected map directory, raw Recast stage and optional output .json.gz');
  console.log(JSON.stringify(build(resolve(root),resolve(stage),output),null,2));
}
