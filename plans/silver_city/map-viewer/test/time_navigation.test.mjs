import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cases, scene } from './stable-fixtures.mjs';
import { traceFailure } from '../scripts/navigation-time.mjs';
import { GroundSteps } from '../scripts/navigation-stable.mjs';
import { compensate } from '../scripts/navigation-time-lines.mjs';
import { ClearanceField, room } from '../scripts/navigation-clearance.mjs';

test('clearance binning agrees with exhaustive distance at bin seams and on stacked floors', () => {
  const segments = [];
  for (let i = 0; i < 110; i++) {
    const a = [(i - 50) * 67, (i % 12) * 220 - 800, (i % 3) * 300];
    const b = [a[0] + 111, a[1] - 985, a[2] - 50];
    segments.push({ a, b, dx: 111, dy: -985, inv: 1 / (111 ** 2 + 985 ** 2) });
  }
  const walls = { reach: 550, segments };
  for (const x of [-1100, -550.001, -550, -0.01, 0, 549.999, 550, 1100])
    for (const y of [-550, 0, 550])
      for (const z of [10, 300, 650]) {
        const p = [x, y, z];
        const exhaustive = Math.min(...segments.map((s) => room({ segments: [s], reach: 550 }, p)));
        assert.equal(room(walls, p), exhaustive);
      }
});

test('a close pass midway on a long straight can be reshaped on the same ground', () => {
  run('nearWall', (world, nav, req) => {
    const plan = reply(nav.plan({ ...req, motion_candidates: 4 }));
    const guide = nav.active.path.guides[0];
    assert.equal(guide.kept.length, 2);
    const field = new ClearanceField(world);
    const alt = compensate(field, guide, [2470, 95, plan.start.feet_cm[2]], 0, 1);
    assert.equal(alt.source, 'tangent');
    assert.deepEqual(alt.ids, guide.ids);
    assert.deepEqual(alt.kept[0].p, plan.start.feet_cm);
    assert.deepEqual(alt.kept.at(-1).p, plan.target.feet_cm);
    assert(alt.kept[1].p[1] > plan.start.feet_cm[1]);
    assert.equal(traceFailure(world, alt, sample(alt.kept.map((n) => n.p)), new Set()), null);
  });
});

function sample(points) {
  const trace = [];
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1],
      b = points[i],
      n = Math.ceil(Math.hypot(b[0] - a[0], b[1] - a[1]) / 25);
    for (let j = 1; j <= n; j++) trace.push(...a.map((v, k) => v + ((b[k] - v) * j) / n));
  }
  return trace;
}

function reply(job, fn) {
  const results = job.walks.map((w, i) => ({
    status: 'reached',
    seconds: 6 + i,
    trace: sample(w.points),
    ...fn?.(w, i),
  }));
  return job.finish({ results, actor: 'fixture-policy', simulator: 'fixture-sim', cached: 0 });
}

function run(name, fn) {
  const { world, nav, req } = scene(cases[name]);
  try {
    fn(world, nav, { ...req, route_style: 'fastest' });
  } finally {
    world.close();
  }
}

test('mesh height steps are independent of subdivision and the direction of travel', () => {
  for (const direction of [1, -1]) {
    const ledge = new GroundSteps(33000);
    for (let i = 1; i < 4; i++) assert.equal(ledge.accept(5, 33000 + direction * i * 11), true);
    assert.equal(ledge.accept(5, 33000 + direction * 44), false);
    assert.equal(new GroundSteps(33000).accept(25, 33000 + direction * 40), true);
    assert.equal(new GroundSteps(33000).accept(25, 33000 + direction * 42), false);
    const slope = new GroundSteps(33000);
    for (let i = 1; i <= 30; i++) assert.equal(slope.accept(10, 33000 + direction * i * 9), true);
    assert.equal(slope.accept(60, 33000 + direction * 324), true);
    const stairs = new GroundSteps(33000);
    for (let i = 1; i <= 10; i++) assert.equal(stairs.accept(27, 33000 + direction * i * 18), true);
  }
});

test('only a verified turn can replace a missed short stop on one polygon', () => {
  const { world, nav, req } = scene({ from:[4.1,4.2], to:[4.1,4.85], rectangles:[[0,0,9,9]] }, 96);
  try {
    const direct = nav.plan({ ...req, route_style:'fastest' });
    const retry = reply(direct, () => ({ status:'miss' }));
    assert.ok(retry.walks?.length);
    const plan = reply(retry);
    assert.equal(plan.status, 'ok');
    const [walk] = plan.segments;
    assert.equal(walk.motion.source, 'turn_approach');
    assert.equal(walk.corridor.length, 1);
    assert.equal(walk.corners_cm.length, 3);
    assert.deepEqual(walk.corners_cm.at(-1), plan.target.feet_cm);
    assert.equal(nav.validateTrace({route_revision:plan.route_revision, leg:0, trace:sample(walk.corners_cm)}).status, 'ok');
  } finally {
    world.close();
  }
});

test('local walk predictions reject stale, blocked and wrong-floor detours without changing the plan', () => {
  run('nearWall', (world, nav, req) => {
    const real = reply(nav.plan(req));
    const active = nav.active, rev = real.route_revision;
    const [start, end] = real.segments[0].corners_cm;
    const from = start.map((v,i) => v*.7 + end[i]*.3);
    const to = start.map((v,i) => v*.4 + end[i]*.6);
    const straight = sample([from, to]);
    const wrongFloor = straight.map((v,i) => i%3 === 2 ? v + 150 : v);
    const wall = sample([from, [from[0], -600, from[2]], to]);
    const query = {route_revision: rev, feet_cm: from, traces:[wall, wrongFloor, straight]};
    const result = nav.localWalk(query);
    assert.equal(result.status, 'ok');
    assert.equal(result.index, 2);
    assert.equal(result.heights_cm.length, straight.length/3);
    assert.equal(nav.localWalk({...query, traces:[wrongFloor, wall]}).status, 'blocked');
    assert.equal(nav.localWalk({...query, traces:[[]]}).status, 'invalid_request');
    assert.equal(nav.localWalk({...query, route_revision:rev-1}).status, 'discard_stale');
    const flight = (line, revision=rev) => nav.groundTrace({
      route_revision:revision, points:[from, ...Array.from({length:line.length/3},
        (_,i) => line.slice(i*3, i*3+3))],
    });
    assert.equal(flight(straight).status, 'ok');
    assert.equal(flight(straight).heights_cm.length, straight.length/3+1);
    assert.equal(flight(wall).status, 'blocked');
    assert.equal(flight(wrongFloor).status, 'blocked');
    assert.equal(flight(straight, rev-1).status, 'discard_stale');
    assert.equal(nav.groundTrace({route_revision:rev, points:[]}).status, 'invalid_request');
    assert.equal(nav.groundTrace({route_revision:rev, points:[[0,0,NaN]]}).status, 'invalid_request');
    assert.equal(nav.revision, rev);
    assert.equal(nav.active, active);
  });
});

test('pin comparisons use controller scores without replacing a suspended walk', () => {
  run('fork', (mesh, nav, req) => {
    const real = reply(nav.plan(req));
    assert.equal(real.status, 'ok');
    const active = nav.active;
    const revision = nav.revision;
    const estimate = reply(nav.preview(req), () => ({ seconds: 5 }));
    assert.equal(estimate.preview, true);
    assert.equal(estimate.cost_model, 'pc_actor');
    assert.equal(estimate.estimated_seconds, 5);
    assert.deepEqual(estimate.links, []);
    assert.equal(estimate.segments, undefined);
    assert.equal(nav.preview({ ...req, feet_cm: [1, 2] }).status, 'invalid_coordinate');
    const failed = nav.preview(req).finish({ error: 'not available' });
    assert.equal(failed.status, 'model_unavailable');
    assert.equal(nav.active, active);
    assert.equal(nav.revision, revision);
    assert.equal(nav.walkHeights({route_revision: revision, points: real.segments[0].corners_cm,
      corridor: real.segments[0].corridor}).status, 'ok');
  });
});

test('the actor can select a longer line; no candidates become active before selection', () => {
  run('fork', (world, nav, req) => {
    const job = nav.plan({ ...req, camera_yaw: 170, camera_pitch: -10, character_yaw: -11, motion_candidates: 8 });
    assert(!nav.active);
    assert(job.walks.length >= 2);
    for (const item of job.walks) {
      assert.deepEqual(item.pose, [170, -10, -11, 0, 0, 'Run']);
      assert.equal(item.heights.length, item.points.length - 1);
    }
    const lengths = job.walks.map((w) =>
      w.points.slice(1).reduce((d, p, i) => d + Math.hypot(p[0] - w.points[i][0], p[1] - w.points[i][1]), 0)
    );
    const index = lengths.indexOf(Math.max(...lengths));
    assert(lengths[index] > Math.min(...lengths) + 5);
    const r = reply(job, (_, i) => ({ seconds: i === index ? 3 : 9 }));
    assert.equal(r.status, 'ok');
    assert.equal(r.cost_model, 'pc_actor');
    assert.equal(r.route_style, 'fastest');
    assert.equal(r.estimated_seconds, 3);
    assert.equal(r.segments[0].estimated_seconds, 3);
    assert.deepEqual(r.segments[0].corners_cm, job.walks[index].points);
    const walk = r.segments[0],
      rev = r.route_revision;
    const query = { route_revision: rev, points: walk.corners_cm, corridor: walk.corridor };
    assert.deepEqual(nav.walkHeights(query).heights, job.walks[index].heights);
    assert.equal(nav.walkHeights({ ...query, corridor: [] }).status, 'profile_unavailable');
    const updated = nav.update({ route_revision: rev, grounded: true, feet_cm: r.start.feet_cm, compact: true });
    assert.equal(updated.route_revision, rev);
    assert.equal(updated.route_style, 'fastest');
    assert.deepEqual(updated.segments[0].corners_cm, walk.corners_cm);
    nav.cancel();
    assert.equal(nav.walkHeights(query).status, 'discard_stale');
  });
});

test('reused geometry still checks current direction, closures, samples and scores', () => {
  run('nearWall', (mesh, nav, req) => {
    const command = { ...req, camera_yaw: 20, motion_candidates: 2 };
    const first = reply(nav.plan(command));
    assert.equal(first.status, 'ok');
    assert.equal(first.motion.geometry_cached, 0);
    const second = reply(nav.plan(command), () => ({ seconds: 5 }));
    assert.equal(second.motion.geometry_cached, 1);
    assert.equal(second.estimated_seconds, 5);
    assert.notEqual(first.route_revision, second.route_revision);
    assert.deepEqual(first.segments[0].corners_cm, second.segments[0].corners_cm);
    const bad = reply(nav.plan(command), () => ({ trace: [0, 0, 2000] }));
    assert.equal(bad.status, 'coverage_unknown');
    const other = reply(nav.plan({ ...command, camera_yaw: -30 }));
    assert.equal(other.motion.geometry_cached, 0);
    mesh.meta.mesh_revision = 'new mesh';
    const changed = reply(nav.plan(command));
    assert.equal(changed.motion.geometry_cached, 0);
  });
});

test('a wall, an impossible step and the wrong floor defeat a lower predicted time', () => {
  run('bridge', (world, nav, req) => {
    const route = reply(nav.plan({ ...req, motion_candidates: 2 }));
    assert.equal(route.status, 'ok');
    const guide = nav.active.path.guides[0];
    const [x, y, z] = route.start.feet_cm;
    assert.equal(traceFailure(world, guide, [x + 35, y, z + 600], new Set()).reason, 'floor');
    assert.equal(traceFailure(world, guide, [x + 501, y, z], new Set()).reason, 'step_size');
    const wall = sample([
      [x, y, z],
      [x, y - 150, z],
    ]);
    assert(traceFailure(world, guide, wall, new Set()));
    const path = sample(route.segments[0].corners_cm);
    const edge = route.segments[0].shared_edges[0];
    assert.equal(traceFailure(world, guide, path, new Set([edge.id])).reason, 'closed_portal');
    const fail = reply(nav.plan({ ...req, motion_candidates: 2 }), () => ({ seconds: 0.5, trace: wall }));
    assert.equal(fail.status, 'coverage_unknown');
    assert.equal(fail.reason, 'no_feasible_prediction');
    assert.deepEqual(fail.failed_walks, [{ after_link: null, before_link: null }]);
    assert.equal(nav.active, null);
  });
});

test('an invalid pose or unavailable controller does not publish a fake ETA', () => {
  run('narrow', (_world, nav, req) => {
    for (const extra of [
      { camera_yaw: NaN },
      { camera_pitch: 91 },
      { motion_candidates: 0 },
      { gait: 'idle' },
      { max_transfers: -1 },
      { allowed_links: [5] },
      { velocity_xy_cm_s: [1] },
    ])
      assert.equal(nav.plan({ ...req, ...extra }).status, 'invalid_request');
    const job = nav.plan(req);
    assert.equal(job.finish({ error: 'no model' }).status, 'model_unavailable');
    assert(!nav.active);
    const bad = nav.plan(req).finish({ results: [] });
    assert.equal(bad.status, 'planner_error');
    assert(!nav.active);
  });
});

test('scope and cooldown are evaluated on the chosen walking time', () => {
  run('nearWall', (mesh, nav, req) => {
    const a = mesh.locate([600, 100, 0]),
      b = mesh.locate([4400, 100, 0]);
    const link = {
      link_id: 'line',
      kind: 'test_action',
      from: mesh.byRef.get(a.surface),
      to: mesh.byRef.get(b.surface),
      trigger_cm: a.feet_cm,
      landing_cm: b.feet_cm,
    };
    mesh.links.set(link.link_id, link);
    mesh.meta.mesh_revision = 'test';
    const request = {
      ...req,
      capabilities: ['test_action'],
      link_states: {
        line: {
          available: true,
          verified: true,
          mesh_revision: 'test',
          seconds: 1,
          ready_in_ms: 5000,
        },
      },
    };
    const bounds = { ...request, origins_cm: [a.feet_cm, b.feet_cm], goal_cm: b.feet_cm };
    assert.deepEqual(nav.arrivalBounds(bounds).seconds, [0, 0]);
    for (const extra of [{ allowed_links: [] }, { max_transfers: 0 }, { capabilities: [] }])
      assert.ok(nav.arrivalBounds({ ...bounds, ...extra }).seconds[0] > 5);
    assert.equal(nav.arrivalBounds({ ...bounds, origins_cm: [[100, 100]] }).status, 'invalid_request');
    assert.equal(nav.arrivalBounds({ ...bounds, origins_cm: Array(50).fill(a.feet_cm) }).status, 'invalid_request');
    function evaluate(o) {
      return reply(nav.plan({ ...request, ...o }), (w) => ({
        seconds: Math.abs(w.points.at(-1)[0] - w.points[0][0]) > 2000 ? 15 : 2,
      }));
    }
    const chosen = evaluate({});
    assert.equal(chosen.segments.length, 3);
    assert.equal(chosen.segments[1].link_id, 'line');
    assert.equal(chosen.segments[1].wait_seconds, 3);
    assert.equal(chosen.estimated_seconds, 8);
    const missedExit = reply(nav.plan({ ...request, motion_candidates: 2 }),
      walk => walk.points.at(-1)[0] > 4000 ? { status: 'miss' } : { seconds: 2 });
    assert.equal(missedExit.reason, 'no_feasible_prediction');
    assert.deepEqual(missedExit.failed_walks.map(leg => leg.after_link).sort(), ['line', null]);
    assert.ok(missedExit.failed_walks.every(leg => leg.before_link === null));
    assert.equal(evaluate({ allowed_links: [] }).segments.length, 1);
    assert.equal(evaluate({ max_transfers: 0 }).segments.length, 1);
    assert.equal(evaluate({ disabled: ['line'] }).segments.length, 1);
    assert.equal(
      evaluate({ link_states: { line: { ...request.link_states.line, ready_in_ms: 30000 } } }).segments.length,
      1
    );
  });
});

test('a cancelled trial cannot publish a late result; a missed stop cannot win', () => {
  run('fork', (_world, nav, req) => {
    const stale = nav.plan(req);
    nav.cancel();
    assert.equal(reply(stale).status, 'discard_stale');
    assert.equal(nav.active, null);
    const job = nav.plan({ ...req, motion_candidates: 6 });
    const route = reply(job, (_w, i) =>
      i === 0 ? { status: 'miss', end_error_cm: 41, seconds: 1 } : { seconds: 9 }
    );
    assert.equal(route.status, 'ok');
    assert.equal(route.estimated_seconds, 9);
    assert.equal(route.motion.predicted_arrival, true);
    const allMiss = reply(nav.plan({ ...req, motion_candidates: 2 }), () => ({ status: 'miss', end_error_cm: 36 }));
    assert.equal(allMiss.status, 'coverage_unknown');
    assert.equal(nav.active, null);
  });
});

test('an early collision check remains private and cannot poison the next plan', () => {
  run('nearWall', (_world, nav, req) => {
    const job = nav.plan({ ...req, motion_candidates: 1 });
    const origin = job.walks[0].points[0];
    const segment = sample([origin, [origin[0] + 350, origin[1], origin[2]]]);
    assert.equal(job.probe(0, segment), true);
    const wall = sample([segment.slice(-3), [origin[0] + 350, origin[1] - 180, origin[2]]]);
    assert.equal(job.probe(0, wall), false);
    const bad = reply(job);
    assert.equal(bad.status, 'coverage_unknown');
    assert(!nav.active);
    const fresh = reply(nav.plan({ ...req, motion_candidates: 1 }));
    assert.equal(fresh.status, 'ok');
    const traced = nav.validateTrace({ route_revision: fresh.route_revision, leg: 0, trace: segment });
    assert.equal(traced.status, 'ok');
    nav.cancel();
    assert.equal(
      nav.validateTrace({ route_revision: fresh.route_revision, leg: 0, trace: segment }).status,
      'discard_stale'
    );
  });
});
