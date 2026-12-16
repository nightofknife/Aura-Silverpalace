// Bake dense PC maps with a single global grid and bounded per-tile triangle input.
import {
  Detour, NavMesh, NavMeshParams, Raw, RecastBuildContext, RecastChunkyTriMesh, TrianglesArray,
  VerticesArray, freeCompactHeightfield, freeContourSet, freeHeightfield, freePolyMesh,
  freePolyMeshDetail, statusFailed, statusToReadableString,
} from 'recast-navigation';
import {
  buildTiledNavMeshRcConfig, generateTileNavMeshData, getBoundingBox, tiledNavMeshGeneratorConfigDefaults,
} from 'recast-navigation/generators';

// Recast computes each side of a tile border from a different local origin.
// One float32 unit of open space can make moveAlongSurface choose a distant
// edge when a target lies exactly between adjacent faces. Use a single
// rounding of the shared grid coordinate, keeping floor heights unchanged.
export function alignTileBorders(mesh, origin, stride) {
  let adjusted = 0, maxChange = 0;
  for (let i = 0; i < mesh.getMaxTiles(); i++) {
    const tile = mesh.getTile(i), header = tile.header();
    if (!header) continue;
    for (const axis of [0, 2]) {
      const index = axis === 0 ? header.x() : header.y();
      const start = axis === 0 ? origin.x : origin.z;
      const lo = Math.fround(start + index*stride);
      const hi = Math.fround(start + (index+1)*stride);
      if (Math.abs(header.bmin(axis)-lo) > .001 || Math.abs(header.bmax(axis)-hi) > .001)
        throw Error('Unexpected tile bounds for the shared grid');
      header.raw.set_bmin(axis, lo);
      header.raw.set_bmax(axis, hi);
      const snap = value => {
        const result = Math.abs(value-lo) <= .001 ? lo : Math.abs(value-hi) <= .001 ? hi : value;
        if (value !== result) {
          adjusted++;
          maxChange = Math.max(maxChange, Math.abs(value-result));
        }
        return result;
      };
      for (let k = axis; k < header.vertCount()*3; k += 3)
        tile.raw.set_verts(k, snap(tile.verts(k)));
      for (let k = axis; k < header.detailVertCount()*3; k += 3)
        tile.raw.set_detailVerts(k, snap(tile.detailVerts(k)));
    }
  }
  return { adjusted, maximum_change_cm: 100*maxChange };
}

// Assign each triangle by its entire projected AABB. Centroid binning would
// leave holes at seams, especially on long walls. Include Recast's erosion
// border on BOTH sides and a small tolerance for float32 tile coordinates.
export function groupTriangles(vertices, indices, grid, origin) {
  const { tileWidth: w, tileHeight: h, tcs, config } = grid;
  const pad = config.borderSize * config.cs + .002;
  const end = new Uint32Array(w * h);
  function assign(faces) {
    for (let i = 0; i < indices.length; i += 3) {
      const a = 3 * indices[i], b = 3 * indices[i + 1], c = 3 * indices[i + 2];
      const x1 = Math.min(vertices[a], vertices[b], vertices[c]);
      const x2 = Math.max(vertices[a], vertices[b], vertices[c]);
      const z1 = Math.min(vertices[a+2], vertices[b+2], vertices[c+2]);
      const z2 = Math.max(vertices[a+2], vertices[b+2], vertices[c+2]);
      const left = Math.max(0, Math.floor((x1 - origin[0] - pad) / tcs));
      const right = Math.min(w - 1, Math.floor((x2 - origin[0] + pad) / tcs));
      const low = Math.max(0, Math.floor((z1 - origin[2] - pad) / tcs));
      const high = Math.min(h - 1, Math.floor((z2 - origin[2] + pad) / tcs));
      if (!(low <= high && left <= right)) throw Error('Invalid triangle or tile bounds at face ' + i / 3);
      for (let y = low; y <= high; y++) {
        for (let x = left; x <= right; x++) {
          const tile = y * w + x;
          if (faces) faces[end[tile]++] = i;
          else end[tile]++;
        }
      }
    }
  }
  assign(null);
  let count = 0;
  for (let i = 0; i < end.length; i++) {
    const size = end[i];
    end[i] = count;
    count += size;
  }
  if (count > 0xffffffff) throw Error('Too many triangle references for a 32-bit tile index');
  const faces = new Uint32Array(count);
  assign(faces);
  return { faces, end };
}

function bakeTile(positions, local, grid, tile, context) {
  const triangles = new TrianglesArray();
  const chunks = new RecastChunkyTriMesh();
  let result;
  try {
    triangles.copy(local);
    // The JS generator queries at most 512 leaf chunks. Balanced subdivision
    // with <=256 leaves prevents silent truncation on dense city blocks.
    const count = local.length / 3;
    if (!chunks.init(positions, triangles, count, Math.max(256, Math.ceil(count / 256))))
      throw Error('Could not index tile collision');
    context.resetLog();
    result = generateTileNavMeshData(positions, triangles, grid.config, chunks, tile, {}, true, context);
    const polys = result.intermediates.polyMesh?.npolys();
    if (!result.success) {
      // Empty rasterized tiles cannot be serialized by Detour.
      if (polys === 0 && result.error === 'Failed to create Detour navmesh data') return null;
      throw Error('Tile ' + tile.x + ',' + tile.y + ' failed. ' + result.error);
    }
    return result.data ? { data: result.data, polys, x: tile.x, y: tile.y } : null;
  } finally {
    const fields = result?.intermediates;
    if (fields?.heightfield) freeHeightfield(fields.heightfield);
    if (fields?.compactHeightfield) freeCompactHeightfield(fields.compactHeightfield);
    if (fields?.contourSet) freeContourSet(fields.contourSet);
    if (fields?.polyMesh) freePolyMesh(fields.polyMesh);
    if (fields?.polyMeshDetail) freePolyMeshDetail(fields.polyMeshDetail);
    chunks.destroy();
    triangles.destroy();
  }
}

export function buildCheckedTiles(vertices, indices, settings) {
  const { bbMin, bbMax } = getBoundingBox(vertices, indices);
  const grid = buildTiledNavMeshRcConfig({
    recastConfig: { ...tiledNavMeshGeneratorConfigDefaults, ...settings },
    navMeshBounds: [bbMin, bbMax],
  });
  const { tileWidth: w, tileHeight: h, tcs, orig } = grid;
  const context = new RecastBuildContext();
  const positions = new VerticesArray();
  const mesh = new NavMesh();
  const tiles = [];
  const audit = { columns: w, rows: h, with_input: 0, with_walk: 0, max_input_faces: 0, max_polys: 0 };
  try {
    const { faces, end } = groupTriangles(vertices, indices, grid, bbMin);
    positions.copy(vertices);
    for (let id = 0; id < end.length; id++) {
      const start = id ? end[id - 1] : 0;
      const count = end[id] - start;
      if (!count) continue;
      const x = id % w, y = Math.floor(id / w);
      const tile = {
        x, y,
        bmin: [bbMin[0] + x * tcs, bbMin[1], bbMin[2] + y * tcs],
        bmax: [bbMin[0] + (x+1) * tcs, bbMax[1], bbMin[2] + (y+1) * tcs],
      };
      const local = new Uint32Array(3 * count);
      for (let j = 0; j < count; j++) {
        const i = faces[start + j];
        local[3*j] = indices[i];
        local[3*j+1] = indices[i+1];
        local[3*j+2] = indices[i+2];
      }
      audit.with_input++;
      audit.max_input_faces = Math.max(audit.max_input_faces, count);
      const built = bakeTile(positions, local, grid, tile, context);
      if (built) {
        tiles.push(built);
        audit.max_polys = Math.max(audit.max_polys, built.polys);
      }
    }
    // Detour reserves 22 bits for tile and polygon together. Size using the
    // measured population if the rectangular grid over-allocates empty tiles.
    let { maxTiles, maxPolysPerTile: maxPolys } = grid;
    while (maxPolys < audit.max_polys && maxTiles / 2 >= tiles.length) {
      maxTiles /= 2;
      maxPolys *= 2;
    }
    if (maxPolys < audit.max_polys || tiles.length > maxTiles)
      throw Error('Detour tile capacity exceeded ' + JSON.stringify({ ...audit, tiles: tiles.length }));
    const params = NavMeshParams.create({ orig, tileWidth: tcs, tileHeight: tcs, maxTiles, maxPolys });
    try {
      if (!mesh.initTiled(params)) throw Error('Could not initialize tiled navmesh');
    } finally {
      Raw.destroy(params.raw);
    }
    for (const tile of tiles) {
      const { status } = mesh.addTile(tile.data, Detour.DT_TILE_FREE_DATA, 0);
      if (statusFailed(status))
        throw Error('Cannot add tile ' + tile.x + ',' + tile.y + ' ' + statusToReadableString(status));
      tile.data = null; // ownership transferred to the mesh
      audit.with_walk++;
    }
    const borders = alignTileBorders(mesh, orig, tcs);
    return { mesh, audit: { ...audit, maxTiles, maxPolys, borders } };
  } catch (error) {
    mesh.destroy();
    throw error;
  } finally {
    for (const tile of tiles) tile.data?.destroy();
    context.destroy();
    positions.destroy();
    Raw.destroy(grid.config);
  }
}
