import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cases, scene } from './stable-fixtures.mjs';
import { bendFrame, curvedLine } from '../scripts/navigation-curves.mjs';
import { at, ClearanceField, norm } from '../scripts/navigation-clearance.mjs';
import { heightsFor, traceFailure } from '../scripts/navigation-time.mjs';
import { guide } from '../scripts/navigation-time-lines.mjs';

test('opposite bends preserve position, tangent and zero endpoint curvature at every offset', () => {
  const a = [10, 70, 0], b = [2010, 70, 0];
  const frame = bendFrame(a, b, [.8, .6], [.6, .8]);
  for (const shift of [-160, 0, 160]) {
    const f = t => frame.evaluate(t, shift);
    assert.equal(norm(f(0), a), 0);
    assert.equal(norm(f(1), b), 0);
    assert.equal(f(.5)[1] - frame.evaluate(.5)[1], shift);
    for (const [end, h, slope] of [[0, 1e-5, .75], [1, -1e-5, 4 / 3]]) {
      assert.ok(Math.abs((f(end + h)[1] - f(end)[1]) / (2000 * h) - slope) < 1e-7);
      const dd = f(end + h + h)[1] - 2 * f(end + h)[1] + f(end)[1];
      assert.ok(Math.abs(dd / (2000 * h) ** 2) < 1e-6);
    }
  }
  assert.equal(bendFrame(a, b, [-1, 0], [1, 0]), null);
  assert.equal(bendFrame(a, a, [1, 0], [1, 0]), null);
});

function replay(points) {
  const trace = [];
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i], count = Math.ceil(norm(a, b) / 20);
    for (let j = 1; j <= count; j++) trace.push(...at(a, b, j / count));
  }
  return trace;
}

function run(config, fn) {
  const { world, nav, req } = scene(config);
  try {
    fn(world, nav, { ...req, route_style: 'fastest', rolling_walk: true, capabilities: [] });
  } finally {
    world.close();
  }
}

function choose(job, index) {
  return job.finish({
    actor: 'test', simulator: 'test',
    results: job.walks.map((w, i) => ({
      status: 'reached', seconds: i === index ? 10 : 50, trace: replay(w.points),
    })),
  });
}

test('a continuous proposal survives ordered portal, height, trace and progress checks', () => {
  run(cases.bends, (mesh, nav, req) => {
    const job = nav.plan(req);
    assert.ok(job.walks.length <= 3);
    const count = job.walks.map(w => w.points.length);
    const plan = choose(job, count.indexOf(Math.max(...count)));
    assert.equal(plan.status, 'ok');
    const walk = plan.segments[0], line = nav.active.path.guides[0];
    assert.equal(walk.motion.source, 'curve');
    assert.ok(walk.motion.curve.sections >= 2);
    assert.deepEqual(walk.corners_cm[0], plan.start.feet_cm);
    assert.deepEqual(walk.corners_cm.at(-1), plan.target.feet_cm);
    assert.equal(line.cuts.length + 1, line.ids.length);
    assert.deepEqual(line.heights, heightsFor(mesh, line));
    assert.equal(traceFailure(mesh, line, replay(walk.corners_cm), new Set()), null);
    const mid = Math.floor(line.ids.length / 2);
    const blocked = new Set([mesh.polys[line.ids[mid - 1]].ref + '>' + mesh.polys[line.ids[mid]].ref]);
    assert.equal(traceFailure(mesh, line, replay(walk.corners_cm), blocked).reason, 'closed_portal');
    const update = nav.update({ route_revision: plan.route_revision, feet_cm: walk.corners_cm[4], grounded: true });
    assert.equal(update.status, 'ok');
  });
});

test('a failed sweep leaves the original route intact and no curve escapes the walking request', () => {
  run(cases.rounded, (mesh, nav, req) => {
    const plan = choose(nav.plan(req), 0);
    const line = nav.active.path.guides[0], before = structuredClone(line.kept);
    assert.notEqual(plan.segments[0].motion.source, 'curve');
    let checked = 0;
    assert.equal(curvedLine(new ClearanceField(mesh), line, 0, () => { checked++; return { reason: 'wall' }; }, guide), null);
    assert.ok(checked > 0);
    assert.deepEqual(line.kept, before);
    for (const extra of [{ rolling_walk: false }, { motion_candidates: 1 }]) {
      const plain = choose(nav.plan({ ...req, ...extra }), 0);
      assert.ok(!plain.motion.trials.some(t => t.curve));
    }
  });
});

test('no extra steering on a straight road below another floor', () => {
  run(cases.bridge, (mesh, nav, req) => {
    const plan = choose(nav.plan(req), 0);
    assert.equal(plan.segments[0].corners_cm.length, 2);
    assert.ok(plan.segments[0].corners_cm.every(p => p[2] < 100));
    assert.ok(!plan.motion.trials.some(t => t.curve));
  });
});
