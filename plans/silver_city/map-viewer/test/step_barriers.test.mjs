import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync as read, writeFileSync as write, mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { createHash } from 'node:crypto';
import { bakeConfig, buildCheckedTiles } from '../scripts/recast-tiles.mjs';
import * as R from 'recast-navigation';
import { stageHash, readStage, candidates } from '../scripts/step-candidates.mjs';
import { scan } from '../scripts/step-sections.mjs';
import { crossing, screen, loadStepBarriers, appendTriangles } from '../scripts/step-barriers.mjs';

// A flat low slab, vertical curb, flat high slab. Angles are represented by
// rotating the actual collision vertices. Coordinate units are game cm.
function sample({
  h = 46,
  hEnd = h,
  width = 400,
  lowDepth = 448,
  topDepth = 448,
  front = true,
  offset = 0,
  lean = 0,
  theta = 0,
  awning = false,
  post = false,
  count = 1,
  bottom = 53,
} = {}) {
  const vv = [],
    faces = [],
    z = 33071,
    c = Math.cos(theta),
    s = Math.sin(theta);
  function triangle(...ps) {
    const i = vv.length / 3;
    for (const [x, y, v] of ps) vv.push((448 + x * c - y * s) / 100, v / 100, -(x * s + y * c) / 100);
    faces.push(i, i + 1, i + 2);
  }
  function quad(a, b, c, d) {
    triangle(a, b, c);
    triangle(a, c, d);
  }
  const xLow = -lowDepth,
    xHi = topDepth;
  const floor = (x, y) => z - h + ((h - hEnd) * y) / width + lean * (x + 42);
  quad(
    [xLow, 0, floor(xLow, 0)],
    [0, 0, floor(0, 0)],
    [0, width, floor(0, width)],
    [xLow, width, floor(xLow, width)]
  );
  quad([0, 0, z], [xHi, 0, z], [xHi, width, z], [0, width, z]);
  if (front)
    for (let k = 0; k < count; k++) {
      const a = (width * k) / count,
        b = (width * (k + 1)) / count;
      quad([offset, a, z], [offset, b, z], [offset, b, z - bottom], [offset, a, z - bottom]);
    }
  if (awning) quad([0, 0, z + 180], [xHi, 0, z + 180], [xHi, width, z + 180], [0, width, z + 180]);
  if (post) quad([10, 198, z], [10, 199, z], [10, 199, z + 180], [10, 198, z + 180]);
  const v = new Float32Array(vv),
    f = new Uint32Array(faces);
  const geometry = { vertices: v.length / 3, triangles: f.length / 3, bounds: [[], []] };
  for (let j = 0; j < 3; j++) {
    const values = Array.from(v).filter((_, i) => i % 3 === j);
    geometry.bounds[0].push(Math.min(...values));
    geometry.bounds[1].push(Math.max(...values));
  }
  return { v, f, geometry, digest: stageHash(v, f, geometry) };
}
const evaluate = (options) => {
  const stage = sample(options);
  return scan(stage, candidates(stage));
};
test('a 46cm level change is admitted to the second pass only with a continuous vertical face', () => {
  assert.equal(evaluate({}).stats.proposals, 1);
  assert.equal(evaluate({ front: false }).stats.proposals, 0);
  assert.equal(evaluate({ offset: 2 }).stats.proposals, 0);
  assert.equal(evaluate({ h: 44.94 }).stats.proposals, 0);
  assert.equal(evaluate({ h: 48.1 }).stats.proposals, 0);
  assert.equal(evaluate({ h: 47.94 }).stats.proposals, 1);
});
test('support is evaluated 42cm from the face and retains real ground across curb width', () => {
  assert.equal(evaluate({ h: 45.2, lean: 0.01 }).stats.proposals, 1);
  assert.equal(evaluate({ h: 44.8, lean: -0.01 }).stats.proposals, 0);
  assert.equal(evaluate({ topDepth: 75 }).stats.proposals, 0);
  assert.equal(evaluate({ lowDepth: 76 }).stats.proposals, 0);
  assert.equal(evaluate({ awning: true }).stats.proposals, 0);
});
test('a thin post splits the proposed segment even between longitudinal station samples', () => {
  const out = evaluate({ post: true });
  assert.equal(out.stats.proposals, 2);
  assert(out.records[0].proposals[0].end < 157);
  assert(out.records[0].proposals[1].start > 240);
});
test('reject short discontinuities; join matching coplanar facets if the combined length suffices', () => {
  const short = evaluate({ width: 90 });
  assert.equal(short.stats.proposals, 0);
  assert.equal(short.stats.short, 1);
  const joined = evaluate({ count: 8 });
  assert.equal(joined.records.length, 1);
  assert.equal(joined.records[0].source.length, 8);
  assert.equal(joined.stats.proposals, 1);
});
test('mixed edge scans are independent of orientation, preserving both 45cm transitions', () => {
  for (const theta of [0, 0.17, 1.17, 2.9, 4.96]) {
    const up = evaluate({ theta, h: 44.5, hEnd: 45.5 }).records[0].proposals[0];
    assert(Math.abs(up.lo - 200) < 1);
    assert(Math.abs(up.start - up.lo - 49) < 0.01);
    const down = evaluate({ theta, h: 45.5, hEnd: 44.5 }).records[0].proposals[0];
    assert(Math.abs(down.hi - 200) < 1);
    assert(Math.abs(down.hi - down.end - 49) < 0.01);
  }
});
test('a mismatched raw stage must not be reused', () => {
  const a = sample(),
    b = sample({ theta: 1 });
  assert.throws(() => scan(b, candidates(a)), /Source geometry changed/);
});

test('synthetic Detour round trip, append-only geometry and grid phase', async (t) => {
  const out = mkdtempSync(join(tmpdir(), 'silver-pc-steps-'));
  t.after(() => rmSync(out, { recursive: true, force: true }));
  const src = sample(),
    { v, f, geometry } = src;
  write(join(out, 'geometry-info.json'), JSON.stringify(geometry));
  write(join(out, 'positions.f32'), v);
  write(join(out, 'triangle-indices.u32'), f);
  assert.equal(readStage(out).digest, src.digest);
  const { misses, ...meta } = scan(src, candidates(src));
  write(join(out, 'step-sections.json'), JSON.stringify(meta));
  await R.init();
  const meshCfg = bakeConfig({
    cellSize: 0.07,
    cellHeight: 0.03,
    tileSize: 128,
    maxEdgeLen: 32,
    agent: { radius_m: 0.42, height_m: 1.92, max_step_m: 0.45, slope_degrees: 44 },
  });
  const testPath = join(out, 'baseline.detour');
  function bake(r, before) {
    const { mesh } = buildCheckedTiles(r.vertices, r.indices, meshCfg);
    const q = new R.NavMeshQuery(mesh);
    const available = crossing(q, meta.records[0], 200, 46);
    if (before) {
      const sha = (path) => createHash('sha256').update(read(path)).digest('hex');
      write(testPath, R.exportNavMesh(mesh));
      write(
        join(out, 'walk-main-build.json'),
        JSON.stringify({
          config: meshCfg,
          detour_sha256: sha(testPath),
          inputs: { geometry_sha256: sha(join(out, 'geometry-info.json')) },
        })
      );
    }
    q.destroy();
    mesh.destroy();
    return available;
  }
  const raster = { vertices: v, indices: f };
  assert.equal(bake(raster, true), true);
  const first = await screen(out, testPath, out);
  const wrong = join(out, 'wrong.detour');
  write(wrong, 'not this bake');
  await assert.rejects(screen(out, wrong, out), /baseline bake/);
  assert.equal(first.segments, 1);
  const path = join(out, 'step-barriers.json');
  const patch = loadStepBarriers(path, v, f, geometry, meshCfg);
  assert.equal(patch.audit.added_triangles, 2);
  assert.equal(patch.audit.segments, 1);
  const after = appendTriangles(raster, patch);
  assert.deepEqual(after.indices.slice(0, f.length), f);
  assert.deepEqual(after.vertices.slice(0, v.length), v);
  assert.equal(bake(after, false), false);
  assert.throws(() => loadStepBarriers(path, v, f, geometry, { ...meshCfg, walkableClimb: 14 }), /Agent or grid/);
  const data = JSON.parse(read(path));
  data.barriers[0].start_cm[1] += 10;
  const bad = join(out, 'tampered.json');
  write(bad, JSON.stringify(data));
  assert.throws(() => loadStepBarriers(bad, v, f, geometry, meshCfg), /Invalid step barrier geometry/);
  // Match the second vertical phase against its own source digest. The visible
  // 46 cm rise stays identical but its raster height is now 16 instead of 15.
  const locked = sample({ bottom: 55 });
  write(join(out, 'geometry-info.json'), JSON.stringify(locked.geometry));
  write(join(out, 'positions.f32'), locked.v);
  write(join(out, 'triangle-indices.u32'), locked.f);
  write(join(out, 'step-sections.json'), JSON.stringify(scan(locked, candidates(locked))));
  assert.equal(bake({ vertices: locked.v, indices: locked.f }, true), false);
  const second = await screen(out, testPath, out);
  assert.equal(second.segments, 0);
  assert.equal(second.no_chord, 1);
});
