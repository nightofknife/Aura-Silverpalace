// A rounded top or a recessed intact prop can be simplified back into
// its supporting floor. Only reserve convex parts confirmed by both the
// independent column audit and the original, unmodified collision stage.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { column } from './obstacle-probes.mjs';

const sha = (data) => createHash('sha256').update(data).digest('hex');
const cross = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
const fail = (good, message) => {
  if (!good) throw Error('Invalid obstacle correction: ' + message);
};
const near = (a, b) => Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) < 0.0001;

function hull(points) {
  points.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const half = (seq) => {
    const rim = [];
    for (const point of seq) {
      while (rim.length >= 2 && cross(rim.at(-2), rim.at(-1), point) <= 0) rim.pop();
      rim.push(point);
    }
    rim.pop();
    return rim;
  };
  return [...half(points), ...half(points.reverse())];
}

function floorHeight(v, f, triangle, x, z) {
  fail(Number.isSafeInteger(triangle) && triangle >= 0 && triangle < f.length / 3, 'support face');
  const [a, b, c] = [0, 1, 2].map((i) => 3 * f[3 * triangle + i]);
  const dx = v[b] - v[a],
    dz = v[b + 2] - v[a + 2],
    dy = v[b + 1] - v[a + 1];
  const ex = v[c] - v[a],
    ez = v[c + 2] - v[a + 2],
    ey = v[c + 1] - v[a + 1];
  const nx = dy * ez - dz * ey,
    ny = dz * ex - dx * ez,
    nz = dx * ey - dy * ex;
  fail(ny > 0 && ny / Math.hypot(nx, ny, nz) >= 0.99, 'support normal');
  const i = ((z - v[a + 2]) * ex - (x - v[a]) * ez) / ny;
  const j = ((x - v[a]) * dz - (z - v[a + 2]) * dx) / ny;
  fail(Math.min(i, j, 1 - i - j) >= -1e-5, 'outside support triangle');
  return v[a + 1] + i * dy + j * ey;
}

export function propCap(row, vertices, indices, ranges, config) {
  const { first, end, solid_index, placement, support } = row;
  fail(
    Number.isSafeInteger(placement) &&
      Number.isSafeInteger(solid_index) &&
      solid_index >= 0 &&
      Number.isSafeInteger(first) &&
      Number.isSafeInteger(end) &&
      first >= 0 &&
      end > first &&
      end <= indices.length / 3 &&
      ranges[solid_index * 2] === first &&
      ranges[solid_index * 2 + 1] === end,
    'incomplete convex part'
  );
  fail(['LevelBuilding', 'LevelLargeDecoration'].includes(row.profile), 'non-blocking or unknown profile');
  const { x, z, low, high } = column(vertices, indices, first, end);
  fail(
    near(100 * x, row.center_xy_cm[0]) &&
      near(-100 * z, row.center_xy_cm[1]) &&
      near(100 * low, row.low_cm) &&
      near(100 * high, row.high_cm),
    'column mismatch'
  );
  fail(near(100 * x, support?.xyz_cm?.[0]) && near(-100 * z, support?.xyz_cm?.[1]), 'support location');
  fail(support.triangle < first || support.triangle >= end, 'self support');
  const ground = floorHeight(vertices, indices, support.triangle, x, z);
  fail(
    near(100 * ground, support.xyz_cm[2]) &&
      low < ground &&
      ground < high &&
      Math.abs(100 * ground - row.feet_cm[2]) <= 200 * config.ch + 0.01 &&
      Math.hypot(100 * x - row.feet_cm[0], -100 * z - row.feet_cm[1]) <= 0.5,
    'misplaced support'
  );
  const cut = row.template == null ? config.ch * config.walkableClimb : 0.2;
  fail(high - row.feet_cm[2] / 100 >= cut - 1e-5, 'no overlap in the inspected height band');
  // This is a downward, non-walkable cap. Ground under a different floor,
  // the object's visible mesh and the source used for vaulting remain intact.
  const y = Math.max(high, ground + (config.walkableClimb + 3) * config.ch);
  const ids = new Set(indices.subarray(3 * first, 3 * end));
  const rim = hull(Array.from(ids, (i) => [vertices[i * 3], vertices[i * 3 + 2]])).map(([u, w]) => {
    const r = Math.hypot(u - x, w - z);
    fail(r > 1e-6, 'empty horizontal footprint');
    return [u + (config.cs * (u - x)) / r, w + (config.cs * (w - z)) / r];
  });
  fail(rim.length >= 3, 'invalid footprint');
  // Positive winding in Recast XZ points down. Fan from an interior point
  // instead of joining two otherwise separate primitives of the same prop.
  const data = [];
  for (let i = 0; i < rim.length; i++) {
    const a = rim[i],
      b = rim[(i + 1) % rim.length];
    fail(cross([x, z], a, b) > 0, 'invalid cap orientation');
    data.push(x, y, z, a[0], y, a[1], b[0], y, b[1]);
  }
  return {
    data,
    summary: {
      placement,
      solid_index,
      support: support.triangle,
      ground_cm: 100 * ground,
      height_cm: 100 * (y - ground),
      expanded_cm: 100 * config.cs,
      triangles: data.length / 9,
    },
  };
}

export function propReserves(root, path, vertices, indices, ranges, inputs, config, barriers, supports) {
  const raw = readFileSync(path);
  const report = JSON.parse(raw);
  const parent = JSON.parse(readFileSync(join(root, 'walk-main-build.json')));
  const index = JSON.parse(readFileSync(join(root, 'navigation-index.json')));
  fail(
    report.schema === 'silver_obstacle_supports.v1' &&
      parent.detour_sha256 === report.base_detour_sha256 &&
      !parent.prop_reserves &&
      index.mesh_revision === report.mesh_revision &&
      index.map_id === inputs.geometry_source.map_id &&
      index.map_version === inputs.geometry_source.map_version &&
      inputs.geometry_source.parent_mesh_revision === report.source_revision &&
      report.solid_ranges_sha256 === parent.geometry.solid_ranges_hash &&
      isDeepStrictEqual(report.input_hash, inputs) &&
      isDeepStrictEqual(parent.inputs, inputs) &&
      isDeepStrictEqual(parent.config, config) &&
      isDeepStrictEqual(parent.step_barriers ?? null, barriers?.audit ?? null) &&
      isDeepStrictEqual(parent.support_surfaces ?? null, supports?.audit ?? null) &&
      (report.step_barriers_sha256 ?? null) === (barriers?.audit.sha256 ?? null) &&
      (report.support_survey_sha256 ?? null) === (supports?.audit.sha256 ?? null),
    'parent geometry or grid changed'
  );
  for (const name of ['obstacle-probes.json', 'destructible-probes.json'])
    fail(sha(readFileSync(join(root, name))) === report.reports[name], 'source probes changed');
  const objects = new Set(),
    parts = new Set(),
    data = [],
    items = [];
  for (const row of report.matches) {
    fail(!parts.has(row.solid_index), 'duplicate primitive');
    const cap = propCap(row, vertices, indices, ranges, config);
    objects.add(row.placement);
    parts.add(row.solid_index);
    items.push(cap.summary);
    data.push(...cap.data);
  }
  fail(
    objects.size > 0 && objects.size === report.object_count && parts.size === report.column_count,
    'empty or incomplete survey'
  );
  const packed = Float32Array.from(data);
  return {
    packed,
    audit: {
      sha256: sha(raw),
      source_mesh_revision: report.mesh_revision,
      binary_sha256: sha(packed),
      triangles: data.length / 9,
      placements: objects.size,
      parts: items,
    },
  };
}
