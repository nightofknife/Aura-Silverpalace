// All distances are in world centimetres, measured from the already eroded
// walk mesh. Only unlinked parts of a polygon side are walls.
import { uncovered } from './vault-geometry.mjs';

export const norm = (a, b) => Math.hypot(b[0]-a[0], b[1]-a[1]);
export const at = (a, b, t) => [
  a[0]+(b[0]-a[0])*t, a[1]+(b[1]-a[1])*t, a[2]+(b[2]-a[2])*t,
];
export const clamp = t => Math.max(0, Math.min(1, t));
export const radius = 550;

function segment(a, b) {
  const dx = b[0]-a[0], dy = b[1]-a[1];
  return { a, b, dx, dy, inv: 1 / Math.max(1e-9, dx*dx+dy*dy) };
}

// A neighbourhood represents one portal flood on one floor. Only cache
// immutable wall geometry. Neither a measured distance nor a pass/fail
// decision at one point may be reused as the result for another point.
const spatialBins = new WeakMap();
const narrowReach = 265;
const stride = 7;

function pack(segments) {
  const data = new Float64Array(segments.length * stride);
  let k = 0;
  for (const {a, b, dx, dy, inv} of segments) {
    data[k++] = a[0];
    data[k++] = a[1];
    data[k++] = dx;
    data[k++] = dy;
    data[k++] = inv;
    data[k++] = a[2];
    data[k++] = b[2] - a[2];
  }
  return data;
}

function candidates(walls, p, limit) {
  let bins = spatialBins.get(walls);
  if (!bins) {
    bins = walls.segments.length < 18 ? { small: pack(walls.segments) } : { wide: new Map(), narrow: new Map() };
    spatialBins.set(walls, bins);
  }
  if (bins.small) return bins.small;
  const narrow = limit <= narrowReach;
  const cells = narrow ? bins.narrow : bins.wide;
  const reach = narrow ? narrowReach : walls.reach;
  const size = narrow ? 185 : 275;
  const x = Math.floor(p[0] / size), y = Math.floor(p[1] / size);
  let column = cells.get(x);
  if (!column) cells.set(x, (column = new Map()));
  let near = column.get(y);
  if (near) return near;
  // Expand the entire cell, including its corners. A small-threshold query
  // never populates the wider neighbourhood used for exact measurements.
  const left = x * size - reach, right = (x + 1) * size + reach;
  const bottom = y * size - reach, top = (y + 1) * size + reach;
  near = pack(walls.segments.filter(({a, b}) => !(
    (a[0] < left && b[0] < left) || (a[0] > right && b[0] > right) ||
    (a[1] < bottom && b[1] < bottom) || (a[1] > top && b[1] > top))));
  column.set(y, near);
  return near;
}

// Return the true distance capped at limit, or any witness below stopAt.
// Only the Boolean predicate may ask for early termination.
function distanceToWall(walls, p, limit, stopAt) {
  let best = limit * limit;
  const data = candidates(walls, p, limit);
  for (let i = 0; i < data.length; i += stride) {
    const x = p[0] - data[i], y = p[1] - data[i + 1];
    const dx = data[i + 2], dy = data[i + 3];
    const t = clamp((x * dx + y * dy) * data[i + 4]);
    const ex = x - dx * t, ey = y - dy * t;
    const d = ex * ex + ey * ey;
    if (d >= best) continue;
    const dz = p[2] - data[i + 5] - data[i + 6] * t;
    const gap = Math.sqrt(d);
    if (Math.abs(dz) <= 55 + .80 * gap) {
      if (gap < stopAt) return gap;
      best = d;
    }
  }
  return Math.sqrt(best);
}

export function room(walls, p) {
  return distanceToWall(walls, p, walls.reach, 0);
}

export function cappedRoom(walls, p, cap) {
  return distanceToWall(walls, p, Math.min(walls.reach, cap), 0);
}

export function hasRoom(walls, p, threshold) {
  return threshold <= walls.reach && distanceToWall(walls, p, threshold, threshold) >= threshold;
}

export function exposure(d, reach) {
  const x = Math.max(0, 1 - d / radius);
  const centring = reach > radius ? .65*(1-d/reach)**2 : 0;
  return 1 + centring + x*x*(1.65 + 9.5/(1 + d/55));
}

// Reuse the portal flood for nearby requests, even when the actual feet or
// camera have changed. Keep custom radii and closed gates query-local.
// Store edges only: anchors and lane costs depend on the current request.
const neighbourhoods = new WeakMap();
const segmentBudget = 120000;
function sharedEdges(mesh) {
  const revision = mesh.meta?.mesh_revision;
  let store = neighbourhoods.get(mesh);
  if (!store || store.revision !== revision) {
    store = { revision, entries: new Map(), count: 0 };
    neighbourhoods.set(mesh, store);
  }
  return store;
}

export class ClearanceField {
  constructor(mesh, disabled = [], reach = radius, roads = null) {
    this.roads = roads;
    this.reach = reach;
    this.mesh = mesh;
    this.blocked = new Set(disabled);
    this.faces = new Map();
    this.shared = !this.blocked.size && reach === radius ? sharedEdges(mesh) : null;
  }

  face(id) {
    if (this.faces.has(id)) return this.faces.get(id);
    const p = this.mesh.polys[id];
    const points = this.mesh.polygon(id).vertices_cm;
    const walls = [], gates = [];
    for (let i = 0; i < points.length; i++) {
      const a = points[i], b = points[(i+1) % points.length];
      const linked = [];
      for (const edge of p.outgoing) {
        if (edge.side !== i || this.blocked.has(edge.id)) continue;
        linked.push([edge.low, edge.high]);
        const u = at(a, b, edge.low), v = at(a, b, edge.high);
        gates.push({ ...segment(u, v), from: id, to: edge.to });
      }
      for (const [lo, hi] of uncovered(linked)) {
        const u = at(a, b, lo), v = at(a, b, hi);
        // Finer than one Detour link-interval quantum at a tile seam.
        if (norm(u, v) > 1e-3) walls.push(segment(u, v));
      }
    }
    const face = { points, walls, gates };
    this.faces.set(id, face);
    return face;
  }

  nearby(id) {
    const src = this.face(id);
    if (src.near) return src.near;
    const shared = this.shared;
    const segments = shared?.entries.get(id);
    if (segments) {
      shared.entries.delete(id);
      shared.entries.set(id, segments);
      src.near = { segments, reach: this.reach, roads: this.roads };
      return src.near;
    }
    let left = Infinity, right = -Infinity, low = Infinity, high = -Infinity;
    for (const [x, y] of src.points) {
      left = Math.min(left, x-this.reach); right = Math.max(right, x+this.reach);
      low = Math.min(low, y-this.reach); high = Math.max(high, y+this.reach);
    }
    const outside = ({ a, b }) => (a[0] < left && b[0] < left) || (a[0] > right && b[0] > right)
      || (a[1] < low && b[1] < low) || (a[1] > high && b[1] > high);
    const near = [];
    const seen = new Set([id]);
    for (const current of seen) {
      const face = this.face(current);
      for (const wall of face.walls) if (!outside(wall)) near.push(wall);
      for (const gate of face.gates) if (!seen.has(gate.to) && !outside(gate)) seen.add(gate.to);
    }
    if (shared && near.length <= segmentBudget / 4) {
      while (shared.entries.size >= 1536 || shared.count + near.length > segmentBudget) {
        const oldest = shared.entries.keys().next().value;
        shared.count -= shared.entries.get(oldest).length;
        shared.entries.delete(oldest);
      }
      shared.entries.set(id, near);
      shared.count += near.length;
    }
    src.near = { segments: near, reach: this.reach, roads: this.roads };
    return src.near;
  }

  gate(from, to) {
    return this.face(from).gates.find(g => g.to === to);
  }

  // A wide portal between triangles is not itself evidence of a wide road.
  // Maximize clearance from the real boundary around it, with a mild centre tie-break.
  anchor(gate) {
    if (gate.anchor) return gate.anchor;
    const walls = this.nearby(gate.from);
    const count = Math.max(2, Math.min(14, 2*Math.ceil(norm(gate.a, gate.b)/220)));
    let best = -Infinity;
    for (let i = 0; i <= count; i++) {
      const t = .04 + .92*i/count;
      const p = at(gate.a, gate.b, t);
      const gap = room(walls, p);
      // Preserve the measured wall gap. A lane is a cost, never a wall.
      const score = gap - 12*Math.abs(t-.5) - (this.roads ? 140*this.roads.penalty(p) : 0);
      if (score > best) {
        best = score;
        gate.anchor = { p, t, gap };
      }
    }
    return gate.anchor;
  }
}
