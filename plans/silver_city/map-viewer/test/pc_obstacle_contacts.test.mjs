// PC .28 geometry regressions. Raw video, client and bridge are not required.
import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { init } from 'recast-navigation';
import { cm, world } from '../scripts/navigation-mesh.mjs';
import { norm as dist } from '../scripts/navigation-clearance.mjs';
import { prepare } from '../scripts/obstacle-probes.mjs';
import { destructibleAt, readDestructibles } from '../scripts/destructible-sources.mjs';

const dir = process.env.GRAYBOX_NAV_SOURCE ??
  fileURLToPath(new URL('../../data/extracted/pc-1.0.0.28/navigation-obstacles-v7/', import.meta.url));
const read = file => readFileSync(join(dir,file));
const meta = existsSync(join(dir,'navigation-index.json')) && JSON.parse(read('navigation-index.json'));
const enabled = meta?.map_version === '1.0.0.28' && meta?.tile_audit?.borders;

// Walk the real Detour surface independently of the controller and actor model.
async function openProbe() {
  await init();
  const { mesh, query } = prepare(dir);
  return {
    locate(point) {
      const hit = query.findNearestPoly(world(point), { halfExtents: { x: .1, y: .48, z: .1 } });
      assert.ok(hit.success && hit.nearestRef);
      const pos = cm(hit.nearestPoint);
      assert.ok(dist(point,pos) <= 6 && Math.abs(pos[2]-point[2]) <= 45);
      return { ref: hit.nearestRef, pos };
    },
    move(start, point) {
      const step = query.moveAlongSurface(start.ref, world(start.pos), world(point), { maxVisitedSize: 32 });
      assert.ok(step.success && step.visited.length > 0 && step.visited.length < 32);
      const ref = step.visited.at(-1);
      const height = query.getPolyHeight(ref, step.resultPosition);
      const pos = cm(height.success ? { ...step.resultPosition, y: height.height }
        : query.closestPointOnPoly(ref, step.resultPosition).closestPoint);
      assert.ok(pos.every(Number.isFinite) && Math.abs(pos[2]-start.pos[2]) <= 47);
      assert.ok(dist(pos,start.pos) <= dist(point,start.pos)+5);
      return { ref, pos, contact: dist(point,pos) > .1 };
    },
    close() { query.destroy(); mesh.destroy(); },
  };
}

test('destructible face ranges include the first face and exclude the end', () => {
  const props = [{first_triangle: 12, end_triangle: 24}, {first_triangle: 24, end_triangle: 60}];
  assert.equal(destructibleAt([], 12), null);
  assert.equal(destructibleAt(props, 11), null);
  assert.equal(destructibleAt(props, 12), props[0]);
  assert.equal(destructibleAt(props, 23), props[0]);
  assert.equal(destructibleAt(props, 24), props[1]);
  assert.equal(destructibleAt(props, 60), null);
});

test('PC curb rails stop the recorded diagonal but preserve the real opening', {
  skip: !enabled || !meta.destructibles,
}, async () => {
  const props = readDestructibles(dir, JSON.parse(read('walk-main-build.json')).geometry);
  const segment = props.find(p => p.id === 1001411045002);
  assert.equal(segment.parent, 1001411045000);
  assert.deepEqual(segment.xyz_cm, [169333.75,25219.41,32114.8]);
  assert.deepEqual(segment.rotation_deg, [0,2.25,0]);
  assert.match(segment.name, /Fence_Destruction_B/);
  const surface = await openProbe();
  function advance(a, b) {
    const steps = Math.ceil(dist(a,b)/5);
    let pos = surface.locate(a);
    for (let i=1; i<=steps && !pos.contact; i++)
      pos = surface.move(pos, a.map((v,k) => v+(b[k]-v)*i/steps));
    return pos;
  }
  try {
    assert.ok(advance([166854.16,23929.33,32113.83], [169641.41,25415.73,32123.60]).contact);
    const cross = x => advance([x,24950,32114], [x,25480,32114]);
    for (const x of [168960,169225,169400,169505,170215]) assert.ok(cross(x).contact);
    assert.ok(Math.abs(cross(169400).pos[1] - 25174.95) < 19);
    for (const x of [169610,169800,169950]) assert.ok(!cross(x).contact);
  } finally { surface.close(); }
});

test('PC main city: two measured forward contacts and a float32 tile seam', { skip: !enabled }, async () => {
  const surface = await openProbe();
  try {
    for (const [x, y, z] of [[173203.423654,40378.030411,32121.148403],
                              [172941.738122,41190.187511,32121.149117]]) {
      let pos = surface.locate([x,y-120,z]);
      for (let d = -115; d <= 110; d += 5) {
        pos = surface.move(pos,[x,y+d,z]);
        if (pos.contact) break;
      }
      assert.ok(pos.contact);
      assert.ok(Math.abs(pos.pos[1]-y) < 19, 'contact differs by more than one raster cell');
      assert.throws(()=>surface.locate([x,y+110,z]));
    }
    const begin = [55835.272216796875,119221.52099609375,33012.19177246094];
    const target = [55834.846303129016,119201.52380560478,32998.6772273137];
    const next = surface.move(surface.locate(begin),target);
    assert.ok(!next.contact && dist(next.pos,target)<.1);
  } finally { surface.close(); }
});

test('PC convex part probes are bound to this mesh revision', {
  skip: !enabled || !existsSync(join(dir,'obstacle-probes.json')),
}, () => {
  const report = JSON.parse(read('obstacle-probes.json'));
  assert.equal(report.mesh_revision,meta.mesh_revision);
  for (const group of ['flowerpot','flowerbed','tree','lamp']) {
    const stats = report.summary[group];
    assert.ok(stats.tested >= 1000);
    assert.equal(stats.current_inside,0);
  }
});

test('intact object probes cover both rail variants, cartoned goods and other props', {
  skip: !enabled || !meta.destructibles || !existsSync(join(dir,'destructible-probes.json')),
}, () => {
  const report = JSON.parse(read('destructible-probes.json'));
  assert.equal(report.mesh_revision, meta.mesh_revision);
  assert.equal(report.totals.placements, meta.destructibles.included);
  assert.equal(report.totals.current_inside, 0);
  assert.equal(report.conflicts.length, 0);
  for (const id of [1029,1030]) {
    const rail = report.summary[id];
    assert.ok(rail.placements > 500);
    assert.equal(rail.columns, 5*rail.parts);
  }
  for (const id of [1005,1006,1007,1009,1011,1025,1026,1027,1028,1049,1050,1051])
    assert.ok(report.summary[id].columns > 0);
  for (const id of [1024,2024,1043]) assert.equal(report.summary[id], undefined);
});
