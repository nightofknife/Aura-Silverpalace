// Reproducible checks against a locally reconstructed world, with no runtime connection.
import assert from 'node:assert/strict';
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { cm, distance, loadMesh, world } from './navigation-mesh.mjs';
import { NavigationPlanner } from './navigation-planner.mjs';

const root = process.env.GRAYBOX_NAV_SOURCE;
const started = performance.now();
const mesh = await loadMesh(root);
const planner = new NavigationPlanner(mesh);
const { polys } = mesh;
const summary = { ...mesh.meta, startup_ms: performance.now() - started, polygons: polys.length,
  regions: mesh.regions.size, directed_entrances: mesh.entrances.size, anchored_candidates: mesh.links.size };
const replay = { spacing_cm: 20, routes: 0, steps: 0, max_xy_error_cm: 0, max_height_step_cm: 0,
  changed_corridors: 0 };

// Exercise the chosen line, not just graph connectivity. A tile crack can
// return success from Detour while projecting a short step metres off course.
function validateSteps(walk) {
  const expected = new Set(walk.corridor);
  let ref = walk.corridor[0], pos = walk.corners_cm[0];
  for (let i = 1; i < walk.corners_cm.length; i++) {
    const a = walk.corners_cm[i-1], b = walk.corners_cm[i];
    const n = Math.max(1, Math.ceil(Math.hypot(b[0]-a[0], b[1]-a[1])/replay.spacing_cm));
    for (let j = 1; j <= n; j++) {
      const p = a.map((v,k) => v+(b[k]-v)*j/n);
      const step = mesh.query.moveAlongSurface(ref,world(pos),world(p),{ maxVisitedSize: 32 });
      assert(step.success && step.visited.length && step.visited.length < 32);
      ref = step.visited.at(-1);
      assert(expected.has(ref), 'Step left the planned walk corridor');
      const h = mesh.query.getPolyHeight(ref,step.resultPosition);
      const next = cm(h.success ? { ...step.resultPosition, y:h.height } :
        mesh.query.closestPointOnPoly(ref,step.resultPosition).closestPoint);
      const xy = Math.hypot(next[0]-p[0],next[1]-p[1]), dz = Math.abs(next[2]-pos[2]);
      assert(xy <= .1 && dz <= 47, JSON.stringify({ref, pos, p, next}));
      replay.max_xy_error_cm = Math.max(replay.max_xy_error_cm, xy);
      replay.max_height_step_cm = Math.max(replay.max_height_step_cm, dz);
      replay.steps++;
      pos = next;
    }
  }
  if (walk.planned_stability.changed_corridor) replay.changed_corridors++;
  replay.routes++;
}
const component = new Int32Array(polys.length).fill(-1);
const sizes = [];
let directed = 0, clipped = 0, oneWay = 0;
for (let i = 0; i < polys.length; i++) {
  if (component[i] !== -1) continue;
  const pending = [i];
  component[i] = sizes.length;
  for (const id of pending) {
    const p = polys[id];
    for (const edge of p.outgoing) {
      directed++;
      assert.ok(edge.low >= 0 && edge.low < edge.high && edge.high <= 1);
      if (edge.low || edge.high < 1) clipped++;
      if (!polys[edge.to].outgoing.some(e => e.to === id)) oneWay++;
    }
    for (const edge of [...p.incoming, ...p.outgoing]) {
      const other = edge.from === id ? edge.to : edge.from;
      if (component[other] !== -1) continue;
      component[other] = sizes.length;
      pending.push(other);
    }
  }
  sizes.push(pending.length);
}
const largest = sizes.reduce((a, size, i) => size > sizes[a] ? i : a, 0);
Object.assign(summary, { directed_edges: directed, clipped_edges: clipped, nonreciprocal_edges: oneWay,
  weak_walk_components: sizes.length, largest_walk_component: sizes[largest],
  isolated_polygons: sizes.filter(n => n === 1).length });

// Count projected area with layers kept separate. This is not a coverage
// percentage: missing terrain has no independently known denominator.
const regions = new Map();
for (const r of mesh.regions.values()) {
  const first = r.members[0];
  const row = { region: r.id, component: component[first], surfaces: [],
    min_cm: [Infinity, Infinity, Infinity], max_cm: [-Infinity, -Infinity, -Infinity],
    projected_m2: 0, entrances: [], exits: [], special_in: [], special_out: [] };
  for (const id of r.members) {
    assert.equal(component[id], row.component);
    const face = mesh.polygon(id);
    row.surfaces.push(face.surface);
    const points = face.vertices_cm;
    let twiceArea = 0;
    for (const [i, p] of points.entries()) {
      const q = points[(i + 1) % points.length];
      twiceArea += p[0] * q[1] - p[1] * q[0];
      for (let axis = 0; axis < 3; axis++) {
        row.min_cm[axis] = Math.min(row.min_cm[axis], p[axis]);
        row.max_cm[axis] = Math.max(row.max_cm[axis], p[axis]);
      }
    }
    row.projected_m2 += Math.abs(twiceArea) / 20000;
  }
  regions.set(r.id, row);
}
const portals = [];
for (const e of mesh.entrances.values()) {
  const from_region = polys[e.from].region.id, to_region = polys[e.to].region.id;
  regions.get(from_region).exits.push(e.id);
  regions.get(to_region).entrances.push(e.id);
  const portal = mesh.portal(e);
  assert.ok(distance(...portal.endpoints_cm) > 0);
  portals.push({ ...portal, from_region, to_region });
}
for (const link of mesh.links.values()) {
  regions.get(polys[link.from].region.id).special_out.push(link.link_id);
  regions.get(polys[link.to].region.id).special_in.push(link.link_id);
}
const rows = [...regions.values()];
assert.equal(rows.reduce((n, r) => n + r.surfaces.length, 0), polys.length);
summary.projected_m2_with_layers = rows.reduce((n, r) => n + r.projected_m2, 0);
summary.largest_component_projected_m2 = rows.reduce((n, r) => n + (r.component === largest ? r.projected_m2 : 0), 0);
writeFileSync(join(root, 'navigation-regions.json'), JSON.stringify({ ...mesh.meta, regions: rows, portals }));
console.log(JSON.stringify(summary));

function validate(route) {
  assert.equal(route.status, 'ok');
  assert.equal(route.segments.length, 1);
  const walk = route.segments[0];
  if (route.route_style === 'stable') validateSteps(walk);
  assert.equal(walk.corridor[0], route.start.surface);
  assert.equal(walk.corridor.at(-1), route.target.surface);
  assert.equal(walk.corridor.length, walk.polygons.length);
  assert.equal(walk.corridor.length - 1, walk.shared_edges.length);
  assert.ok(distance(walk.corners_cm.at(-1), route.target.feet_cm) <= .5);
  for (const [i, e] of walk.shared_edges.entries()) {
    assert.equal(e.from, walk.corridor[i]);
    assert.equal(e.to, walk.corridor[i + 1]);
    assert.ok(distance(...e.endpoints_cm) > 0);
  }
}

const samples = { street: [], levels: [], long: [] };
let seed = 78183;
const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) % polys.length;
function point(id) {
  const p = polys[id];
  const hit = mesh.query.closestPointOnPoly(p.ref, p.point);
  return cm(hit.closestPoint);
}
let isolated;
for (let n = 0; n < 25000; n++) {
  const a = random(), b = random();
  if (sizes[component[a]] === 1 && !isolated) isolated = point(a);
  if (component[a] !== largest) continue;
  const feet_cm = point(a);
  if (samples.levels.length < 32) {
    const p = polys[a].point;
    const found = mesh.query.queryPolygons(p, { x: .1, y: 40, z: .1 });
    for (const ref of found.polyRefs) {
      const other = mesh.byRef.get(ref >>> 0);
      if (other === a || component[other] !== largest) continue;
      const hit = mesh.query.closestPointOnPoly(ref, p);
      const goal_cm = cm(hit.closestPoint);
      if (!hit.isPointOverPoly || Math.abs(goal_cm[2] - feet_cm[2]) < 500) continue;
      goal_cm[0] = feet_cm[0];
      goal_cm[1] = feet_cm[1];
      samples.levels.push({ feet_cm, goal_cm });
      break;
    }
  }
  if (component[b] !== largest) continue;
  const goal_cm = point(b);
  const d = distance(feet_cm, goal_cm);
  if (d > 75000 && samples.long.length < 16) samples.long.push({ feet_cm, goal_cm });
  if (d > 5000 && d < 40000 && samples.street.length < 48) samples.street.push({ feet_cm, goal_cm });
  if (isolated && samples.long.length === 16 && samples.street.length === 48 && samples.levels.length === 32) break;
}

const stats = values => {
  const sorted = [...values].sort((a, b) => a - b);
  const pick = p => Number(sorted[Math.ceil(values.length * p) - 1]?.toFixed(4));
  return { n: values.length, p50: pick(.5), p95: pick(.95), max: pick(1) };
};
const examples = {};
for (const [kind, group] of Object.entries(samples)) {
  const cold = [], hot = [], update = [], lengths = [], failures = {};
  for (const request of group) {
    const start = performance.now();
    const first = planner.plan(request);
    const dt = performance.now() - start;
    if (first.status !== 'ok') {
      failures[first.status] = (failures[first.status] ?? 0) + 1;
      continue;
    }
    validate(first);
    if (kind === 'levels') assert.notEqual(first.start.surface, first.target.surface);
    cold.push(dt);
    lengths.push(first.segments[0].length_cm / 100);
    examples[kind] ??= { request, result: first };
    for (let i = 0; i < 10; i++) {
      const begin = performance.now();
      const answer = planner.plan(request);
      const middle = performance.now();
      const next = planner.update({ feet_cm: request.feet_cm, route_revision: answer.route_revision, grounded: true });
      update.push(performance.now() - middle);
      hot.push(middle - begin);
      assert.equal(next.status, 'ok');
      assert.equal(next.route_revision, answer.route_revision);
    }
  }
  summary[kind] = { samples: group.length, ok: cold.length, failures, meters: stats(lengths),
    first_ms: stats(cold), hot_ms: stats(hot), update_ms: stats(update) };
  console.log(kind, JSON.stringify(summary[kind]));
  assert.ok(cold.length > 0);
}
assert.ok(isolated);
const request = { feet_cm: examples.street.request.feet_cm, goal_cm: isolated };
const result = planner.plan(request);
assert.equal(result.status, 'coverage_unknown');
examples.island = { request, result };
summary.island = result.status;
if (replay.routes) summary.stable_replay = replay;
writeFileSync(join(root, 'navigation-examples.json'), JSON.stringify(examples, null, 2));
writeFileSync(join(root, 'navigation-check.json'), JSON.stringify(summary, null, 2));
mesh.close();
