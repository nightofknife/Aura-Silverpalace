// Optional camera layer for the 20 Hz PC decision stream. One normalized
// decision carries one pulse per axis, independent of the number of ticks.
import { wrap } from './posture-actor.mjs';
const modes = { walk: 0, run: 1, sprint: 2 };
// The selector belongs to the UI. Store the recording profile and model
// separately so the CSV remains unambiguous even for the pre-profile rate.
export function lookRate(cfg, rate) {
  if (rate === 'fast' || rate === false)
    return { gain: cfg.gain, profile: cfg.profile, version: cfg.version, legacy: false };
  if (rate === 'v1')
    return { gain: cfg.v1Gain, profile: cfg.v1Profile, version: cfg.v1Version, legacy: false };
  if (rate === 'slow' || rate === true)
    return { gain: 1, profile: 'legacy', version: cfg.v1Version, legacy: true };
  throw Error('未知镜头转速');
}
export class LookDrive {
  constructor(actor, { response = 'instant', legacy = false, rate = legacy ? 'slow' : 'fast', tick } = {}) {
    this.actor = actor;
    this.cfg = actor.data.look;
    Object.assign(this, lookRate(this.cfg, rate));
    this.delay = this.legacy ? this.cfg.legacyDelay : this.cfg.delay;
    this.response = response;
    if (!['instant', 'lagged'].includes(response) || this.cfg.hz !== 20 || this.delay > 1 / 20)
      throw Error('未知镜头模式');
    this.tick =
      tick ||
      ((...args) => {
        actor.tick(...args);
        return actor.sample();
      });
    this.yawLag = 0;
    this.pitchLag = 0;
    this.last = actor.sample().cam;
    this.travel = 0;
    this.decisions = 0;
  }
  drive(gait, yaw, pitch) {
    const cfg = this.cfg,
      a = this.actor;
    if (!['stop', 'walk', 'run', 'sprint'].includes(gait)) throw Error('步态无效');
    for (const axis of [yaw, pitch]) {
      if (
        !Number.isFinite(axis) ||
        Math.abs(axis) > 1 ||
        Math.abs(axis - Math.round(axis * cfg.grid) / cfg.grid) > 1e-7
      )
        throw Error('镜头输入须在 -1 到 1 之间，每格 ' + 1 / cfg.grid);
    }
    yaw = Math.round(yaw * cfg.grid) / cfg.grid;
    pitch = Math.round(pitch * cfg.grid) / cfg.grid;
    const forward = +(gait !== 'stop'),
      g = forward ? modes[gait] : Math.min(a.schedule.gait, 1);
    const h = yaw * this.gain * cfg.yaw,
      v = pitch * this.gain * cfg.pitch,
      dt = 1 / 60;
    const lagged = this.response === 'lagged',
      decay = Math.exp(-cfg.rate * dt);
    const steps = 60 / cfg.hz;
    const rows = [];
    this.decisions++;
    for (let j = 0; j < steps; j++) {
      let dh = h / steps,
        dv = v / steps;
      if (lagged) {
        dh = dv = 0;
        this.yawLag *= decay;
        this.pitchLag *= decay;
        const delivered = this.delay - j * dt;
        if (delivered <= dt + 1e-10 && (j === 0 || delivered > 1e-10)) {
          const p = a.state[a.I.camera_pitch];
          const weight = Math.exp(-cfg.rate * Math.max(0, dt - delivered));
          dh = h;
          dv = Math.max(a.role.pitchBounds[0], Math.min(a.role.pitchBounds[1], p + v)) - p;
          this.yawLag += dh * weight;
          this.pitchLag += dv * weight;
        }
      }
      const f = this.tick(forward, 0, g, dh, dv, h || v ? 2 : 0);
      f.controlYaw = f.cam;
      f.controlPitch = f.pitch;
      if (lagged) {
        f.cam = wrap(f.cam - this.yawLag);
        f.pitch -= this.pitchLag;
      }
      this.travel += wrap(f.cam - this.last);
      this.last = f.cam;
      Object.assign(f, {
        travel: this.travel,
        decision: this.decisions,
        lookYaw: yaw,
        lookPitch: pitch,
        request: gait,
      });
      rows.push(f);
    }
    return rows;
  }
}

export function beginLook(run, response, rate = 'fast') {
  const controls = new LookDrive(run.actor, { response, rate, tick: (...args) => run.tick(...args) });
  const { legacy, profile, version, gain } = controls;
  run.look = { response, legacy, profile, version, gain };
  Object.assign(run.frames[0], {
    decision: 0,
    lookYaw: 0,
    lookPitch: 0,
    controlYaw: run.frames[0].cam,
    controlPitch: run.frames[0].pitch,
    travel: 0,
    request: 'stop',
  });
  run.look.segments = [];
  run.release = 0;
  return controls;
}
export function cameraTrial(run, response, rate, segments) {
  const controls = beginLook(run, response, rate);
  for (const [n, gait, yaw, pitch] of segments) {
    if (!Number.isInteger(n) || n <= 0 || n > 1200 || controls.decisions + n > 2400)
      throw Error('一段试算最多 120 秒');
    for (let j = 0; j < n; j++) controls.drive(gait, yaw, pitch);
  }
  run.release = run.frames.length - 1;
  // Continue with the exact same actor. A zero request still has a camera
  // response tail and, after W, the stride-dependent stopping curve.
  for (let j = 0; j < 70; j++) controls.drive('stop', 0, 0);
  run.reason = 'look';
  return run;
}
