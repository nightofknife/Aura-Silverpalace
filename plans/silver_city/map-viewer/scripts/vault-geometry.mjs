// Geometry-only survey in Unreal centimetres. No avatar capabilities are inferred here.
export const survey = Object.freeze({
  stride_cm: 120, span_cm: 600, vertical_cm: 250, relief_cm: 300,
  min_rise_cm: 18, inset_cm: 15, headroom_probe_cm: 400, runout_probe_cm: 500,
});

export function uncovered(intervals) {
  const result = [];
  let start = 0;
  for (const [lo, hi] of intervals.sort((a, b) => a[0] - b[0])) {
    if (lo > start) result.push([start, lo]);
    start = Math.max(start, hi);
  }
  if (start < 1) result.push([start, 1]);
  return result;
}

const lerp = (a, b, t) => a.map((n, i) => n + t * (b[i] - n));
const cell = 400;
const key = (x, y) => x * 100000 + y;

// Remove the linked portion only. Tile borders can contain several partial portals.
export function boundaries(mesh) {
  const edges = [], bins = new Map();
  for (const [id, poly] of mesh.polys.entries()) {
    const { vertices_cm: points } = mesh.polygon(id);
    for (let i = 0; i < points.length; i++) {
      const a = points[i], b = points[(i + 1) % points.length];
      const portals = poly.outgoing.filter(e => e.side === i).map(e => [e.low, e.high]);
      for (const [lo, hi] of uncovered(portals)) {
        const p = lerp(a, b, lo), q = lerp(a, b, hi);
        const dx = q[0] - p[0], dy = q[1] - p[1], length = Math.hypot(dx, dy);
        if (length < 5) continue;
        const sign = (poly.point.x * 100 - p[0]) * dy + (poly.point.z * 100 + p[1]) * dx > 0 ? -1 : 1;
        const edge = { id, p, q, length, nx: sign * dy / length, ny: -sign * dx / length };
        edges.push(edge);
        for (let x = Math.floor(Math.min(p[0], q[0]) / cell); x <= Math.floor(Math.max(p[0], q[0]) / cell); x++) {
          for (let y = Math.floor(Math.min(p[1], q[1]) / cell); y <= Math.floor(Math.max(p[1], q[1]) / cell); y++) {
            const k = key(x, y);
            if (!bins.has(k)) bins.set(k, []);
            bins.get(k).push(edge);
          }
        }
      }
    }
  }
  return { edges, bins };
}

// Cast horizontally out of each edge. Stop at the nearest entering boundary;
// jumping over a third walkable strip would require a separate action.
export function* pairs(index, stats, limits = survey) {
  stats.edges = index.edges.length;
  stats.samples = 0;
  for (const edge of index.edges) {
    const { nx, ny } = edge;
    const slots = Math.ceil(edge.length / limits.stride_cm);
    for (let i = 0; i < slots; i++) {
      stats.samples++;
      const p = lerp(edge.p, edge.q, (i + .5) / slots);
      const x2 = p[0] + limits.span_cm * nx, y2 = p[1] + limits.span_cm * ny;
      let other, end, best = limits.span_cm;
      for (let x = Math.floor(Math.min(p[0], x2) / cell); x <= Math.floor(Math.max(p[0], x2) / cell); x++) {
        for (let y = Math.floor(Math.min(p[1], y2) / cell); y <= Math.floor(Math.max(p[1], y2) / cell); y++) {
          const bin = index.bins.get(key(x, y));
          if (!bin) continue;
          for (const e of bin) {
            if (e.id === edge.id) continue;
            const alignment = nx * e.nx + ny * e.ny;
            if (alignment >= -.001) continue;
            const distance = ((e.p[0] - p[0]) * e.nx + (e.p[1] - p[1]) * e.ny) / alignment;
            if (distance <= .1 || distance >= best) continue;
            const u = ((p[0] + distance * nx - e.p[0]) * (e.q[0] - e.p[0]) +
              (p[1] + distance * ny - e.p[1]) * (e.q[1] - e.p[1])) / (e.length * e.length);
            if (u < 0 || u > 1) continue;
            const q = lerp(e.p, e.q, u);
            if (Math.abs(p[2] - q[2]) > limits.vertical_cm) continue;
            best = distance;
            other = e;
            end = q;
          }
        }
      }
      if (other && best >= 35 && nx * other.nx + ny * other.ny < -.5) {
        yield { edge, other, p, q: end };
      }
    }
  }
}

export function category(source) {
  if (/flowerbed|planter|flowerbox|parterre|plantbed/i.test(source)) return 'planter';
  if (/flowerpot|flower_pot/i.test(source)) return 'pot';
  if (/fence|railing|guardrail|balustrade|handrail|railguard/i.test(source)) return 'fence';
  if (/wall|parapet|kerb|curb/i.test(source)) return 'wall';
  return 'other';
}
