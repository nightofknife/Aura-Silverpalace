import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { init, exportNavMesh, importNavMesh, NavMeshQuery } from 'recast-navigation';
import { getBoundingBox } from 'recast-navigation/generators';
import { buildCheckedTiles, countWalkTriangles } from '../scripts/recast-tiles.mjs';
import { rebuildAffectedTiles } from '../scripts/recast-incremental.mjs';
import { appendTriangles } from '../scripts/step-barriers.mjs';

await init();
const config = {
  cs: 0.2,
  ch: 0.1,
  tileSize: 32,
  walkableRadius: 2,
  walkableHeight: 15,
  walkableClimb: 3,
  minRegionArea: 1,
  mergeRegionArea: 2,
};
const sha = (bytes) => createHash('sha256').update(bytes).digest('hex');
const cap = (x, y, u, v) => [x, 1, y, u, 1, y, u, 1, v, x, 1, y, u, 1, v, x, 1, v];
const correction = Float32Array.from([...cap(6.82, 1.5, 8.3, 3.8), 18.6, 1, 9, 18.95, 1, 9, 18.6, 1, 10]);

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'silver-increment-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  // A remote down-facing cap sets the existing Y bound. Two full-width
  // ground triangles touch every tile, including tiles without additions.
  const vertices = Float32Array.from([0, 0, 0, 0, 0, 16, 32, 0, 16, 32, 0, 0, 30, 4, 2, 31, 4, 2, 30, 4, 3]);
  const indices = Uint32Array.from([0, 1, 2, 0, 2, 3, 4, 5, 6]);
  const { bbMin, bbMax } = getBoundingBox(vertices, indices);
  const geometry = { bounds: [bbMin, bbMax] };
  const inputs = {
    geometry_source: { map_id: 'test', map_version: 'v1' },
    geometry_sha256: sha(JSON.stringify(geometry)),
    positions_sha256: sha(vertices),
    triangles_sha256: sha(indices),
    movement_links_sha256: sha('test'),
  };
  const { mesh, audit } = buildCheckedTiles(vertices, indices, config);
  const bytes = exportNavMesh(mesh);
  mesh.destroy();
  const report = { config, geometry, inputs, tile_audit: audit, detour_sha256: sha(bytes) };
  writeFileSync(join(root, 'walk-main-build.json'), JSON.stringify(report));
  writeFileSync(join(root, 'walk-main.detour'), bytes);
  function add(packed = correction) {
    return appendTriangles({ vertices: vertices.slice(), indices: indices.slice() }, { packed });
  }
  return { root, bytes, report, inputs, add };
}

test('three downward faces and erosion borders reproduce a complete bake byte for byte', (t) => {
  const { root, inputs, add, report } = fixture(t);
  const { vertices, indices } = add();
  const events = [];
  const { mesh, audit } = rebuildAffectedTiles(
    root,
    vertices,
    indices,
    config,
    correction,
    (r) => events.push(r),
    inputs
  );
  const full = buildCheckedTiles(vertices, indices, config);
  const bytes = exportNavMesh(mesh),
    reloaded = importNavMesh(bytes).navMesh;
  const query = new NavMeshQuery(reloaded);
  try {
    assert.deepEqual(bytes, exportNavMesh(full.mesh));
    assert.deepEqual(bytes, exportNavMesh(reloaded));
    assert.equal(countWalkTriangles(mesh), countWalkTriangles(reloaded));
    assert.equal(audit.with_walk, full.audit.with_walk);
    assert.equal(audit.max_polys, full.audit.max_polys);
    assert.deepEqual(audit.incremental.rebuilt, [
      [0, 0],
      [1, 0],
      [2, 1],
      [3, 1],
    ]);
    assert.equal(audit.incremental.reused, full.audit.with_walk - 4);
    assert.ok(events.some((e) => e.stage === 'tiles' && e.done === 4 && e.total === 4));
    const hit = (x) =>
      query.findNearestPoly({ x, y: 0, z: 2 }, { halfExtents: { x: 0.1, y: 0.4, z: 0.1 } }).nearestRef;
    assert.equal(hit(7.5), 0);
    assert.ok(hit(4) && hit(21));
    assert.equal(sha(readFileSync(join(root, 'walk-main.detour'))), report.detour_sha256);
  } finally {
    query.destroy();
    mesh.destroy();
    full.mesh.destroy();
    reloaded.destroy();
  }
});

test('a different configuration, source, grid, digest or incomplete tail is refused', (t) => {
  const { root, bytes, add, inputs } = fixture(t);
  const { vertices, indices } = add();
  const run = (cfg = config, source = inputs, packed = correction) =>
    rebuildAffectedTiles(root, vertices, indices, cfg, packed, null, source);
  assert.throws(() => run({ ...config, walkableHeight: 16 }), /grid configuration/);
  assert.throws(() => run(config, { ...inputs, geometry_source: { map_version: 'v2' } }), /geometry source/);
  assert.throws(() => run(config, { ...inputs, positions_sha256: sha('wrong') }), /positions_sha256/);
  assert.throws(() => run(config, inputs, correction.slice(0, -9)), /raster tail/);
  const keep = indices.at(-1);
  indices[indices.length - 1] = 0;
  assert.throws(() => run(), /correction indices/);
  indices[indices.length - 1] = keep;
  vertices[0] = -1;
  assert.throws(() => run(), /world bounds|tile configuration/);
  vertices[0] = 0;
  writeFileSync(join(root, 'walk-main.detour'), bytes.slice(1));
  assert.throws(() => run(), /parent Detour digest/);
});
test('the additive fast path cannot silently remove an occupied tile', (t) => {
  const { root, inputs, add } = fixture(t);
  const packed = Float32Array.from(cap(0.0, 0.0, 7, 7));
  const { vertices, indices } = add(packed);
  assert.throws(
    () => rebuildAffectedTiles(root, vertices, indices, config, packed, null, inputs),
    /tile occupancy at 0,0/
  );
});
