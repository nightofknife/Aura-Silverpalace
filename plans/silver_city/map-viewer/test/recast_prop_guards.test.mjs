import assert from 'node:assert/strict';
import test from 'node:test';
import { propCap } from '../scripts/recast-prop-guards.mjs';

// A recessed 0.4 m wide box centred on world (100, 200) cm, and a distinct
// flat support through the centre. Its upper surface can be varied independently.
function fixture(top = 0.6) {
  const vertices = new Float32Array([
    0.8,
    -0.25,
    -2.2,
    1.2,
    -0.25,
    -2.2,
    1.2,
    -0.25,
    -1.8,
    0.8,
    -0.25,
    -1.8,
    0.8,
    top,
    -2.2,
    1.2,
    top,
    -2.2,
    1.2,
    top,
    -1.8,
    0.8,
    top,
    -1.8,
    0,
    0,
    -3,
    1,
    0,
    -1,
    2,
    0,
    -3,
  ]);
  const indices = new Uint32Array([
    0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6, 0, 4, 5, 0, 5, 1, 1, 5, 6, 1, 6, 2, 2, 6, 7, 2, 7, 3, 3, 7, 4, 3, 4, 0, 8,
    9, 10,
  ]);
  const row = {
    placement: 5,
    solid_index: 0,
    first: 0,
    end: 12,
    profile: 'LevelBuilding',
    center_xy_cm: [100, 200],
    low_cm: -25,
    high_cm: 100 * top,
    feet_cm: [100, 200, 2],
    support: { triangle: 12, xyz_cm: [100, 200, 0] },
  };
  const build = (overrides = {}) =>
    propCap({ ...row, ...overrides }, vertices, indices, new Uint32Array([0, 12]), {
      cs: 0.07,
      ch: 0.03,
      walkableClimb: 15,
    });
  return { build, vertices, indices };
}

test('caps are downward only, stay on the original primitive and expand radially by one cell', () => {
  const { build, vertices, indices } = fixture();
  const oldVertices = vertices.slice(),
    oldIndices = indices.slice();
  const { data, summary } = build();
  assert.equal(summary.triangles, 4);
  assert.equal(summary.support, 12);
  for (let i = 0; i < data.length; i += 9) {
    const [x, y, z, u, v, w, p, q, r] = data.slice(i, i + 9);
    assert.ok(Math.abs(x - 1) < 1e-6 && Math.abs(z + 2) < 1e-6);
    assert.ok(Math.abs(y - 0.6) < 1e-6 && v === y && q === y);
    assert.ok(Math.abs(Math.hypot(u - x, w - z) - Math.SQRT2 * 0.2 - 0.07) < 1e-6);
    assert.ok((w - z) * (p - x) - (u - x) * (r - z) < 0);
  }
  assert.deepEqual(vertices, oldVertices);
  assert.deepEqual(indices, oldIndices);
});

test('reject stale, non-blocking and unrelated supports', () => {
  const { build, indices, vertices } = fixture();
  assert.throws(() => build({ first: 1 }), /incomplete convex/);
  assert.throws(() => build({ profile: 'BlockVehicle' }), /non-blocking/);
  assert.throws(() => build({ center_xy_cm: [100, -200] }), /column mismatch/);
  assert.throws(() => build({ feet_cm: [100, 200, 20] }), /misplaced support/);
  assert.throws(() => build({ support: null }), /support location/);
  assert.throws(() => build({ support: { triangle: 12, xyz_cm: [100, 201, 0] } }), /support location/);
  assert.throws(() => build({ support: { triangle: 1, xyz_cm: [100, 200, 0] } }), /self support/);
  assert.throws(() => build({ support: { triangle: 13, xyz_cm: [100, 200, 0] } }), /support face/);
  indices.set([8, 10, 9], 36);
  assert.throws(() => build(), /support normal/);
  indices.set([8, 9, 10], 36);
  for (let i = 24; i < vertices.length; i += 3) vertices[i] += 10;
  assert.throws(() => build(), /outside support triangle/);
});

test('intact destructibles use their own overlap band, leaving low ordinary steps alone', () => {
  const { build } = fixture(0.31);
  assert.throws(() => build(), /no overlap/);
  const { summary } = build({ template: 1011, profile: 'LevelLargeDecoration' });
  assert.equal(summary.height_cm, 54);
  assert.throws(() => fixture(0.18).build({ template: 1011 }), /no overlap/);
});
