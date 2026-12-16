// Re-render independently simulated PC traces in world space. The orange
// comparison position interpolates measured samples only for display.
// Never re-seed, clamp a trace to a Detour polygon or call an input device.
import { dist } from './motion-surface.mjs';

export function pairedTrack(model, track) {
  const profile = model.profiles.find((x) => x.name === model.recordings.model_character);
  const rows = track.real,
    points = rows.map((r) => r.slice(1, 4));
  let cursor = 0,
    distance = 0,
    length = 0,
    stride = 0,
    last = track.sim[0],
    lastPos = last.slice(1, 4);
  const frames = track.sim.map((row) => {
    const [t, x, y, z, v, yaw, cam, gait, phase, clip] = row;
    const at = [x, y, z];
    while (cursor + 1 < rows.length && rows[cursor + 1][0] <= t) cursor++;
    const a = rows[cursor],
      b = rows[cursor + 1] || a;
    const u = Math.max(0, Math.min(1, (t - a[0]) / Math.max(0.000001, b[0] - a[0])));
    const interp = (k) => a[k] + u * (b[k] - a[k]);
    const seen = [interp(1), interp(2), interp(3)];
    const dt = t - last[0],
      cycle = profile.phases.Moving[model.gaits[gait] + 'SyncMarkerConfig'].AnimationDuration;
    distance += dist(lastPos, at);
    stride = (stride + (Math.min(1, v / Math.max(1, profile.modes[gait] * 0.45)) * dt) / cycle) % 1;
    const accel = dt > 0 ? (v - last[4]) / dt : 0;
    lastPos = at;
    last = row;
    return {
      t,
      pos: at,
      v,
      yaw,
      cam,
      gait,
      phase,
      clip,
      cycle,
      stride,
      accel,
      distance,
      seen,
      seenSpeed: interp(4),
      measuredIndex: cursor,
      delta: dist(seen, at),
    };
  });
  for (let i = 1; i < points.length; i++) length += dist(points[i - 1], points[i]);
  const release = frames.findIndex((f) => Math.abs(f.t - track.release) < 0.000003);
  if (
    release < 0 ||
    Math.abs(frames.at(-1).delta - track.settled_cm) > 0.003 ||
    Math.abs(frames[release].delta - track.final_cm) > 0.003
  )
    throw Error('回放校验失败');
  return {
    trace: track,
    frames,
    goal: { pos: points.at(-1) },
    route: { length, points },
    distance,
    release,
    reason: 'comparison',
  };
}
export function trackLabel(item) {
  return (
    item.version.slice(-5) +
    ' · ' +
    (item.stage === 'dev' ? '开发' : '盲验') +
    ' · ' +
    item.case +
    ' · ' +
    item.settled_cm.toFixed(1) +
    ' cm'
  );
}
