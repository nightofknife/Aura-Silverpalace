import assert from 'node:assert/strict';
import { test } from 'node:test';
import { existsSync, readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { init, importNavMesh, NavMeshQuery } from 'recast-navigation';
import { WalkMesh, world } from '../scripts/navigation-mesh.mjs';
import { traceFailure } from '../scripts/navigation-time.mjs';

function fixture() {
  const refs = [17, 24, 31, 38];
  const polys = refs.map((ref) => ({ ref, outgoing: [] }));
  for (let a = 0; a < 3; a++) {
    for (const [from, to] of [[a, a + 1], [a + 1, a]]) {
      polys[from].outgoing.push({ to, endpoints_cm: [[20 * a, -65, 0], [20 * a, 65, 0]] });
    }
  }
  const mesh = {
    byRef: new Map(refs.map((ref, i) => [ref, i])),
    polys,
    portal: (e) => e,
    query: {
      raycast: (ref) => ({ success: true, t: ref === refs[0] ? 0 : 2, hitNormal: { x: 0, y: 0, z: 0 } }),
      moveAlongSurface: (ref, p, q) => ({ success: true, resultPosition: q, visited: refs.slice(refs.indexOf(ref)) }),
      closestPointOnPoly: (ref, p) => ({ success: true, closestPoint: { ...p }, isPointOverPoly: true }),
    },
  };
  const run = (closed = new Set()) => traceFailure(mesh, null, [60, 0, 0], closed, {
    p: [0, 0, 0], ref: refs[0], heights: [],
  });
  return { mesh, run };
}

test('a shared start and the complete matching sequence of open boundaries allow a straight crossing', () => {
  const { run } = fixture();
  assert.equal(run(), null);
  for (const key of ['17>24', '24>31', '31>38'])
    assert.equal(run(new Set([key])).reason, 'closed_portal');
});

test('mismatched or corner cut boundaries, floor discontinuities and movement slides fail closed', () => {
  for (const change of [
    m => m.polys[2].outgoing.shift(),
    m => { m.polys[2].outgoing[0].endpoints_cm[0][1] = 4; },
    m => { m.polys[1].outgoing[1].endpoints_cm[0][1] = 0; },
    m => { for (const e of [m.polys[2].outgoing[1], m.polys[3].outgoing[0]])
      for (const p of e.endpoints_cm) p[0] = 5; },
    m => {
      const project = m.query.closestPointOnPoly;
      m.query.closestPointOnPoly = (ref, p) => {
        const result = project(ref, p);
        if (ref === 31) result.closestPoint.y += .05;
        return result;
      };
    },
    m => {
      const move = m.query.moveAlongSurface;
      m.query.moveAlongSurface = (ref, p, q) => {
        const result = move(ref, p, q);
        if (ref === 24) result.visited.splice(1, 1);
        return result;
      };
    },
  ]) {
    const { mesh, run } = fixture();
    change(mesh);
    assert.equal(run().reason, 'blocked_chord');
  }
});

// Read only the native links along the tested chain, without constructing a world graph.
function assemble(navMesh, query, refs) {
  const byRef = new Map(refs.map((ref, i) => [ref, i]));
  const polys = refs.map((ref, index) => {
    const { tileIndex, tilePolygonIndex: polyIndex } = navMesh.decodePolyId(ref);
    const tile = navMesh.getTile(tileIndex), poly = tile.polys(polyIndex);
    const outgoing = [];
    for (let j = poly.firstLink() >>> 0; j !== 0xffffffff;) {
      const e = tile.links(j), out = e.ref() >>> 0;
      if (byRef.has(out)) outgoing.push({
        id: ref + '>' + out, from: index, to: byRef.get(out), side: e.edge(),
        low: e.side() === 0xff ? 0 : e.bmin() / 255,
        high: e.side() === 0xff ? 1 : e.bmax() / 255,
      });
      j = e.next() >>> 0;
    }
    return { ref, index, tileIndex, polyIndex, region: { id: 0 }, outgoing };
  });
  return {
    byRef, mesh: navMesh, query, polys, entrances: new Set(),
    portal: WalkMesh.prototype.portal, polygon: WalkMesh.prototype.polygon,
  };
}

const binary = new URL('../../data/extracted/pc-1.0.0.28/navigation-walk-v8/walk-main.detour', import.meta.url);
const snapshot = 'c3c1214f6868d2f997ddaa0013fc68de8feaca0060609d444ae7f53a9ba2bebe';
test('PC v8 recorded 40.94 cm chord crosses three surfaces despite a zero-length Detour hit', {
  skip: !existsSync(binary),
}, async (t) => {
  const data = readFileSync(binary);
  if (createHash('sha256').update(data).digest('hex') !== snapshot) return t.skip('different PC snapshot');
  await init();
  const { navMesh } = importNavMesh(data);
  const query = new NavMeshQuery(navMesh);
  try {
    const p = [164610.1318359375, 31791.415405273438, 32123.9990234375];
    const q = [164580.237141, 31763.449949, 32124.015041];
    const ref = 6690958;
    const { visited } = query.moveAlongSurface(ref, world(p), world(q), { maxVisitedSize: 32 });
    assert.deepEqual(visited, [ref, 6690959, 6690965]);
    const mesh = assemble(navMesh, query, visited);
    const ray = query.raycast(ref, world(p), world(q));
    assert.equal(ray.t, 0);
    assert.deepEqual(ray.hitNormal, { x: 0, y: 0, z: 0 });
    assert.equal(traceFailure(mesh, null, q, new Set(), { p, ref, heights: [] }), null);
    assert.equal(traceFailure(mesh, null, q, new Set(['6690959>6690965']), { p, ref }).reason, 'closed_portal');
  } finally {
    query.destroy();
    navMesh.destroy();
  }
});
