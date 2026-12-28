// Bake dense PC maps with a single global grid and bounded per-tile triangle input.
import {
  Detour, NavMesh, NavMeshParams, Raw, Recast, RecastBuildContext, RecastChunkyTriMesh, TrianglesArray,
  UnsignedCharArray, VerticesArray, freeCompactHeightfield, freeContourSet, freeHeightfield, freePolyMesh,
  freePolyMeshDetail, statusFailed, statusToReadableString,
} from 'recast-navigation';
import {
  buildTiledNavMeshRcConfig, generateTileNavMeshData, getBoundingBox, tiledNavMeshGeneratorConfigDefaults,
} from 'recast-navigation/generators';
import { bakeHeightBands, heightAudit } from './recast-height.mjs';

export function bakeConfig(settings) {
  const { agent, cellSize: cs, cellHeight: ch, tileSize = 192, maxEdgeLen = 12,
    minRegionArea = 4, mergeRegionArea = 12, maxSimplificationError = 1.3,
    detailSampleDist = 6, detailSampleMaxError = 1 } = settings;
  if (![cs, ch, agent?.height_m, agent?.radius_m].every(n => Number.isFinite(n) && n > 0) ||
      ![agent.max_step_m, agent.slope_degrees, maxSimplificationError, detailSampleDist,
        detailSampleMaxError].every(n => Number.isFinite(n) && n >= 0) ||
      agent.slope_degrees >= 90 || tileSize < 1 ||
      ![tileSize, maxEdgeLen, minRegionArea, mergeRegionArea].every(n => Number.isSafeInteger(n) && n >= 0))
    throw Error('Invalid Recast agent or grid settings');
  // Avoid changing an exact centimetre multiple by one voxel through
  // floating-point division, while rounding real clearance requirements up.
  const cells = value => Math.abs(value-Math.round(value)) < 1e-9 ? Math.round(value) : value;
  const walkableHeight = Math.ceil(cells(agent.height_m/ch));
  const walkableRadius = Math.ceil(cells(agent.radius_m/cs));
  const walkableClimb = Math.floor(cells(agent.max_step_m/ch));
  if (walkableHeight < 3 || walkableHeight > 255 || walkableRadius > 127 || walkableClimb >= walkableHeight)
    throw Error('Recast agent does not fit compact heightfield or erosion limits');
  return { cs, ch, tileSize, maxEdgeLen, walkableHeight, walkableRadius, walkableClimb,
    walkableSlopeAngle: agent.slope_degrees, minRegionArea, mergeRegionArea,
    maxSimplificationError, detailSampleDist, detailSampleMaxError };
}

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

// Detour uses 22 bits for tile and polygon combined. Reallocate bits
// according to occupied tiles, preserving the default layout when it fits.
export function tileCapacity(grid, count, peak, current) {
  let { maxTiles, maxPolysPerTile: maxPolys } = grid;
  while (maxPolys < peak.polys && maxTiles > 1) {
    maxTiles /= 2;
    maxPolys *= 2;
  }
  if (peak.polys > maxPolys || count > maxTiles) {
    const { x, y } = current;
    throw Error('Detour tile capacity exceeded ' + JSON.stringify({
      tile: { x, y }, peak, tiles: count, maxTiles, maxPolys,
    }));
  }
  return { maxTiles, maxPolys };
}

// The unfiltered PC bake contains only ground polygons. Its detail triangles
// are exactly those expanded by getNavMeshPositionsAndIndices, without
// allocating twelve JS numbers per triangle twice during verification.
export function countWalkTriangles(mesh) {
  let count = 0;
  for (let i = 0; i < mesh.getMaxTiles(); i++) {
    const header = mesh.getTile(i).header();
    if (header) count += header.detailTriCount();
  }
  return count;
}

export function buildCheckedTiles(vertices, indices, settings, progress, prepareReuse) {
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
  const audit = {
    columns: w, rows: h, with_input: 0, with_walk: 0, max_input_faces: 0, max_polys: 0,
    tile_width_m: tcs, border_cells: grid.config.borderSize, warnings: 0,
    vertical: heightAudit(bbMin[1], bbMax[1], grid.config.ch),
  };
  try {
    // Only use a previous mesh after its original grid and its complete
    // additions have been verified against this exact Recast configuration.
    const reuse = prepareReuse?.(grid, bbMin, bbMax, audit);
    const { faces, end } = groupTriangles(vertices, indices, grid, bbMin);
    const total = reuse?.changed.size ?? end.reduce((n, last, i) => n + Number(last > (end[i-1] ?? 0)), 0);
    progress?.({ stage: 'tiles', total, done: 0 });
    if (!reuse) positions.copy(vertices);
    let { maxTiles, maxPolysPerTile: maxPolys } = grid;
    let done = 0;
    function collect(built) {
      tiles.push(built);
      if (built.polys > audit.max_polys) {
        audit.max_polys = built.polys;
        audit.densest = { x: built.x, y: built.y, polys: built.polys };
      }
      ({ maxTiles, maxPolys } = tileCapacity(grid, tiles.length, audit.densest, built));
    }
    for (let id = 0; id < end.length; id++) {
      const start = id ? end[id - 1] : 0;
      const count = end[id] - start;
      if (!count) continue;
      audit.with_input++;
      audit.max_input_faces = Math.max(audit.max_input_faces, count);
      const previous = reuse?.tiles.get(id);
      if (reuse && !reuse.changed.has(id)) {
        if (previous) collect(previous);
        continue;
      }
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
      const points = reuse ? reuse.compact(vertices, local) : vertices;
      if (reuse) positions.copy(points);
      const built = bakeHeightBands(points, local, tile, grid.config, audit.vertical, (ids, bounds) => {
        const part = bakeTile(positions, ids, grid, bounds, context);
        for (const message of context.logs) {
          if (message.category === Recast.RC_LOG_WARNING) audit.warnings++;
        }
        return part;
      });
      if (built) collect(built);
      if (reuse && !!built !== !!previous)
        throw Error('Incremental rebuild changed tile occupancy at ' + x + ',' + y);
      done++;
      progress?.({ stage: 'tiles', total, done, x, y, occupied: tiles.length,
        max_polys: audit.max_polys });
    }
    if (reuse && (done !== total || tiles.length !== reuse.tiles.size ||
        maxTiles !== reuse.maxTiles || maxPolys !== reuse.maxPolys))
      throw Error('Incremental rebuild changed Detour capacity or tile count');
    progress?.({ stage: 'assemble', tiles: tiles.length, maxTiles, maxPolys });
    const params = NavMeshParams.create({ orig, tileWidth: tcs, tileHeight: tcs, maxTiles, maxPolys });
    try {
      if (!mesh.initTiled(params)) throw Error('Could not initialize tiled navmesh');
    } finally {
      Raw.destroy(params.raw);
    }
    for (const tile of tiles) {
      // Re-add every tile, in its original order, so Detour regenerates
      // links in both directions even on a neighbour with unchanged geometry.
      if (tile.bytes) {
        tile.data = new UnsignedCharArray();
        tile.data.copy(tile.bytes);
      }
      const { status, tileRef } = mesh.addTile(tile.data, Detour.DT_TILE_FREE_DATA, 0);
      if (statusFailed(status))
        throw Error('Cannot add tile ' + tile.x + ',' + tile.y + ' ' + statusToReadableString(status));
      tile.data = null; // ownership transferred to the mesh
      if (reuse && tileRef !== reuse.tiles.get(tile.y*w + tile.x)?.ref)
        throw Error('Incremental rebuild changed Detour reference at ' + tile.x + ',' + tile.y);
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
