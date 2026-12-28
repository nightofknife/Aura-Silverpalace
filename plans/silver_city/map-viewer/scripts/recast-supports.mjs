// Reinsert a measured, horizontal collision mesh omitted by the regular
// extractor. A survey point can corroborate a plane, never define its outline.
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { stageHash } from './step-candidates.mjs';

const digest = (bytes) => createHash('sha256').update(bytes).digest('hex');
const vector = (q, n = 3) => Array.isArray(q) && q.length === n && q.every(Number.isFinite);
const cross = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
function above(p, [a, b, c]) {
  const det = cross(a, b, c);
  if (!(det > 0)) throw Error('Support requires an upward face');
  const u = cross(p, b, c) / det,
    v = cross(a, p, c) / det,
    w = 1 - u - v;
  if (Math.min(u, v, w) < -1e-7) return null;
  return a[2] * u + b[2] * v + c[2] * w;
}

export function projectSupport(shape, instance) {
  const mat = instance.world_transform_3x4;
  if (
    instance.profile !== 'LevelBuilding' ||
    instance.omitted_as !== 'no_valid_triangle_or_convex_payload' ||
    !Array.isArray(mat) ||
    mat.length !== 3 ||
    !mat.every((r) => vector(r, 4)) ||
    digest(Float32Array.from(mat.flat())) !== instance.pose_sha256
  )
    throw Error('Unverified blocking profile or placement');
  const { local_vertices_cm: points, triangles: faces } = shape;
  if (
    !Array.isArray(points) ||
    !points.every((v) => vector(v)) ||
    !Array.isArray(faces) ||
    !faces.length ||
    !faces.every((f) => vector(f) && f.every((i) => Number.isSafeInteger(i) && i >= 0 && i < points.length))
  )
    throw Error('Invalid support triangles');
  const xyz = points.map(([x, y, z]) => mat.map(([a, b, c, d]) => a * x + b * y + c * z + d));
  const heights = xyz.map((p) => p[2]);
  if (Math.max(...heights) - Math.min(...heights) > 0.1) throw Error('Support is not horizontal');
  const triangles = faces.map((face) => face.map((i) => xyz[i]));
  if (triangles.some(([a, b, c]) => !(cross(a, b, c) > 0))) throw Error('Support requires an upward face');
  const samples = instance.field?.rows_xy_z_nz;
  if (!Array.isArray(samples) || !samples.every((q) => vector(q, 4))) throw Error('Missing support observations');
  const matches = [];
  for (const p of samples) {
    const floor = triangles.map((tri) => above(p, tri)).find((z) => z !== null);
    if (floor == null || p[3] < 0.99 || p[2] < floor - 0.1 || p[2] > floor + 3)
      throw Error('Inconsistent measured support');
    // A step lip can overlap this floor. Keep the actual lip, and count
    // only direct hits on the recovered plane as corroborating observations.
    if (Math.abs(p[2] - floor) <= 0.1) matches.push(p);
  }
  if (matches.length < 3 || !matches.slice(2).some((p) => Math.abs(cross(matches[0], matches[1], p)) > 1))
    throw Error('Insufficient non-collinear support observations');
  return { triangles, hits: matches.length, total: samples.length };
}

export function loadSupports(path, vertices, indices, geometry, source) {
  const raw = readFileSync(path);
  const survey = JSON.parse(raw.toString('utf8').replace(/^\uFEFF/, ''));
  if (
    survey.schema !== 'silver_horizontal_support.v1' ||
    !source?.parent_mesh_revision ||
    survey.map_id !== source.map_id ||
    survey.map_version !== source.map_version ||
    survey.parent_mesh_revision !== source.parent_mesh_revision ||
    survey.stage_sha256 !== stageHash(vertices, indices, geometry) ||
    !Array.isArray(survey.instances) ||
    !survey.instances.length
  )
    throw Error('Support survey does not match the raw PC map');
  const seen = new Set(),
    data = [],
    items = [];
  for (const row of survey.instances) {
    const key = row.cell + '/' + row.component_offset;
    if (seen.has(key)) throw Error('Duplicate support component');
    seen.add(key);
    const { triangles, hits, total } = projectSupport(survey.shape, row);
    for (const tri of triangles) for (const [x, y, z] of tri) data.push(0.01 * x, 0.01 * z, -0.01 * y);
    items.push({
      key,
      placement: row.atlas_placement,
      measured_hits: hits,
      samples: total,
      triangles: triangles.length,
    });
  }
  const packed = Float32Array.from(data);
  if (!packed.every(Number.isFinite)) throw Error('Invalid world bounds on support');
  return {
    packed,
    audit: { sha256: digest(raw), triangles: packed.length / 9, instances: items, binary_sha256: digest(packed) },
  };
}
