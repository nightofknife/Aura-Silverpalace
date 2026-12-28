// Recast's rcSpan stores 13 bits per height. Its rasterizer silently
// clamps taller input at 8191, so reserve one cell for the top voxel.
const LIMIT = 8190;

export function heightAudit(min, max, ch) {
  const cells = Math.ceil((max - min) / ch);
  if (!Number.isSafeInteger(cells) || cells < 0) throw Error('Invalid Recast height range');
  return {
    mode: cells > LIMIT ? 'tile' : 'global', global_cells: cells, limit: LIMIT,
    max_cells: cells > LIMIT ? 0 : cells, split: [], empty_bands: 0,
  };
}

// Only split a tall tile in an empty vertical interval. All triangles
// including erosion padding participate. Preserve input order per band.
function split(vertices, indices, clearance, tile) {
  const intervals = [];
  for (let i = 0; i < indices.length; i += 3) {
    const a = vertices[3*indices[i]+1], b = vertices[3*indices[i+1]+1], c = vertices[3*indices[i+2]+1];
    intervals.push([Math.min(a,b,c), Math.max(a,b,c)]);
  }
  intervals.sort((a,b) => a[0]-b[0]);
  let top = intervals[0][1], gap = 0, cut;
  for (const [lo, hi] of intervals) {
    if (lo-top > gap) {
      gap = lo-top;
      cut = (lo+top)/2;
    }
    top = Math.max(top, hi);
  }
  if (!(gap > clearance))
    throw Error('No safe Recast height split at tile ' + tile.x + ',' + tile.y + ' (gap ' + gap + ' m)');
  const low = [], high = [];
  for (let i = 0; i < indices.length; i += 3) {
    const band = vertices[3*indices[i]+1] < cut ? low : high;
    band.push(indices[i], indices[i+1], indices[i+2]);
  }
  return { low: Uint32Array.from(low), high: Uint32Array.from(high), cut, gap };
}

export function bakeHeightBands(vertices, indices, tile, config, audit, bake) {
  // Retain the original phase and exact bounds of existing low-resolution builds.
  if (audit.mode === 'global') return bake(indices, tile);
  const { ch, walkableHeight, walkableClimb } = config;
  function build(ids) {
    let lo = Infinity, hi = -Infinity;
    for (let j = 0; j < ids.length; j++) {
      const y = vertices[3*ids[j]+1];
      lo = Math.min(lo, y);
      hi = Math.max(hi, y);
    }
    if (!Number.isFinite(lo+hi)) throw Error('Invalid height at tile ' + tile.x + ',' + tile.y);
    // Adjacent tiles use the same integer world lattice. The vertex buffer
    // stays in absolute Recast coordinates, including negative altitudes.
    const start = Math.floor(lo/ch)-1, end = Math.ceil(hi/ch)+2;
    if (end-start <= LIMIT) {
      audit.max_cells = Math.max(audit.max_cells, end-start);
      const bmin = [...tile.bmin], bmax = [...tile.bmax];
      bmin[1] = start*ch;
      bmax[1] = end*ch;
      return bake(ids, { ...tile, bmin, bmax });
    }
    const { low, high, cut, gap } = split(vertices, ids, (walkableHeight+walkableClimb+3)*ch, tile);
    const row = { x: tile.x, y: tile.y, cut_m: cut, gap_m: gap, faces: [low.length/3, high.length/3] };
    audit.split.push(row);
    let lower, upper;
    try {
      lower = build(low);
      upper = build(high);
      row.polys = [lower?.polys ?? 0, upper?.polys ?? 0];
      // This generator assigns layer 0 to each Detour tile. Never allow
      // one occupied band to overwrite another at the same XZ address.
      if (lower && upper)
        throw Error('Multiple walkable Recast height bands at tile ' + tile.x + ',' + tile.y);
      audit.empty_bands += Number(!lower) + Number(!upper);
      return lower ?? upper;
    } catch (error) {
      lower?.data.destroy();
      upper?.data.destroy();
      throw error;
    }
  }
  return build(indices);
}
