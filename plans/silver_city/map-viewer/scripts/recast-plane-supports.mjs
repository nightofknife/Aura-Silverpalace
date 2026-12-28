// The original cooked collision determines the exact outline. Adjacent
// ground is a publication check only. No inferred bridges or expanded edges.
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { importNavMesh, NavMeshQuery } from 'recast-navigation';

const sha = (data) => createHash('sha256').update(data).digest('hex');
function check(condition, label) {
  if (!condition) throw Error('Invalid static support: ' + label);
}

export function planeTriangles(row, shape) {
  const mat = row.world_transform_3x4;
  check(row.profile === 'LevelBuilding' && row.omitted_as === 'no_valid_triangle_or_convex_payload' &&
    Number.isSafeInteger(row.instance) && Number.isSafeInteger(row.count) &&
    row.instance >= 0 && row.instance < row.count, 'blocking placement');
  check(Array.isArray(mat) && mat.length === 3 && mat.every(r => Array.isArray(r) && r.length === 4 &&
    r.every(Number.isFinite)) && sha(Float64Array.from(mat.flat())) === row.pose_sha256, 'instance matrix');
  const xyz = shape.local_vertices_cm.map(([x, y, z]) =>
    mat.map(([a, b, c, d]) => a * x + b * y + c * z + d));
  const h = xyz.map(p => p[2]);
  check(h.length === 4 && Math.max(...h) - Math.min(...h) <= 0.1 && mat[2][2] > 0, 'horizontal top');
  const triangles = shape.triangles.map(face => face.map(i => xyz[i]));
  check(triangles.length === 2 && triangles.every(([a, b, c]) =>
    (b[0] - a[0]) * (c[1] - a[1]) > (b[1] - a[1]) * (c[0] - a[0])), 'upward winding');
  return triangles;
}

// Require same-height walkable ground beside the *actual* footprint. An empty
// centre only corroborates an omission and can also contain unwalkable props.
// All existing collision, erosion, contact and prop tests still apply.
export function screenSeam(matrix, radiusCm, supported) {
  const scales = [0, 1].map(i => Math.hypot(matrix[0][i], matrix[1][i]));
  const [w, l] = scales[0] < scales[1] ? [0, 1] : [1, 0];
  const width = scales[w] * 100, length = scales[l] * 100;
  if (width < 2 * radiusCm || width > 10 * radiusCm) return { reason: 'outside_strip_width' };
  const samples = Math.max(5, Math.ceil(length / (3 * radiusCm)));
  let adjacent = 0, paired = 0, gaps = 0, previousGap = false, consecutive = false;
  for (let i = 0; i < samples; i++) {
    const along = (i + .5) / samples * 100 - 50;
    const centre = matrix.map(v => v[3] + v[l] * along);
    const near = sign => [2, 3, 4].some(r => {
      const shift = sign * (50 + r * radiusCm / scales[w]);
      return supported(centre.map((v, j) => v + matrix[j][w] * shift));
    });
    const left = near(-1), right = near(1);
    if (left || right) adjacent++;
    if (left && right) paired++;
    const gap = left && right && !supported(centre);
    if (gap) gaps++;
    consecutive ||= previousGap && gap;
    previousGap = gap;
  }
  if (adjacent * 5 < samples * 4 || paired * 3 < samples) return { reason: 'unverified_adjacent_floor' };
  if (!consecutive) return { reason: 'no_confirmed_strip_gap' };
  return { width_cm: width, length_cm: length, samples, adjacent, paired, gaps };
}

export function selectPlaneSupports(previous, out, source, reference, config, extra) {
  const raw = readFileSync(source), survey = JSON.parse(raw);
  const known = JSON.parse(readFileSync(reference));
  check(survey.schema === 'silver_plane_supports.v1' && survey.map_id === known.map_id &&
    survey.map_version === known.map_version && survey.parent_mesh_revision === known.parent_mesh_revision &&
    survey.stage_sha256 === known.stage_sha256 && isDeepStrictEqual(survey.shape, known.shape) &&
    isDeepStrictEqual(survey.source_revision, known.source_revision), 'inconsistent measured reference');
  const prior = JSON.parse(readFileSync(join(previous, 'walk-main-build.json')));
  const bytes = readFileSync(join(previous, 'walk-main.detour'));
  check(sha(bytes) === prior.detour_sha256, 'previous Detour identity');
  const { navMesh } = importNavMesh(bytes);
  const query = new NavMeshQuery(navMesh);
  const tolerance = 5 * config.ch;
  const supported = ([x, y, z]) => {
    const probe = { x: x * .01, y: z * .01, z: -y * .01 };
    const hit = query.findNearestPoly(probe, { halfExtents: { x: .04, y: tolerance, z: .04 } });
    return hit.success && !!hit.nearestRef &&
      Math.hypot(hit.nearestPoint.x - probe.x, hit.nearestPoint.z - probe.z) <= .001 &&
      Math.abs(hit.nearestPoint.y - probe.y) <= tolerance;
  };
  const seen = new Set(), accepted = [], data = [], rejected = {};
  try {
    for (const row of survey.instances) {
      const key = [row.cell, row.component_offset, row.instance].join('/');
      check(!seen.has(key) && survey.packages[row.cell]?.blake3_160, 'missing or duplicate owner');
      seen.add(key);
      const triangles = planeTriangles(row, survey.shape);
      const verdict = screenSeam(row.world_transform_3x4, config.walkableRadius * config.cs * 100, supported);
      if (verdict.reason) {
        rejected[verdict.reason] = (rejected[verdict.reason] ?? 0) + 1;
        continue;
      }
      accepted.push({ key, ...verdict, pose_sha256: row.pose_sha256 });
      for (const tri of triangles) for (const [x, y, z] of tri) data.push(.01 * x, .01 * z, -.01 * y);
    }
  } finally {
    query.destroy();
    navMesh.destroy();
  }
  const packed = Float32Array.from(data);
  check(packed.length > 0 && packed.every(Number.isFinite), 'empty or invalid result');
  const combined = new Float32Array(extra.packed.length + packed.length);
  combined.set(extra.packed);
  combined.set(packed, extra.packed.length);
  const selection = JSON.stringify({ evidence: survey.evidence, parent_detour_sha256: prior.detour_sha256,
    heights_tolerance_cm: 100 * tolerance, rejected, accepted }, null, 2);
  writeFileSync(join(out, 'selected-plane-supports.json'), selection);
  return {
    combined,
    audit: { sha256: sha(raw), evidence: survey.evidence, scanned_cells: survey.scanned_cells,
      counts: survey.counts, rejected, instances: accepted.length, triangles: packed.length / 9,
      selection_sha256: sha(selection), binary_sha256: sha(packed), combined_sha256: sha(combined) },
  };
}
