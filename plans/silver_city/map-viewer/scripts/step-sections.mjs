// Exact local vertical sections in world cm. The height is measured at capsule
// contact, not at the base of the riser and not on the simplified Detour detail mesh.
import { readFileSync as read, writeFileSync as write } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { readStage, edgeOf, edgePosition, gridFor } from './step-candidates.mjs';

const near = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]) <= 0.25 && Math.abs(a[2] - b[2]) <= 0.25;
const tangent = (a, b) =>
  a.normal[0] * b.normal[0] + a.normal[1] * b.normal[1] > 0.9999998 && Math.abs(a.slope - b.slope) < 0.0005;
const key = (x, y) => Math.floor(x / 5) * 200003 + Math.floor(y / 5);

// Facets from one planar front can have multiple top edges. Join only contiguous,
// collinear fronts pointing to the same side, with no invented gap or angle.
export function mergeEdges({ v, f }, candidates) {
  const all = candidates.map(([i, j]) => edgeOf(v, f, i, j));
  const starts = new Map(),
    ends = new Map(),
    seen = new Set(),
    out = [];
  for (const e of all) {
    e.end = edgePosition(e, e.length);
    for (const [k, xyz] of [
      [starts, e.anchor],
      [ends, e.end],
    ]) {
      const h = key(...xyz);
      if (!k.has(h)) k.set(h, []);
      k.get(h).push(e);
    }
  }
  const neighbours = (map, pt) => {
    const values = [];
    for (let u = -1; u <= 1; u++)
      for (let v = -1; v <= 1; v++) {
        const h = key(pt[0] + 5 * u, pt[1] + 5 * v);
        for (const e of map.get(h) || []) if (!seen.has(e.face)) values.push(e);
      }
    return values;
  };
  for (const base of all.sort((a, b) => b.length - a.length || a.face - b.face)) {
    if (seen.has(base.face)) continue;
    let start = base.anchor,
      end = base.end;
    const chain = [];
    const [nx, ny] = base.normal;
    const compatible = (p) => Math.abs((p[0] - base.anchor[0]) * nx + (p[1] - base.anchor[1]) * ny) < 0.3;
    function consume(e) {
      chain.push(e.face);
      seen.add(e.face);
      for (const q of neighbours(starts, e.anchor)) {
        if (tangent(e, q) && near(e.anchor, q.anchor) && near(e.end, q.end)) seen.add(q.face);
      }
    }
    consume(base);
    while (true) {
      const prev = neighbours(ends, start).find(
        (e) => near(e.end, start) && tangent(base, e) && compatible(e.anchor)
      );
      if (!prev) break;
      consume(prev);
      start = prev.anchor;
    }
    while (true) {
      const next = neighbours(starts, end).find(
        (e) => near(e.anchor, end) && tangent(base, e) && compatible(e.end)
      );
      if (!next) break;
      consume(next);
      end = next.end;
    }
    const dx = end[0] - start[0],
      dy = end[1] - start[1],
      length = Math.hypot(dx, dy);
    out.push({
      face: base.face,
      source: chain,
      anchor: start,
      normal: [dy / length, -dx / length],
      length,
      slope: (end[2] - start[2]) / length,
    });
  }
  return out;
}

// Only triangles in the relevant floor column are materialized. Long edges use
// several subqueries to keep a diagonal from collecting an entire square block.
function localTriangles({ v, f }, g, e, settings) {
  const { w, h, x0, y0, inv, index, members, span } = g;
  const near = new Set(),
    res = [],
    [x, y, z] = e.anchor,
    [nx, ny] = e.normal;
  const reach = settings.probe + 2;
  const bottom = Math.min(z, z + e.length * e.slope) - settings.threshold - 10;
  const top = Math.max(z, z + e.length * e.slope) + settings.height + 4;
  for (let s = 0; s < e.length; s += 500) {
    const t = Math.min(s + 500, e.length),
      a = x - ny * s,
      b = x - ny * t,
      c = y + nx * s,
      d = y + nx * t;
    const left = Math.max(0, Math.floor((Math.min(a, b) - reach - x0) * inv)),
      right = Math.min(w - 1, Math.floor((Math.max(a, b) + reach - x0) * inv));
    const low = Math.max(0, Math.floor((Math.min(c, d) - reach - y0) * inv)),
      high = Math.min(h - 1, Math.floor((Math.max(c, d) + reach - y0) * inv));
    for (let row = low; row <= high; row++) {
      const head = row * w + left,
        tail = row * w + right;
      for (let k = head ? index[head - 1] : 0, end = index[tail]; k < end; k++) {
        const face = members[k],
          height = span[face];
        if (height >>> 16 <= top + 500 && (height & 65535) >= bottom + 500) near.add(face);
      }
    }
  }
  for (const face of near) {
    const local = [];
    for (let k = 0; k < 3; k++) {
      const i = 3 * f[3 * face + k],
        dx = v[i] * 100 - x,
        dy = -v[i + 2] * 100 - y,
        t = ny * -dx + nx * dy;
      local.push({ x: nx * dx + ny * dy, t, z: 100 * v[i + 1] - z - t * e.slope });
    }
    const [a, b, c] = local,
      lo = Math.min(a.t, b.t, c.t),
      hi = Math.max(a.t, b.t, c.t);
    if (hi < -0.01 || lo > e.length + 0.01 || Math.min(a.x, b.x, c.x) > reach || Math.max(a.x, b.x, c.x) < -reach)
      continue;
    const dx = b.x - a.x,
      dy = b.t - a.t,
      dz = b.z - a.z,
      ex = c.x - a.x,
      ey = c.t - a.t,
      ez = c.z - a.z;
    const mx = dy * ez - dz * ey,
      my = dz * ex - dx * ez,
      mz = dx * ey - dy * ex,
      m = Math.hypot(mx, my, mz);
    if (m < 1e-8) continue;
    res.push({ face, lo, hi, a, b, c, up: mz > 0.9985 * m, vertical: mx < -0.9999 * m });
  }
  return res;
}
const lerp = (a, b, t) => a + t * (b - a);
function line(t, a, b) {
  const f = (t - a.t) / (b.t - a.t);
  return [lerp(a.x, b.x, f), lerp(a.z, b.z, f)];
}
function slice(t, row) {
  // A half-open slice avoids counting both triangles on a coplanar diagonal twice.
  let a = row.a,
    b = row.b,
    c = row.c;
  if (a.t > b.t) [a, b] = [b, a];
  if (b.t > c.t) [c, b] = [b, c];
  if (a.t > b.t) [a, b] = [b, a];
  const p = line(t, a, c),
    q = t < b.t ? line(t, a, b) : line(t, b, c);
  return p[0] < q[0] ? [...p, ...q] : [...q, ...p];
}
function trim(s, x0, x1) {
  const left = Math.max(x0, s[0]),
    right = Math.min(x1, s[2]);
  if (right < left) return null;
  if (s[2] - s[0] < 1e-8) return [left, s[1], right, s[3]];
  const m = (s[3] - s[1]) / (s[2] - s[0]);
  return [left, s[1] + (left - s[0]) * m, right, s[1] + (right - s[0]) * m];
}
function covers(parts, lo, hi, eps = 0.16) {
  let max = lo;
  for (const p of parts.sort((a, b) => a[0] - b[0])) {
    if (p[0] > max + eps) break;
    if (p[1] > max) max = p[1];
    if (max >= hi - eps) return true;
  }
  return false;
}
function addFloor(parts, seg, h, variation) {
  if (Math.max(Math.abs(seg[1] - h), Math.abs(seg[3] - h)) <= variation) parts.push([seg[0], seg[2]]);
}
function section(rows, t, cfg) {
  const { probe, radius, height, threshold, step, variation } = cfg;
  const parts = [];
  let support = -Infinity,
    baseFace = -1;
  for (const row of rows) {
    if (t < row.lo || t >= row.hi || row.hi - row.lo < 1e-7) continue;
    const seg = slice(t, row);
    if (seg[2] < -probe || seg[0] > probe) continue;
    parts.push({ row, seg });
    if (!row.up || seg[0] > -radius || seg[2] < -radius || seg[2] - seg[0] < 1e-7) continue;
    const z = lerp(seg[1], seg[3], (-radius - seg[0]) / (seg[2] - seg[0]));
    if (z > support && z < 3) {
      support = z;
      baseFace = row.face;
    }
  }
  const rise = -support;
  if (!Number.isFinite(rise) || Math.abs(rise - threshold) > 7) return { status: 'layer' };
  const low = [],
    high = [],
    wall = [];
  let capFace = -1;
  for (const { row, seg } of parts) {
    const a = trim(seg, -probe, -0.45),
      b = trim(seg, 0.45, probe);
    if (a) {
      if (Math.max(a[1], a[3]) > support + variation && Math.min(a[1], a[3]) < support + height + 2)
        return { status: 'obstacle_low' };
      if (row.up) addFloor(low, a, support, variation);
    }
    if (b) {
      if (Math.max(b[1], b[3]) > variation && Math.min(b[1], b[3]) < height + 2) return { status: 'obstacle_high' };
      if (row.up) {
        addFloor(high, b, 0, variation);
        if (b[0] <= 1 && b[2] >= 1 && Math.max(Math.abs(b[1]), Math.abs(b[3])) < 0.5) capFace = row.face;
      }
    }
    const middle = trim(seg, -0.45, 0.45);
    if (middle) {
      if (Math.max(middle[1], middle[3]) > variation && Math.min(middle[1], middle[3]) < height + 2)
        return { status: 'obstacle_lip' };
      if (row.vertical) wall.push([Math.min(middle[1], middle[3]), Math.max(middle[1], middle[3])]);
    }
  }
  if (!covers(low, -probe, -0.45)) return { status: 'missing_low' };
  if (capFace < 0 || !covers(high, 0.45, probe)) return { status: 'missing_high' };
  if (!covers(wall, support + 0.65, -0.45)) return { status: 'broken_wall' };
  const status = rise <= threshold ? 'walk' : rise <= threshold + step ? 'critical' : 'too_high';
  return { status, rise, baseFace, capFace };
}
const physical = (s) => s === 'walk' || s === 'critical' || s === 'too_high';
function samples(rows, length, cfg) {
  const stations = [0.05, length - 0.05];
  const spacing = cfg.station;
  for (let i = 1; i * spacing < length - 0.05; i++) stations.push(i * spacing);
  // Thin posts and small facets can sit between two regular sample stations.
  // Examine both sides of every projected vertex in the query band.
  function mark(t) {
    if (t > 0.1 && t < length - 0.1) stations.push(t - 0.04, t + 0.04);
  }
  const lines = [-cfg.probe, -cfg.radius, -0.45, 0.45, 1, cfg.probe];
  for (const r of rows) {
    const vertices = [r.a, r.b, r.c];
    for (let j = 0; j < 3; j++) {
      const p = vertices[j],
        q = vertices[(j + 1) % 3];
      if (Math.abs(p.x) <= cfg.probe + 1) mark(p.t);
      // Also split at edges crossing the detection strip, including facets
      // with all their vertices outside it and seams under the capsule.
      for (const x of lines) {
        if ((p.x - x) * (q.x - x) < 0) mark(lerp(p.t, q.t, (x - p.x) / (q.x - p.x)));
      }
    }
  }
  const order = [];
  for (const s of stations.sort((a, b) => a - b)) if (!order.length || s - order.at(-1) > 0.015) order.push(s);
  const profile = order.map((s) => ({ s, ...section(rows, s, cfg) }));
  const blocks = [];
  let current;
  for (let i = 0; i < profile.length; i++) {
    const p = profile[i];
    if (p.status === current?.status) {
      current.end = i;
      continue;
    }
    let left = 0;
    if (i) {
      const prev = profile[i - 1];
      let l = prev.s,
        h = p.s;
      if (physical(prev.status) || physical(p.status)) {
        while (h - l > 0.025) {
          const m = (l + h) / 2;
          if (section(rows, m, cfg).status === prev.status) l = m;
          else h = m;
        }
      }
      left = (l + h) / 2;
      current.high = left;
    }
    current = { status: p.status, lo: left, high: length, start: i, end: i };
    blocks.push(current);
  }
  return { profile, blocks };
}
export const defaults = {
  radius: 42,
  threshold: 45,
  step: 3,
  cell: 7,
  height: 192,
  probe: 100,
  variation: 1.8,
  station: 5,
};
export function evaluate(stage, grid, edge, settings = defaults) {
  const { radius, cell } = settings;
  const local = localTriangles(stage, grid, edge, settings);
  const { blocks, profile } = samples(local, edge.length, settings);
  const proposals = [],
    unknown = [];
  for (let i = 0; i < blocks.length; i++) {
    const r = blocks[i];
    if (r.status !== 'critical') continue;
    let a = i,
      b = i;
    while (a > 0 && physical(blocks[a - 1].status)) a--;
    while (b + 1 < blocks.length && physical(blocks[b + 1].status)) b++;
    const bodyLo = blocks[a].lo + radius,
      bodyHi = blocks[b].high - radius;
    const first = Math.max(r.lo, bodyLo),
      last = Math.min(r.high, bodyHi);
    // A physical limit already contains the capsule reserve. A threshold
    // inside a continuous tread needs an additional cell for rounded contours.
    const start = r.lo + radius + (blocks[i - 1]?.status === 'walk' ? cell : 0);
    const end = r.high - radius - (blocks[i + 1]?.status === 'walk' ? cell : 0);
    const id = { lo: r.lo, hi: r.high, first, last, start, end };
    if (last - first < cell || end - start < 2 * cell) {
      unknown.push({ ...id, reason: 'short_or_mixed' });
      continue;
    }
    const probes = profile.slice(r.start, r.end + 1);
    proposals.push({
      ...id,
      hMin: Math.min(...probes.map((x) => x.rise)),
      hMax: Math.max(...probes.map((x) => x.rise)),
      baseFaces: [...new Set(probes.map((x) => x.baseFace))],
      capFaces: [...new Set(probes.map((x) => x.capFace))],
    });
  }
  return { proposals, unknown, blocks, profile };
}
const round = (x) => Math.round(1e5 * x) / 1e5;
export function scan(stage, set, settings = defaults) {
  if (!stage.digest || stage.digest !== set.stage_sha256)
    throw Error('Source geometry changed between survey passes');
  if (set.radius !== settings.radius || set.threshold !== settings.threshold || set.step !== settings.step)
    throw Error('Inconsistent stage threshold');
  const t0 = performance.now();
  const edges = mergeEdges(stage, set.candidates);
  const grid = gridFor(stage, 300, 'all');
  const t1 = performance.now();
  const stats = {
    source_edges: set.candidates.length,
    merged_edges: edges.length,
    total_members: grid.members.length,
    indexed_s: +((t1 - t0) / 1000).toFixed(2),
    counts: {},
    sections: 0,
    short: 0,
    proposals: 0,
  };
  const records = [],
    misses = [];
  for (const e of edges) {
    const { face, source, length } = e;
    if (length < 2 * settings.radius + 2 * settings.cell) {
      stats.short++;
      misses.push({ face, source, reason: 'short', length: round(length), anchor: e.anchor, normal: e.normal });
      continue;
    }
    const row = evaluate(stage, grid, e, settings);
    const { proposals, profile, blocks, unknown } = row;
    stats.sections += profile.length;
    for (const p of profile) stats.counts[p.status] = (stats.counts[p.status] || 0) + 1;
    if (proposals.length) {
      stats.proposals += proposals.length;
      const context = blocks.filter((b) => physical(b.status)).map((b) => [b.status, round(b.lo), round(b.high)]);
      records.push({ ...e, proposals, context, unknown });
    } else if (!unknown.length)
      misses.push({ face, source, reason: 'no_contact_band', states: [...new Set(blocks.map((q) => q.status))] });
    if (unknown.length)
      misses.push({ face, source, reason: 'short_or_mixed', anchor: e.anchor, normal: e.normal, unknown });
  }
  stats.total_s = +((performance.now() - t0) / 1000).toFixed(2);
  stats.max_rss_mib = Math.round(process.resourceUsage().maxRSS / 1024);
  stats.unconfirmed = misses.filter((row) => row.reason !== 'no_contact_band').length;
  return { stage_sha256: stage.digest, settings, stats, records, misses };
}
if (import.meta.url === pathToFileURL(resolve(process.argv[1] || '.')).href) {
  const [source, out] = process.argv.slice(2);
  if (!source || !out) throw Error('Expected source stage and prior step-candidates output');
  const stage = readStage(source),
    set = JSON.parse(read(join(out, 'step-candidates.json'), 'utf8'));
  const { misses, ...output } = scan(stage, set);
  console.log(output.stats);
  write(join(out, 'step-sections.json'), JSON.stringify(output));
  write(join(out, 'step-unconfirmed.json'), JSON.stringify(misses));
}
