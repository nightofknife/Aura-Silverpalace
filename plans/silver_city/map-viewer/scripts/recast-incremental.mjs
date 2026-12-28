// Incremental PC Recast bake for strictly additive, unindexed correction
// triangles. The caller verifies the parent barrier and support manifests.
// Detour data is copied from an immutable MSET export, never from a live mesh.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { buildCheckedTiles, groupTriangles } from './recast-tiles.mjs';

const sha = (bytes) => createHash('sha256').update(bytes).digest('hex');
function requireMatch(ok, reason) {
  if (!ok) throw Error('Incompatible incremental Recast input: ' + reason);
}

function readTiles(bytes, grid, config, expected) {
  const u32 = (i) => bytes.readUInt32LE(i);
  const f32 = (i) => bytes.readFloatLE(i);
  requireMatch(bytes.length >= 40 && u32(0) === 0x4d534554 && u32(4) === 1, 'expected MSET v1');
  const count = u32(8),
    maxTiles = u32(32),
    maxPolys = u32(36);
  const { orig, tcs, tileWidth: w, tileHeight: h } = grid;
  requireMatch(
    count === expected.with_walk &&
      maxTiles === expected.maxTiles &&
      maxPolys === expected.maxPolys &&
      count <= maxTiles &&
      maxTiles * maxPolys === 2 ** 22,
    'tile capacity'
  );
  requireMatch(
    f32(12) === orig.x &&
      f32(16) === orig.y &&
      f32(20) === orig.z &&
      f32(24) === Math.fround(tcs) &&
      f32(28) === Math.fround(tcs),
    'grid origin or stride'
  );
  const tiles = new Map();
  let prev = -1,
    p = 40;
  for (let i = 0; i < count; i++) {
    requireMatch(p + 108 <= bytes.length, 'truncated tile header');
    const ref = u32(p),
      length = u32(p + 4),
      start = p + 8;
    p = start + length;
    requireMatch(p <= bytes.length && u32(start) === 0x444e4156 && u32(start + 4) === 7, 'Detour v7 tile data');
    const x = u32(start + 8),
      y = u32(start + 12),
      id = y * w + x,
      polys = u32(start + 24);
    requireMatch(
      x < w && y < h && id > prev && u32(start + 16) === 0 && ref === (maxTiles + i) * maxPolys,
      'tile order, layer or reference at ' + x + ',' + y
    );
    // PC exports contain only ordinary ground polygons (six vertex slots).
    const size =
      100 +
      12 * u32(start + 28) +
      32 * polys +
      12 * u32(start + 32) +
      12 * u32(start + 36) +
      12 * u32(start + 40) +
      4 * u32(start + 44) +
      16 * u32(start + 48);
    requireMatch(
      size === length && polys > 0 && polys <= maxPolys && u32(start + 52) === 0,
      'tile byte layout at ' + x + ',' + y
    );
    requireMatch(
      f32(start + 72) === Math.fround(orig.x + x * tcs) &&
        f32(start + 80) === Math.fround(orig.z + y * tcs) &&
        f32(start + 84) === Math.fround(orig.x + (x + 1) * tcs) &&
        f32(start + 92) === Math.fround(orig.z + (y + 1) * tcs),
      'unsnapped tile bounds at ' + x + ',' + y
    );
    requireMatch(
      Math.abs(f32(start + 60) - config.walkableHeight * config.ch) < 1e-5 &&
        Math.abs(f32(start + 64) - config.walkableRadius * config.cs) < 1e-5 &&
        Math.abs(f32(start + 68) - config.walkableClimb * config.ch) < 1e-5,
      'capsule at ' + x + ',' + y
    );
    tiles.set(id, { x, y, ref, polys, bytes: bytes.subarray(start, p) });
    prev = id;
  }
  requireMatch(p === bytes.length, 'unexpected data after last tile');
  return { tiles, maxTiles, maxPolys };
}

// Reindex only this tile's vertices for the WASM input. Keep the original
// face order, exact Float32 coordinates, and all erosion-border triangles.
function compact(vertices, indices) {
  const map = new Map(),
    points = new Float32Array(3 * indices.length);
  for (let i = 0; i < indices.length; i++) {
    const id = indices[i];
    let local = map.get(id);
    if (local === undefined) {
      local = map.size;
      map.set(id, local);
      points[3 * local] = vertices[3 * id];
      points[3 * local + 1] = vertices[3 * id + 1];
      points[3 * local + 2] = vertices[3 * id + 2];
    }
    indices[i] = local;
  }
  return points.subarray(0, 3 * map.size);
}

export function rebuildAffectedTiles(root, vertices, indices, config, packed, progress, expectedInputs) {
  const parent = JSON.parse(readFileSync(join(root, 'walk-main-build.json'), 'utf8'));
  requireMatch(isDeepStrictEqual(parent.config, config), 'grid configuration');
  requireMatch(
    isDeepStrictEqual(parent.inputs?.geometry_source, expectedInputs?.geometry_source),
    'geometry source'
  );
  for (const key of ['geometry_sha256', 'positions_sha256', 'triangles_sha256', 'movement_links_sha256']) {
    const wanted = expectedInputs?.[key];
    requireMatch(
      typeof wanted === 'string' && /^[a-f0-9]{64}$/.test(wanted) && parent.inputs?.[key] === wanted,
      key
    );
  }
  requireMatch(
    packed instanceof Float32Array &&
      packed.length > 0 &&
      packed.length % 9 === 0 &&
      packed.length <= vertices.length &&
      packed.length / 3 <= indices.length,
    'expected triangle additions'
  );
  const first = vertices.length - packed.length;
  for (let i = 0; i < packed.length; i++)
    requireMatch(
      Number.isFinite(packed[i]) && packed[i] === vertices[first + i],
      'correction vertices not at raster tail'
    );
  const offset = indices.length - packed.length / 3;
  for (let i = 0; i < packed.length / 3; i++)
    requireMatch(indices[offset + i] === first / 3 + i, 'correction indices not at raster tail');

  return buildCheckedTiles(vertices, indices, config, progress, (grid, min, max, audit) => {
    const previous = parent.tile_audit;
    requireMatch(
      previous.columns === grid.tileWidth &&
        previous.rows === grid.tileHeight &&
        previous.tile_width_m === grid.tcs &&
        previous.border_cells === grid.config.borderSize &&
        previous.vertical?.mode === audit.vertical.mode,
      'tile configuration'
    );
    requireMatch(
      isDeepStrictEqual(
        parent.geometry.bounds.map((p) => p.map(Math.fround)),
        [min, max]
      ),
      'world bounds'
    );
    const binary = readFileSync(join(root, 'walk-main.detour'));
    requireMatch(sha(binary) === parent.detour_sha256, 'parent Detour digest');
    const reuse = readTiles(binary, grid, config, previous);
    const triangles = Uint32Array.from({ length: packed.length / 3 }, (_, i) => i);
    const { end } = groupTriangles(packed, triangles, grid, min);
    const changed = new Set();
    for (let id = 0; id < end.length; id++) if (end[id] > (end[id - 1] ?? 0)) changed.add(id);
    const replaced = [...changed].map((id) => [id % grid.tileWidth, Math.floor(id / grid.tileWidth)]);
    audit.incremental = {
      parent_detour_sha256: parent.detour_sha256,
      added_sha256: sha(packed),
      triangles: packed.length / 9,
      rebuilt: replaced,
      reused: reuse.tiles.size - [...changed].filter((id) => reuse.tiles.has(id)).length,
      padding_m: grid.config.borderSize * grid.config.cs + 0.002,
      diagnostics_scope: 'Warnings, vertical bands and border adjustments refer to the rebuilt tiles.',
    };
    return { ...reuse, changed, compact };
  });
}
