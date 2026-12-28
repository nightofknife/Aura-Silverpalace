// Only add a strip where a real, tall, continuous riser was erroneously
// connected on the base mesh. No change to collision sources or their indices.
import { readFileSync as read, writeFileSync as write } from 'node:fs';
import { resolve, join, dirname } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import { edgePosition, stageHash, stageHashFromFiles } from './step-candidates.mjs';
import { contactLines, checkedContacts } from './step-contacts.mjs';

const cm = (q) => [q.x * 100, -q.z * 100, q.y * 100];
const world = (p) => ({ x: p[0] / 100, y: p[2] / 100, z: -p[1] / 100 });
const sha = (x) => createHash('sha256').update(x).digest('hex');

const distance = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
const near = (q, p) => {
  const v = world(p),
    a = q.findNearestPoly(v, { halfExtents: { x: 0.02, y: 0.3, z: 0.02 } });
  if (
    !a.success ||
    !a.nearestRef ||
    Math.hypot(a.nearestPoint.x - v.x, a.nearestPoint.z - v.z) > 0.0015 ||
    Math.abs(a.nearestPoint.y - v.y) > 0.3
  )
    return null;
  return a;
};
// The destination layer must actually be reachable. A partial Detour
// path and a raycast with no end-layer check are not sufficient.
export function crossing(q, e, s, h, lower = -100, upper = 85) {
  const a = edgePosition(e, s, lower, -h),
    b = edgePosition(e, s, upper);
  const from = near(q, a),
    to = near(q, b);
  if (!from || !to) return false;
  const ray = q.raycast(from.nearestRef, from.nearestPoint, to.nearestPoint);
  if (!ray.success || !(ray.t >= 0.9999)) return false;
  const check = q.moveAlongSurface(from.nearestRef, from.nearestPoint, to.nearestPoint, { maxVisitedSize: 32 });
  if (!check.success || !check.visited.length || check.visited.length >= 32) return false;
  const id = check.visited.at(-1),
    u = q.closestPointOnPoly(id, check.resultPosition);
  return u.success && distance(cm(u.closestPoint), cm(to.nearestPoint)) < 0.5;
}
function unique(accepted, start, end) {
  return accepted.find((k) => distance(k.start_cm, start) < 0.5 && distance(k.end_cm, end) < 0.5);
}
function spans(q, e, r, cfg) {
  const { cell } = cfg,
    n = Math.max(3, Math.ceil((r.last - r.first) / (0.5 * cell))),
    pitch = (r.last - r.first) / n;
  const h = (r.hMin + r.hMax) / 2,
    open = [];
  let run,
    passing = 0;
  for (let i = 0; i < n; i++) {
    const s = r.first + (i + 0.5) * pitch;
    if (crossing(q, e, s, h)) {
      if (!run) {
        run = { lo: s - 0.5 * pitch, hi: s + 0.5 * pitch };
        open.push(run);
      }
      run.hi = s + 0.5 * pitch;
      passing++;
    } else run = null;
  }
  return { tested: n, passing, open };
}
export function selectBarriers(q, survey) {
  const cfg = survey.settings;
  const accepted = [],
    checks = [];
  for (const e of survey.records)
    for (const r of e.proposals) {
      const probe = spans(q, e, r, cfg);
      const item = { face: e.face, source: e.source, physical_span: [r.lo, r.hi], ...probe, decisions: [] };
      checks.push(item);
      if (!probe.open.length) {
        item.result = 'no_open_chord';
        continue;
      }
      item.result = 'examined';
      for (const group of probe.open) {
        // The radius is reserved inside the observed full tread. An opening
        // adjacent to a walkable height has one extra cell of end compensation.
        const a = Math.max(r.start, group.lo),
          b = Math.min(r.end, group.hi);
        if (b - a < 2 * cfg.cell) {
          item.decisions.push({ status: 'short_unconfirmed', from: a, to: b });
          continue;
        }
        const p = edgePosition(e, a),
          v = edgePosition(e, b);
        const other = unique(accepted, p, v);
        if (other) {
          item.decisions.push({ status: 'same_front', ref: other.id });
          other.same_face.push(e.face);
          continue;
        }
        const id = accepted.length + 1;
        const entry = {
          id,
          face: e.face,
          source: e.source,
          same_face: [],
          normal: e.normal,
          start_cm: p,
          end_cm: v,
          stations_cm: [a, b],
          rise_range_cm: [r.hMin, r.hMax],
          base_faces: r.baseFaces,
          cap_faces: r.capFaces,
        };
        accepted.push(entry);
        item.decisions.push({ status: 'accepted', id });
      }
    }
  return { barriers: accepted, checks };
}
export function barrierFaces(segments, cfg) {
  const faces = [];
  for (const s of segments) {
    const {
      start_cm: [x, y, z],
      end_cm: [u, v, w],
    } = s;
    const dz = cfg.step * 3;
    const a = [x, y, z - cfg.threshold],
      b = [x, y, z + dz],
      c = [u, v, w - cfg.threshold],
      d = [u, v, w + dz];
    faces.push([a, c, b], [b, c, d]);
  }
  return faces;
}
export function barrierBuffer(segments, cfg) {
  const raw = barrierFaces(segments, cfg).flatMap((t) => t.flatMap(([x, y, z]) => [x * 0.01, z * 0.01, -y * 0.01]));
  return Float32Array.from(raw);
}
async function loadRecast() {
  const R = await import('recast-navigation');
  await R.init();
  return R;
}
function matchConfig(source, conf) {
  const cfg = source.settings;
  if (
    !cfg ||
    ![
      ['radius', conf.walkableRadius * conf.cs],
      ['threshold', conf.walkableClimb * conf.ch],
      ['height', conf.walkableHeight * conf.ch],
      ['cell', conf.cs],
      ['step', conf.ch],
    ].every(([k, m]) => Number.isFinite(cfg[k]) && Number.isFinite(m) && Math.abs(cfg[k] - 100 * m) < 0.0001)
  )
    throw Error('Agent or grid mismatch for step corrections');
}
export function publish(out, stage, base, pass, survey) {
  const { settings, stage_sha256 } = survey;
  if (stage !== stage_sha256) throw Error('Riser source changed during generation');
  const { barriers, checks } = pass;
  const packed = barrierBuffer(barriers, settings);
  const report = {
    schema: 1,
    kind: 'step_barriers',
    stage_sha256,
    base_detour_sha256: base,
    settings,
    units: 'XYZ world cm in manifest. Binary unindexed Float32LE triangle vertices use Recast metres (X,Z,-Y)/100.',
    lift_cm: 3 * settings.step,
    triangles: 2 * barriers.length,
    binary_sha256: sha(packed),
    barriers,
  };
  write(join(out, 'step-barriers.f32'), packed);
  const manifest = JSON.stringify(report, null, 2);
  const contacts = {
    ...contactLines(survey, checks),
    stage_sha256,
    base_detour_sha256: base,
    barriers_sha256: sha(manifest),
  };
  checkedContacts(contacts, settings.threshold);
  write(join(out, 'step-barriers.json'), manifest);
  write(join(out, 'step-contacts.json'), JSON.stringify(contacts, null, 2));
  write(join(out, 'step-crossings.json'), JSON.stringify(checks, null, 2));
  return {
    segments: barriers.length,
    triangles: report.triangles,
    binary_sha256: report.binary_sha256,
    contact_lines: contacts.lines.length,
    no_chord: checks.filter((c) => !c.open.length).length,
    near_misses: checks.flatMap((k) => k.decisions).filter((d) => d.status === 'short_unconfirmed').length,
  };
}
export async function screen(stage, base, out) {
  const survey = JSON.parse(read(join(out, 'step-sections.json'), 'utf8'));
  const signature = stageHashFromFiles(stage);
  if (!signature || signature !== survey.stage_sha256) throw Error('Raw input changed after riser survey');
  const bytes = read(base),
    baseHash = sha(bytes);
  const build = JSON.parse(read(join(dirname(base), 'walk-main-build.json'), 'utf8'));
  if (
    build.detour_sha256 !== baseHash ||
    build.step_barriers ||
    build.inputs?.geometry_sha256 !== sha(read(join(stage, 'geometry-info.json')))
  )
    throw Error('Use the baseline bake with the same raw stage and no step corrections');
  matchConfig(survey, build.config);
  const R = await loadRecast(),
    mesh = R.importNavMesh(bytes).navMesh;
  const q = new R.NavMeshQuery(mesh);
  try {
    const pass = selectBarriers(q, survey);
    return publish(out, signature, baseHash, pass, survey);
  } finally {
    q.destroy();
    mesh.destroy();
  }
}
// Validate the original, unexpanded input before reserveLowProps mutates it.
export function loadStepBarriers(path, vertices, indices, geometry, conf) {
  const bytes = read(path),
    data = JSON.parse(bytes.toString('utf8').replace(/^\uFEFF/, ''));
  const signature = stageHash(vertices, indices, geometry);
  if (
    data.schema !== 1 ||
    data.kind !== 'step_barriers' ||
    data.stage_sha256 !== signature ||
    !Array.isArray(data.barriers) ||
    !/^[a-f0-9]{64}$/.test(data.base_detour_sha256) ||
    !Number.isSafeInteger(data.triangles) ||
    data.triangles !== 2 * data.barriers.length
  )
    throw Error('Unexpected step barrier source');
  matchConfig(data, conf);
  const xyz = (p) => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);
  for (const b of data.barriers) {
    if (
      !xyz(b.start_cm) ||
      !xyz(b.end_cm) ||
      distance(b.start_cm, b.end_cm) < data.settings.cell ||
      !Number.isInteger(b.face) ||
      b.face < 0 ||
      b.face >= indices.length / 3 ||
      !Array.isArray(b.rise_range_cm) ||
      b.rise_range_cm.length !== 2 ||
      !b.rise_range_cm.every(
        (h) =>
          Number.isFinite(h) && h > data.settings.threshold && h <= data.settings.threshold + data.settings.step
      )
    )
      throw Error('Invalid step barrier segment');
  }
  const packed = barrierBuffer(data.barriers, data.settings);
  if (
    !packed.every(Number.isFinite) ||
    packed.length !== data.triangles * 9 ||
    data.lift_cm !== 3 * data.settings.step ||
    sha(packed) !== data.binary_sha256
  )
    throw Error('Invalid step barrier geometry');
  return {
    packed,
    audit: {
      sha256: sha(bytes),
      segments: data.barriers.length,
      added_triangles: data.triangles,
      binary_sha256: data.binary_sha256,
      base_detour_sha256: data.base_detour_sha256,
      stage_sha256: signature,
    },
  };
}
// After fillConvexSolids and before buildCheckedTiles. Convex filling may
// have allocated extra private capacity; never write to a pooled file Buffer.
export function appendTriangles(raster, ready) {
  if (!ready.packed.length) return raster;
  function extend(src, n) {
    if (src.byteOffset === 0 && src.buffer.byteLength >= n * src.BYTES_PER_ELEMENT)
      return new src.constructor(src.buffer, 0, n);
    const result = new src.constructor(n);
    result.set(src);
    return result;
  }
  const v = raster.vertices.length,
    f = raster.indices.length,
    newFaces = ready.packed.length / 3;
  const vertices = extend(raster.vertices, v + ready.packed.length),
    indices = extend(raster.indices, f + newFaces);
  vertices.set(ready.packed, v);
  for (let i = 0; i < newFaces; i++) indices[f + i] = v / 3 + i;
  return { ...raster, vertices, indices };
}
if (import.meta.url === pathToFileURL(resolve(process.argv[1] || '.')).href) {
  const [stage, base, out] = process.argv.slice(2);
  if (!stage || !base || !out) throw Error('Expected raw stage, baseline walk-main.detour and prior survey output');
  console.log(await screen(stage, base, out));
}
