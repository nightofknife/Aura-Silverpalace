import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { init, importNavMesh, NavMeshQuery } from 'recast-navigation';

const source = process.env.GRAYBOX_NAV_SOURCE ?? fileURLToPath(new URL('../../data/extracted/pc-1.0.0.25/navigation/', import.meta.url));
const walkSpeed = 4.5;
const ascentSeconds = 2.5;
const repeats = 12;
const cellTiles = Number(process.argv[2] ?? 4);
assert(Number.isInteger(cellTiles) && cellTiles > 0);
const extent = { x: .6, y: .65, z: .6 };
const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
const horizontal = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
const toView = ([x, y, z]) => ({ x: x / 100, y: z / 100, z: -y / 100 });
const getJson = (name) => JSON.parse(readFileSync(`${source}/${name}.json`, 'utf8'));
const stats = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  const pick = (p) => Number(sorted[Math.max(0, Math.ceil(sorted.length * p) - 1)]?.toFixed(4) ?? NaN);
  return { n: sorted.length, p50: pick(.5), p95: pick(.95), max: pick(1) };
};

class Heap {
  entries = [];

  push(id, distance) {
    const entry = { id, distance };
    let i = this.entries.length;
    this.entries.push(entry);
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (this.entries[parent].distance <= distance) break;
      this.entries[i] = this.entries[parent];
      i = parent;
    }
    this.entries[i] = entry;
  }

  pop() {
    const first = this.entries[0];
    const last = this.entries.pop();
    if (this.entries.length === 0) return first;
    let i = 0;
    while (2 * i + 1 < this.entries.length) {
      let child = 2 * i + 1;
      if (child + 1 < this.entries.length && this.entries[child + 1].distance < this.entries[child].distance) child++;
      if (this.entries[child].distance >= last.distance) break;
      this.entries[i] = this.entries[child];
      i = child;
    }
    this.entries[i] = last;
    return first;
  }
}

await init();
const importedAt = performance.now();
const { navMesh } = importNavMesh(new Uint8Array(readFileSync(`${source}/walk-main.detour`)));
const query = new NavMeshQuery(navMesh, { maxNodes: 65535 });
const polys = [];
const byRef = new Map();
for (let index = 0; index < navMesh.getMaxTiles(); index++) {
  const tile = navMesh.getTile(index);
  const header = tile.header();
  if (!header) continue;
  const base = navMesh.getPolyRefBase(tile);
  const cell = `${Math.floor(header.x() / cellTiles)},${Math.floor(header.y() / cellTiles)}`;
  for (let i = 0; i < header.polyCount(); i++) {
    const polygon = tile.polys(i);
    if (polygon.getType() !== 0 || !polygon.flags()) continue;
    const ref = (base + i) >>> 0;
    const point = { x: 0, y: 0, z: 0 };
    const count = polygon.vertCount();
    for (let j = 0; j < count; j++) {
      const v = polygon.verts(j) * 3;
      point.x += tile.verts(v) / count;
      point.y += tile.verts(v + 1) / count;
      point.z += tile.verts(v + 2) / count;
    }
    const refs = [];
    for (let at = polygon.firstLink() >>> 0; at !== 0xffffffff;) {
      const link = tile.links(at);
      refs.push(link.ref() >>> 0);
      at = link.next() >>> 0;
    }
    byRef.set(ref, polys.length);
    polys.push({ ref, point, cell, refs, outgoing: [], incoming: [], portal: -1 });
  }
}
const parent = Int32Array.from(polys, (_, i) => i);
function root(i) {
  while (parent[i] !== i) {
    parent[i] = parent[parent[i]];
    i = parent[i];
  }
  return i;
}
for (const [from, polygon] of polys.entries()) {
  for (const ref of polygon.refs) {
    const to = byRef.get(ref);
    if (to === undefined || to === from) continue;
    const next = polys[to];
    const edge = { from, to, cost: Math.max(.001, dist(polygon.point, next.point) / walkSpeed), movement: null };
    polygon.outgoing.push(edge);
    next.incoming.push(edge);
    if (polygon.cell === next.cell) parent[root(from)] = root(to);
  }
  delete polygon.refs;
}
const regions = new Map();
for (const [id, polygon] of polys.entries()) {
  const group = root(id);
  if (!regions.has(group)) regions.set(group, { members: [], portals: [] });
  polygon.region = regions.get(group);
  polygon.local = polygon.region.members.length;
  polygon.region.members.push(id);
}

const anchors = getJson('movement-walk-anchors');
const anchorById = new Map(anchors.nodes.map((node) => [node.id, node]));
const movementEdges = [];
for (const link of anchors.links) {
  if (link.kind !== 'SMRapidAscent') continue;
  const begin = anchorById.get(link.from);
  const end = anchorById.get(link.to);
  const origin = toView(begin.xyz_cm);
  const target = toView(end.xyz_cm);
  const from = byRef.get(begin.polygon_ref >>> 0);
  const to = byRef.get(end.polygon_ref >>> 0);
  if (from === undefined || to === undefined || from === to) continue;
  const movement = { id: link.from, origin, target };
  const cost = ascentSeconds + (dist(polys[from].point, origin) + dist(polys[to].point, target)) / walkSpeed;
  const edge = { from, to, cost, movement };
  polys[from].outgoing.push(edge);
  polys[to].incoming.push(edge);
  movementEdges.push(edge);
}
const portals = [];
function register(id) {
  const polygon = polys[id];
  if (polygon.portal >= 0) return;
  polygon.portal = portals.length;
  polygon.region.portals.push(id);
  portals.push(id);
}
for (const polygon of polys) {
  for (const edge of polygon.outgoing) {
    if (!edge.movement && polys[edge.to].region === polygon.region) continue;
    register(edge.from);
    register(edge.to);
  }
}

function localTree(goal, reversed = true) {
  const destination = polys[goal];
  const region = destination.region;
  const cost = new Float64Array(region.members.length).fill(Infinity);
  const next = new Int32Array(region.members.length).fill(-1);
  const work = new Heap();
  cost[destination.local] = 0;
  work.push(goal, 0);
  while (work.entries.length) {
    const { id, distance } = work.pop();
    const at = polys[id];
    if (cost[at.local] !== distance) continue;
    for (const edge of reversed ? at.incoming : at.outgoing) {
      const nextId = reversed ? edge.from : edge.to;
      const p = polys[nextId];
      if (edge.movement || p.region !== region) continue;
      const proposal = distance + edge.cost;
      if (proposal >= cost[p.local]) continue;
      cost[p.local] = proposal;
      next[p.local] = id;
      work.push(nextId, proposal);
    }
  }
  return { cost, next };
}

for (const id of portals) polys[id].entryTable = localTree(id);
const preprocessMs = performance.now() - importedAt;
console.log(JSON.stringify({ polygons: polys.length, regions: regions.size, portals: portals.length, movementEdges: movementEdges.length, preprocessMs }));

function makePolicy(goal, allowMovement, omittedMovement = null) {
  const local = localTree(goal);
  const distance = new Float64Array(portals.length).fill(Infinity);
  const option = new Array(portals.length);
  const heap = new Heap();
  function relax(id, length, step) {
    const index = polys[id].portal;
    if (length >= distance[index]) return;
    distance[index] = length;
    option[index] = step;
    heap.push(id, length);
  }
  for (const id of polys[goal].region.portals) relax(id, local.cost[polys[id].local], { to: goal, local });
  while (heap.entries.length) {
    const { id, distance: d } = heap.pop();
    const polygon = polys[id];
    if (d !== distance[polygon.portal]) continue;
    for (const other of polygon.region.portals) {
      if (other !== id) relax(other, d + polygon.entryTable.cost[polys[other].local], { to: id, local: polygon.entryTable });
    }
    for (const edge of polygon.incoming) {
      if (edge.movement ? !allowMovement || edge.movement.id === omittedMovement : polys[edge.from].region === polygon.region) continue;
      relax(edge.from, d + edge.cost, edge);
    }
  }
  return { local, distance, option, goal };
}

function materialize(start, goal, corridor, moves) {
  const parts = [];
  let nextStart = start;
  let offset = 0;
  let meters = 0;
  for (const move of [...moves, { offset: corridor.length, origin: goal }]) {
    const refs = corridor.slice(offset, move.offset);
    const straight = query.findStraightPath(nextStart, move.origin, refs, { maxStraightPathPoints: Math.max(1024, refs.length + 2) });
    try {
      if (!straight.success || straight.straightPathCount < 1) return null;
      const points = Array.from({ length: straight.straightPathCount }, (_, i) => ({
        x: straight.straightPath.get(3 * i), y: straight.straightPath.get(3 * i + 1), z: straight.straightPath.get(3 * i + 2),
      }));
      if (dist(points.at(-1), move.origin) > .65) return null;
      meters += points.reduce((sum, point, index) => index ? sum + dist(points[index - 1], point) : sum, 0);
      parts.push({ kind: 'walk', points });
    } finally {
      straight.straightPath.destroy();
      straight.straightPathFlags.destroy();
      straight.straightPathRefs.destroy();
    }
    if (!move.id) break;
    parts.push({ kind: 'rapid_ascent', id: move.id, target: move.target });
    nextStart = move.target;
    offset = move.offset;
  }
  return { meters, seconds: meters / walkSpeed + moves.length * ascentSeconds, parts };
}

function rounded(point) {
  const result = query.findNearestPoly(point, { halfExtents: extent });
  if (!result.success || !result.nearestRef) return null;
  const id = byRef.get(result.nearestRef >>> 0);
  return id === undefined ? null : { id, point: result.nearestPoint };
}

function entranceChoice(from, policy, limit) {
  const polygon = polys[from];
  let best = polygon.region === polys[policy.goal].region ? policy.local.cost[polygon.local] : Infinity;
  let choice = Number.isFinite(best) ? { to: policy.goal, local: policy.local } : null;
  const candidates = limit === Infinity ? polygon.region.portals : [...polygon.region.portals]
    .sort((p, q) => polys[p].entryTable.cost[polygon.local] - polys[q].entryTable.cost[polygon.local]).slice(0, limit);
  for (const id of candidates) {
    const exit = polys[id];
    const cost = exit.entryTable.cost[polygon.local] + policy.distance[exit.portal];
    if (cost < best) {
      best = cost;
      choice = { to: id, local: exit.entryTable };
    }
  }
  return choice && { best, choice };
}

function unwind(from, policy, choice) {
  const refs = [polys[from].ref];
  const moves = [];
  let at = from;
  while (at !== policy.goal) {
    const step = choice ?? policy.option[polys[at].portal];
    assert(step, 'Policy is incomplete');
    choice = null;
    if (step.local) {
      while (at !== step.to) {
        at = step.local.next[polys[at].local];
        assert(at >= 0, 'Local route is incomplete');
        refs.push(polys[at].ref);
      }
    } else {
      if (step.movement) moves.push({ ...step.movement, offset: refs.length });
      at = step.to;
      refs.push(polys[at].ref);
    }
    assert(refs.length <= 16384, 'Route loop');
  }
  return { refs, moves };
}

function lookupRoute(start, target, policy, limit = Infinity) {
  const a = rounded(start);
  const b = rounded(target);
  if (!a || !b || b.id !== policy.goal) return null;
  const selected = entranceChoice(a.id, policy, limit);
  if (!selected) return null;
  const { refs, moves } = unwind(a.id, policy, selected.choice);
  const route = materialize(a.point, b.point, refs, moves);
  return route && { ...route, weight: selected.best };
}

function gatewayQuery(start, target, gateways) {
  const a = rounded(start), b = rounded(target);
  if (!a || !b) return null;
  const end = polys[b.id];
  if (polys[a.id].region === end.region) return null;
  let best = Infinity, choice = null;
  for (const gate of gateways) {
    if (polys[gate.id].region !== end.region) continue;
    const lastCost = gate.exitTable.cost[end.local];
    if (!Number.isFinite(lastCost)) continue;
    const start = entranceChoice(a.id, gate.policy, Infinity);
    if (start && start.best + lastCost < best) {
      choice = { gate, start };
      best = start.best + lastCost;
    }
  }
  if (!choice) return null;
  const { gate, start: selected } = choice;
  const { refs, moves } = unwind(a.id, gate.policy, selected.choice);
  const tail = [];
  for (let point = b.id; point !== gate.id;) {
    tail.push(polys[point].ref);
    point = gate.exitTable.next[polys[point].local];
    assert(point >= 0 && tail.length < 4096, 'Target connector is incomplete');
  }
  refs.push(...tail.reverse());
  return materialize(a.point, b.point, refs, moves);
}

function detourRoute(start, target) {
  const a = rounded(start);
  const b = rounded(target);
  if (!a || !b) return null;
  const path = query.findPath(polys[a.id].ref, polys[b.id].ref, a.point, b.point, { maxPathPolys: 8192 });
  try {
    if (!path.success || !path.polys.size || path.polys.get(path.polys.size - 1) !== polys[b.id].ref) return null;
    const refs = Array.from({ length: path.polys.size }, (_, index) => path.polys.get(index));
    return materialize(a.point, b.point, refs, []);
  } finally {
    path.polys.destroy();
  }
}

function exactCost(start, end, omitted = null) {
  const distance = new Float64Array(polys.length).fill(Infinity);
  const work = new Heap();
  distance[start] = 0;
  work.push(start, 0);
  while (work.entries.length) {
    const { id, distance: d } = work.pop();
    if (d !== distance[id]) continue;
    if (id === end) return d;
    for (const edge of polys[id].outgoing) {
      if (edge.movement && edge.movement.id === omitted) continue;
      if (d + edge.cost >= distance[edge.to]) continue;
      distance[edge.to] = d + edge.cost;
      work.push(edge.to, distance[edge.to]);
    }
  }
  return Infinity;
}

function groundDistances(start) {
  const distance = new Float64Array(polys.length).fill(Infinity);
  const heap = new Heap();
  distance[start] = 0;
  heap.push(start, 0);
  while (heap.entries.length) {
    const { id, distance: d } = heap.pop();
    if (d !== distance[id]) continue;
    for (const edge of polys[id].outgoing) {
      if (edge.movement || d + edge.cost >= distance[edge.to]) continue;
      distance[edge.to] = d + edge.cost;
      heap.push(edge.to, distance[edge.to]);
    }
  }
  return distance;
}

function pickLongCases() {
  const groups = Int32Array.from(polys, (_, index) => index);
  const counts = new Uint32Array(polys.length);
  function groupRoot(id) {
    while (id !== groups[id]) {
      groups[id] = groups[groups[id]];
      id = groups[id];
    }
    return id;
  }
  for (const [id, polygon] of polys.entries()) {
    for (const edge of polygon.outgoing) if (!edge.movement) groups[groupRoot(id)] = groupRoot(edge.to);
  }
  for (let id = 0; id < groups.length; id++) counts[groupRoot(id)]++;
  let largest = 0;
  for (let id = 0; id < counts.length; id++) if (counts[id] > counts[largest]) largest = id;
  const members = [];
  for (let id = 0; id < groups.length; id++) if (groupRoot(id) === largest) members.push(id);
  const axes = [[1, 0], [0, 1], [-1, 0], [0, -1], [1, 1], [-1, 1], [1, -1], [-1, -1]];
  const seeds = [...new Set(axes.map(([x, z]) => {
    const score = (id) => polys[id].point.x * x + polys[id].point.z * z;
    return members.reduce((best, id) => score(id) > score(best) ? id : best, members[0]);
  }))];
  const stable = (id) => rounded(polys[id].point)?.id === id;
  const scanned = new Set();
  const candidates = [];
  for (let step = 0; step < seeds.length && scanned.size < 14; step++) {
    const from = seeds[step];
    if (!stable(from) || scanned.has(from)) continue;
    scanned.add(from);
    const distances = groundDistances(from);
    const sorted = members.filter((id) => Number.isFinite(distances[id]) && distances[id] * walkSpeed >= 900
      && polys[from].region !== polys[id].region && horizontal(polys[from].point, polys[id].point) >= 350)
      .sort((a, b) => distances[b] - distances[a]);
    const destinations = [];
    for (const to of sorted) {
      if (polys[to].portal >= 0 || destinations.some((id) => horizontal(polys[id].point, polys[to].point) < 180) || !stable(to)) continue;
      destinations.push(to);
      candidates.push({ from, to, graphMeters: distances[to] * walkSpeed });
      if (destinations.length === 3) break;
    }
    if (destinations.length && !scanned.has(destinations[0])) seeds.push(destinations[0]);
  }
  candidates.sort((a, b) => b.graphMeters - a.graphMeters);
  const byStart = new Map();
  const cases = [];
  for (const sample of candidates) {
    const count = byStart.get(sample.from) ?? 0;
    if (count >= 2) continue;
    byStart.set(sample.from, count + 1);
    cases.push(sample);
    if (cases.length === 16) break;
  }
  return { cases, largestGroundComponent: members.length, sweeps: scanned.size };
}

function runLongBenchmark() {
  const { cases, largestGroundComponent, sweeps } = pickLongCases();
  assert(cases.length >= 8, 'Too few long cross-world walking routes were found');
  const sampled = [];
  const policies = new Map();
  for (const sample of cases) {
    const start = polys[sample.from].point;
    const target = polys[sample.to].point;
    const policy = makePolicy(sample.to, false);
    const answer = lookupRoute(start, target, policy);
    assert(answer, 'A reachable long route did not materialize');
    assert(Math.abs(answer.weight * walkSpeed - sample.graphMeters) < .001, 'Long route changed the expected connector cost');
    const chosen = entranceChoice(sample.from, policy, Infinity);
    const corridor = unwind(sample.from, policy, chosen.choice);
    policies.set(sample.to, policy);
    sampled.push({ ...sample, start, target, meters: answer.meters, polyCount: corridor.refs.length,
      waypointCount: answer.parts[0].points.length, heat: [], bakedGateways: [], cold: [], detour: [] });
  }
  sampled.sort((a, b) => b.meters - a.meters);
  for (const sample of sampled) {
    for (let repeat = 0; repeat < 60; repeat++) {
      const startTime = performance.now();
      const answer = lookupRoute(sample.start, sample.target, policies.get(sample.to));
      sample.heat.push(performance.now() - startTime);
      assert(answer);
    }
  }
  for (const sample of sampled) {
    const gates = polys[sample.to].region.portals.map((id) => ({ id, exitTable: localTree(id, false), policy: makePolicy(id, false) }));
    for (let repeat = 0; repeat < 60; repeat++) {
      const startTime = performance.now();
      const answer = gatewayQuery(sample.start, sample.target, gates);
      sample.bakedGateways.push(performance.now() - startTime);
      assert(answer);
      sample.bakedGatewayMeters = answer.meters;
    }
  }
  for (const sample of sampled) {
    for (let repeat = 0; repeat < 12; repeat++) {
      const startTime = performance.now();
      const newPolicy = makePolicy(sample.to, false);
      const result = lookupRoute(sample.start, sample.target, newPolicy);
      sample.cold.push(performance.now() - startTime);
      assert(result);
    }
  }
  for (const sample of sampled) {
    for (let repeat = 0; repeat < 8; repeat++) {
      const startTime = performance.now();
      const result = detourRoute(sample.start, sample.target);
      if (!result) break;
      sample.detour.push(performance.now() - startTime);
      sample.detourMeters = result.meters;
    }
  }
  const timings = (routes) => Object.fromEntries(['heat', 'bakedGateways', 'cold', 'detour']
    .map((key) => [key, stats(routes.flatMap((item) => item[key]))]));
  const summary = {
    routes: sampled.length, largestGroundComponent, sweeps,
    routeMeters: stats(sampled.map((sample) => sample.meters)),
    longest: { ...sampled[0], timings: timings(sampled.slice(0, 1)) },
    detourCompleted: sampled.filter((item) => item.detour.length > 0).length,
    timings: timings(sampled),
    worstByMode: Object.fromEntries(['heat', 'bakedGateways', 'cold', 'detour'].map((key) => {
      const worst = sampled.reduce((max, row) => Math.max(-Infinity, ...row[key]) > Math.max(-Infinity, ...max[key]) ? row : max);
      return [key, { routeMeters: worst.meters, elapsedMs: stats(worst[key]).max }];
    })),
  };
  const report = { tileGroup: cellTiles, polygons: polys.length, portals: portals.length, preprocessMs, ...summary, samples: sampled };
  writeFileSync(resolve(source, 'bench-pc-long-routes.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ ...summary, longest: {
    meters: summary.longest.meters, polyCount: summary.longest.polyCount, waypointCount: summary.longest.waypointCount,
    start: summary.longest.start, target: summary.longest.target, timings: summary.longest.timings,
    bakedGatewayMeters: summary.longest.bakedGatewayMeters, detourMeters: summary.longest.detourMeters,
  } }));
}

if (process.argv.includes('--long')) {
  runLongBenchmark();
  query.destroy();
  navMesh.destroy();
  process.exit(0);
}

let randomSeed = 1696003;
function random(limit) {
  randomSeed = (Math.imul(randomSeed, 1664525) + 1013904223) >>> 0;
  return Math.floor(randomSeed / 0x100000000 * limit);
}
const points = anchors.nodes.map((node) => toView(node.xyz_cm));
const testCases = { street: [], height: [], device: [] };
const keys = new Set();
for (let tries = 0; tries < 10000 && testCases.street.length < 48; tries++) {
  const i = random(points.length), j = random(points.length);
  const key = `${i}-${j}`;
  if (i === j || keys.has(key)) continue;
  const a = points[i], b = points[j];
  const dxz = horizontal(a, b), dy = Math.abs(a.y - b.y);
  if (dxz < 90 || dxz > 430 || dy > 5) continue;
  const sourceLoc = rounded(a), targetLoc = rounded(b);
  if (!sourceLoc || !targetLoc || polys[sourceLoc.id].cell === polys[targetLoc.id].cell) continue;
  const reference = detourRoute(a, b);
  if (!reference || reference.meters < 8 || reference.meters > dxz * 5 + 65) continue;
  keys.add(key);
  testCases.street.push({ a, b, reference, target: targetLoc.id });
}

const groundParent = Int32Array.from(polys, (_, i) => i);
function groundRoot(i) {
  while (groundParent[i] !== i) {
    groundParent[i] = groundParent[groundParent[i]];
    i = groundParent[i];
  }
  return i;
}
const bins = new Map();
function locationKey(x, z) { return `${x},${z}`; }
for (const [id, polygon] of polys.entries()) {
  for (const edge of polygon.outgoing) if (!edge.movement) groundParent[groundRoot(id)] = groundRoot(edge.to);
  const key = locationKey(Math.floor(polygon.point.x / 18), Math.floor(polygon.point.z / 18));
  if (!bins.has(key)) bins.set(key, []);
  bins.get(key).push(id);
}
const heightGroups = new Set();
for (let tries = 0; tries < 25000 && testCases.height.length < 40; tries++) {
  const id = random(polys.length), polygon = polys[id], a = polygon.point;
  const bx = Math.floor(a.x / 18), bz = Math.floor(a.z / 18);
  const cell = locationKey(bx, bz);
  if (heightGroups.has(cell)) continue;
  let sample = null;
  for (let dx = -1; dx <= 1 && !sample; dx++) for (let dz = -1; dz <= 1 && !sample; dz++) {
    for (const other of bins.get(locationKey(bx + dx, bz + dz)) ?? []) {
      if (other === id || groundRoot(other) !== groundRoot(id)) continue;
      const lowerOrHigher = polys[other];
      if (Math.abs(lowerOrHigher.point.y - a.y) < 6 || horizontal(a, lowerOrHigher.point) > 18) continue;
      const snapped = query.closestPointOnPoly(lowerOrHigher.ref, { x: a.x, y: lowerOrHigher.point.y, z: a.z });
      const b = snapped.closestPoint;
      if (!snapped.success || !snapped.isPointOverPoly || Math.abs(b.y - a.y) < 6) continue;
      const sourceLoc = rounded(a), targetLoc = rounded(b);
      if (!sourceLoc || !targetLoc || sourceLoc.id === targetLoc.id || Math.abs(targetLoc.point.y - sourceLoc.point.y) < 6) continue;
      const reference = detourRoute(a, b);
      if (!reference || reference.meters < 8 || reference.meters > 1200) continue;
      sample = { a, b, reference, target: targetLoc.id, verticalM: Math.abs(targetLoc.point.y - sourceLoc.point.y) };
      break;
    }
  }
  if (sample) {
    heightGroups.add(cell);
    testCases.height.push(sample);
  }
}

function near(id, reverse) {
  const queue = [id];
  const seen = new Set(queue);
  const candidates = [];
  for (let at = 0; at < queue.length && at < 180; at++) {
    const position = polys[queue[at]];
    for (const edge of reverse ? position.incoming : position.outgoing) {
      const next = reverse ? edge.from : edge.to;
      if (edge.movement || seen.has(next)) continue;
      const gap = dist(polys[id].point, polys[next].point);
      if (gap > 22) continue;
      seen.add(next);
      queue.push(next);
      if (gap >= 5 && Math.abs(polys[id].point.y - polys[next].point.y) < 2) candidates.push(next);
    }
  }
  return candidates.length ? polys[candidates[random(candidates.length)]].point : null;
}
const tested = new Set();
for (let tries = 0; tries < 1200 && testCases.device.length < 32; tries++) {
  const edge = movementEdges[random(movementEdges.length)];
  if (tested.has(edge.movement.id) || edge.movement.target.y - edge.movement.origin.y < 6) continue;
  tested.add(edge.movement.id);
  const a = near(edge.from, true), b = near(edge.to, false);
  if (!a || !b) continue;
  const source = rounded(a), target = rounded(b);
  if (!source || !target) continue;
  const expected = exactCost(source.id, target.id);
  if (!Number.isFinite(expected)) continue;
  testCases.device.push({ a, b, expected, source: source.id, target: target.id });
}
console.log('selected', JSON.stringify(Object.fromEntries(Object.entries(testCases).map(([key, cases]) => [key, cases.length]))));

const policyCache = new Map();
const cold = [];
function policyFor(goal, useMovement, omit = null) {
  const key = `${goal}-${useMovement}-${omit}`;
  if (!policyCache.has(key)) {
    const then = performance.now();
    policyCache.set(key, makePolicy(goal, useMovement, omit));
    cold.push(performance.now() - then);
  }
  return policyCache.get(key);
}
const results = {};
for (const [kind, cases] of Object.entries(testCases)) {
  const times = [], detourTimes = [], stretches = [], nearestTwo = [];
  const secondPolicyTimes = [];
  let complete = 0, usesDevice = 0, maskedReachable = 0, validWalkBackup = 0, nearestTwoComplete = 0, recoveredByMask = 0;
  const details = [];
  for (const sample of cases) {
    const policy = policyFor(sample.target, kind === 'device');
    const route = lookupRoute(sample.a, sample.b, policy);
    if (!route) continue;
    complete++;
    if (sample.reference) {
      stretches.push(route.meters / sample.reference.meters);
      const candidate = lookupRoute(sample.a, sample.b, policy, 2);
      if (candidate) { nearestTwoComplete++; nearestTwo.push(candidate.meters / sample.reference.meters); }
    } else {
      stretches.push(route.weight / sample.expected);
      const device = route.parts.find((part) => part.kind === 'rapid_ascent');
      if (device) {
        usesDevice++;
        const alternativeCost = exactCost(sample.source, sample.target, device.id);
        if (Number.isFinite(alternativeCost)) {
          maskedReachable++;
          const start = performance.now();
          const alternate = lookupRoute(sample.a, sample.b, makePolicy(sample.target, true, device.id));
          secondPolicyTimes.push(performance.now() - start);
          if (alternate && !alternate.parts.some((part) => part.id === device.id)) {
            assert(Math.abs(alternate.weight - alternativeCost) < 1e-7);
            recoveredByMask++;
          }
        }
        if (lookupRoute(sample.a, sample.b, policyFor(sample.target, false))) validWalkBackup++;
      }
    }
    details.push({ start: sample.a, target: sample.b, meters: route.meters, seconds: route.seconds,
      steps: route.parts.length, device: route.parts.find((part) => part.id)?.id,
      distanceReference: sample.reference?.meters, graphCostReference: sample.expected });
    for (let n = 0; n < repeats; n++) {
      let start = performance.now();
      lookupRoute(sample.a, sample.b, policy);
      times.push(performance.now() - start);
      if (sample.reference) {
        start = performance.now();
        detourRoute(sample.a, sample.b);
        detourTimes.push(performance.now() - start);
      }
    }
  }
  results[kind] = { chosen: cases.length, complete, heatMs: stats(times), detourMs: stats(detourTimes), stretch: stats(stretches),
    nearestTwo: { complete: nearestTwoComplete, stretch: stats(nearestTwo) }, usesDevice, maskedReachable, validWalkBackup,
    recoveredByMask, maskedRepairMs: stats(secondPolicyTimes), verticalM: stats(cases.flatMap((sample) => sample.verticalM ?? [])), examples: details.slice(0, 3) };
  console.log(kind, JSON.stringify(results[kind]));
}
const report = { tileGroup: cellTiles, polygons: polys.length, regions: regions.size, portals: portals.length, preprocessMs,
  walkSpeed, ascentSeconds, coldPolicyMs: stats(cold), results };
const gatewayTimes = [], gatewayStretch = [], gatewayOfflineMs = [];
const usedGates = new Set();
const arbitrary = testCases.street.filter((test) => polys[test.target].portal < 0).slice(0, 32);
for (const test of arbitrary) {
  const started = performance.now();
  const gateways = polys[test.target].region.portals.map((id) => {
    usedGates.add(id);
    return { id, exitTable: localTree(id, false), policy: makePolicy(id, false) };
  });
  gatewayOfflineMs.push(performance.now() - started);
  const route = gatewayQuery(test.a, test.b, gateways);
  if (!route) continue;
  gatewayStretch.push(route.meters / test.reference.meters);
  for (let i = 0; i < repeats; i++) {
    const start = performance.now();
    gatewayQuery(test.a, test.b, gateways);
    gatewayTimes.push(performance.now() - start);
  }
}
report.newGoalWithBakedGateways = { chosen: arbitrary.length, complete: gatewayStretch.length, distinctGates: usedGates.size,
  onlineMs: stats(gatewayTimes), stretch: stats(gatewayStretch), offlineMsPerGoalRegion: stats(gatewayOfflineMs) };
console.log('New goals from pre-baked gateways', JSON.stringify(report.newGoalWithBakedGateways));

const repairTimes = [], cachedRepairTimes = [], repairExamples = [];
let primaryDeviceCases = 0, knownReachable = 0, repairSuccess = 0;
for (const edge of movementEdges) {
  const a = rounded(edge.movement.origin), b = rounded(edge.movement.target);
  if (!a || !b || a.id !== edge.from || b.id !== edge.to) continue;
  const primary = lookupRoute(a.point, b.point, makePolicy(b.id, true));
  const id = edge.movement.id;
  if (!primary?.parts.some((part) => part.id === id)) continue;
  primaryDeviceCases++;
  const groundOrOther = exactCost(a.id, b.id, id);
  if (!Number.isFinite(groundOrOther)) continue;
  knownReachable++;
  const started = performance.now();
  const backupPolicy = makePolicy(b.id, true, id);
  const backup = lookupRoute(a.point, b.point, backupPolicy);
  repairTimes.push(performance.now() - started);
  if (!backup || backup.parts.some((part) => part.id === id)) continue;
  assert(Math.abs(backup.weight - groundOrOther) < 1e-7);
  repairSuccess++;
  for (let i = 0; i < repeats; i++) {
    const queryStart = performance.now();
    const cached = lookupRoute(a.point, b.point, backupPolicy);
    const valid = cached && !cached.parts.some((part) => part.id === id);
    cachedRepairTimes.push(performance.now() - queryStart);
    assert(valid);
  }
  if (repairExamples.length < 3) repairExamples.push({ blocked: id, replacement: backup.parts.filter((p) => p.id).map((p) => p.id) });
}
report.maskedDeviceSurvey = { primaryDeviceCases, knownReachable, repairSuccess, repairMs: stats(repairTimes),
  cachedRepairMs: stats(cachedRepairTimes), repairExamples };
console.log('Device closure survey', JSON.stringify(report.maskedDeviceSurvey));
writeFileSync(resolve(source, `bench-pc-portal-${cellTiles}.json`), JSON.stringify(report, null, 2));
console.log('cold policy', JSON.stringify(report.coldPolicyMs));
query.destroy();
navMesh.destroy();
