// Contiguous ranges in the pre-FastGeo portion of the unfilled collision stage.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

export function readDestructibles(root, info) {
  if (!info.destructibles) return [];
  const bytes = readFileSync(join(root, 'destructible-obstacles.json'));
  if (createHash('sha256').update(bytes).digest('hex') !== info.destructibles.sha256)
    throw Error('Destructible collision source mismatch');
  const { templates, instances } = JSON.parse(bytes);
  const rows = [];
  const ids = new Set();
  for (const row of instances) {
    const type = templates[row.template];
    if (!type || !Number.isSafeInteger(row.id) || row.id <= info.fastgeo.placementCount || ids.has(row.id))
      throw Error('Invalid destructible identity');
    ids.add(row.id);
    if (type.excluded) continue;
    if (!Number.isInteger(row.first_triangle) || !Number.isInteger(row.end_triangle) ||
        row.first_triangle < 0 || row.end_triangle <= row.first_triangle || row.end_triangle > info.triangles ||
        (rows.length && rows.at(-1).end_triangle !== row.first_triangle))
      throw Error('Invalid destructible triangle range');
    rows.push({ ...row, name: type.mesh, primitives: type.primitives });
  }
  if (rows.length !== info.destructibles.included || ids.size !== info.destructibles.instances)
    throw Error('Incomplete destructible collision stage');
  return rows;
}

export function destructibleAt(rows, face) {
  if (!rows.length || face < rows[0].first_triangle || face >= rows.at(-1).end_triangle) return null;
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (rows[mid].end_triangle <= face) lo = mid + 1;
    else hi = mid;
  }
  return rows[lo];
}
