import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import { init, importNavMesh, NavMeshQuery } from 'recast-navigation';
import { WalkMesh, world } from '../scripts/navigation-mesh.mjs';
import { traceFailure } from '../scripts/navigation-time.mjs';

// Frozen PC tour endpoints, replayed offline with 60/50/40/50 ms ticks.
// These are two consecutive simulated feet positions and the actual portal.
const cases = [
  {
    leg: 3, from: 5826878, to: 5826812,
    p: [124821.838, 70742.355, 32110.769653320312],
    q: [124813.638, 70776.432, 32110.251],
    gate: [[124873.8525390625, 70777.0263671875, 32108.999633789062],
           [124726.85546875, 70679.0283203125, 32120.999145507812]],
  },
  {
    leg: 11, from: 6894156, to: 6894154,
    p: [107338.567, 17358.767, 32442.849731445312],
    q: [107332.782, 17368.082, 32443.575],
    gate: [[107296.8505859375, 20216.026306152344, 32819.99816894531],
           [107338.85498046875, 17339.027404785156, 32441.998291015625]],
  },
];

function fixture(row = cases[0], overrides = {}) {
  const { from, to, p, q, gate } = row;
  const rays = [];
  const query = {
    moveAlongSurface(ref, a, b) {
      return { success: true, resultPosition: b, visited: ref === from ? [from, to] : [to] };
    },
    raycast(ref, a, b) {
      rays.push([ref, a, b]);
      return { success: true, t: ref === from ? 0 : Number.MAX_VALUE, hitNormal: { x: 0, y: 0, z: 0 } };
    },
    closestPointOnPoly(ref, pos) {
      const { x, y, z } = pos;
      const point = { x: Math.fround(x), y: Math.fround(y), z: Math.fround(z) };
      return { success: true, closestPoint: point, isPointOverPoly: ref === from || x === world(q).x };
    },
    ...overrides,
  };
  const mesh = {
    query, byRef: new Map([[from, 0], [to, 1]]), entrances: new Set(),
    polys: [from, to].map((ref, i) => ({
      ref, outgoing: [{ from: i, to: 1-i, side: 0, low: 0, high: 1 }],
    })),
    portal: WalkMesh.prototype.portal,
    polygon(i) { return { surface: this.polys[i].ref, vertices_cm: i ? [...gate].reverse() : gate }; },
  };
  const guide = { ids: [0, 1], kept: [{ p }] };
  return { mesh, rays, guide, run: (closed = new Set()) => traceFailure(mesh, guide, q, closed) };
}

for (const row of cases) {
  test('tour leg ' + row.leg + ' retries only the original forward chord at a rounded portal', () => {
    const { run, rays } = fixture(row);
    assert.equal(run(), null);
    assert.deepEqual(rays, [row.from, row.to].map(ref => [ref, world(row.p), world(row.q)]));
  });
}

test('a genuine wall normal, positive hit distance, failed cast or third face cannot use the retry', () => {
  for (const change of [{ success: false }, { t: .0001 }, { t: .7 }, { hitNormal: { x: 0, y: 0, z: 1 } }]) {
    const f = fixture(), cast = f.mesh.query.raycast;
    f.mesh.query.raycast = (...args) => ({ ...cast(...args), ...change });
    assert.equal(f.run().reason, 'blocked_chord');
    assert.equal(f.rays.length, 1);
  }
  const { from, to } = cases[0];
  const extra = fixture(cases[0], {
    moveAlongSurface: (ref, a, b) => ({ success: true, resultPosition: b, visited: [from, 999, to] }),
  });
  assert.equal(extra.run().reason, 'blocked_chord');
});

test('clipped gates, endpoints, missing adjacency and a closed portal stay blocked', () => {
  for (const side of [0, 1]) {
    const f = fixture();
    f.mesh.polys[side].outgoing[0].low = .75;
    assert.equal(f.run().reason, 'blocked_chord');
    f.mesh.polys[side].outgoing.length = 0;
    assert.equal(f.run().reason, 'blocked_chord');
  }
  const row = cases[0];
  for (const gate of [[row.p, row.gate[1]], [row.p, row.p], row.gate.map(([x,y,z]) => [x, y+.03, z])])
    assert.equal(fixture({ ...row, gate }).run().reason, 'blocked_chord');
  const closed = fixture();
  assert.equal(closed.run(new Set([row.from + '>' + row.to])).reason, 'closed_portal');
  assert.equal(closed.rays.length, 0);
});

test('both start heights must agree and the destination must remain inside the neighbouring polygon', () => {
  for (const dy of [.0003, -4.11]) {
    const f = fixture(), project = f.mesh.query.closestPointOnPoly;
    f.mesh.query.closestPointOnPoly = (ref, p) => {
      const hit = project(ref, p);
      if (ref === cases[0].to) hit.closestPoint.y += dy;
      return hit;
    };
    assert.equal(f.run().reason, 'blocked_chord');
  }
  const outside = fixture(), project = outside.mesh.query.closestPointOnPoly;
  outside.mesh.query.closestPointOnPoly = (...args) => ({ ...project(...args), isPointOverPoly: false });
  assert.equal(outside.run().reason, 'blocked_chord');
  const retry = fixture(), cast = retry.mesh.query.raycast;
  retry.mesh.query.raycast = (...args) => ({ ...cast(...args), t: args[0] === cases[0].to ? .85 : 0 });
  assert.equal(retry.run().reason, 'blocked_chord');
  const escape = fixture(), move = escape.mesh.query.moveAlongSurface;
  escape.mesh.query.moveAlongSurface = (ref, a, b) =>
    ref === cases[0].from ? move(ref, a, b) : { success: true, resultPosition: b, visited: [ref, 999] };
  assert.equal(escape.run().reason, 'blocked_chord');
});

// If this exact PC snapshot is available, replay with native Detour queries.
// No full planner, motion network, client or bridge is needed.
const dir = new URL('../../data/extracted/pc-1.0.0.28/navigation-precision-v8/', import.meta.url);
const report = new URL('walk-main-build.json', dir), binary = new URL('walk-main.detour', dir);
const hasSnapshot = existsSync(report) && existsSync(binary) && JSON.parse(readFileSync(report)).detour_sha256 ===
  '26eaff46557abf270bd87ec8cac94ea7fc1f7efbac0b9acaa8993dfcddcf06d7';
test('the PC v8 Detour reproduces the two zero-length hits and confirms both forward crossings', {
  skip: !hasSnapshot,
}, async () => {
  await init();
  const { navMesh } = importNavMesh(readFileSync(binary));
  const query = new NavMeshQuery(navMesh);
  try {
    for (const row of cases) {
      const { mesh, guide, run } = fixture(row);
      mesh.query = query;
      mesh.mesh = navMesh;
      mesh.polygon = WalkMesh.prototype.polygon;
      // Read the two actual link intervals without constructing a global graph.
      for (const face of mesh.polys) {
        const { tileIndex, tilePolygonIndex } = navMesh.decodePolyId(face.ref);
        Object.assign(face, { tileIndex, polyIndex: tilePolygonIndex, region: { id: 0 }, outgoing: [] });
        const tile = navMesh.getTile(tileIndex);
        for (let i = tile.polys(tilePolygonIndex).firstLink() >>> 0; i !== 0xffffffff;) {
          const link = tile.links(i), to = mesh.byRef.get(link.ref() >>> 0);
          if (to !== undefined) {
            assert.equal(link.side(), 0xff);
            face.outgoing.push({ from: mesh.byRef.get(face.ref), to, side: link.edge(), low: 0, high: 1 });
          }
          i = link.next() >>> 0;
        }
      }
      assert.deepEqual(mesh.portal(mesh.polys[0].outgoing[0]).endpoints_cm, row.gate);
      const ray = query.raycast(row.from, world(row.p), world(row.q));
      assert.equal(ray.t, 0);
      assert.deepEqual(ray.hitNormal, { x: 0, y: 0, z: 0 });
      assert.equal(run(), null);
      assert.equal(run(new Set([row.from + '>' + row.to])).reason, 'closed_portal');
      if (row.leg === 3) {
        const outside = [124881.736, 70792.644, row.q[2]];
        const wall = query.raycast(row.to, world(row.q), world(outside));
        assert.ok(wall.t > .83 && wall.t < .85);
        assert.equal(traceFailure(mesh, { ids: [1], kept: [{ p: row.q }] }, outside, new Set()).reason, 'wall');
      } else {
        const underpass = [row.q[0], row.q[1], 32029.0283203125];
        assert.equal(traceFailure(mesh, guide, underpass, new Set()).reason, 'floor');
      }
    }
  } finally {
    query.destroy();
    navMesh.destroy();
  }
});
