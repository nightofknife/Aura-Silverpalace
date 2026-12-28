import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { init, NavMeshQuery } from 'recast-navigation';
import { generateTiledNavMesh } from 'recast-navigation/generators';
import { WalkMesh, world, cm } from '../scripts/navigation-mesh.mjs';
import { NavigationPlanner } from '../scripts/navigation-planner.mjs';
import { uncovered, category, pairs } from '../scripts/vault-geometry.mjs';

await init();
const vertices = [], indices = [];
function platform(x, y, z, width, depth) {
  const i = vertices.length / 3;
  vertices.push(x, y, z, x, y, z + depth, x + width, y, z + depth, x + width, y, z);
  indices.push(i, i + 1, i + 2, i, i + 2, i + 3);
}
platform(0, 0, 0, 20, 12);
platform(0, 6, 0, 12, 12);
platform(23, 0, 0, 5, 5);
platform(23, 10, 8, 5, 5);
const built = generateTiledNavMesh(vertices, indices, { cs: .2, ch: .1, tileSize: 32,
  walkableClimb: 3, walkableHeight: 15, walkableRadius: 2, minRegionArea: 1, mergeRegionArea: 2 });
assert.ok(built.success);
const query = new NavMeshQuery(built.navMesh);
const street = [200, -200, 0], roof = [200, -200, 600], far = [2500, -200, 0];
const island = [2500, -1000, 1000], pad = [970, -200, 0], exit = [970, -200, 600];
const nodes = [street, roof, pad, exit, far].map((p, id) => {
  const hit = query.findNearestPoly(world(p), { halfExtents: { x: .1, y: .5, z: .1 } });
  assert.ok(hit.nearestRef);
  return { id, polygon_ref: hit.nearestRef, xyz_cm: cm(hit.nearestPoint) };
});
query.destroy();
const links = [
  { id: 'ascent', kind: 'rapid_ascent', from: 2, to: 3 },
  { id: 'drop', kind: 'drop', from: 1, to: 0 },
  { id: 'wall', kind: 'vault', from: 2, to: 4 },
];
const mesh = new WalkMesh(built.navMesh, { nodes, links }, { map_id: 'SP_OW_Main',
  map_version: 'fixture', mesh_revision: 'A', coverage_complete: true }, 1);
after(() => mesh.close());
const verified = { verified: true, mesh_revision: 'A', seconds: 2, available: true };
const up = { feet_cm: street, goal_cm: roof, capabilities: ['rapid_ascent', 'drop'],
  link_states: { ascent: verified, drop: verified } };

test('Unreal cm and Recast metres round trip, floor selection and height gap', () => {
  assert.deepEqual(world([800, 300, 600]), { x: 8, y: 6, z: -3 });
  for (const p of [street, roof, far, pad]) assert.ok(cm(world(p)).every((v, i) => Math.abs(v - p[i]) < 1e-8));
  const lower = mesh.locate(street), upper = mesh.locate(roof);
  assert.notEqual(lower.surface, upper.surface);
  assert.equal(mesh.locate(roof, { surface: lower.surface }).status, 'outside_coverage');
  const between = [200, -200, (lower.feet_cm[2] + upper.feet_cm[2]) / 2];
  assert.equal(mesh.locate(between).status, 'outside_coverage');
  assert.equal(mesh.locate(between, { z: 350 }).status, 'surface_ambiguous');
});

test('ground destinations default to 40 cm vertically and preserve explicit or device tolerances', () => {
  const nav = new NavigationPlanner(mesh);
  const crossing = nav.plan(up);
  assert.equal(crossing.target.tolerance_z_cm, 40);
  assert.equal(crossing.target.radius_xy_cm, 35);
  assert.equal(crossing.segments[0].end.tolerance_z_cm, 20);
  assert.equal(crossing.segments[1].end.tolerance_z_cm, 20);
  const exact = nav.plan({ feet_cm: street, goal_cm: pad, tolerance_z_cm: 12 });
  assert.equal(exact.target.tolerance_z_cm, 12);
  assert.equal(exact.segments[0].end.tolerance_z_cm, 12);
});

test('directed links, cooldown at predicted arrival, explicit state and capabilities', () => {
  const nav = new NavigationPlanner(mesh);
  const route = nav.plan({ ...up, link_states: { ascent: { ...verified, ready_in_ms: 10000 } } });
  assert.equal(route.status, 'ok');
  assert.deepEqual(route.segments.map(s => s.kind), ['walk', 'rapid_ascent', 'walk']);
  const [a, action, b] = route.segments;
  assert.equal(a.end.surface, action.from_surface);
  assert.equal(b.corridor[0], action.to_surface);
  assert.equal(a.estimated_seconds + action.wait_seconds, 10);
  assert.equal(b.end.arrival, 'settled');
  assert.equal(nav.plan({ ...up, feet_cm: roof, goal_cm: street }).segments[1].kind, 'drop');
  assert.equal(nav.plan({ ...up, disabled: ['ascent'] }).status, 'temporarily_blocked');
  assert.equal(nav.plan({ ...up, capabilities: [] }).status, 'conditions_unmet');
  assert.equal(nav.plan({ ...up, link_states: { ascent: { ...verified, mesh_revision: 'B' } } }).status, 'link_unverified');
  assert.equal(nav.plan({ ...up, goal_cm: far }).status, 'link_unverified');
  assert.equal(nav.plan({ ...up, goal_cm: island }).status, 'unreachable');
  mesh.meta.coverage_complete = false;
  assert.equal(nav.plan({ ...up, goal_cm: island }).status, 'coverage_unknown');
  mesh.meta.coverage_complete = true;
});

test('centred legs respect directed action endpoints, cooldown and fresh evidence', () => {
  const nav = new NavigationPlanner(mesh);
  const request = { ...up, route_style: 'stable', link_states: { ascent: { ...verified, ready_in_ms: 10000 } } };
  const answer = nav.plan(request);
  assert.equal(answer.route_style, 'stable');
  const [a, action, b] = answer.segments;
  assert.deepEqual(a.corners_cm.at(-1), action.trigger.feet_cm);
  assert.deepEqual(b.corners_cm[0], action.end.feet_cm);
  assert.equal(a.estimated_seconds + action.wait_seconds, 10);
  assert.equal(action.kind, 'rapid_ascent');
  assert.equal(nav.update({ route_revision: answer.route_revision, grounded: true,
    feet_cm: street, compact: true }).status, 'link_unverified');
  assert.equal(nav.plan({ ...request, disabled: ['ascent'] }).status, 'temporarily_blocked');
});

test('shared edges, alternate gate and continuous update fenced by revision', () => {
  const nav = new NavigationPlanner(mesh);
  const request = { feet_cm: street, goal_cm: [1720, -200, 0] };
  const route = nav.plan(request);
  const walk = route.segments[0];
  assert.equal(walk.corridor.length - 1, walk.shared_edges.length);
  assert.ok(walk.shared_edges.length >= 2);
  for (const [i, edge] of walk.shared_edges.entries()) {
    assert.equal(edge.from, walk.corridor[i]);
    assert.equal(edge.to, walk.corridor[i + 1]);
    assert.notDeepEqual(...edge.endpoints_cm);
  }
  const next = mesh.polys[mesh.byRef.get(walk.corridor[1])];
  const obs = { route_revision: route.route_revision, grounded: true, feet_cm: cm(next.point) };
  const advanced = nav.update(obs);
  assert.equal(advanced.route_revision, route.route_revision);
  assert.deepEqual(advanced.segments[0].corridor, walk.corridor.slice(1));
  const gate = walk.shared_edges.find(e => e.entrance);
  const changed = nav.update({ ...obs, feet_cm: street, disabled: [gate.id] });
  assert.equal(changed.status, 'ok');
  assert.ok(changed.route_revision > route.route_revision);
  assert.ok(!changed.segments[0].shared_edges.some(e => e.id === gate.id));
  assert.equal(nav.update(obs).status, 'discard_stale');
  assert.equal(nav.update({ ...obs, route_revision: changed.route_revision, visit_id: 2 }).status, 'relocalize');
  assert.equal(nav.plan(request).status, 'ok');
  assert.equal(nav.plan({ ...request, map_version: 'other' }).status, 'map_version_mismatch');
  assert.equal(nav.active, null);
});

test('goal change, wrong landing, projection limits, invalid input and cancellation', () => {
  const nav = new NavigationPlanner(mesh);
  const route = nav.plan(up);
  const hold = nav.update({ route_revision: route.route_revision, grounded: false, feet_cm: roof });
  assert.equal(hold.status, 'airborne');
  assert.equal(nav.probe({ route_revision: route.route_revision, feet_cm: street }).status, 'airborne');
  const landed = nav.update({ route_revision: route.route_revision, grounded: true, feet_cm: island });
  assert.equal(landed.status, 'unreachable');
  const fresh = nav.plan(up);
  const turn = nav.update({ route_revision: fresh.route_revision, grounded: true, feet_cm: street, goal_cm: pad });
  assert.equal(turn.status, 'ok');
  assert.equal(turn.segments.length, 1);
  assert.equal(turn.instance_id, null);
  nav.cancel();
  assert.equal(nav.update({ route_revision: turn.route_revision }).status, 'discard_stale');
  assert.equal(nav.plan({ ...up, goal_cm: [0, 0, NaN] }).status, 'invalid_coordinate');
  assert.equal(nav.plan({ ...up, goal_cm: [500000, 500000, 0] }).endpoint, 'goal');
  assert.equal(nav.plan({ ...up, disabled: ['bad'] }).status, 'unknown_connection');
});

test('probe checks the actual layer, never crosses an action or promotes a stale result', () => {
  const nav = new NavigationPlanner(mesh);
  const route = nav.plan(up);
  const revision = route.route_revision;
  assert.equal(nav.probe({ route_revision: revision, feet_cm: [250, -200, 0] }).status, 'ok');
  assert.equal(nav.probe({ route_revision: revision, feet_cm: roof }).status, 'outside_corridor');
  const firstStep = { route_revision: revision, grounded: true, feet_cm: street, link_states: up.link_states };
  assert.equal(nav.update(firstStep).route_revision, revision);
  assert.equal(nav.update({ ...firstStep, link_states: {} }).status, 'link_unverified');
  assert.equal(nav.probe({ route_revision: revision, feet_cm: street }).status, 'discard_stale');
});

test('local table fallback excludes directed interior edges without modifying cached paths', () => {
  const data = mesh.region(mesh.locate(street).surface);
  const interior = data.faces.flatMap(f => f.exits).find(e => !e.entrance);
  assert.ok(interior);
  const nav = new NavigationPlanner(mesh);
  const point = ref => cm(mesh.polys[mesh.byRef.get(ref)].point);
  const request = { feet_cm: point(interior.from), goal_cm: point(interior.to) };
  const direct = nav.plan(request);
  assert.equal(direct.segments[0].shared_edges[0].id, interior.id);
  const detour = nav.plan({ ...request, disabled: [interior.id] });
  if (detour.status === 'ok') {
    assert.ok(detour.segments[0].shared_edges.every(edge => edge.id !== interior.id));
  } else assert.equal(detour.status, 'temporarily_blocked');
  assert.equal(nav.plan(request).segments[0].shared_edges[0].id, interior.id);
});

test('portal search agrees with independent polygon relaxation on directed closures', () => {
  const nav = new NavigationPlanner(mesh);
  const { polys } = mesh;
  const start = mesh.byRef.get(mesh.locate(street).surface);
  const reachable = polys.flatMap((p, id) => Math.abs(p.point.y) < 1 && p.point.x < 20 ? [id] : []);
  for (let mask = 0; mask < 8; mask++) {
    const disabled = new Set(reachable.flatMap(id => polys[id].outgoing)
      .filter(e => mask && (e.from * 23 + e.to * 7 + mask) % 9 < 2).map(e => e.id));
    const cost = new Float64Array(polys.length).fill(Infinity);
    cost[start] = 0;
    for (let pass = 0; pass < reachable.length; pass++) {
      for (const id of reachable) for (const e of polys[id].outgoing) {
        if (!disabled.has(e.id)) cost[e.to] = Math.min(cost[e.to], cost[id] + e.cost);
      }
    }
    for (const goal of reachable) {
      const path = nav.search.find(start, goal, { disabled: [...disabled] });
      if (!Number.isFinite(cost[goal])) {
        assert.notEqual(path.status, 'ok');
        continue;
      }
      assert.equal(path.status, 'ok');
      const actual = path.ids.slice(1).reduce((sum, to, i) => {
        const edge = polys[path.ids[i]].outgoing.find(e => e.to === to);
        assert.ok(!disabled.has(edge.id));
        return sum + edge.cost;
      }, 0);
      assert.ok(Math.abs(actual - cost[goal]) < 1e-7);
    }
  }
});

test('boundary scan removes partial shared edges and stops at the first facing surface on this level', () => {
  assert.deepEqual(uncovered([[.7, 1], [.2, .3], [.25, .5]]), [[0, .2], [.5, .7]]);
  assert.deepEqual(uncovered([[0, 1]]), []);
  assert.equal(category('SM_FlowerBed_A'), 'planter');
  const wall = (id, x, z, nx) => ({ id, nx, ny: 0, length: 100, p: [x, 0, z], q: [x, 100, z] });
  const start = wall(1, 0, 0, 1);
  const edges = [start, wall(2, 60, 800, -1), wall(3, 360, 0, -1), wall(4, 160, 5, -1)];
  const found = [...pairs({ edges: [start], bins: new Map([[0, edges]]) }, {})];
  assert.equal(found.length, 1);
  assert.equal(found[0].other.id, 4);
});

test('independent vault directions need fresh permission bound to mesh and survey', () => {
  const nav = new NavigationPlanner(mesh);
  const row = { ab: 'V1:ab', ba: 'V1:ba',
    a: { surface: nodes[2].polygon_ref, feet_cm: nodes[2].xyz_cm },
    b: { surface: nodes[4].polygon_ref, feet_cm: nodes[4].xyz_cm } };
  mesh.attachVaults({ revision: 'survey1', crossings: [row] });
  const request = { feet_cm: street, goal_cm: far, capabilities: ['vault'] };
  assert.notEqual(nav.plan(request).status, 'ok');
  assert.notEqual(nav.plan({ ...request, link_states: { [row.ab]: verified } }).status, 'ok');
  const link_states = { [row.ab]: { ...verified, vault_revision: 'survey1' } };
  const route = nav.plan({ ...request, link_states });
  assert.equal(route.status, 'ok');
  assert.equal(route.segments[1].link_id, row.ab);
  assert.equal(nav.plan({ ...request, link_states, disabled: [row.ab] }).status, 'temporarily_blocked');
  assert.notEqual(nav.plan({ ...request, link_states, feet_cm: far, goal_cm: street }).status, 'ok');
});
