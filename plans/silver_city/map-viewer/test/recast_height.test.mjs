import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { init, exportNavMesh, importNavMesh, getNavMeshPositionsAndIndices, NavMeshQuery } from 'recast-navigation';
import { bakeConfig, buildCheckedTiles, countWalkTriangles, tileCapacity } from '../scripts/recast-tiles.mjs';

await init();

const fine = {
  agent: { height_m: 1.92, radius_m: .42, max_step_m: .45, slope_degrees: 44 },
  cellSize: .07, cellHeight: .03, tileSize: 720, maxEdgeLen: 32,
  detailSampleDist: 6, detailSampleMaxError: 1, minRegionArea: 4, mergeRegionArea: 12,
  maxSimplificationError: 1.3,
};

test('the PC profile uses 64, 6 and 15 voxels and old settings keep their original defaults', () => {
  const c = bakeConfig(fine);
  assert.deepEqual([c.walkableHeight,c.walkableRadius,c.walkableClimb,c.tileSize,c.maxEdgeLen], [64,6,15,720,32]);
  const old = bakeConfig(JSON.parse(readFileSync(new URL('../../reproduction/agent-settings.json', import.meta.url))));
  assert.deepEqual([old.walkableHeight,old.walkableRadius,old.walkableClimb,old.tileSize,old.maxEdgeLen],
    [15,2,3,192,12]);
  assert.equal(bakeConfig({ ...fine, agent: { ...fine.agent, max_step_m: .44 } }).walkableClimb,14);
  assert.throws(() => bakeConfig({ ...fine, cellHeight: .001 }), /compact heightfield/);
  assert.throws(() => bakeConfig({ ...fine, tileSize: 32.5 }), /settings/);
});

test('Detour shares the 22-bit budget and identifies both the dense and overflowing tiles', () => {
  const grid = { maxTiles:8192, maxPolysPerTile:512 };
  const peak = { x:24, y:40, polys:1413 }, current = { x:34, y:14 };
  assert.deepEqual(tileCapacity(grid,2018,peak,current), { maxTiles:2048, maxPolys:2048 });
  assert.throws(() => tileCapacity(grid,2049,peak,current),
    /capacity exceeded .*"tile":\{"x":34,"y":14\}.*"peak":\{"x":24,"y":40,"polys":1413\}/);
});

function geometry() {
  // A distant non-walkable fragment below a real floor triggers 13-bit overflow.
  const vertices = [1,-1.16,1, 1.1,-1.16,1, 1,-1.16,1.1];
  const indices = [0,1,2];
  for (const y of [330.25,335.35]) {
    const v = vertices.length/3;
    vertices.push(0,y,0, 0,y,6, 16,y,6, 16,y,0);
    indices.push(v,v+1,v+2,v,v+2,v+3);
  }
  return { vertices: Float32Array.from(vertices), indices: Uint32Array.from(indices) };
}

test('a deep fragment neither flattens the city nor moves its two floors at a tile seam', () => {
  const { vertices, indices } = geometry();
  const original = vertices.slice(), reports = [];
  const { mesh, audit } = buildCheckedTiles(vertices, indices, bakeConfig({ ...fine, tileSize:64 }),
    report => reports.push(report));
  const reloaded = importNavMesh(exportNavMesh(mesh)).navMesh;
  try {
    assert.equal(audit.vertical.mode, 'tile');
    assert.ok(audit.vertical.global_cells > 8191 && audit.vertical.max_cells < 8191);
    assert.equal(audit.vertical.split.length, 1);
    assert.equal(audit.vertical.empty_bands, 1);
    assert.deepEqual(vertices, original);
    assert.equal(reports.at(-2).done, audit.with_input);
    for (const m of [mesh,reloaded]) {
      assert.equal(countWalkTriangles(m),getNavMeshPositionsAndIndices(m)[1].length/3);
      const q = new NavMeshQuery(m);
      try {
        for (const y of [330.25,335.35]) {
          const start = { x:1, y, z:3 }, end = { x:15, y, z:3 };
          const route = q.computePath(start,end);
          assert.ok(route.success && route.path.length >= 2);
          assert.ok(route.path.every(p => Math.abs(p.y-y) < .031));
          assert.ok(Math.abs(route.path.at(-1).x-end.x) < .01);
        }
      } finally { q.destroy(); }
    }
  } finally { reloaded.destroy(); mesh.destroy(); }
});

test('an unsupported vertical split cannot discard a real floor or slice a continuous triangle', () => {
  const opts = bakeConfig({ ...fine, tileSize:64 });
  const { vertices, indices } = geometry();
  vertices.fill(0,0,9);
  for (const i of [3,4,5,6]) vertices[3*i+1] = -1;
  assert.throws(() => buildCheckedTiles(vertices,indices.slice(3),opts),
    /Multiple walkable Recast height bands at tile 0,0/);
  assert.throws(() => buildCheckedTiles(vertices,[3,4,9],opts),/No safe Recast height split at tile 0,0/);
});

test('a cross-tile stair obeys the configured climb after quantization', () => {
  // One vertical cell of separation from either limit avoids a phase-dependent test.
  for (const [rise, maxStep, pass] of [[.42,.45,true],[.42,.36,false],[.51,.45,false]]) {
    const c = bakeConfig({ ...fine, tileSize:64, agent:{ ...fine.agent, max_step_m:maxStep } });
    const edge = 64*c.cs, y = 330.25, h = y+rise;
    const vertices = Float32Array.from([
      0,y,0, 0,y,4, edge,y,4, edge,y,0,
      edge,h,0, edge,h,4, 2*edge,h,4, 2*edge,h,0,
      1,-1.16,1, 1.1,-1.16,1, 1,-1.16,1.1,
    ]);
    const indices = Uint32Array.from([0,1,2, 0,2,3, 4,5,6, 4,6,7, 8,9,10, 3,2,5, 3,5,4]);
    const { mesh } = buildCheckedTiles(vertices,indices,c);
    const q = new NavMeshQuery(mesh);
    try {
      const from = { x:1, y, z:2 }, to = { x:8, y:h, z:2 };
      const origin = q.findNearestPoly(from, { halfExtents: { x:.2, y:.5, z:.2 } });
      const ray = q.raycast(origin.nearestRef,origin.nearestPoint,to);
      const route = q.computePath(from,to);
      // Detour can successfully return a partial path ending at the blocked edge.
      assert.equal(ray.success && ray.t >= 1,pass);
      assert.equal(route.success && Math.abs(route.path.at(-1).x-to.x) < .01,pass);
    } finally { q.destroy(); mesh.destroy(); }
  }
});

test('the CLI records source version, grid, binary digest, and absolute world anchors', () => {
  const dir = mkdtempSync(join(tmpdir(),'silver-recast-'));
  const put = (name,value) => writeFileSync(join(dir,name), ArrayBuffer.isView(value) ? value : JSON.stringify(value));
  const get = name => JSON.parse(readFileSync(join(dir,name)));
  const source = { map_version: 'test-grid' };
  const { vertices,indices } = geometry();
  try {
    put('settings.json', { ...fine, geometry_source:source });
    put('geometry-info.json', { vertices:vertices.length/3, triangles:indices.length/3 });
    put('positions.f32', vertices);
    put('triangle-indices.u32', indices);
    put('movement-links.json', { nodes:[{ id:'a', xyz_cm:[800,-300,33025] }], links:[] });
    const exe = fileURLToPath(new URL('../scripts/build-recast.mjs',import.meta.url));
    const cli = spawnSync(process.execPath,[exe], { encoding:'utf8', env: { ...process.env, GRAYBOX_RECAST_PROGRESS:'1',
      GRAYBOX_RECAST_STAGE:dir, GRAYBOX_NAV_SOURCE:dir, GRAYBOX_AGENT_SETTINGS:join(dir,'settings.json') } });
    assert.equal(cli.status,0,cli.stderr);
    const events = cli.stderr.trim().split(/\r?\n/).map(line => JSON.parse(line));
    assert.equal(events.at(-1).stage,'done');
    assert.ok(events.some(event => event.stage === 'tiles' && event.done === 1));
    const report = get('walk-main-build.json');
    assert.deepEqual(report.config, bakeConfig(fine));
    assert.deepEqual(report.inputs.geometry_source,source);
    assert.equal(report.navmesh_vertices,report.navmesh_triangles*3);
    assert.equal(report.detour_sha256,createHash('sha256').update(readFileSync(join(dir,'walk-main.detour'))).digest('hex'));
    const anchor = get('movement-walk-anchors.json').nodes[0];
    assert.ok(anchor.offset_cm < 3.1 && Math.abs(anchor.xyz_cm[2]-33025) < 3.1);
  } finally { rmSync(dir,{ recursive:true, force:true }); }
});
