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

// Large walk polygons can have hundreds of nearby obstacle edges. Queries
// in the same spatial bin share an exact broad phase. Expand the bin by
// the entire reach, keeping all segments which could affect any point in it.
const spatialBins = new WeakMap();
function candidates(walls, p) {
  if (walls.segments.length<40) return walls.segments;
  const size=walls.reach, x=Math.floor(p[0]/size), y=Math.floor(p[1]/size);
  if (!spatialBins.has(walls)) spatialBins.set(walls,new Map());
  const bins=spatialBins.get(walls);
  const key=x+','+y;
  let near=bins.get(key);
  if (near) return near;
  const left=(x-1)*size, right=(x+2)*size, bottom=(y-1)*size, top=(y+2)*size;
  near=walls.segments.filter(({a,b})=>!(
    (a[0]<left && b[0]<left) || (a[0]>right && b[0]>right) ||
    (a[1]<bottom && b[1]<bottom) || (a[1]>top && b[1]>top)));
  bins.set(key,near);
  return near;
}

export function room(walls, p) {
  let best = walls.reach * walls.reach;
  for (const {a, b, dx, dy, inv} of candidates(walls,p)) {
    const x = p[0]-a[0], y = p[1]-a[1], t = clamp((x*dx+y*dy)*inv);
    const ex = x-dx*t, ey = y-dy*t;
    const d = ex*ex + ey*ey;
    if (d >= best) continue;
    const dz = p[2] - a[2] - (b[2]-a[2])*t;
    // Reject a wall above/below a ramp or overpass. Floor identity also
    // comes from the local portal flood, never a global XY projection.
    if (Math.abs(dz) <= 55 + .80*Math.sqrt(d)) best = d;
  }
  return Math.sqrt(best);
}

export function exposure(d, reach) {
  const x = Math.max(0, 1 - d / radius);
  const centring = reach > radius ? .65*(1-d/reach)**2 : 0;
  return 1 + centring + x*x*(1.65 + 9.5/(1 + d/55));
}

export class ClearanceField {
  constructor(mesh, disabled = [], reach = radius) {
    this.reach = reach;
    this.mesh = mesh;
    this.blocked = new Set(disabled);
    this.faces = new Map();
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
    src.near = { segments: near, reach: this.reach };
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
      const score = gap - 12*Math.abs(t-.5);
      if (score > best) {
        best = score;
        gate.anchor = { p, t, gap };
      }
    }
    return gate.anchor;
  }
}
