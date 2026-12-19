// Build driveable polylines across ordered, clipped 3D portals. All distances
// are in cm. Candidate generation never creates a traversable off-mesh edge.
import { at, clamp, norm, room } from './navigation-clearance.mjs';
import { cm, world } from './navigation-mesh.mjs';
import { chord, solve, unstableStep } from './navigation-stable.mjs';
import { azimuth, turn, sprint, yawRate } from './navigation-time-search.mjs';

const point = (p, i) => ({ p, before: i, after: i });
const valid = (a, b, gates, visit) => a.after <= b.before && chord(a, b, gates, visit);
const bend = (a, b, c) => turn(azimuth(a.p, b.p), azimuth(b.p, c.p));

// Place a new vertex only in the original contiguous run of walk faces.
// A world XY intersection with another floor must never be sufficient.
function vertex(ctx, p, lo, hi) {
  for (let i = lo; i <= hi; i++) {
    const hit = ctx.mesh.query.closestPointOnPoly(ctx.refs[i], world(p));
    if (!hit.success || !hit.isPointOverPoly) continue;
    const q = cm(hit.closestPoint);
    if (norm(p, q) <= 0.1 && Math.abs(q[2] - p[2]) <= 45) return point([p[0], p[1], q[2]], i);
  }
  return null;
}

function clear(ctx, a, b, threshold) {
  if (!valid(a, b, ctx.gates)) return false;
  let memo = ctx.clearance.get(a);
  if (!memo) ctx.clearance.set(a, (memo = new Map()));
  if (memo.has(b)) return memo.get(b) >= threshold;
  let gap = Infinity;
  const complete = chord(a, b, ctx.gates, (i, p, q) => {
    const near = ctx.field.nearby(ctx.ids[i]);
    const n = Math.max(1, Math.ceil(norm(p, q) / 45));
    for (let k = 0; k <= n; k++) {
      gap = Math.min(gap, room(near, at(p, q, k / n)));
      if (gap < threshold) return false;
    }
  });
  // Never memoize a partial minimum as exact. A later pass may ask
  // whether a different amount of room exists along this same chord.
  if (complete) memo.set(b, gap);
  return complete;
}

// Eliminate back-and-forth motion. Keep an incoming chord in the state:
// keeping only the shortest prefix needlessly brakes at its outgoing corner.
function pull(ctx, base, clearance) {
  const dp = base.map(() => []);
  dp[0].push({ cost: 0, from: null, i: 0 });
  for (let j = 1; j < base.length; j++) {
    const b = base[j];
    for (let i = j - 1; i >= 0 && j - i <= 36; i--) {
      const a = base[i],
        length = norm(a.p, b.p);
      if (i + 1 !== j && !clear(ctx, a, b, clearance)) continue;
      let best = Infinity,
        from;
      for (const prev of dp[i]) {
        const angle = prev.from ? bend(base[prev.from.i], a, b) : 0;
        const cost = prev.cost + length / sprint + (angle / yawRate) * (1 + angle / 60);
        if (cost < best) {
          best = cost;
          from = prev;
        }
      }
      if (from) dp[j].push({ cost: best, from, i: j });
    }
  }
  const route = [];
  for (let q = dp.at(-1).sort((a, b) => a.cost - b.cost)[0]; q; q = q.from) route.push(base[q.i]);
  return route.reverse();
}

// Split a sharp turn over a sprint-sized arc. Midpoints are projected back
// onto the detail mesh; do not draw a Bezier across a wall or between floors.
function round(ctx, nodes, reach) {
  const out = [nodes[0]];
  for (let j = 1; j < nodes.length - 1; j++) {
    const a = nodes[j - 1],
      b = nodes[j],
      c = nodes[j + 1];
    const u = norm(a.p, b.p),
      v = norm(b.p, c.p);
    const arc = Math.min(0.4 * u, 0.4 * v, reach);
    let accepted = false;
    if (arc >= 40 && bend(a, b, c) >= 18) {
      for (const d of [arc, arc * 0.45]) {
        const x = at(b.p, a.p, d / u),
          y = at(b.p, c.p, d / v);
        const anchors = [x, at(b.p, at(x, y, 0.5), 0.5), y].map((p) => vertex(ctx, p, out.at(-1).after, c.before));
        if (anchors.some((n) => !n)) continue;
        const part = [out.at(-1), ...anchors, c];
        if (part.slice(1).some((n, i) => !valid(part[i], n, ctx.gates))) continue;
        out.push(...anchors);
        accepted = true;
        break;
      }
    }
    if (!accepted) out.push(b);
  }
  out.push(nodes.at(-1));
  return out;
}

function relax(ctx, input, step, iterations) {
  const nodes = input.slice();
  for (let pass = 0; pass < iterations; pass++) {
    const old = nodes.slice();
    for (let j = 1; j < nodes.length - 1; j++) {
      const a = old[j - 1],
        b = old[j],
        c = old[j + 1];
      const u = norm(a.p, b.p),
        v = norm(b.p, c.p);
      if (u + v < 1) continue;
      const goal = at(a.p, c.p, u / (u + v)),
        delta = norm(goal, b.p);
      if (delta < 1) continue;
      for (const scale of [1, 0.5, 0.2]) {
        const q = vertex(ctx, at(b.p, goal, scale * Math.min(0.72, step / delta)), nodes[j - 1].after, c.before);
        if (!q || !valid(nodes[j - 1], q, ctx.gates) || !valid(q, c, ctx.gates)) continue;
        const near = ctx.field.nearby(ctx.ids[q.after]);
        if (room(near, q.p) < Math.min(110, room(near, b.p) - 0.1)) continue;
        nodes[j] = q;
        break;
      }
    }
  }
  return nodes;
}

// Seed an independent narrow route by passing a string through the portals.
// No path-wide preference for the centre of a street. Open gates can slide.
function string(ctx, a, b, margin) {
  const nodes = [point(a, 0)];
  for (const [i, g] of ctx.gates.entries()) {
    const x = at(g.a, g.b, 0.5);
    nodes.push({ p: x, before: i, after: i + 1 });
  }
  nodes.push(point(b, ctx.ids.length - 1));
  for (let pass = 0; pass < 8; pass++) {
    for (let j = 1; j < nodes.length - 1; j++) {
      const i = pass % 2 ? nodes.length - 1 - j : j,
        g = ctx.gates[i - 1];
      const left = nodes[i - 1].p,
        right = nodes[i + 1].p;
      const d = Math.max(0.001, norm(g.a, g.b));
      const project = (p) => ((p[0] - g.a[0]) * g.dx + (p[1] - g.a[1]) * g.dy) / d;
      const side = (p) => Math.abs((p[1] - g.a[1]) * g.dx - (p[0] - g.a[0]) * g.dy) / d;
      const u = side(left),
        v = side(right);
      if (u + v < 0.001) continue;
      const t = (project(left) * v + project(right) * u) / ((u + v) * d);
      const inset = Math.min(0.47, margin / d);
      nodes[i].p = at(g.a, g.b, Math.max(inset, Math.min(1 - inset, clamp(t))));
    }
  }
  // Resolve coarse gate heights on the actual floor before actor sampling.
  for (let j = 1; j < nodes.length - 1; j++) {
    const m = nodes[j];
    const hit = ctx.mesh.query.closestPointOnPoly(ctx.refs[m.after], world(m.p));
    if (!hit.success || norm(cm(hit.closestPoint), m.p) > 0.2) return null;
    m.p = [m.p[0], m.p[1], 100 * hit.closestPoint.y];
  }
  return nodes;
}

function guide(ctx, kept, source) {
  const cuts = [];
  let length = 0,
    curvature = 0,
    peak = 0,
    margin = Infinity;
  for (let j = 1; j < kept.length; j++) {
    const a = kept[j - 1],
      b = kept[j];
    const d = norm(a.p, b.p);
    if (kept.length > 2 && d < 0.1) return null;
    if (Math.abs(b.p[2] - a.p[2]) > Math.max(d, 20)) return null;
    length += d;
    if (j > 1) {
      const deg = bend(kept[j - 2], a, b);
      peak = Math.max(peak, deg);
      const span = Math.min(norm(kept[j - 2].p, a.p), d);
      const steering = deg / yawRate;
      curvature += Math.max(0, steering - span / sprint) * 0.6 + steering * (deg / 100);
    }
    if (
      !valid(a, b, ctx.gates, (i, p, q) => {
        if (i < b.after) cuts[i] = q;
        const near = ctx.field.nearby(ctx.ids[i]);
        const n = Math.max(1, Math.ceil(norm(p, q) / 35));
        for (let k = 0; k <= n; k++) margin = Math.min(margin, room(near, at(p, q, k / n)));
      })
    )
      return null;
  }
  if (ctx.gates.some((_, i) => !cuts[i])) return null;
  const preview = length / sprint + curvature + (turn(ctx.yaw, azimuth(kept[0].p, kept[1].p)) / yawRate) * 0.5;
  return {
    ids: ctx.ids,
    kept,
    gates: ctx.gates,
    cuts,
    length,
    preview,
    source,
    metrics: { minimum_margin_cm: margin, clearance_cap_cm: ctx.field.reach, max_turn_degrees: peak },
  };
}

export function lines(field, ids, start, goal, yaw, seed = null) {
  const mesh = field.mesh,
    refs = ids.map((id) => mesh.polys[id].ref);
  const gates = ids.slice(1).map((id, i) => field.gate(ids[i], id));
  if (gates.some((g) => !g)) return [];
  const ctx = { ids, refs, gates, mesh, field, yaw, clearance: new Map() };
  const direct = guide(ctx, [point(start, 0), point(goal, ids.length - 1)], 'direct');
  if (direct && !unstableStep(mesh, { guides: [direct] }) && direct.metrics.minimum_margin_cm > 65) return [direct];
  const results = direct ? [direct] : [],
    seen = new Set();
  function add(nodes, source) {
    if (!nodes || nodes.length < 2 || nodes.length > 2048) return;
    const key = nodes
      .map((n) =>
        n.p
          .slice(0, 2)
          .map((x) => Math.round(x / 4))
          .join()
      )
      .join('/');
    if (seen.has(key)) return;
    seen.add(key);
    const candidate = guide(ctx, nodes, source);
    if (candidate) results.push(candidate);
  }
  const arc = sprint / ((yawRate * Math.PI) / 180);
  const base = seed ?? solve(field, ids, start, goal);
  if (base) {
    add(base.kept, 'reference');
    for (const gap of [65, 160, 245]) {
      const taut = pull(ctx, base.kept, gap);
      add(taut, 'chord');
      add(relax(ctx, round(ctx, taut, arc), 45, 2), 'arc');
      add(round(ctx, relax(ctx, taut, 28, 2), arc * 0.75), 'blend');
    }
  }
  for (const gap of [55, 150]) {
    const s = string(ctx, start, goal, gap);
    if (!s) continue;
    const taut = pull(ctx, s, gap * 0.6);
    add(taut, 'string');
    add(relax(ctx, round(ctx, taut, arc), 35, 2), 'sweep');
  }
  return results;
}

// Two whole lines may fail at different bends. Join a clear prefix to another
// suffix inside a common *walk polygon*, then rerun the controller from the
// true origin. Do not splice actor states or add times from partial runs.
export function joinLines(field, left, right, yaw) {
  const mesh = field.mesh;
  const match = new Map(right.ids.map((n, i) => [n, i]));
  const joins = [];
  for (let i = 1; i < left.ids.length - 1; i++) {
    const j = match.get(left.ids[i]);
    if (!j || j === right.ids.length - 1) continue;
    const p = left.cuts[i - 1],
      q = right.cuts[j];
    const mid = at(p, q, 0.5);
    const drift = norm(left.cuts[i], q) + norm(p, right.cuts[j - 1]);
    joins.push({ i, j, mid, score: drift + 200 * Math.abs(i / left.ids.length - 0.5) });
  }
  for (const { i, j, mid } of joins.sort((a, b) => a.score - b.score).slice(0, 16)) {
    const ids = left.ids.slice(0, i).concat(right.ids.slice(j));
    if (new Set(ids).size !== ids.length) continue;
    const gates = left.gates.slice(0, i).concat(right.gates.slice(j));
    const ctx = { mesh, field, ids, gates, refs: ids.map((n) => mesh.polys[n].ref), yaw };
    const a = left.kept.filter((n) => n.after < i);
    const b = right.kept
      .filter((n) => n.before > j)
      .map((n) => ({ p: n.p, before: n.before + i - j, after: n.after + i - j }));
    if (!a.length || !b.length) continue;
    for (const bridge of [[], [vertex(ctx, mid, i, i)]]) {
      if (bridge.includes(null)) continue;
      const path = guide(ctx, [...a, ...bridge, ...b], 'joined');
      if (path) return path;
    }
  }
  return null;
}

// A real actor may start turning before the centreline turns. Use its
// simulated tracking error to shift the nearby controls against the cut.
// The route endpoints remain untouched. Recheck both neighbouring chords
// after every displacement and simulate the resulting line from scratch.
export function compensate(field, original, contact, yaw, gain) {
  const { ids, gates } = original;
  const mesh = field.mesh,
    refs = ids.map((id) => mesh.polys[id].ref);
  const ctx = { mesh, ids, refs, field, gates, yaw };
  const points = original.kept.slice(),
    stations = [0];
  let distance = Infinity,
    station = 0,
    edge = 0,
    correction;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1].p,
      b = points[i].p,
      d = norm(a, b);
    const t = clamp(
      ((contact[0] - a[0]) * (b[0] - a[0]) + (contact[1] - a[1]) * (b[1] - a[1])) / Math.max(0.01, d * d)
    );
    const q = at(a, b, t);
    const gap = Math.hypot(norm(contact, q), q[2] - contact[2]);
    if (gap < distance) {
      distance = gap;
      station = stations.at(-1) + d * t;
      edge = i;
      correction = [q[0] - contact[0], q[1] - contact[1]];
    }
    stations.push(stations.at(-1) + d);
  }
  if (!correction || distance > 150) return null;
  // A long straight can graze an obstacle midway, far from any turn.
  // Move only the local tangent in the available cross section. This
  // avoids throwing away the whole fast line for a single close pass.
  if (Math.min(station - stations[edge - 1], stations[edge] - station) > 310) {
    const a = points[edge - 1],
      b = points[edge];
    const d = norm(a.p, b.p);
    const q = at(a.p, b.p, (station - stations[edge - 1]) / d);
    const dx = (b.p[1] - a.p[1]) / d,
      dy = (a.p[0] - b.p[0]) / d;
    for (const offset of [25, 50, 80]) {
      let best = null,
        gap = sprint / 60;
      for (const side of [-offset, offset]) {
        const p = [q[0] + side * dx, q[1] + side * dy, contact[2]];
        const v = vertex(ctx, p, a.after, b.before);
        if (!v || !valid(a, v, gates) || !valid(v, b, gates)) continue;
        const available = room(field.nearby(ids[v.after]), v.p);
        if (available > gap) {
          best = v;
          gap = available;
        }
      }
      if (best) {
        points.splice(edge, 0, best);
        return guide(ctx, points, 'tangent');
      }
    }
  }
  const magnitude = Math.hypot(...correction);
  if (magnitude < 0.1) return null;
  const push = Math.min(75, Math.max(15, magnitude) * gain) / magnitude;
  let moved = false;
  for (let i = 1; i < points.length - 1; i++) {
    const a = points[i - 1],
      b = points[i],
      c = points[i + 1];
    const weight = Math.max(0, 1 - Math.abs(stations[i] - station) / 310);
    if (!weight) continue;
    for (const scale of [1, 0.6, 0.25]) {
      const p = [
        b.p[0] + weight * scale * push * correction[0],
        b.p[1] + weight * scale * push * correction[1],
        b.p[2],
      ];
      const v = vertex(ctx, p, a.after, c.before);
      if (!v || !valid(a, v, gates) || !valid(v, c, gates)) continue;
      points[i] = v;
      moved = true;
      break;
    }
  }
  return moved ? guide(ctx, points, 'compensated') : null;
}
