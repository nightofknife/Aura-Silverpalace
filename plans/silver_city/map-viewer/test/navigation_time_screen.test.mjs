import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cappedRoom, ClearanceField, hasRoom, norm, room } from '../scripts/navigation-clearance.mjs';
import { profileRoadCost, screenCost, screenWalks, walkingSeconds } from '../scripts/navigation-time-screen.mjs';
import { RoadField } from '../scripts/navigation-roads.mjs';
import { cases, scene } from './stable-fixtures.mjs';

function segment(a, b) {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  return { a, b, dx, dy, inv: 1 / (dx * dx + dy * dy) };
}

function brute(walls, p) {
  let best = walls.reach;
  for (const {a, b, dx, dy, inv} of walls.segments) {
    const x = p[0] - a[0], y = p[1] - a[1];
    const u = Math.max(0, Math.min(1, (x * dx + y * dy) * inv));
    const d = Math.sqrt((x - dx * u) ** 2 + (y - dy * u) ** 2);
    if (Math.abs(p[2] - a[2] - (b[2] - a[2]) * u) <= 55 + .8 * d) best = Math.min(best, d);
  }
  return best;
}

test('narrow threshold queries and exact wall distances agree on both floors and across grid seams', () => {
  const segments = Array.from({length: 147}, (_, i) => {
    const p = [(i - 74) * 35, i % 5 * 191 - 570, (i % 2) * 450];
    return segment(p, [p[0] + 505, p[1] + 151, p[2] - 63]);
  });
  for (const reach of [550, 1230]) {
    const walls = Object.freeze({ reach, segments });
    for (const x of [-1100, -550.001, -185, 0, 184.999, 275, 550, 1100])
      for (const y of [-370, -185.001, 0, 185, 275, 550])
        for (const z of [0, 125, 450, 800]) {
          const p = [x, y, z], expected = brute(walls, p);
          for (const limit of [160, 33, 245, 265, 265.01, 550, reach + 5]) {
            assert.equal(hasRoom(walls, p, limit), expected >= limit);
            assert.equal(cappedRoom(walls, p, limit), Math.min(limit, expected));
          }
          assert.equal(room(walls, p), expected);
        }
  }
  // One failed sample is an upper bound. A smaller threshold can pass.
  const edges = { reach: 550, segments: [segment([0, 50, 0], [90, 50, 0]), segment([0, 10, 0], [90, 10, 0])] };
  const feet = [20, 0, 0];
  assert.equal(hasRoom(edges, feet, 65), false);
  assert.equal(hasRoom(edges, feet, 10), true);
  assert.equal(room(edges, feet), 10);
});

test('reusing a static neighbourhood keeps costs local and respects closure and revision changes', () => {
  const {world, req} = scene(cases.nearWall);
  try {
    const hit = world.locate(req.feet_cm);
    const id = world.byRef.get(hit.surface);
    const open = new ClearanceField(world);
    const edge = world.polys[id].outgoing[0], gate = open.gate(id, edge.to);
    const p = gate.a.map((x,k) => (x + gate.b[k]) / 2);
    const shared = open.nearby(id);
    const roads = { penalty: () => 2 };
    const next = new ClearanceField(world, [], undefined, roads).nearby(id);
    assert.equal(next.segments, shared.segments);
    assert.equal(next.roads, roads);
    assert.equal(shared.roads, null);
    const closed = new ClearanceField(world, [edge.id]);
    assert.equal(closed.gate(id, edge.to), undefined);
    assert.notEqual(closed.nearby(id).segments, shared.segments);
    assert.ok(room(closed.nearby(id), p) < .001);
    assert.ok(room(shared, p) > 1);
    assert.notEqual(new ClearanceField(world, [], 1400).nearby(id).segments, shared.segments);
    world.meta.mesh_revision = 'replacement';
    assert.notEqual(new ClearanceField(world).nearby(id).segments, shared.segments);
  } finally {
    world.close();
  }
});

function proposal(points, metrics = {}) {
  return {
    ids: [1], kept: points.map(p => ({ p })),
    length: points.slice(1).reduce((s, p, i) => s + norm(points[i], p), 0),
    metrics: { minimum_margin_cm: 150, ...metrics },
  };
}

test('cheap PC timing penalizes bends, late turns and lane use, independent of straight point density', () => {
  const direct = proposal([[0, 0], [3000, 0]]);
  const dense = proposal([[0, 0], [15, 0], [120, 0], [1200, 0], [3000, 0]]);
  const zigzag = proposal([[0, 0], [900, 0], [900, 1200], [1800, 1200]]);
  assert.equal(walkingSeconds(dense, 0), walkingSeconds(direct, 0));
  assert.ok(walkingSeconds(zigzag, 0) > walkingSeconds(direct, 0));
  assert.ok(walkingSeconds(direct, 180) > walkingSeconds(direct, 0));
  for (const extra of [{road_cost_cm: 900}, {terrain_cost_cm: 900}, {minimum_margin_cm: 5}]) {
    const risky = proposal([[0, 0], [3000, 0]], extra);
    assert.ok(screenCost(risky, 0) > screenCost(direct, 0));
  }
  assert.equal(walkingSeconds(proposal([[0, 0], [0, 0]]), 0), 0);
  const curve = { ...direct, curve: { original: 'arc' } };
  assert.deepEqual(screenWalks([zigzag, curve, direct], 0, 2, x => x !== direct), [zigzag, curve]);
});

function jobFixture(name, fn) {
  const { world, nav, req } = scene(cases[name]);
  try {
    fn(world, nav, { ...req, route_style: 'fastest', capabilities: [], rolling_walk: true });
  } finally {
    world.close();
  }
}

test('lane exposure follows the measured detail floor and does not charge a bridge on another floor', () => {
  const roads = new RoadField([[[0, 0, 0], [1200, 0, 0]]]);
  const points = [[0, 0, 200], [1200, 0, 200]];
  const line = proposal(points, roads.measure(points));
  assert.equal(profileRoadCost(line, roads), 0);
  line.heights = [[200, 0, 0, 0, 200]];
  assert.equal(profileRoadCost(line, roads), roads.measure([
    points[0], [300, 0, 0], [600, 0, 0], [900, 0, 0], points[1],
  ]).road_cost_cm);
  assert.ok(line.profileRoad > 0);
  assert.equal(line.metrics.road_cost_cm, 0);
  const upper = proposal(points, roads.measure(points));
  upper.heights = [[200, 200, 200, 200, 200]];
  assert.equal(profileRoadCost(upper, roads), 0);
  assert.ok(screenCost(line, 0) > screenCost(upper, 0));
});

function reply(job, duration = 1) {
  return job.finish({ actor: 'screen-test', simulator: 'fixture', results: job.walks.map((w, i) => {
    if (duration === null) return { status: 'miss' };
    const trace = [];
    for (let j = 1; j < w.points.length; j++) {
      const a = w.points[j - 1], b = w.points[j];
      const n = Math.max(1, Math.ceil(norm(a, b) / 20));
      for (let k = 1; k <= n; k++) trace.push(...a.map((x, d) => x + (b[d] - x) * k / n));
    }
    return { status: 'reached', seconds: duration + i, trace };
  }) });
}

test('a failed first batch opens new geometry, cold and cached, with no leaked decisions', () => {
  jobFixture('bends', (world, nav, req) => {
    const first = nav.plan(req);
    const points = first.walks.map(w => w.points);
    const late = reply(first, null);
    assert.ok(late.walks?.length);
    assert.ok(late.walks.some(w => !points.some(p => JSON.stringify(p) === JSON.stringify(w.points))));
    const chosen = reply(late, 2);
    assert.equal(chosen.status, 'ok');
    assert.equal(chosen.motion.expanded_groups, 1);
    assert.equal(chosen.motion.staged_groups, 1);
    assert.equal(chosen.motion.rounds, 2);
    assert.equal(chosen.motion.geometry_cached, 0);
    const retry = nav.plan(req);
    assert.deepEqual(retry.walks.map(w => w.points), points);
    const current = reply(retry, 3);
    assert.equal(current.status, 'ok');
    assert.equal(current.motion.geometry_cached, 1);
    assert.equal(current.motion.expanded_groups, 0);
    assert.ok(chosen.motion.generated_lines > current.motion.generated_lines);
    assert.equal(current.estimated_seconds, 3);
    assert.notEqual(chosen.route_revision, current.route_revision);
    const missed = reply(nav.plan(req), null);
    assert.deepEqual(missed.walks, late.walks);
    const final = reply(missed, 4);
    assert.equal(final.motion.geometry_cached, 1);
    assert.equal(final.motion.expanded_groups, 1);
    assert.equal(final.estimated_seconds, 4);
  });
});

test('screening estimates never substitute for a successful verified trajectory', () => {
  jobFixture('fork', (world, nav, req) => {
    let job = nav.plan(req), rounds = 0;
    while (job.walks && rounds < 4) {
      job = reply(job, null);
      rounds++;
    }
    assert.ok(rounds >= 2 && rounds <= 3);
    assert.equal(job.status, 'coverage_unknown');
    assert.equal(job.reason, 'no_feasible_prediction');
    assert.equal(job.estimated_seconds, undefined);
    assert.equal(job.segments, undefined);
    assert.equal(nav.active, null);
  });
});

test('an unexpectedly slow first pass opens alternatives without publishing the first winner', () => {
  jobFixture('bends', (world, nav, req) => {
    const initial = nav.plan(req);
    const initialCount = initial.walks.length;
    const alternatives = reply(initial, 280);
    assert.ok(alternatives.walks?.length);
    assert.equal(nav.active, null);
    const result = reply(alternatives, 40);
    assert.equal(result.status, 'ok');
    assert.equal(result.motion.expanded_groups, 1);
    assert.ok(result.estimated_seconds < 280);
    assert.equal(result.motion.candidates, initialCount + alternatives.walks.length);
    assert.equal(result.motion.candidates, result.motion.trials.length);
  });
});

test('screening retains a safer alternative when the first two geometries skim a wall', () => {
  const fast = proposal([[0, 0], [1500, 0]], { minimum_margin_cm: 5 });
  const same = { ...fast, curve: { original: 'arc' } };
  const wider = proposal([[0, 0], [22000, 0]]);
  const chosen = screenWalks([fast, same, wider], 0, 4, () => true);
  assert.ok(chosen.includes(wider));
  assert.ok(chosen.includes(fast));
  assert.ok(chosen.includes(same));
});

test('only automatic rolling walks stage candidates and exact repeats reuse geometry', () => {
  jobFixture('nearWall', (world, nav, req) => {
    const plan = (extra = {}) => reply(nav.plan({ ...req, ...extra }));
    const original = plan();
    assert.equal(original.motion.staged_groups, 1);
    assert.equal(plan().motion.geometry_cached, 1);
    assert.equal(plan({ camera_yaw: 50 }).motion.geometry_cached, 0);
    assert.equal(plan({ feet_cm: [req.feet_cm[0] + 5, ...req.feet_cm.slice(1)] }).motion.geometry_cached, 0);
    const [from, to] = original.segments[0].corridor;
    const reverse = world.polys[world.byRef.get(to)].outgoing.find(edge => edge.to === world.byRef.get(from));
    assert.equal(plan({ disabled: [reverse.id] }).motion.geometry_cached, 0);
    assert.equal(plan({ rolling_walk: false }).motion.staged_groups, 0);
    const limited = plan({ motion_candidates: 1 });
    assert.equal(limited.motion.candidates, 1);
    assert.equal(limited.motion.staged_groups, 0);
    assert.equal(limited.motion.geometry_cached, 0);
    const different = nav.plan({ ...req, camera_pitch: -15, gait: 'Walk' });
    assert.ok(different.walks.every(w => w.pose[1] === -15 && w.pose[5] === 'Walk'));
    assert.equal(reply(different).motion.geometry_cached, 1);
    world.meta.mesh_revision = 'new';
    assert.equal(plan().motion.geometry_cached, 0);
  });
});
