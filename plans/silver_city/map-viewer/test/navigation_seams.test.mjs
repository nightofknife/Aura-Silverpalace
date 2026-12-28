import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { init, importNavMesh, exportNavMesh, NavMeshQuery, Raw } from 'recast-navigation';
import { generateTiledNavMesh } from 'recast-navigation/generators';
import { loadMesh } from '../scripts/navigation-mesh.mjs';
import { filterCrossFloorSeams } from '../scripts/navigation-seams.mjs';

await init();

// A stacked seam with one spurious link in both directions. The middle
// detail point can disagree with the linear height of the coarse endpoints.
function fixture(
  upper = [2.5, 3, 2.5],
  { missing = false, clipped = false, partial = false, offset = 0 } = {}
) {
  const tiles = [];
  const end = 0xffffffff;
  function create(ref, heights, right, from) {
    const reverse = right ? [...heights].reverse() : heights;
    const z = (i) => (right ? 1 - i : i);
    const pts = [
      [0, reverse[0], z(0)],
      [0, reverse[2], z(1)],
      [right ? 1 : -1, 0, z(0.5)],
    ];
    const extra = [0, reverse[1], z(0.5)];
    const detail = [0, 3, 2, 1, 3, 1, 2, 1];
    if (partial && ref === 2) detail[3] = 0;
    let first = from.length ? 0 : end,
      free = end;
    const edge = from.map((to, i) => {
      let next = i + 1 < from.length ? i + 1 : end;
      return {
        ref: () => to,
        next: () => next,
        edge: () => 0,
        side: () => (right ? 4 : 0),
        bmin: () => (clipped && ref === 3 ? 5 : 0),
        bmax: () => 255,
        raw: { set_next: (n) => (next = n) },
      };
    });
    const poly = {
      verts: (i) => i,
      vertCount: () => 3,
      firstLink: () => first,
      flags: () => 1,
      getType: () => 0,
      raw: { set_firstLink: (n) => (first = n) },
    };
    tiles.push({
      ref,
      verts: (i) => pts[Math.floor(i / 3)][i % 3],
      detailMeshes: () => ({ vertBase: () => 0, triBase: () => 0, vertCount: () => 1, triCount: () => 2 }),
      detailTris: (i) => detail[i],
      detailVerts: (i) => extra[i],
      header: () => ({ polyCount: () => 1, maxLinkCount: () => edge.length }),
      polys: () => poly,
      links: (i) => edge[i],
      linksFreeList: () => free,
      raw: {
        get_polys: () => ({ get_vertCount: poly.vertCount, get_neis: () => 0x8000 }),
        set_linksFreeList: (n) => (free = n),
      },
    });
  }
  create(1, [0, 0, 0], false, [2, 3]);
  create(2, upper, true, missing ? [1] : [4, 1]);
  create(3, [0, offset, 0], true, [1]);
  create(4, upper, false, [2]);
  return {
    getTileAndPolyByRef(ref) {
      const tile = tiles[ref - 1];
      return { tile, poly: tile.polys(), success: true };
    },
    getPolyRefBase: (t) => t.ref,
    getMaxTiles: () => tiles.length,
    getTile: (i) => tiles[i],
  };
}
test('only the proven cross-floor pair is removed and every slot stays accounted for', () => {
  const mesh = fixture();
  assert.deepEqual(filterCrossFloorSeams(mesh), { candidate_pairs: 1, removed_pairs: 1, modified_tiles: 2 });
  for (const [i, to, free] of [
    [0, 3, 0],
    [1, 4, 1],
  ]) {
    const tile = mesh.getTile(i),
      index = tile.polys().firstLink();
    assert.equal(tile.links(index).ref(), to);
    assert.equal(tile.links(index).next(), 0xffffffff);
    assert.equal(tile.linksFreeList(), free);
    assert.equal(tile.links(free).next(), 0xffffffff);
  }
  assert.equal(filterCrossFloorSeams(mesh).removed_pairs, 0);
});
test('preserve any local crossing, insufficient separation or missing reciprocal evidence', () => {
  for (const [upper, opts] of [
    [[0.4, 3, 3]],
    [[3, 0.45, 3]],
    [[3, -3, 3]],
    [[3, 1.92, 3]],
    [[1, 1, 1]],
    [undefined, { missing: true }],
    [undefined, { clipped: true }],
    [undefined, { partial: true }],
    [undefined, { offset: 0.5 }],
  ]) {
    const mesh = fixture(upper, opts);
    assert.equal(filterCrossFloorSeams(mesh).removed_pairs, 0);
    assert.equal(mesh.getTile(0).links(0).ref(), 2);
    assert.equal(mesh.getTile(0).polys().firstLink(), 0);
    assert.equal(mesh.getTile(0).linksFreeList(), 0xffffffff);
  }
});

test('only revision 3 or newer with the measured PC capsule scans for false adjacency', async (t) => {
  const built = generateTiledNavMesh(
    [0, 0, 0, 0, 0, 8, 8, 0, 8, 8, 0, 0], [0, 1, 2, 0, 2, 3],
    { cs: .2, ch: .1, tileSize: 32, walkableHeight: 15, walkableClimb: 3, walkableRadius: 2 }
  );
  assert.ok(built.success);
  const bytes = exportNavMesh(built.navMesh);
  built.navMesh.destroy();
  const root = mkdtempSync(join(tmpdir(), 'silver-seam-'));
  const scan = t.mock.method(Raw.Module.dtPoly.prototype, 'get_neis');
  try {
    const anchors = JSON.stringify({ nodes: [], links: [] });
    writeFileSync(join(root, 'walk-main.detour'), bytes);
    writeFileSync(join(root, 'navigation-anchors.json'), anchors);
    const digest = createHash('sha256').update('test').update(bytes).update(anchors).digest('hex');
    const pc = { height_m: 1.92, radius_m: .42, max_step_m: .45 };
    for (const [revision, agent, enabled] of [
      [undefined, pc, false], [2, pc, false], [3, { ...pc, height_m: 1.50 }, false],
      [3, { ...pc, max_step_m: .42 }, false], [3, pc, true], [4, pc, true],
    ]) {
      writeFileSync(join(root, 'navigation-index.json'), JSON.stringify({
        map_id: 'SP_OW_Main', map_version: 'test', mesh_revision: digest, stable_path_revision: revision, agent,
      }));
      const before = scan.mock.callCount();
      const mesh = await loadMesh(root);
      try {
        assert.equal(scan.mock.callCount() > before, enabled);
        assert.ok(mesh.locate([200, -200, 0]).status === 'ok');
      } finally {
        mesh.close();
      }
    }
  } finally {
    scan.mock.restore();
    rmSync(root, { recursive: true, force: true });
  }
});

const base = fileURLToPath(
  new URL('../../data/extracted/pc-1.0.0.28/navigation-precision-v8/walk-main.detour', import.meta.url)
);
test(
  'v8 base import keeps the original bytes and corrects the observed false seam',
  { skip: !existsSync(base) },
  (t) => {
    const bytes = readFileSync(base);
    const sha = () => createHash('sha256').update(bytes).digest('hex');
    const expected = '26eaff46557abf270bd87ec8cac94ea7fc1f7efbac0b9acaa8993dfcddcf06d7';
    if (sha() !== expected) {
      t.skip('Different PC geometry revision');
      return;
    }
    const { navMesh } = importNavMesh(bytes);
    const q = new NavMeshQuery(navMesh);
    const start = { x: 1022.9864501953125, y: 348.2099914550781, z: -2007.265380859375 };
    const end = { x: 1022.99462890625, y: 348.2099914550781, z: -2007.267333984375 };
    const move = (ref, a, b) => q.moveAlongSurface(ref, a, b, { maxVisitedSize: 32 }).visited.at(-1);
    try {
      assert.equal(move(4305089, start, end), 4307141);
      const before = performance.now();
      const result = filterCrossFloorSeams(navMesh, bytes);
      t.diagnostic('Cold seam scan, proof and removal in ms ' + Math.round(performance.now() - before));
      assert.equal(result.removed_pairs, 45);
      assert.equal(result.modified_tiles, 35);
      assert.equal(result.candidate_pairs, 97);
      assert.equal(move(4305089, start, end), 4307091);
      assert.equal(move(4307091, end, start), 4305089);
      const edge = navMesh.getTileAndPolyByRef(4305089);
      const links = [];
      for (let i = edge.poly.firstLink() >>> 0; i !== 0xffffffff;) {
        const link = edge.tile.links(i);
        links.push(link.ref());
        i = link.next() >>> 0;
      }
      assert.ok(links.includes(4307091) && !links.includes(4307141));
      // No remaining proof even with a full API scan and no file hint.
      assert.equal(filterCrossFloorSeams(navMesh).removed_pairs, 0);
      assert.equal(sha(), expected);
    } finally {
      q.destroy();
      navMesh.destroy();
    }
  }
);
