// Continuous XY proposals on a single walking leg, in world centimetres.
// Keep the same tangents as the adjoining straights, with zero curvature at
// both joins. Z is deliberately not fitted: each sample belongs to a real floor.
import { at, norm, room } from './navigation-clearance.mjs';
import { cm, world } from './navigation-mesh.mjs';
import { chord } from './navigation-stable.mjs';
import { azimuth, turn } from './navigation-time-search.mjs';

const unit = (a, b) => [(b[0] - a[0]) / norm(a, b), (b[1] - a[1]) / norm(a, b)];
const dot = (u, v) => u[0] * v[0] + u[1] * v[1];
const left = u => [-u[1], u[0]];
const node = (p, i) => ({ p, before: i, after: i });

// A graph over the chord cannot double back. A lateral displacement in the
// middle keeps both endpoint derivatives through second order unchanged.
export function bendFrame(a, b, incoming, outgoing) {
  const length = norm(a, b);
  if (length < 180) return null;
  const x = unit(a, b), y = left(x);
  if (Math.min(dot(incoming, x), dot(outgoing, x)) < 0.36) return null;
  const m = length * dot(incoming, y) / dot(incoming, x);
  const n = length * dot(outgoing, y) / dot(outgoing, x);
  function evaluate(t, offset = 0) {
    const s = 1 - t;
    const v = m * t * s ** 3 * (1 + 3 * t) - n * s * t ** 3 * (1 + 3 * s) + offset * (4 * s * t) ** 3;
    return [a[0] + length * t * x[0] + v * y[0], a[1] + length * t * x[1] + v * y[1], 0];
  }
  return { length, evaluate };
}

// Subdivide where the path actually bends. A fixed spacing on the chord
// undersamples steep tangents. Check quarter points too for S inflections.
function samples(frame, offset) {
  const f = t => frame.evaluate(t, offset);
  const points = [f(0)];
  function split(l, r, a, b) {
    const mid = (l + r) / 2, p = f(mid);
    if (r - l > 1 / 256 && (norm(a, b) > 75 || norm(at(a, b, .5), p) > .65 ||
        norm(at(a, b, .25), f((l + mid) / 2)) > .65 || norm(at(a, b, .75), f((mid + r) / 2)) > .65)) {
      split(l, mid, a, p);
      split(mid, r, p, b);
    } else points.push(b);
  }
  split(0, 1, points[0], f(1));
  let length = 0, peak = 0, energy = 0;
  for (let i = 1; i < points.length; i++) {
    const p = points[i - 1], q = points[i], d = norm(p, q);
    if (d < 1 || d > 76) return null;
    if (i > 1) {
      const prev = points[i - 2];
      const angle = turn(azimuth(prev, p), azimuth(p, q)) * Math.PI / 180;
      const k = angle * 200 / (d + norm(prev, p));
      peak = Math.max(peak, k);
      energy += angle * k;
    }
    length += d;
  }
  return { points, length, peak, energy };
}

// Locate the anchor on the original ordered faces, not by nearest world XY.
function anchor(mesh, base, edge, t) {
  const a = base.kept[edge], b = base.kept[edge + 1], p = at(a.p, b.p, t);
  let found;
  chord(a, b, base.gates, (i, x, y) => {
    if (norm(x, p) + norm(p, y) > norm(x, y) + .01) return;
    const hit = mesh.query.closestPointOnPoly(mesh.polys[base.ids[i]].ref, world(p));
    if (!hit.success || !hit.isPointOverPoly || norm(cm(hit.closestPoint), p) > .1) return;
    found = node([p[0], p[1], hit.closestPoint.y * 100], i);
    return false;
  });
  return found;
}

function project(field, base, a, b, shape, sweep) {
  const { mesh } = field, ref = mesh.polys[base.ids[a.after]].ref;
  const cursor = { p: a.p, ref, chain: [ref] }, kept = [node(a.p, 0)];
  let margin = field.reach;
  for (const xy of shape.points.slice(1)) {
    const from = cursor.p, count = Math.ceil(norm(from, xy) / 24);
    for (let j = 1; j <= count; j++) {
      const p = at(from, xy, j / count);
      p[2] = cursor.p[2];
      if (sweep(mesh, null, p, field.blocked, cursor)) return null;
      const id = mesh.byRef.get(cursor.ref);
      margin = Math.min(margin, room(field.nearby(id), cursor.p));
    }
    kept.push(node(cursor.p, cursor.chain.length - 1));
  }
  if (cursor.ref !== mesh.polys[base.ids[b.before]].ref || Math.abs(cursor.p[2] - b.p[2]) > .5 ||
      new Set(cursor.chain).size !== cursor.chain.length) return null;
  kept.at(-1).p = b.p;
  return { kept, ids: cursor.chain.map(r => mesh.byRef.get(r)), margin };
}

// A cluster shares one curve. Rounding every small corner separately would
// force the original changes of direction to remain in an S bend.
function fit(field, base, first, last, sweep) {
  const { kept } = base;
  const p = kept[first].p, prev = kept[first - 1].p, q = kept[last].p, next = kept[last + 1].p;
  const lead = norm(prev, p), exit = norm(q, next);
  const a = anchor(field.mesh, base, first - 1, 1 - Math.min(first === 1 ? .8 : .47, 780 / lead));
  const b = anchor(field.mesh, base, last, Math.min(last === kept.length - 2 ? .8 : .47, 780 / exit));
  if (!a || !b || b.before < a.after) return null;
  const frame = bendFrame(a.p, b.p, unit(prev, p), unit(q, next));
  if (!frame) return null;
  const old = [a, ...kept.slice(first, last + 1), b];
  let limit = 85, length = 0;
  for (let i = 1; i < old.length; i++) {
    length += norm(old[i - 1].p, old[i].p);
    if (!chord(old[i - 1], old[i], base.gates, (id, x, y) => {
      const near = field.nearby(base.ids[id]);
      const count = Math.max(1, Math.ceil(norm(x, y) / 30));
      for (let k = 0; k <= count; k++) limit = Math.min(limit, room(near, at(x, y, k / count)));
    })) return null;
  }
  const step = Math.min(80, .04 * frame.length);
  const shapes = [0, -1, 1, -2, 2, -3, 3].map(i => samples(frame, i * step))
    .filter(s => s && s.length <= length * 1.035 && s.peak < .55);
  // Distances in m and curvature in rad/m. Price changes of heading and
  // leave headroom over the ~4 m theoretical full-speed turning radius.
  const cost = s => s.length / 100 + 7 * s.peak + 3 * s.energy + 20 * Math.max(0, s.peak - .2);
  let best = null, score = Infinity;
  for (const shape of shapes.sort((x, y) => cost(x) - cost(y))) {
    if (cost(shape) >= score) break;
    const arc = project(field, base, a, b, shape, sweep);
    if (!arc || arc.margin < Math.min(limit, 42) - .5) continue;
    const merit = cost(shape) + 3 * Math.max(0, (limit - arc.margin) / 50);
    if (merit >= score) continue;
    score = merit;
    best = { ...arc, first, last, lo: a.after, hi: b.before, length: shape.length };
  }
  return best;
}

export function curvedLine(field, base, yaw, sweep, guide) {
  const { kept } = base, patches = [];
  if (kept.length < 3 || kept.length > 400) return null;
  const edges = kept.slice(1).map((n, i) => norm(kept[i].p, n.p));
  function section(first, last) {
    let total = 0, span = 0, split = first;
    for (let i = first; i <= last; i++) {
      total += turn(azimuth(kept[i - 1].p, kept[i].p), azimuth(kept[i].p, kept[i + 1].p));
      if (i < last) {
        span += edges[i];
        if (edges[i] > edges[split]) split = i;
      }
    }
    if (total < 12) return;
    if (span <= 1650 && total < 185) {
      const patch = fit(field, base, first, last, sweep);
      if (patch) {
        patches.push(patch);
        return;
      }
    }
    if (first < last && edges[split] >= 150) {
      section(first, split);
      section(split + 1, last);
    }
  }
  let first = 1;
  for (let i = 1; i < edges.length; i++) {
    if (edges[i] < 600 && i !== edges.length - 1) continue;
    section(first, i);
    first = i + 1;
  }
  if (!patches.length) return null;

  // Replace both the geometry and the exact face chain. Two consecutive
  // anchors may lie on one polygon. Append the shared face only once.
  const ids = [], points = [];
  let face = 0, index = 0;
  function copy(nodes, offset) {
    for (const n of nodes) points.push({ p: n.p, before: n.before + offset, after: n.after + offset });
  }
  for (const patch of patches) {
    if (face > patch.lo) return null;
    copy(kept.slice(index, patch.first), ids.length - face);
    ids.push(...base.ids.slice(face, patch.lo));
    copy(patch.kept, ids.length);
    ids.push(...patch.ids.slice(0, -1));
    index = patch.last + 1;
    face = patch.hi;
  }
  copy(kept.slice(index), ids.length - face);
  ids.push(...base.ids.slice(face));
  if (points.length > 2048 || new Set(ids).size !== ids.length) return null;
  const gates = ids.slice(1).map((id, i) => field.gate(ids[i], id));
  if (gates.some(g => !g)) return null;
  const line = guide({ mesh: field.mesh, field, ids, gates, yaw }, points, 'curve');
  if (!line) return null;
  line.curve = { original: base.source, sections: patches.length,
    length_cm: Math.round(patches.reduce((sum, arc) => sum + arc.length, 0)) };
  return line;
}
