// Browser counterpart of pc_motion.posture. Each actor takes its own native
// WASM instance so forecasts and manual playback cannot corrupt another run.
const positive = (v, period) => {
  const r = v % period;
  return r < 0 ? r + period : r;
};
// Correct the host atan2 by the signed angular residual. A last-bit
// discrepancy can otherwise choose the opposite foot on an exact U-turn.
function heading(y, x) {
  const v = Math.atan2(y, x),
    r = Math.hypot(x, y);
  if (!x || !y || !r) return v;
  return v + (y * Math.cos(v) - x * Math.sin(v)) / r;
}
const rad = Math.PI / 180;
export const wrap = (x) => ((x %= 360), x > 180 ? x - 360 : x < -180 ? x + 360 : x);
export function rotate(x, y, yaw) {
  const c = Math.cos(yaw * rad),
    s = Math.sin(yaw * rad);
  return [x * c - y * s, y * c + x * s];
}
function sample(track, t) {
  if (t <= track[0][0]) return track[0][1];
  if (t >= track.at(-1)[0]) return track.at(-1)[1];
  let i = 0,
    j = track.length - 1;
  while (i + 1 < j) {
    const k = (i + j) >> 1;
    if (track[k][0] < t) i = k;
    else j = k;
  }
  const [a, x] = track[i],
    [b, y] = track[j];
  return x + ((y - x) * (t - a)) / (b - a);
}
const idle = (gait = 1, name = 'Idle') => ({
  name,
  gait,
  clip: '',
  age: 0,
  time: 0,
  delay: 0,
  freeTurn: false,
});
export class Actor {
  constructor(
    data,
    id = 1001,
    {
      classic = false,
      axis = false,
      command = false,
      cadence = false,
      continuity = false,
      markers = false,
      cameraIdle = 0,
    } = {},
  ) {
    this.data = data;
    this.role = data.profiles.find((p) => p.id === id);
    this.classic = classic;
    this.axis = axis;
    this.markers = markers;
    this.cameraIdle = cameraIdle;
    continuity ||= markers;
    this.continuity = continuity;
    this.continuous = continuity && id === 1001 && !axis;
    this.cadence = cadence || continuity;
    this.command = command || this.cadence;
    const mod = new WebAssembly.Module(Uint8Array.from(atob(data.wasm), (c) => c.charCodeAt(0)));
    const api = new WebAssembly.Instance(mod, {
      env: { sin: Math.sin, cos: Math.cos, atan2: heading, fmod: (x, y) => x % y },
    }).exports;
    if (
      api.sm_version() !== 1 ||
      api.sm_size(0) !== data.configSize ||
      api.sm_size(1) !== 8 * data.states.length ||
      api.sm_size(2) !== 8 * data.actions.length
    )
      throw Error('FlatMotion ABI mismatch');
    this.api = api;
    [this.config, this.state, this.action] = [0, 1, 2].map(
      (i) => new Float64Array(api.memory.buffer, api.sm_buffer(i), api.sm_size(i) / 8),
    );
    this.config.set(this.role.cfg);
    this.I = Object.fromEntries(data.states.map((n, i) => [n, i]));
    this.reset([0, 0, 0]);
  }
  reset(pos, yaw = 0, camera = yaw, gait = 1) {
    this.state.fill(0);
    this.phase = idle(gait);
    this.schedule = {
      gait,
      pending: -1,
      elapsed: 0,
      locked: 0,
      turnMemory: 0,
      runIn: 0,
      walkDuration: 0,
      sprintTime: 0,
      rolling: false,
      transfer: 0,
      flip: false,
      brakeLock: 0,
      left: false,
      redirect: false,
      threshold: 130,
    };
    this.set({
      x: pos[0],
      y: pos[1],
      z: pos[2],
      character_yaw: yaw,
      camera_yaw: camera,
      input_yaw: yaw,
      gait,
      camera_mode: +(gait === 2),
      yaw_timer: this.cameraIdle,
      yaw_idle: this.cameraIdle,
      pitch_timer: this.cameraIdle,
      pitch_idle: this.cameraIdle,
    });
  }
  set(values) {
    for (const key in values) this.state[this.I[key]] = values[key];
  }
  get pos() {
    const { x, y, z } = this.I;
    return [this.state[x], this.state[y], this.state[z]];
  }
  sample() {
    const s = this.state,
      i = this.I;
    return {
      pos: this.pos,
      yaw: s[i.character_yaw],
      cam: s[i.camera_yaw],
      pitch: s[i.camera_pitch],
      t: s[i.time],
      v: s[i.speed],
      gait: s[i.gait],
      phase: this.classic ? 'Base' : this.phase.name,
      clip: this.phase.clip,
    };
  }
  snapshot() {
    return { values: this.state.slice(), phase: { ...this.phase }, schedule: { ...this.schedule } };
  }
  restore(snapshot) {
    this.state.set(snapshot.values);
    this.phase = { ...snapshot.phase };
    this.schedule = { ...snapshot.schedule };
  }
  enter(name, key, gait, axis, turn = 0, mirror = false) {
    const item = this.role.phases[name][key],
      h = item.schedule;
    const duration =
      h.bOverrideDuration && h.OverrideDuration > 0
        ? h.OverrideDuration
        : this.data.curves[item.TranslationCurve].y.at(-1)[0];
    this.phase = { ...idle(gait, name), clip: key, axis, turn, mirror, duration, age: this.phase.age };
  }
  stop(prev) {
    const old = this.phase,
      i = this.I,
      { gait, age } = this.phase,
      name = this.data.gaits[gait];
    let key = 'SprintStop';
    if (gait !== 2) {
      const sync = this.role.phases.Moving[name + 'SyncMarkerConfig'],
        period = sync.AnimationDuration;
      const diff = (m) => (((m.Time - (age % period)) % period) + period) % period;
      const mark = [...(sync.markers ?? [])].sort((a, b) => diff(a) - diff(b))[0];
      key = name + 'Stop' + (mark?.MarkerName === 'L' ? 'LU' : 'RU');
    }
    const heading = prev[i.speed] > 1 ? Math.atan2(prev[i.vy], prev[i.vx]) / rad : prev[i.character_yaw];
    this.enter('Stop', key, gait, heading);
    if (!gait) {
      const fast = prev[i.speed] >= 0.9 * this.role.modes[0];
      this.phase.time = key.endsWith('LU') ? (fast ? 0.35 : 0.2) : fast ? 0.13 : 0.02;
    } else if (gait === 1) this.phase.time = this.axis && this.role.id === 1001 ? 0.15 : 0.08;
    else this.phase.delay = 0.115;
    if (!this.command || this.role.id !== 1001 || this.axis) return;
    const stop = this.phase,
      d = this.role.phases;
    if (old.name === 'Pivot' && gait === 1) {
      const after = old.time - d.Pivot[old.clip].schedule.OverrideTransformInTime;
      stop.time = Math.max(0, Math.min(0.22, after * 0.85));
    } else if (old.name === 'Start' && gait === 1) {
      const gate = d.Start[old.clip].schedule.OverrideTransformOutTime;
      if (old.time > gate) stop.time = Math.min(0.21, Math.max(0.025, (old.time - gate) * 0.9));
      else if (old.time < 0.38) stop.time = 0.05;
    } else if (old.name === 'Moving' && gait === 1 && this.schedule.turnMemory > 0) {
      if (this.schedule.locked <= 0 && prev[i.speed] >= 0.94 * this.role.modes[1]) {
        stop.delay = d.Moving.InputPersistTime * 0.83;
        stop.time = 0;
      } else if (this.schedule.locked > 0) stop.time = 0.2;
    } else if (old.name === 'Start' && gait === 0) {
      if (old.clip.includes('180') && old.time < 0.85) {
        stop.axis = old.axis;
        stop.clip = old.clip.endsWith('R') ? 'WalkStopLU' : 'WalkStopRU';
        stop.time = old.clip.endsWith('R') ? 0.28 : 0.4;
        stop.duration = d.Stop[stop.clip].schedule.OverrideDuration;
      } else if (old.clip === 'WalkStart' && old.time > 0.55) stop.time = Math.min(0.55, old.time * 0.61);
    }
    this.schedule.turnMemory = 0;
    if (this.cadence) this.cadenceStop(old);
    if (this.continuous) this.applyContinuousStop(old);
  }
  cadenceStop(prev) {
    const p = this.phase,
      sch = this.schedule,
      d = this.role.phases;
    if (prev.gait === 0) {
      if (prev.clip === 'WalkStart' && prev.time >= 1) {
        p.clip = 'WalkStopLU';
        p.duration = d.Stop[p.clip].schedule.OverrideDuration;
        p.time = Math.min(0.28, 0.15 + prev.time - 1);
      } else if (
        prev.name === 'Moving' &&
        sch.walkDuration > 0 &&
        prev.age >= sch.walkDuration &&
        prev.age - sch.walkDuration < 0.12
      ) {
        p.clip = 'WalkStopLU';
        p.duration = d.Stop[p.clip].schedule.OverrideDuration;
        p.time = prev.age - sch.walkDuration;
      }
      return;
    }
    if (prev.gait !== 1 || prev.age <= 0) return;
    const sync = d.Moving.RunSyncMarkerConfig,
      period = sync.AnimationDuration,
      half = period / 2;
    p.delay = 0;
    const mod = (t, n) => ((t % n) + n) % n;
    if (prev.name === 'Pivot') {
      const gate = d.Pivot[prev.clip].schedule.OverrideTransformInTime;
      p.time = 0.025 + mod(prev.time - gate, half) * 0.73;
    } else if (prev.name === 'Start' || sch.locked > 0) {
      p.time = prev.age < sch.runIn + 0.05 ? 0.05 : 0.017 + mod(prev.age - sch.runIn, half) * 0.72;
    } else {
      const t = Math.round(prev.age * 60) / 60 + 1 / 60;
      const [elapsed, foot] = sync.markers
        .map((m) => [mod(t - Math.round(m.Time * 60) / 60 + 1e-6, period), m.MarkerName])
        .sort((a, b) => a[0] - b[0])[0];
      p.clip = foot === 'R' ? 'RunStopLU' : 'RunStopRU';
      const item = d.Stop[p.clip];
      p.duration = item.schedule.OverrideDuration;
      p.time = (elapsed / half) * item.markers[1].Time;
      p.delay = Math.max(0, d.Moving.InputPersistTime - 1 / 60);
    }
  }
  applyContinuousStop(old) {
    const p = this.phase,
      d = this.role.phases,
      m = d.Moving;
    this.schedule.brakeLock = p.delay + d.Stop[p.clip].schedule.OverrideTransformInTime;
    if (old.gait !== 1) return;
    const half = m.RunSyncMarkerConfig.AnimationDuration / 2;
    if (old.name === 'Start') {
      const origin = old.clip === 'RunStart' ? m.TimeForRun : this.schedule.runIn;
      if (old.age >= origin + 0.05) {
        p.time = this.markers
          ? (positive(Math.round((old.age - origin) * 60) - 1, Math.round(half * 60)) / 60) * 0.72
          : positive(old.age - origin - 2 / 60, half) * 0.72;
      }
      p.delay = 1 / 60;
    }
    if (old.name === 'Pivot') {
      const t = positive(old.time - d.Pivot[old.clip].schedule.OverrideTransformOutTime - 1 / 60, half);
      p.time = (t / half) * d.Stop[p.clip].markers[1].Time;
      p.delay = 1 / 60;
    }
  }
  applyContinuousPivot(angle, axis) {
    const p = this.phase,
      m = this.role.phases.Moving;
    this.schedule.redirect = false;
    if (p.gait === 1) {
      p.turn = positive(angle, 360);
      p.mirror = false;
    } else if (p.gait === 0) {
      if (this.markers && this.schedule.transfer > 0 && p.age > m.TimeForRun) {
        this.setWalkMarker(angle, axis, p.age);
        return;
      }
      const len = m.WalkSyncMarkerConfig.AnimationDuration,
        t = p.age % len;
      if (t >= len - m.InputPersistTime) {
        const left = this.schedule.left;
        this.enter(
          'Pivot',
          left ? 'WalkPivot' : 'WalkPivot_R',
          0,
          axis,
          positive(angle, 360) - (left ? 0 : 360),
        );
        this.phase.time = Math.max(0, t - len + m.InputPersistTime);
      }
    }
  }
  setWalkMarker(angle, axis, age) {
    const sch = this.schedule,
      d = this.role.phases,
      m = d.Moving;
    const sync = m.RunSyncMarkerConfig,
      walk = m.WalkSyncMarkerConfig.AnimationDuration;
    const phase = positive(
      ((sch.transfer - sync.markers[0].Time) / sync.AnimationDuration) * walk +
        age -
        m.InputPersistTime +
        1 / 60,
      walk,
    );
    let left = phase >= walk / 2;
    if (sch.flip && sch.transfer < d.Start.RunTurnStart180L.schedule.OverrideDuration + m.InputPersistTime)
      left = !left;
    const key = left ? 'WalkPivot' : 'WalkPivot_R';
    this.enter('Pivot', key, 0, axis, positive(angle, 360) - (left ? 0 : 360));
    this.phase.time = (phase % (walk / 2)) + 1 / 60;
    this.phase.base = sample(this.data.curves[d.Pivot[key].RotationCurve].z, this.phase.time);
  }
  releaseWalkGate(dt) {
    const p = this.phase,
      s = this.state,
      i = this.I;
    if (
      p.gait !== 0 ||
      p.name !== 'Pivot' ||
      s[i.gait] !== 1 ||
      s[i.input_gain] <= 0 ||
      this.schedule.redirect ||
      Math.abs(wrap(s[i.input_yaw] - p.axis)) <= 30
    )
      return;
    if (p.time + dt * 0.5 >= this.role.phases.Pivot[p.clip].schedule.OverrideTransformInTime)
      this.phase = idle(1, 'Moving');
  }
  carryMarkers(previous) {
    const next = this.phase,
      sch = this.schedule,
      m = this.role.phases.Moving;
    if (
      sch.redirect &&
      previous.gait === 0 &&
      previous.name === 'Pivot' &&
      previous.time >= previous.duration &&
      next.name === 'Moving' &&
      sch.gait === 1
    ) {
      next.gait = 1;
      next.age = m.RunSyncMarkerConfig.markers[0].Time + m.InputPersistTime;
    }
    if (next.name === 'Idle' || (next.name === 'Start' && next !== previous)) {
      sch.transfer = 0;
      sch.flip = false;
    } else if (previous.gait === 1 && next.gait === 0) {
      sch.transfer = previous.age;
      sch.flip = previous.clip !== 'RunTurnStart180R';
    }
    if (
      previous.name === 'Start' &&
      previous.clip === 'RunStart' &&
      next.name === 'Moving' &&
      previous.time >= previous.duration
    )
      next.age += m.InputPersistTime * 1.5;
  }
  walkHeading(q, last, dt) {
    const i = this.I,
      s = this.state,
      sch = this.schedule,
      clip = this.role.phases.Pivot[q.clip];
    const track = this.data.curves[clip.TranslationCurve],
      t = Math.max(0, q.time - dt);
    const f = sample(track.y, t),
      r = sample(track.x, t) * (q.mirror ? 1 : -1);
    let heading = last[i.character_yaw];
    if (!sch.redirect) {
      const curve = this.data.curves[clip.RotationCurve].z,
        base = q.base || 0;
      const yaw = (at) =>
        wrap(
          s[i.input_yaw] + q.turn * (1 - Math.max(0, (sample(curve, at) - base) / Math.max(1e-6, 1 - base))),
        );
      s[i.character_yaw] = yaw(t);
      heading = yaw(t - 1 / 60);
    }
    [s[i.vx], s[i.vy]] = rotate(f, r, heading);
  }
  continuousMotion(last, dt) {
    if (this.markers) this.releaseWalkGate(dt);
    const p = this.phase,
      sch = this.schedule,
      s = this.state,
      i = this.I,
      m = this.role.phases.Moving;
    const active = s[i.input_gain] > 0,
      axis = s[i.input_yaw],
      diff = Math.abs(wrap(last[i.character_yaw] - axis)),
      sync = m.RunSyncMarkerConfig,
      period = sync.AnimationDuration;
    if (p.gait === 1 && s[i.gait] === 0) {
      const elapsed = (mark) => positive(p.age - mark.Time, period);
      sch.left = [...sync.markers].sort((a, b) => elapsed(a) - elapsed(b))[0].MarkerName === 'L';
    }
    let restart =
      p.name === 'Stop' &&
      active &&
      p.gait === 1 &&
      s[i.gait] === 1 &&
      diff < this.role.phases.Start.FwdStartThreshold;
    if (restart && sch.brakeLock <= dt * 0.5) {
      this.phase = idle();
      restart = false;
    }
    const prior = sch.redirect;
    if (
      p.name === 'Pivot' &&
      active &&
      Math.abs(wrap(axis - p.axis)) > 30 &&
      (p.gait === 0 || last[i.speed] < 80)
    )
      sch.redirect = true;
    if (p.name !== 'Pivot') sch.redirect = false;
    sch.threshold = s[i.gait] === 1 && last[i.speed] >= 400 ? (last[i.yaw_idle] < 0.2 ? 129 : 132) : 130;
    if (restart) {
      const gain = s[i.input_gain];
      s[i.input_gain] = 0;
      this.motion(last, dt);
      s[i.input_gain] = gain;
    } else if (sch.redirect && active) {
      const body = prior ? s[i.character_yaw] : last[i.character_yaw];
      s[i.input_yaw] = p.axis;
      this.motion(last, dt);
      s[i.input_yaw] = axis;
      s[i.character_yaw] = body;
    } else this.motion(last, dt);
    const next = this.phase;
    if (next.name === 'Moving' && next.gait === 1 && p.name === 'Moving' && p.gait !== 1) {
      const carry =
        p.gait === 2
          ? (Math.max(0, p.age - m.SprintStartMinDuration - m.InputPersistTime) * period) /
            m.SprintSyncMarkerConfig.AnimationDuration
          : ((p.age % m.WalkSyncMarkerConfig.AnimationDuration) * period) /
              m.WalkSyncMarkerConfig.AnimationDuration +
            sync.markers[0].Time -
            1 / 60;
      next.age += positive(carry - 1 / 60, period);
    }
    if (next.name === 'Moving' && p.name === 'Pivot' && p.gait === 1 && p.time >= p.duration)
      next.age = p.time - m.InputPersistTime;
    if (next.name === 'Stop') sch.brakeLock = Math.max(0, sch.brakeLock - dt);
    if (this.markers) {
      this.carryMarkers(p);
      if (
        p.name === 'Pivot' &&
        p.gait === 0 &&
        next.name !== 'Stop' &&
        (p === next || p.time >= p.duration) &&
        (sch.transfer || sch.redirect)
      ) {
        this.walkHeading(p, last, dt);
        return;
      }
    }
    const q = next.name === 'Start' || next.name === 'Pivot' ? next : p;
    if (
      (q.name !== 'Start' && q.name !== 'Pivot') ||
      q.base ||
      q.time < dt - 1e-9 ||
      next.name === 'Stop' ||
      (next !== q && q.time < q.duration)
    )
      return;
    const clip = this.role.phases[q.name][q.clip],
      turn = this.data.curves[clip.RotationCurve];
    if (!turn) return;
    const t = Math.max(0, q.time - dt),
      track = this.data.curves[clip.TranslationCurve];
    const f = sample(track.y, t),
      r = sample(track.x, t) * (q.mirror ? 1 : -1);
    let heading = last[i.character_yaw];
    if (!sch.redirect) {
      const yaw = (at) => wrap(s[i.input_yaw] + q.turn * (1 - Math.min(1, Math.max(0, sample(turn.z, at)))));
      s[i.character_yaw] = yaw(t);
      heading = yaw(t - 1 / 60);
    }
    [s[i.vx], s[i.vy]] = rotate(f, r, heading);
  }
  motion(last, dt) {
    const i = this.I,
      s = this.state,
      prev = this.phase,
      d = this.role.phases;
    const active = s[i.input_gain] > 0,
      axis = s[i.input_yaw],
      g =
        this.command && active && prev.name === 'Pivot' && Math.abs(wrap(s[i.input_yaw] - prev.axis)) <= 30
          ? prev.gait
          : s[i.gait],
      name = this.data.gaits[g];
    const angle = wrap(last[i.character_yaw] - axis);
    if (!active) {
      if (prev.name === 'Idle') return;
      if (prev.name !== 'Stop') this.stop(last);
    } else if (prev.name === 'Idle' || (prev.name === 'Stop' && last[i.speed] < 10)) {
      const side = angle > 0 ? 'L' : 'R',
        a = Math.abs(angle);
      let key = g === 0 ? 'Walk' : 'Run';
      if (a >= (g === 0 ? d.Start.WalkTurnStart180Threshold : d.Start.BwdStartThreshold))
        key += 'TurnStart180' + side;
      else if (g !== 0 && a >= d.Start.FwdStartThreshold) key += 'TurnStart90' + side;
      else key += 'Start';
      this.enter('Start', key, g, axis, angle);
    } else {
      if (
        prev.name === 'Stop' ||
        g !== prev.gait ||
        (['Start', 'Pivot'].includes(prev.name) && Math.abs(wrap(axis - prev.axis)) > 30)
      )
        this.phase = { ...idle(g, 'Moving'), age: prev.name === 'Stop' || g !== prev.gait ? 0 : prev.age };
      if (
        this.phase.name === 'Moving' &&
        last[i.speed] >= 80 &&
        Math.abs(angle) >= Math.max(this.command ? this.schedule.threshold : 120, d.Pivot.MinPivotAngle)
      ) {
        if (this.command && g === 0 && this.schedule.pending !== 1) {
          const cycle = d.Moving.WalkSyncMarkerConfig.AnimationDuration;
          const second = this.phase.age % cycle >= cycle * 0.5,
            key = second ? 'WalkPivot' : 'WalkPivot_R';
          this.enter('Pivot', key, 0, axis, angle, angle < 0 === second);
          const clip = d.Pivot[key];
          if (second && clip.markers?.length >= 2 && clip.RotationCurve) {
            this.phase.time = clip.markers[1].Time;
            this.phase.base = sample(this.data.curves[clip.RotationCurve].z, this.phase.time);
          }
        } else {
          const mode = this.command && g === 0 ? 1 : g;
          this.enter(
            'Pivot',
            this.data.gaits[mode] + 'Pivot' + (!mode && angle < 0 ? '_R' : ''),
            mode,
            axis,
            angle,
            mode !== 0 && angle < 0,
          );
        }
        if (this.continuous) this.applyContinuousPivot(angle, axis);
        this.phase.delay = 1 / 60;
      }
    }
    const p = this.phase;
    if (active) p.age += dt;
    if (p.name === 'Moving' && Math.abs(wrap(axis - last[i.input_yaw])) >= 30 && last[i.speed] > 80) {
      p.freeTurn =
        g === 1 &&
        (this.command
          ? this.schedule.locked <= 0
          : p.age >= d.Start.RunStart.schedule.OverrideDuration + d.Moving.InputPersistTime);
      p.delay = (p.freeTurn ? 1 : 2) / 60;
    }
    if (p.delay > (p.name === 'Moving' ? 1e-8 : 0)) {
      p.delay -= dt;
      for (const k of [i.character_yaw, i.vx, i.vy]) s[k] = last[k];
      return;
    }
    if (p.name === 'Moving') {
      if (p.freeTurn) return;
      const v = Math.max(
        s[i.speed],
        Math.min(
          this.role.modes[g] * s[i.input_gain],
          last[i.speed] + this.role.accel[g] * s[i.input_gain] * dt,
        ),
      );
      const yaw = last[i.character_yaw] + 0.5 * wrap(s[i.character_yaw] - last[i.character_yaw]);
      [s[i.vx], s[i.vy]] = rotate(v, 0, yaw);
      return;
    }
    const clip = d[p.name][p.clip],
      cur = this.data.curves[clip.TranslationCurve],
      t = p.time + dt / 2;
    p.time += dt;
    let f = sample(cur.y, t),
      r = sample(cur.x, t) * (p.mirror ? 1 : -1);
    if (p.name === 'Stop') {
      s[i.character_yaw] = last[i.character_yaw];
      if (p.time >= p.duration) {
        this.phase = idle(g);
        f = r = 0;
      }
      [s[i.vx], s[i.vy]] = rotate(f, r, p.axis);
      return;
    }
    const turn = this.data.curves[clip.RotationCurve];
    if (turn) {
      let alpha = Math.max(0, Math.min(1, sample(turn.z, t)));
      if (p.base) alpha = Math.max(0, (alpha - p.base) / Math.max(1e-6, 1 - p.base));
      s[i.character_yaw] = wrap(axis + p.turn * (1 - alpha));
    }
    [s[i.vx], s[i.vy]] = rotate(f, r, s[i.character_yaw]);
    if (p.time >= p.duration) this.phase = { ...idle(g, 'Moving'), age: p.age };
  }
  tick(f, r, gait = 1, look = 0, pitch = 0, activity = look || pitch ? 2 : 0) {
    const s = this.state,
      i = this.I,
      dt = 1 / 60,
      prev = s.slice();
    const phase = this.phase,
      sch = this.schedule;
    if (this.command) {
      if (gait === sch.gait) sch.pending = -1;
      else {
        if (sch.pending !== gait) {
          sch.pending = gait;
          sch.elapsed = 0;
          if (gait === 2) sch.rolling = prev[i.speed] >= 0.8 * this.role.modes[1];
        }
        const m = this.role.phases.Moving;
        let wait = gait === 2 ? m.SprintStartMinDuration : gait === 0 ? m.GaitPendingDuration : 1 / 60;
        if (this.cadence && gait === 2 && sch.rolling) wait = m.TimeForRun;
        if (this.cadence && sch.gait === 2) {
          wait = m.GaitPendingDuration;
          if (sch.sprintTime < m.SprintStartMinDuration) sch.elapsed = 0;
        }
        if (sch.elapsed + dt * 0.5 >= wait) {
          sch.gait = gait;
          sch.pending = -1;
        }
        sch.elapsed += dt;
      }
      gait = sch.gait;
      sch.sprintTime = gait === 2 ? sch.sprintTime + dt : 0;
      if (
        phase.name === 'Moving' &&
        phase.gait === 1 &&
        !phase.freeTurn &&
        sch.locked <= dt &&
        phase.age > 0
      ) {
        phase.freeTurn = true;
        phase.delay = 0;
      }
    }
    this.action.set([f, r, look, pitch, activity, gait]);
    if (this.api.sm_advance(this.config.byteOffset, s.byteOffset, this.action.byteOffset, dt, 1, 0))
      throw Error('移动参数无效');
    if (this.classic) return;
    let hold = false;
    if (this.command) {
      sch.turnMemory = Math.max(0, sch.turnMemory - dt);
      if (s[i.input_gain] && prev[i.input_gain] && Math.abs(wrap(s[i.input_yaw] - prev[i.input_yaw])) >= 30)
        sch.turnMemory = 2 * this.role.phases.Moving.RunSyncMarkerConfig.AnimationDuration;
      if (phase.name === 'Start' && !s[i.input_gain] && !this.axis) {
        let gate = this.role.phases.Start[phase.clip].schedule.OverrideTransformInTime;
        if (phase.clip.includes('WalkTurnStart180')) gate = Math.max(gate, 0.69);
        if (phase.time + dt * 0.5 < gate) {
          hold = true;
          s[i.input_yaw] = phase.axis;
          s[i.input_gain] = 1;
          s[i.gait] = phase.gait;
        }
      }
    }
    if (this.continuous) this.continuousMotion(prev, dt);
    else this.motion(prev, dt);
    const p = this.phase;
    if (hold) {
      s[i.input_gain] = 0;
      s[i.gait] = sch.gait;
    }
    if (this.command && !hold) {
      if (phase.gait === 0 && gait === 1 && p.name === 'Moving') {
        p.freeTurn = true;
        p.delay = 0;
      }
      if (p.name === 'Start' && p !== phase) {
        sch.locked = p.duration;
        sch.turnMemory = 0;
        sch.runIn = this.role.phases.Start[p.clip].schedule.OverrideTransformInTime;
        sch.walkDuration = p.clip.startsWith('WalkTurnStart') ? p.duration : 0;
      }
      sch.locked = Math.max(0, sch.locked - dt);
    }
    if (
      this.axis &&
      this.role.id === 1001 &&
      s[i.input_gain] >= 0.8 &&
      ['Moving', 'Start'].includes(p.name) &&
      ((p.gait === 0 && p.age > 0.5) || (p.gait === 1 && p.age > 0.4))
    ) {
      [s[i.vx], s[i.vy]] = rotate(p.gait ? 240.439 : 88.078, 0, s[i.character_yaw]);
    }
    s[i.speed] = Math.hypot(s[i.vx], s[i.vy]);
    s[i.x] = prev[i.x] + s[i.vx] * dt;
    s[i.y] = prev[i.y] + s[i.vy] * dt;
    s[i.ax] = (s[i.vx] - prev[i.vx]) / dt;
    s[i.ay] = (s[i.vy] - prev[i.vy]) / dt;
    s[i.distance] = prev[i.distance] + s[i.speed] * dt;
    s[i.turn_rate] = wrap(s[i.character_yaw] - prev[i.character_yaw]) / dt;
    s[i.brake] = Number(p.name === 'Stop' || !!s[i.brake]);
  }
}
