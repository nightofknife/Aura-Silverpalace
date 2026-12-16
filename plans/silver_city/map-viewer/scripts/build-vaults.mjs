import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { BufferGeometry, BufferAttribute, Ray, DoubleSide } from 'three';
import { MeshBVH } from 'three-mesh-bvh';
import { loadMesh, cm, world } from './navigation-mesh.mjs';
import { boundaries, category, pairs, survey } from './vault-geometry.mjs';
import { destructibleAt, readDestructibles } from './destructible-sources.mjs';

const root = process.env.GRAYBOX_NAV_SOURCE;
const stage = process.env.GRAYBOX_RECAST_STAGE ?? join(root, '.work/recast');
const read = name => JSON.parse(readFileSync(join(root, name), 'utf8'));
const mesh = await loadMesh(root, { vaults: false });
const build = read('walk-main-build.json');
const info = JSON.parse(readFileSync(join(stage, 'geometry-info.json')));
if (JSON.stringify(info) !== JSON.stringify(build.geometry)) throw Error('Collision stage and mesh build disagree');
const raw = read('fastgeo-main/model.json');
const review = read('generated-slab-review.json');
if (review.revision !== info.fastgeo.review_revision || raw.triangles !== review.source_triangle_count) {
  throw Error('Collision review mismatch');
}
const triangles = readFileSync(join(stage, 'triangle-indices.u32'));
const vertices = readFileSync(join(stage, 'positions.f32'));
if (triangles.length !== info.triangles * 12 || vertices.length !== info.vertices * 12) throw Error('Truncated geometry');
const geom = new BufferGeometry();
geom.setIndex(new BufferAttribute(new Uint32Array(triangles.buffer, triangles.byteOffset, triangles.length / 4), 1));
geom.setAttribute('position', new BufferAttribute(new Float32Array(vertices.buffer, vertices.byteOffset, vertices.length / 4), 3));
const bvh = new MeshBVH(geom, { indirect: true });
const ray = new Ray();
function cast(x, y, z, dx, dy, dz, length) {
  ray.origin.set(x / 100, z / 100, -y / 100);
  ray.direction.set(dx, dz, -dy);
  return bvh.raycastFirst(ray, DoubleSide, 0, length / 100);
}

// Undo the filtering in prepare_recast_input.py without relying on the viewer's simplified mesh.
const excluded = review.parts.filter(p => p.category !== 'air_wall').sort((a, b) => a.first_triangle - b.first_triangle);
const air = new Set(review.parts.filter(p => p.category === 'air_wall').map(p => p.placement));
const airBounds = review.parts.filter(p => p.category === 'air_wall').map(p => p.bounds_m);
const ordinary = [];
if (info.ordinary_air_wall_hash) {
  const bytes = readFileSync(join(stage, 'ordinary-air-walls.json'));
  if (createHash('sha256').update(bytes).digest('hex') !== info.ordinary_air_wall_hash)
    throw Error('Ordinary air wall source mismatch');
  for (const row of JSON.parse(bytes)) {
    // FastGeo placements are nonnegative. -1 is a regular unnamed BodySetup.
    row.placement = -1 - row.placement;
    ordinary.push(row);
    air.add(row.placement);
    airBounds.push(row.bounds_m);
  }
}
let removed = 0;
const shifts = excluded.map(p => {
  const offset = p.first_triangle - removed;
  removed += p.end_triangle - p.first_triangle;
  return { offset, removed };
});
const base = info.triangles - raw.triangles + removed;
const destructibles = readDestructibles(root, info);
if (destructibles.length && destructibles.at(-1).end_triangle !== base)
  throw Error('Destructible range does not end at the FastGeo boundary');
function source(hit) {
  let index = hit.faceIndex - base;
  if (index < 0) {
    const prop = destructibleAt(destructibles, hit.faceIndex);
    if (prop) return { name: prop.name, placement: prop.id, destructible: true };
    const wall = ordinary.find(p => p.first_triangle <= hit.faceIndex && hit.faceIndex < p.end_triangle);
    return { name: 'BodySetup', placement: wall?.placement ?? -1 };
  }
  let left = 0, right = shifts.length;
  while (left < right) {
    const mid = (left + right) >>> 1;
    if (shifts[mid].offset <= index) left = mid + 1;
    else right = mid;
  }
  if (left) index += shifts[left - 1].removed;
  let lo = 0, hi = raw.parts.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (raw.parts[mid][0] <= index) lo = mid + 1;
    else hi = mid;
  }
  const [, placement, , , name] = raw.parts[lo];
  return { name, placement };
}

function anchor(edge, p) {
  const ref = mesh.polys[edge.id].ref;
  const point = [p[0] - edge.nx * survey.inset_cm, p[1] - edge.ny * survey.inset_cm, p[2]];
  let hit = mesh.query.closestPointOnPoly(ref, world(point));
  // At a corner the inward normal can leave a narrow triangle. Stay in that
  // convex face by interpolating towards its own centroid, never snapping across.
  if (!hit.success || !hit.isPointOverPoly) {
    const center = cm(mesh.polys[edge.id].point);
    const t = Math.min(1, survey.inset_cm / Math.hypot(center[0] - p[0], center[1] - p[1]));
    hit = mesh.query.closestPointOnPoly(ref, world(p.map((v, i) => v + t * (center[i] - v))));
  }
  if (!hit.success || !hit.isPointOverPoly) return null;
  return { surface: ref, feet_cm: cm(hit.closestPoint) };
}

function room(a, nx, ny) {
  const [x, y, z] = a.feet_cm;
  const max = survey.runout_probe_cm;
  const r = mesh.query.raycast(a.surface, world(a.feet_cm), world([x + nx * max, y + ny * max, z]));
  return r.success ? Math.round(max * Math.min(1, r.t)) : null;
}

const stats = { pairs: 0, rejected: {}, categories: {} };
const reject = key => { stats.rejected[key] = (stats.rejected[key] ?? 0) + 1; };
const rows = [], occupied = new Set();
function inspect({ edge, other, p, q }) {
  stats.pairs++;
  if (mesh.polys[edge.id].outgoing.some(e => e.to === other.id)) return reject('already_connected');
  let a = anchor(edge, p), b = anchor(other, q);
  if (!a || !b) return reject('outside_face');
  if (b.feet_cm[2] < a.feet_cm[2]) [a, b] = [b, a];
  const [x, y, z] = a.feet_cm, [u, v, w] = b.feet_cm;
  const span = Math.hypot(u - x, v - y);
  const nx = (u - x) / span, ny = (v - y) / span;
  if (w - z > survey.vertical_cm) return reject('layer');
  const key = [Math.round((x + u) / 120), Math.round((y + v) / 120), Math.round(z / 50),
    Math.round(w / 50), Math.round(Math.abs(nx) * 3)].join('/');
  if (occupied.has(key)) return reject('duplicate');
  // The near-vertical face is essential. A gap in navigation alone is not an obstacle.
  const hit = cast(x, y, z + survey.min_rise_cm, nx, ny, 0, span);
  if (!hit || Math.abs(hit.face.normal.y) > .62) return reject('no_riser');
  const obj = source(hit);
  if (air.has(obj.placement)) return reject('air_wall');
  const entry = hit.distance * 100;
  if (entry < 12 || entry >= span - 12) return reject('end_blocked');
  const back = cast(u, v, z + survey.min_rise_cm, -nx, -ny, 0, span);
  const exit = back ? span - back.distance * 100 : entry;
  if (back && air.has(source(back).placement)) return reject('air_wall');
  const limit = z + survey.relief_cm;
  // A column still blocking at the top of the scan is not a measured low obstacle.
  if (cast(x, y, limit, nx, ny, 0, span)) return reject('tall');
  let peak = w, clearance = survey.headroom_probe_cm, crown = null;
  const count = Math.ceil(span / 18);
  for (let i = -2; i <= count; i++) {
    const d = i === -2 ? entry + 2 : i === -1 ? Math.max(entry, exit - 2) : span * i / count;
    const sx = x + d * nx, sy = y + d * ny;
    const top = cast(sx, sy, limit, 0, 0, -1, survey.relief_cm + 60);
    if (!top) return reject('unsupported');
    const h = top.point.y * 100;
    if (h < z - 50 || (i === 0 && Math.abs(h - z) > 30) ||
        (i === count && Math.abs(h - w) > 30)) return reject('ground_gap');
    if (h > peak) peak = h;
    if (h >= z + survey.min_rise_cm) {
      const cap = source(top);
      if (air.has(cap.placement)) return reject('air_wall');
      if (cap.placement === obj.placement) crown = Math.max(crown ?? h, h);
    }
  }
  if (crown === null || peak - crown > 40) return reject('no_matching_cap');
  if (airBounds.some(([lo, hi]) => Math.min(x, u) - 20 <= hi[0] * 100 && Math.max(x, u) + 20 >= lo[0] * 100 &&
      -Math.max(y, v) - 20 <= hi[2] * 100 && -Math.min(y, v) + 20 >= lo[2] * 100 &&
      peak + 5 >= lo[1] * 100 && z <= hi[1] * 100)) return reject('air_wall');
  const ledge = peak - w < survey.min_rise_cm;
  if (!ledge && (!back || exit <= entry + 1 || exit > span - 12)) return reject('no_far_edge');
  // Sample three overhead strips. This is not a swept character or jump test.
  for (const side of [0, -20, 20]) {
    const ox = x - side * ny, oy = y + side * nx;
    if (cast(ox, oy, peak + 5, nx, ny, 0, span)) return reject('obstructed');
    for (let i = 0; i <= count; i++) {
      const d = span * i / count;
      const ceiling = cast(ox + nx * d, oy + ny * d, peak + 2, 0, 0, 1, clearance);
      if (ceiling) clearance = Math.min(clearance, ceiling.distance * 100 + 2);
    }
  }
  a.room_cm = room(a, -nx, -ny);
  b.room_cm = room(b, nx, ny);
  if (!a.room_cm || !b.room_cm) return reject('no_runout');
  const kind = category(obj.name);
  stats.categories[kind] = (stats.categories[kind] ?? 0) + 1;
  occupied.add(key);
  rows.push({ a, b, source: obj.name, placement: obj.placement, category: kind,
    ...(obj.destructible ? { destructible_id: obj.placement } : {}),
    profile: ledge ? 'ledge' : 'over', span_cm: Math.round(span), crest_z_cm: Math.round(peak),
    height_cm: Math.round(peak - z), thickness_cm: ledge ? null : Math.round(exit - entry),
    clearance_cm: Math.floor(clearance) });
}

const index = boundaries(mesh);
console.log('Boundary segments', index.edges.length);
for (const pair of pairs(index, stats)) {
  inspect(pair);
  if (stats.pairs % 50000 === 0) console.log(stats.pairs, 'pairs', rows.length, 'candidates');
}
const crossings = rows.map((row, i) => {
  const id = 'V' + String(i + 1).padStart(6, '0');
  return { id, ab: id + ':ab', ba: id + ':ba', ...row };
});
const revision = createHash('sha256').update(mesh.meta.mesh_revision).update(JSON.stringify(survey))
  .update(JSON.stringify(crossings)).digest('hex');
const output = { ...mesh.meta, evidence: 'geometry_only', verified: false, revision, survey, stats,
  crossings };
writeFileSync(join(root, 'navigation-vaults.json'), JSON.stringify(output));
console.log(JSON.stringify({ ...stats, candidates: rows.length, directed: rows.length * 2, revision }));
mesh.close();
