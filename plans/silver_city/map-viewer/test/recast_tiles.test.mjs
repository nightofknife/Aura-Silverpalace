import assert from 'node:assert/strict';
import { test } from 'node:test';
import { init, NavMeshQuery, exportNavMesh, importNavMesh } from 'recast-navigation';
import { generateTiledNavMesh } from 'recast-navigation/generators';
import { groupTriangles, buildCheckedTiles } from '../scripts/recast-tiles.mjs';
import { fillConvexSolids, reserveLowProps } from '../scripts/recast-solids.mjs';

await init();

test('only low intact prop solids reserve step height in the raster copy', () => {
  const source = Float32Array.from([
    0,3,1, 1,3,1, 1,3.38,1,
    0,4,1, 1,4,1, 1,4.38,1,
    0,5,2, 1,5,2, 1,5.98,2,
  ]);
  const vertices = source.slice();
  const indices = Uint32Array.from([0,1,2,3,4,5,6,7,8]);
  const ranges = Uint32Array.from([0,1,1,2,2,3]);
  const props = [{ first_triangle: 1, end_triangle: 3, primitives: ['BoxElems','ConvexElems'] }];
  const config = { ch: .1, walkableClimb: 3 };
  const audit = reserveLowProps(vertices,indices,ranges,props,config);
  assert.equal(audit.lifted,1);
  assert.ok(Math.abs(vertices[16] - 4.60) < .0001);
  assert.ok(Math.abs(source[16] - 4.38) < .0001);
  for (let i=0; i<vertices.length; i++)
    if (i !== 16) assert.equal(vertices[i], source[i]);
  assert.throws(() => reserveLowProps(vertices,indices,ranges,[{ ...props[0], end_triangle: 2 }],config));
});

test('a tall solid crossing terrain has no interior floor, the same hollow mesh retains it', () => {
  const vertices = Float32Array.from([
    0,0,0, 0,0,24, 24,0,24, 24,0,0,
    7,-2,7, 7,-2,17, 17,-2,17, 17,-2,7,
    7,7,7, 7,7,17, 17,7,17, 17,7,7,
  ]);
  const indices = Uint32Array.from([0,1,2, 0,2,3, 4,6,5, 4,7,6, 8,9,10, 8,10,11,
    4,5,9, 4,9,8, 5,6,10, 5,10,9, 6,7,11, 6,11,10, 7,4,8, 7,8,11]);
  const settings = { cs: .2, ch: .1, tileSize: 48, walkableHeight: 15, walkableClimb: 3,
    walkableRadius: 2, minRegionArea: 1, mergeRegionArea: 2 };
  const filled = fillConvexSolids(vertices,indices,[2,14],settings);
  assert.equal(filled.audit.filled,1);
  assert.throws(() => fillConvexSolids(vertices,indices,[2,14,10,12],settings), /Bad primitive/);
  for (const geometry of [{vertices,indices},filled]) {
    const { mesh } = buildCheckedTiles(geometry.vertices,geometry.indices,settings);
    const q = new NavMeshQuery(mesh);
    try {
      const standing = (x,y) => Boolean(q.findNearestPoly({x,y,z:12},
        {halfExtents:{x:.1,y:.4,z:.1}}).nearestRef);
      assert.equal(standing(12,0),geometry !== filled);
      assert.ok(standing(12,7) && standing(4,0));
    } finally { q.destroy(); mesh.destroy(); }
  }
});

test('long faces and padding cross tile seams without duplicate face IDs in a tile', () => {
  const grid = { tileWidth: 4, tileHeight: 1, tcs: 10, config: { borderSize: 5, cs: .2 } };
  const vertices = [1, 0, 1, 1, 0, 3, 35, 0, 1, 20.4, 0, 4, 21, 0, 5, 21, 0, 6];
  const r = groupTriangles(vertices, [0, 1, 2, 3, 4, 5], grid, [0, 0, 0]);
  assert.deepEqual([...r.end], [1, 3, 5, 6]);
  assert.deepEqual([...r.faces], [0, 0, 3, 0, 3, 0]);
  assert.throws(() => groupTriangles(vertices, [0, 1, 10], grid, [0, 0, 0]), /Invalid triangle/);
});

test('tile bake preserves cross-seam walls, shared ground and overlapping floors', () => {
  const vertices = [], indices = [];
  function horizontal(x, y, z, w, d) {
    const a = vertices.length / 3;
    vertices.push(x, y, z, x, y, z+d, x+w, y, z+d, x+w, y, z);
    indices.push(a, a+1, a+2, a, a+2, a+3);
  }
  horizontal(0, 0, 0, 32, 16);
  horizontal(0, 5, 0, 32, 16);
  const a = vertices.length / 3;
  vertices.push(12.8, 0, 0, 12.8, 2, 0, 12.8, 2, 10, 12.8, 0, 10);
  indices.push(a, a+1, a+2, a, a+2, a+3);
  const settings = { cs: .2, ch: .1, tileSize: 32, walkableHeight: 15, walkableClimb: 3,
    walkableRadius: 2, minRegionArea: 1, mergeRegionArea: 2 };
  const reference = generateTiledNavMesh(vertices, indices, settings);
  const { mesh, audit } = buildCheckedTiles(vertices, indices, settings);
  const reloaded = importNavMesh(exportNavMesh(mesh)).navMesh;
  try {
    assert.equal(audit.with_walk, 15);
    for (const ground of [reference.navMesh, mesh, reloaded]) {
      const query = new NavMeshQuery(ground);
      try {
        for (const [y, z, blocked] of [[0, 5, true], [0, 13, false], [5, 5, false]]) {
          const from = { x: 3, y, z }, to = { x: 29, y, z };
          const nearest = query.findNearestPoly(from, { halfExtents: { x: .2, y: .5, z: .2 } });
          const sight = query.raycast(nearest.nearestRef, nearest.nearestPoint, to);
          assert.ok(sight.success);
          assert.equal(sight.t < 1, blocked);
          const route = query.computePath(from, to);
          assert.ok(route.success && Math.abs(route.path.at(-1).x - to.x) < .1);
          if (blocked) assert.ok(route.path.some(point => point.z > 10));
        }
      } finally { query.destroy(); }
    }
  } finally {
    reloaded.destroy();
    mesh.destroy();
    reference.navMesh.destroy();
  }
});
