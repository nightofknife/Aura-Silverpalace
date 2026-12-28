// Offline geometry screening. Input is the unfilled Recast stage, world units in m.
// Internal XYZ and output intervals use game-world cm, Z up.
import { readFileSync as read, writeFileSync as write, mkdirSync, openSync, readSync, closeSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';

const cast = (file, Type) => {
  const b = read(file);
  if (b.byteLength % 4) throw Error('Invalid geometry');
  return new Type(b.buffer, b.byteOffset, b.byteLength / 4);
};
function stamp(hash, geometry) {
  return hash
    .update(geometry.solid_ranges_hash || '')
    .update(geometry.destructibles?.sha256 || '')
    .digest('hex');
}
const newHash = () => createHash('sha256').update('SP_OW_Main-step-stage-v1\0');
export function stageHash(vertices, indices, geometry) {
  return stamp(newHash().update(vertices).update(indices), geometry);
}
export function stageHashFromFiles(stage) {
  const hash = newHash(),
    buffer = Buffer.allocUnsafe(4 * 1024 * 1024);
  for (const file of ['positions.f32', 'triangle-indices.u32']) {
    const fd = openSync(join(stage, file), 'r');
    try {
      let n;
      while ((n = readSync(fd, buffer, 0, buffer.length, null)) > 0) hash.update(buffer.subarray(0, n));
    } finally {
      closeSync(fd);
    }
  }
  return stamp(hash, JSON.parse(read(join(stage, 'geometry-info.json'), 'utf8')));
}
export function readStage(stage) {
  const geometry = JSON.parse(read(join(stage, 'geometry-info.json'), 'utf8'));
  const v = cast(join(stage, 'positions.f32'), Float32Array),
    f = cast(join(stage, 'triangle-indices.u32'), Uint32Array);
  if (geometry.triangles * 3 !== f.length || geometry.vertices * 3 !== v.length) throw Error('Truncated raw stage');
  const digest = stageHash(v, f, geometry);
  return { v, f, geometry, digest };
}
// Project outward vertical triangles to their upper edge. Each edge has a fixed inward
// normal and an increasing tangent (-ny, nx). Sweeps are parameterized by distance.
export function edgeOf(v, f, face, j) {
  const i = 3 * face,
    a = f[i + j] * 3,
    b = f[i + ((j + 1) % 3)] * 3,
    c = f[i + ((j + 2) % 3)] * 3;
  const x = 100 * v[a],
    y = -100 * v[a + 2],
    z = 100 * v[a + 1],
    dx = 100 * v[b] - x,
    dy = -100 * v[b + 2] - y,
    dz = 100 * v[b + 1] - z;
  const ex = 100 * v[c] - x,
    ey = -100 * v[c + 2] - y,
    ez = 100 * v[c + 1] - z;
  const length = Math.hypot(dx, dy);
  let nx = dz * ey - dy * ez,
    ny = dx * ez - dz * ex;
  const m = Math.hypot(nx, ny);
  if (!(m > 0 && length > 0)) throw Error('Degenerate edge');
  nx /= m;
  ny /= m;
  const positive = dy * nx - dx * ny > 0;
  // Recompute the perpendicular from the actual upper edge to avoid a height-dependent drift.
  nx = (positive ? dy : -dy) / length;
  ny = (positive ? -dx : dx) / length;
  return {
    face,
    j,
    anchor: positive ? [x, y, z] : [x + dx, y + dy, z + dz],
    normal: [nx, ny],
    length,
    slope: (positive ? dz : -dz) / length,
  };
}
export function edgePosition(e, s, u = 0, dz = 0) {
  const [x, y, z] = e.anchor,
    [nx, ny] = e.normal;
  return [x + nx * u - ny * s, y + ny * u + nx * s, z + e.slope * s + dz];
}
// Two-pass packed AABB histogram. A triangle is indexed in every intersecting bin,
// including both sides of boundaries. The map stage is not mutated.
export function gridFor({ v, f, geometry }, step = 250, mode = 'floors') {
  const [lo, hi] = geometry.bounds;
  const x0 = 100 * lo[0] - step,
    y0 = -100 * hi[2] - step,
    inv = 1 / step;
  const w = Math.ceil(100 * (hi[0] - lo[0]) * inv) + 3,
    h = Math.ceil(100 * (hi[2] - lo[2]) * inv) + 3;
  const index = new Uint32Array(w * h),
    span = new Uint32Array(f.length / 3);
  if (Math.min(lo[1] * 100 + 500, 65000 - hi[1] * 100) < 1) throw Error('Stage exceeds packed height limits');
  let total = 0,
    n = 0;
  function place(members) {
    for (let i = 0, t = 0; i < f.length; i += 3, t++) {
      if (members && !span[t]) continue;
      const a = 3 * f[i],
        b = 3 * f[i + 1],
        c = 3 * f[i + 2];
      const ax = 100 * v[a],
        ay = -100 * v[a + 2],
        az = 100 * v[a + 1],
        bx = 100 * v[b],
        by = -100 * v[b + 2],
        bz = 100 * v[b + 1],
        cx = 100 * v[c],
        cy = -100 * v[c + 2],
        cz = 100 * v[c + 1];
      if (!members) {
        if (mode === 'floors') {
          const dx = bx - ax,
            dy = by - ay,
            dz = bz - az,
            ex = cx - ax,
            ey = cy - ay,
            ez = cz - az;
          const nx = dy * ez - dz * ey,
            ny = dz * ex - dx * ez,
            nz = dx * ey - dy * ex;
          if (nz <= 0 || nx * nx + ny * ny > 0.003 * nz * nz) continue;
        }
        const z0 = Math.floor(Math.min(az, bz, cz) + 500),
          z1 = Math.ceil(Math.max(az, bz, cz) + 500);
        span[t] = (z0 << 16) | z1;
        n++;
      }
      const left = Math.floor((Math.min(ax, bx, cx) - x0 - 0.01) * inv),
        right = Math.floor((Math.max(ax, bx, cx) - x0 + 0.01) * inv);
      const low = Math.floor((Math.min(ay, by, cy) - y0 - 0.01) * inv),
        high = Math.floor((Math.max(ay, by, cy) - y0 + 0.01) * inv);
      for (let y = low; y <= high; y++) {
        for (let j = y * w + left, end = y * w + right; j <= end; j++) {
          if (members) members[index[j]++] = t;
          else index[j]++;
        }
      }
    }
  }
  place(null);
  for (let i = 0; i < index.length; i++) {
    const count = index[i];
    index[i] = total;
    total += count;
  }
  if (total > 135000000) throw Error('Index exceeds configured memory allowance: ' + total);
  const members = new Uint32Array(total);
  place(members);
  return { w, h, x0, y0, inv, index, members, span, count: n };
}
// Exact triangle overlap against the 42cm radius line. Coarse screen only: an underlying
// triangle may be covered by another floor. The next pass resolves topmost support.
function nearLip(v, f, j, e, rx, ry, low, high) {
  const [nx, ny] = e.normal;
  let prev = 3 * f[j + 2],
    x0 = 100 * v[prev] - rx,
    y0 = -100 * v[prev + 2] - ry,
    s0 = -ny * x0 + nx * y0,
    u0 = nx * x0 + ny * y0,
    z0 = 100 * v[prev + 1];
  let start = Infinity,
    finish = -Infinity,
    mn = Infinity,
    mx = -Infinity;
  for (let k = 0; k < 3; k++) {
    const a = 3 * f[j + k],
      dx = 100 * v[a] - rx,
      dy = -100 * v[a + 2] - ry,
      s = -ny * dx + nx * dy,
      u = nx * dx + ny * dy,
      z = 100 * v[a + 1];
    if ((u <= 0 && u0 >= 0) || (u >= 0 && u0 <= 0)) {
      const t = u === u0 ? 0 : u0 / (u0 - u);
      const station = s0 + t * (s - s0),
        elev = z0 + t * (z - z0);
      if (station < start) start = station;
      if (station > finish) finish = station;
      if (elev < mn) mn = elev;
      if (elev > mx) mx = elev;
    }
    s0 = s;
    u0 = u;
    z0 = z;
  }
  return finish > 0.02 && start < e.length - 0.02 && mn <= high && mx >= low;
}
function couldRise(v, f, g, e, radius, threshold, step) {
  const { w, h, x0, y0, inv, index, members, span } = g;
  const [nx, ny] = e.normal,
    [x, y, z] = e.anchor;
  const rx = x - radius * nx,
    ry = y - radius * ny;
  const lo = Math.min(z, z + e.slope * e.length) - threshold - step - 0.015,
    hi = Math.max(z, z + e.slope * e.length) - threshold + 0.015;
  const packedLow = lo + 500,
    packedHigh = hi + 500;
  for (let i = 0; i < e.length; i += 450) {
    const j = Math.min(i + 450, e.length),
      a = rx - i * ny,
      b = ry + i * nx,
      c = rx - j * ny,
      d = ry + j * nx;
    const x1 = Math.max(0, Math.floor((Math.min(a, c) - x0) * inv)),
      x2 = Math.min(w - 1, Math.floor((Math.max(a, c) - x0) * inv));
    const y1 = Math.max(0, Math.floor((Math.min(b, d) - y0) * inv)),
      y2 = Math.min(h - 1, Math.floor((Math.max(b, d) - y0) * inv));
    for (let cy = y1; cy <= y2; cy++) {
      const l = cy * w + x1,
        r = cy * w + x2;
      for (let k = l ? index[l - 1] : 0, end = index[r]; k < end; k++) {
        const t = members[k],
          range = span[t];
        if (range >>> 16 > packedHigh || (range & 65535) < packedLow) continue;
        if (nearLip(v, f, 3 * t, e, rx, ry, lo, hi)) return true;
      }
    }
  }
  return false;
}
export function candidates(stage, { radius = 42, threshold = 45, step = 3, minLength = 20 } = {}) {
  const { v, f } = stage;
  const t0 = performance.now(),
    grid = gridFor(stage);
  const t1 = performance.now();
  const result = [],
    stats = {
      source_faces: f.length / 3,
      flat_faces: grid.count,
      cell_members: grid.members.length,
      vertical_top_edges: 0,
      candidates: 0,
      short: 0,
    };
  for (let i = 0, face = 0; i < f.length; i += 3, face++) {
    const ia = 3 * f[i],
      ib = 3 * f[i + 1],
      ic = 3 * f[i + 2];
    const az = 100 * v[ia + 1],
      bz = 100 * v[ib + 1],
      cz = 100 * v[ic + 1];
    const rise = Math.max(az, bz, cz) - Math.min(az, bz, cz);
    if (rise < threshold - 1.25) continue;
    let j = 0;
    if (Math.abs(az - bz) < 0.76 && cz < az) j = 0;
    else if (Math.abs(bz - cz) < 0.76 && az < bz) j = 1;
    else if (Math.abs(cz - az) < 0.76 && bz < cz) j = 2;
    else continue;
    const a = 3 * f[i + j],
      b = 3 * f[i + ((j + 1) % 3)],
      c = 3 * f[i + ((j + 2) % 3)];
    const dx = 100 * (v[b] - v[a]),
      dy = 100 * (v[a + 2] - v[b + 2]),
      ex = 100 * (v[c] - v[a]),
      ey = 100 * (v[a + 2] - v[c + 2]);
    const cross = dx * ey - dy * ex,
      length2 = dx * dx + dy * dy;
    if (length2 < minLength * minLength || cross * cross > length2 * rise * rise * 0.005 ** 2) continue;
    const e = edgeOf(v, f, face, j);
    if (Math.abs(e.slope) > 0.003) continue;
    stats.vertical_top_edges++;
    if (!couldRise(v, f, grid, e, radius, threshold, step)) continue;
    result.push([face, j]);
    stats.candidates++;
    if (e.length < 2 * radius) stats.short++;
  }
  stats.index_s = +(1e-3 * (t1 - t0)).toFixed(3);
  stats.scan_s = +(1e-3 * (performance.now() - t1)).toFixed(3);
  return { stage_sha256: stage.digest, radius, threshold, step, minLength, stats, candidates: result };
}
if (import.meta.url === pathToFileURL(resolve(process.argv[1] || '.')).href) {
  const [source, out] = process.argv.slice(2);
  if (!source || !out) throw Error('Expected raw source stage directory and separate output directory');
  mkdirSync(out, { recursive: true });
  const stage = readStage(source);
  const result = candidates(stage);
  result.stats.max_rss_mib = process.resourceUsage().maxRSS / 1024;
  console.log(result.stats);
  write(join(out, 'step-candidates.json'), JSON.stringify(result));
}
