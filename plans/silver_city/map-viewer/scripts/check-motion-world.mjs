// Numeric consistency of the offline browser model with the Python lab,
// followed by tests on the complete Detour world. No client process needed.
import assert from 'node:assert/strict';
import { readFileSync as read } from 'node:fs';
import { pairedTrack } from './motion-recordings.mjs';
import { Actor, wrap } from './posture-actor.mjs';
import { openSurface, WorldRun, simulateRoute, dist } from './motion-surface.mjs';

import { LookDrive } from './look-drive.mjs';
const [dataFile, meshFile, scenarioFile, lookFile] = process.argv.slice(2);
const model = JSON.parse(read(dataFile));
let error = 0,
  angleError = 0,
  count = 0;
for (const sample of JSON.parse(read(scenarioFile))) {
  const a = new Actor(model, sample.id, {
    axis: sample.axis,
    command: sample.command,
    cadence: sample.cadence,
    continuity: sample.continuity,
    markers: sample.markers,
    cameraIdle: sample.cameraIdle,
  });
  a.reset([0, 0, 0]);
  let i = 0;
  for (const [n, f, r, g, look] of sample.commands) {
    for (let step = 0; step < n; step++) {
      a.tick(f, r, g, look);
      const actual = a.sample(),
        expected = sample.values[i++];
      const xy = dist(actual.pos, expected);
      error = Math.max(error, xy);
      angleError = Math.max(
        angleError,
        Math.abs(wrap(actual.yaw - expected[2])),
        Math.abs(wrap(actual.cam - expected[3])),
      );
      if (xy > 1e-4 || angleError > 1e-4 || actual.clip !== expected[4])
        throw Error(JSON.stringify([sample.id, sample.axis, i, xy, angleError, actual, expected]));
      count++;
    }
  }
  assert.equal(i, sample.values.length);
}
const summary = { frames: count, max_xy_cm: error, max_angle_degrees: angleError, routes: {} };
if (lookFile) {
  const look = { frames: 0, max_xy_cm: 0, max_speed_cm_s: 0, max_angle_degrees: 0 };
  assert.equal(model.look.grid, 100);
  assert.equal(model.look.gain, 8);
  assert.equal(model.look.v1Gain, 4);
  const seen = new Set();
  const probe = new Actor(model, 1001, { markers: true });
  assert.throws(() => new LookDrive(probe, { rate: 'unknown' }));
  for (const v of [0.001, -0.131, 1.01, NaN, true]) {
    assert.throws(() => new LookDrive(probe).drive('run', v, 0));
    assert.throws(() => new LookDrive(probe).drive('stop', 0, v));
  }
  for (const sample of JSON.parse(read(lookFile))) {
    const a = new Actor(model, sample.id, { markers: true });
    const control = new LookDrive(a, sample);
    assert.equal(control.profile, sample.profile);
    assert.equal(control.version, sample.version);
    assert.equal(control.gain, sample.gain);
    seen.add(sample.profile + '/' + sample.response);
    let step = 0;
    for (const [n, g, y, p] of sample.commands) {
      for (let j = 0; j < n; j++)
        for (const f of control.drive(g, y, p)) {
          const x = sample.values[step++];
          const err = dist(f.pos, x);
          const vel = Math.abs(f.v - x[7]);
          const angles = Math.max(
            ...[f.yaw, f.cam, f.pitch, f.controlYaw, f.controlPitch].map((v, i) =>
              Math.abs(wrap(v - x[i + 2])),
            ),
          );
          if (
            err > 1e-5 ||
            angles > 1e-5 ||
            vel > 1e-5 ||
            f.clip !== x[8] ||
            !Number.isFinite(err + angles + vel)
          )
            throw Error(JSON.stringify([sample.id, sample.response, sample.profile, step, f, x]));
          look.max_xy_cm = Math.max(look.max_xy_cm, err);
          look.max_angle_degrees = Math.max(look.max_angle_degrees, angles);
          look.max_speed_cm_s = Math.max(look.max_speed_cm_s, vel);
          look.frames++;
        }
    }
    assert.equal(step, sample.values.length);
  }
  assert.equal(seen.size, 6);
  look.profiles = [...seen];
  summary.dual_axis = look;
}
const surface = await openSurface(new Uint8Array(read(meshFile)));
try {
  for (const [id, opt] of Object.entries(model.presets)) {
    const options = { markers: true, id: 1001, start: opt.feet_cm, goal: opt.goal_cm, gait: 1 };
    if (id === 'island') {
      assert.throws(() => new WorldRun(surface, model, options), /连通/);
      summary.routes.island = { status: 'disconnected' };
      continue;
    }
    const w = simulateRoute(surface, model, { ...options, secondPress: true });
    if (w.retry) {
      assert.ok(w.retry.firstError > 35);
      const replay = new WorldRun(surface, model, options);
      for (const f of w.frames.slice(1)) {
        const copy = replay.tick(...f.input);
        assert.ok(dist(copy.pos, f.pos) < 1e-6 && Math.abs(copy.pos[2] - f.pos[2]) < 1e-6);
      }
    }
    const goalError = dist(w.here.pos, w.goal.pos);
    summary.routes[id] = {
      status: w.reason,
      polygons: w.route.faces,
      distance_m: w.route.length / 100,
      travelled_m: w.distance / 100,
      seconds: w.frames.at(-1).t,
      error_cm: goalError,
      contact_frames: w.contacts,
      second_press: w.retry ?? null,
    };
    assert.equal(w.reason, 'settled', id);
    assert.ok(w.frames.every((f) => f.pos.every(Number.isFinite)));
    assert.ok(goalError <= 35);
    assert.ok(Math.abs(w.here.pos[2] - w.goal.pos[2]) <= 30);
  }
  const matrix = [];
  for (const id of ['street', 'levels', 'plaza']) {
    const loc = model.presets[id];
    for (const role of model.profiles)
      for (let gait = 0; gait < 3; gait++) {
        const w = simulateRoute(surface, model, {
          start: loc.feet_cm,
          goal: loc.goal_cm,
          id: role.id,
          gait,
          markers: true,
          secondPress: true,
        });
        assert.equal(w.reason, 'settled', role.name + ' ' + id + ' ' + gait);
        const xy = dist(w.here.pos, w.goal.pos),
          z = Math.abs(w.here.pos[2] - w.goal.pos[2]);
        assert.ok(xy <= 35 && z <= 30);
        matrix.push({
          id,
          role: role.name,
          gait: model.gaits[gait],
          xy_cm: xy,
          z_cm: z,
          second_press: w.retry ?? null,
        });
      }
  }
  summary.world_matrix = {
    count: matrix.length,
    without_second_press: matrix.filter((x) => !x.second_press).length,
    results: matrix,
  };
  if (model.recordings) {
    let observed = 0,
      located = 0,
      sim = 0;
    const ids = new Set(),
      faces = new Set();
    for (const pair of model.recordings.tracks) {
      const run = pairedTrack(model, pair);
      assert.ok(!ids.has(pair.key));
      ids.add(pair.key);
      sim += run.frames.length;
      assert.ok(
        run.frames.every(
          (f, i) =>
            Number.isFinite(f.delta) && Number.isFinite(f.accel) && (i === 0 || f.t >= run.frames[i - 1].t),
        ),
      );
      for (const p of run.route.points) {
        observed++;
        try {
          const hit = surface.locate(p);
          faces.add(hit.ref);
          located++;
        } catch (error) {
          if (!error.message.includes('步行面')) throw error;
        }
      }
    }
    summary.recording_overlays = {
      traces: ids.size,
      predicted_frames: sim,
      observations: observed,
      located,
      faces: faces.size,
    };
  }
  assert.throws(() => surface.locate([0, 0, 1e7]));
  assert.throws(() => surface.locate([1, NaN, 2]));
} finally {
  surface.close();
}
console.log(JSON.stringify(summary, null, 2));
