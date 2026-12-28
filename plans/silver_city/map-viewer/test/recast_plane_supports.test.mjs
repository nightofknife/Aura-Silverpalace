import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';
import { init, NavMeshQuery } from 'recast-navigation';
import { buildCheckedTiles } from '../scripts/recast-tiles.mjs';
import { planeTriangles, screenSeam } from '../scripts/recast-plane-supports.mjs';

const shape = {
  local_vertices_cm: [[50, 50, 0], [50, -50, 0], [-50, 50, 0], [-50, -50, 0]],
  triangles: [[1, 0, 2], [1, 2, 3]],
};
const transform = [[0, -13, 0, 280], [2, 0, 0, -10], [0, 0, 1, 25]];
function instance(matrix = transform) {
  return {
    profile: 'LevelBuilding', omitted_as: 'no_valid_triangle_or_convex_payload', instance: 1, count: 2,
    world_transform_3x4: matrix,
    pose_sha256: createHash('sha256').update(Float64Array.from(matrix.flat())).digest('hex'),
  };
}

test('an oriented batch placement retains the exact original top, winding and elevation', () => {
  const faces = planeTriangles(instance(), shape);
  assert.deepEqual(faces, [
    [[930, 90, 25], [-370, 90, 25], [-370, -110, 25]],
    [[930, 90, 25], [-370, -110, 25], [930, -110, 25]],
  ]);
});

test('nonblocking profiles, incomplete instances, changed poses, reversed or tilted faces are refused', () => {
  const row = instance();
  for (const changed of [
    { ...row, profile: 'BlockVehicle' }, { ...row, omitted_as: 'no_query' }, { ...row, instance: 2 },
    { ...row, pose_sha256: '' }, instance([[0, 13, 0, 280], ...transform.slice(1)]),
    instance([transform[0], transform[1], [.03, 0, 1, 25]]),
  ]) assert.throws(() => planeTriangles(changed, shape), /Invalid static support/);
});

test('a continuous supported strip can be published without widening or translating the source', () => {
  const result = screenSeam(transform, 42, ([, y, z]) => Math.abs(y + 10) > 100 && z === 25);
  assert.equal(result.gaps, result.samples);
  assert.equal(result.width_cm, 200);
  assert.equal(result.length_cm, 1300);
  assert.equal(screenSeam(transform, 42, ([, y]) => y > 0).reason, 'unverified_adjacent_floor');
  assert.equal(screenSeam(transform, 42, () => true).reason, 'no_confirmed_strip_gap');
  assert.equal(screenSeam(transform, 42, ([x, y]) => Math.abs(x - 280) > 10 || y !== -10).reason,
    'no_confirmed_strip_gap');
  assert.equal(screenSeam(transform, 10, () => false).reason, 'outside_strip_width');
});

test('native baking closes a ground seam but retains the wall and a separate upper floor', async () => {
  await init();
  const coords = [];
  const quad = (a, b, c, d) => coords.push(...a, ...b, ...c, ...a, ...c, ...d);
  const floor = (x, end, y) => quad([x, y, 0], [x, y, 13], [end, y, 13], [end, y, 0]);
  floor(0, 5.5, 0);
  floor(7.5, 13, 0);
  floor(0, 13, 4);
  quad([6.5, 0, 0], [6.5, 2, 0], [6.5, 2, 8], [6.5, 0, 8]);
  const config = { cs: .07, ch: .03, tileSize: 64, walkableHeight: 64, walkableClimb: 15,
    walkableRadius: 6, minRegionArea: 4, mergeRegionArea: 12 };
  for (const addSupport of [false, true]) {
    if (addSupport) {
      const plane = instance([[2, 0, 0, 650], [0, 13, 0, -650], [0, 0, 1, 0]]);
      for (const face of planeTriangles(plane, shape))
        for (const [x, y, z] of face) coords.push(x / 100, z / 100, -y / 100);
    }
    const { mesh } = buildCheckedTiles(Float32Array.from(coords),
      Uint32Array.from({ length: coords.length / 3 }, (_, i) => i), config);
    const query = new NavMeshQuery(mesh);
    try {
      for (const [y, z, open] of [[0, 4, false], [0, 11, addSupport], [4, 4, true]]) {
        const hit = query.findNearestPoly({ x: 2, y, z }, { halfExtents: { x: .1, y: .4, z: .1 } });
        assert.ok(hit.nearestRef);
        const ray = query.raycast(hit.nearestRef, hit.nearestPoint, { x: 11, y, z });
        assert.ok(ray.success);
        assert.equal(ray.t >= 1, open);
      }
    } finally {
      query.destroy();
      mesh.destroy();
    }
  }
});
