// All public positions are foot XYZ in world centimetres. Detour is Y up in metres.
import { init, importNavMesh, NavMeshQuery } from 'recast-navigation';
import { Actor, rotate } from './posture-actor.mjs';

export const nav = ([x, y, z]) => ({ x: x / 100, y: z / 100, z: -y / 100 });
export const cm = (v) => [100 * v.x, -100 * v.z, 100 * v.y];
export const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const length3 = (a, b) => Math.hypot(dist(a, b), a[2] - b[2]);
export async function openSurface(bytes) {
  await init();
  const { navMesh } = importNavMesh(bytes);
  return new Surface(navMesh);
}
export class Surface {
  constructor(mesh) {
    this.mesh = mesh;
    this.query = new NavMeshQuery(mesh, { maxNodes: 65535 });
  }
  close() {
    this.query.destroy();
    this.mesh.destroy();
  }
  locate(pos) {
    if (!Array.isArray(pos) || pos.length !== 3 || !pos.every(Number.isFinite))
      throw Error('请输入有效的脚底 XYZ 厘米坐标');
    const p = nav(pos);
    const hit = this.query.findNearestPoly(p, { halfExtents: { x: 0.1, y: 0.48, z: 0.1 } });
    if (
      !hit.success ||
      !hit.nearestRef ||
      dist(pos, cm(hit.nearestPoint)) > 6 ||
      Math.abs(hit.nearestPoint.y - p.y) > 0.45
    )
      throw Error('此处没有匹配的步行面，请检查坐标和楼层');
    return { ref: hit.nearestRef, pos: cm(hit.nearestPoint) };
  }
  path(start, end) {
    const q = this.query,
      a = nav(start.pos),
      b = nav(end.pos);
    const found = q.findPath(start.ref, end.ref, a, b, { maxPathPolys: 20000 });
    try {
      if (!found.success || !found.polys.size || found.polys.get(found.polys.size - 1) !== end.ref)
        throw Error('当前步行网格无法连通两点，未启用特殊通行');
      const r = q.findStraightPath(a, b, found.polys, { maxStraightPathPoints: found.polys.size + 2 });
      try {
        if (!r.success || !r.straightPathCount) throw Error('无法生成连续折线');
        const points = Array.from({ length: r.straightPathCount }, (_, i) =>
          cm({
            x: r.straightPath.get(3 * i),
            y: r.straightPath.get(3 * i + 1),
            z: r.straightPath.get(3 * i + 2),
          }),
        );
        if (length3(points.at(-1), end.pos) > 1) throw Error('规划只到达了部分路径');
        return {
          points,
          faces: found.polys.size,
          length: points.reduce((sum, p, i) => sum + (i ? length3(points[i - 1], p) : 0), 0),
        };
      } finally {
        r.straightPath.destroy();
        r.straightPathFlags.destroy();
        r.straightPathRefs.destroy();
      }
    } finally {
      found.polys.destroy();
    }
  }
  move(start, target) {
    if (!target.every(Number.isFinite) || dist(start.pos, target) > 50) throw Error('物理帧位移越界');
    if (dist(start.pos, target) < 1e-6) return { ...start, contact: false };
    const q = this.query;
    const r = q.moveAlongSurface(start.ref, nav(start.pos), nav(target), { maxVisitedSize: 32 });
    if (!r.success || !r.visited.length || r.visited.length >= 32) throw Error('无法确认地面连接');
    const ref = r.visited.at(-1);
    const h = q.getPolyHeight(ref, r.resultPosition);
    // At shared edges Detour can project the result back onto a clipped
    // portal. Bound that correction independently from the vertical step.
    const v = h.success
      ? { ...r.resultPosition, y: h.height }
      : q.closestPointOnPoly(ref, r.resultPosition).closestPoint;
    const pos = cm(v);
    if (
      !pos.every(Number.isFinite) ||
      Math.abs(pos[2] - start.pos[2]) > 47 ||
      dist(pos, start.pos) > dist(target, start.pos) + 5
    )
      throw Error('楼层或台阶变化过大，停止推进');
    return { ref, pos, contact: dist(pos, target) > 0.1 };
  }
}

export class WorldRun {
  constructor(surface, data, options) {
    this.surface = surface;
    this.actor = new Actor(data, options.id, options);
    this.here = surface.locate(options.start);
    this.goal = surface.locate(options.goal);
    this.route = surface.path(this.here, this.goal);
    const a = this.here.pos,
      b = this.route.points[1] ?? this.goal.pos;
    const facing = (Math.atan2(b[1] - a[1], b[0] - a[0]) * 180) / Math.PI;
    this.gait = options.gait ?? 1;
    this.actor.reset(a, options.yaw ?? facing, options.camera ?? facing, this.gait);
    this.frames = [this.actor.sample()];
    this.contacts = 0;
    this.distance = 0;
    this.reason = 'ready';
    this.corner = 1;
    this.coast = false;
    this.quiet = 0;
    this.lastProgress = 0;
    this.best = Infinity;
  }
  tick(f, r, gait, look = 0, pitch = 0, activity) {
    const actor = this.actor;
    actor.tick(f, r, gait, look, pitch, activity);
    const dest = actor.pos;
    const hit = this.surface.move(this.here, dest);
    const delta = dist(hit.pos, this.here.pos);
    if (hit.contact) {
      this.contacts++;
      // Preserve tangential motion. Detour clamps the attempted displacement to the ground.
      actor.set({
        vx: (hit.pos[0] - this.here.pos[0]) * 60,
        vy: (hit.pos[1] - this.here.pos[1]) * 60,
        speed: delta * 60,
      });
    }
    actor.set({ x: hit.pos[0], y: hit.pos[1], z: hit.pos[2] });
    this.distance += length3(hit.pos, this.here.pos);
    this.here = hit;
    const frame = actor.sample();
    frame.input = [f, r, gait, look];
    frame.contact = !!hit.contact;
    frame.distance = this.distance;
    frame.surface = hit.ref;
    const prev = this.frames.at(-1);
    const sync = this.actor.role.phases.Moving[this.actor.data.gaits[frame.gait] + 'SyncMarkerConfig'];
    frame.cycle = sync.AnimationDuration;
    frame.stride =
      ((prev.stride || 0) +
        Math.min(1, frame.v / Math.max(1, this.actor.role.modes[frame.gait] * 0.45)) / (60 * frame.cycle)) %
      1;
    frame.accel = (frame.v - prev.v) * 60;
    this.frames.push(frame);
    this.quiet = delta < 0.025 && frame.v < 1 ? this.quiet + 1 : 0;
    return frame;
  }
  forecast() {
    const a = this.actor,
      m = a.snapshot();
    try {
      for (let j = 0; j < 210; j++) {
        a.tick(0, 0, this.gait);
        if (j > 10 && a.phase.name === 'Idle' && a.state[a.I.speed] < 0.01) break;
      }
      return a.pos;
    } finally {
      a.restore(m);
    }
  }
  shouldRelease(remaining, goal) {
    // A different foot may be planted at the next control step. Test several
    // release times, without mutating the actor, and reject moving past the goal.
    const a = this.actor,
      origin = a.snapshot();
    try {
      const now = dist(this.forecast(), goal);
      if (now < 3 || remaining <= 12) return true;
      const p = this.here.pos;
      let best = now;
      for (let i = 0; i < 8; i++) {
        const at = a.pos;
        const axis = rotate(goal[0] - at[0], goal[1] - at[1], -a.state[a.I.camera_yaw]);
        const mag = Math.max(0.01, Math.hypot(...axis));
        for (let j = 0; j < 3; j++) a.tick(axis[0] / mag, axis[1] / mag, this.gait);
        const future = a.pos;
        if ((goal[0] - p[0]) * (goal[0] - future[0]) + (goal[1] - p[1]) * (goal[1] - future[1]) <= 0) break;
        best = Math.min(best, dist(this.forecast(), goal));
      }
      const overshoot = dist(a.pos, p) > remaining;
      return (best >= now - 0.25 && (now <= 35 || overshoot)) || remaining < 15;
    } finally {
      a.restore(origin);
    }
  }
  auto() {
    const pts = this.route.points,
      p = this.here.pos,
      last = pts.length - 1,
      goal = this.goal.pos;
    while (this.corner < last && length3(p, pts[this.corner]) < 48) {
      this.corner++;
      this.best = Infinity;
    }
    const next = pts[this.corner] ?? goal;
    const left = dist(p, next),
      remaining = dist(p, goal),
      t = this.frames.length - 1;
    if (left < this.best - 3) {
      this.best = left;
      this.lastProgress = t;
    }
    // Detour often emits a portal very close to a straight final segment.
    // Permit braking before it only when the chord and remaining route coincide.
    const inline =
      this.corner === last - 1 && left + dist(next, goal) <= remaining + 0.4 && Math.abs(goal[2] - p[2]) < 20;
    if (!this.coast && (this.corner >= last || inline) && remaining < 340) {
      this.coast = this.shouldRelease(remaining, goal);
    }
    const yaw = this.actor.state[this.actor.I.camera_yaw];
    const [f, r] = this.coast
      ? [0, 0]
      : rotate((next[0] - p[0]) / Math.max(0.01, left), (next[1] - p[1]) / Math.max(0.01, left), -yaw);
    for (let i = 0; i < 3; i++)
      this.tick(Math.max(-1, Math.min(1, f)), Math.max(-1, Math.min(1, r)), this.gait);
    if (this.coast && this.quiet >= 12 && this.actor.phase.name === 'Idle') {
      const now = this.here.pos;
      this.reason = dist(now, goal) <= 35 && Math.abs(now[2] - goal[2]) <= 30 ? 'settled' : 'outside';
    } else if (!this.coast && t - this.lastProgress > 180) this.reason = 'stuck';
    else if (this.frames.length > 54000) this.reason = 'timeout';
    else this.reason = 'running';
    return this.reason;
  }
}

// Search a short, optional second press in the simulator only. The first
// pass is retained if the alternate input misses or fails a surface check.
function trySecondPress(run) {
  const a = run.actor,
    goal = run.goal.pos,
    start = a.snapshot(),
    initial = dist(a.pos, goal);
  let best = null;
  try {
    for (let rest = 1; rest <= 6; rest++) {
      for (let j = 0; j < 3; j++) a.tick(0, 0, run.gait);
      if (rest < 2) continue;
      const hold = a.snapshot(),
        inputs = [];
      for (let push = 1; push <= 10; push++) {
        const at = a.pos,
          len = dist(at, goal);
        if (len < 12 || len > initial) break;
        const [f, r] = rotate((goal[0] - at[0]) / len, (goal[1] - at[1]) / len, -a.state[a.I.camera_yaw]);
        inputs.push([Math.min(1, Math.max(-1, f)), Math.min(1, Math.max(-1, r))]);
        for (let j = 0; j < 3; j++) a.tick(...inputs.at(-1), run.gait);
        if (push < 3) continue;
        const error = dist(run.forecast(), goal);
        if (error < 15 && (!best || error < best.error)) best = { rest, inputs: inputs.slice(), error };
      }
      a.restore(hold);
    }
  } finally {
    a.restore(start);
  }
  return best;
}

export function simulateRoute(surface, data, options) {
  const direct = new WorldRun(surface, data, options);
  while (direct.auto() === 'running') {}
  if (!options.secondPress || direct.reason !== 'outside') return direct;
  try {
    return secondPass(surface, data, options, direct);
  } catch (error) {
    // Keep the original complete run and surface the failed optional trial.
    direct.retryError = error.message;
    return direct;
  }
}
function secondPass(surface, data, options, direct) {
  const retry = new WorldRun(surface, data, options);
  const goal = retry.goal.pos;
  while (retry.auto() === 'running' && !retry.coast) {
    if (retry.corner < retry.route.points.length - 1 || Math.abs(retry.here.pos[2] - goal[2]) > 25) continue;
    const remaining = dist(retry.here.pos, goal);
    if (remaining > Math.min(310, 1.2 * retry.actor.role.modes[retry.gait] + 90) || remaining < 50) continue;
    const plan = trySecondPress(retry);
    if (!plan) continue;
    retry.retry = {
      firstError: dist(direct.here.pos, goal),
      start: retry.frames.length - 1,
      restMs: plan.rest * 50,
      pushMs: plan.inputs.length * 50,
    };
    for (let j = 0; j < plan.rest * 3; j++) retry.tick(0, 0, retry.gait);
    for (const [f, r] of plan.inputs) for (let j = 0; j < 3; j++) retry.tick(f, r, retry.gait);
    retry.coast = true;
    while (retry.auto() === 'running') {}
    return retry.reason === 'settled' ? retry : direct;
  }
  return direct;
}
