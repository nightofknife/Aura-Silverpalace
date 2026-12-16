// Offline only. Sample connected, level exercises on the PC mesh and check simulated traces on it.
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { cm, loadMesh, world } from '../plans/silver_city/map-viewer/scripts/navigation-mesh.mjs';
import { Surface, dist } from '../plans/silver_city/map-viewer/scripts/motion-surface.mjs';

const [command, file, arg, output] = process.argv.slice(2);
if (!file || !['sample', 'verify'].includes(command)) throw Error('sample file.json [count] [seed] | verify file.json tracks.json result.json');
const root = dirname(dirname(fileURLToPath(import.meta.url)));
const nav = join(root, 'plans/silver_city/data/extracted/pc-1.0.0.28/navigation');
const mesh = await loadMesh(nav, { vaults: false });
if (mesh.meta.map_version !== '1.0.0.28') throw Error('Unexpected PC data');
const ground = new Surface(mesh.mesh);
const initialSeed = Number(command === 'sample' ? output ?? 281216 : 281216);
if (!Number.isInteger(initialSeed) || initialSeed < 0 || initialSeed > 0xffffffff) throw Error('Invalid seed');
let seed = initialSeed;
const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
const pick = rows => rows[Math.floor(random() * rows.length)];
const offset = ([x,y,z], a, d) => [x + d*Math.cos(a), y + d*Math.sin(a), z];
const cell = ([x,y]) => [Math.floor(x/10000), Math.floor(y/10000)];
function split(p) {
  const [a,b] = cell(p);
  const h = (Math.imul(a, 73856093) ^ Math.imul(b, 19349663)) >>> 0;
  return h % 10 < 2 ? 'evaluation' : 'train';
}

function leg(p, angle, length) {
  const target = offset(p.pos,angle,length);
  const ray = mesh.query.raycast(p.ref, world(p.pos), world(target));
  if (!ray.success || ray.t < 1) return null;
  const n = Math.ceil(length/38);
  let last = p;
  for (let j = 1; j <= n; j++) {
    const next = ground.move(last, offset(p.pos, angle, j*length/n));
    if (next.contact || Math.abs(next.pos[2] - p.pos[2]) > 8) return null;
    last = next;
  }
  return last;
}

function sample(n) {
  if (!Number.isInteger(n) || n < 1 || n > 50000) throw Error('Invalid course count');
  const courses = [];
  const occupied = new Set();
  let trials = 0;
  while (courses.length < n && ++trials <= 150*n) {
    const poly = pick(mesh.polys);
    if (occupied.has(poly.ref)) continue;
    const p = {ref: poly.ref, pos: cm(mesh.query.closestPointOnPoly(poly.ref, poly.point).closestPoint)};
    const yaw = random()*2*Math.PI;
    const bend = pick([0, 0, 15, 30, 45, 60, 90, 90, 110, 135, 160, 180]) * (random() < .5 ? -1 : 1);
    const a = yaw + bend*Math.PI/180;
    try {
      const start = leg(p, yaw+Math.PI, 345+random()*835);
      if (!start) continue;
      const end = leg(p, a, 232+random()*630);
      if (!end || dist(start.pos, end.pos)<80) continue;
      const points = [p.pos, end.pos];
      if (random()<.34) {
        const c = leg(end, a + pick([-1, 1])*Math.PI/4, 280+random()*330);
        if (c && Math.abs(c.pos[2]-p.pos[2]) < 8) points.push(c.pos);
      }
      // Split by 100 m geographic cells. No route straddles a split.
      if (points.some(v => String(cell(v)) !== String(cell(start.pos)))) continue;
      occupied.add(poly.ref);
      courses.push({id: courses.length, split: split(p.pos), center_surface: poly.ref,
        start: start.pos, start_surface: start.ref, points, yaw: yaw*180/Math.PI, turn: bend});
    } catch (e) {
      if (!String(e).match(/地面连接|台阶变化/)) throw e;
    }
  }
  if (courses.length !== n) throw Error('Not enough level courses');
  const counts = Object.fromEntries(['train','evaluation'].map(s=>[s,courses.filter(c=>c.split===s).length]));
  const cells = new Set(courses.map(c => String(cell(c.start)))).size;
  console.log({trials, counts, cells});
  writeFileSync(file, JSON.stringify({schema:'pc_courses.v1',...mesh.meta, seed: initialSeed, counts, cells, trials, courses}));
}

function verify() {
  const data = JSON.parse(readFileSync(file));
  const batch = JSON.parse(readFileSync(arg));
  if (data.mesh_revision !== mesh.meta.mesh_revision || batch.mesh_revision !== data.mesh_revision) throw Error('Stale mesh');
  const results = [];
  for (const {id, track} of batch.tracks) {
    const course = data.courses[id];
    let p = {ref: course.start_surface, pos: course.start};
    let error = null, tick = 0;
    for (const [x,y] of track) {
      try {
        const dest = [x,y,p.pos[2]];
        p = ground.move(p,dest);
        if (p.contact || dist(p.pos, dest)>.1) { error='contact'; break; }
        if (Math.abs(p.pos[2]-course.start[2])>20) { error='height'; break; }
      } catch (e) { error=String(e); break; }
      tick++;
    }
    results.push({id,tick,error});
  }
  writeFileSync(output,JSON.stringify({mesh_revision: data.mesh_revision, results}));
}
try {
  if (command==='sample') sample(Number(arg??6000));
  else verify();
} finally {
  ground.query.destroy();
  mesh.close();
}
