import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join } from 'node:path';
import { importNavMesh, NavMeshQuery } from 'recast-navigation';

const read = (r, name) => JSON.parse(readFileSync(join(r, name), 'utf8'));
export const loadArray = (r, name, Type) => {
  const bytes = readFileSync(join(r, name));
  return new Type(bytes.buffer, bytes.byteOffset, bytes.length / Type.BYTES_PER_ELEMENT);
};
export function prepare(folder) {
  const info = read(folder, 'navigation-index.json');
  const bytes = readFileSync(join(folder, 'walk-main.detour'));
  const revision = createHash('sha256').update(info.map_version).update(bytes)
    .update(readFileSync(join(folder, 'navigation-anchors.json'))).digest('hex');
  if (revision !== info.mesh_revision) throw Error('Mesh revision mismatch in ' + folder);
  const mesh = importNavMesh(new Uint8Array(bytes)).navMesh;
  return { info, mesh, query: new NavMeshQuery(mesh) };
}
// For a convex solid, the projection of the mean of its vertices lies inside.
// Compute the real vertical span there, rather than testing its bounding box.
export function column(vertices, indices, first, end, fraction = .5, yaw = 0) {
  const ids = new Set(indices.subarray(3*first, 3*end));
  let x = 0, z = 0;
  for (const id of ids) {
    x += vertices[3*id];
    z += vertices[3*id + 2];
  }
  x /= ids.size;
  z /= ids.size;
  if (fraction !== .5) {
    // A rail's long axis is local X. Shift on its projected centreline.
    const ux = Math.cos(yaw), uz = -Math.sin(yaw);
    const offsets = [...ids].map(id => ux*(vertices[3*id]-x) + uz*(vertices[3*id+2]-z));
    const shift = Math.min(...offsets)*(1-fraction) + Math.max(...offsets)*fraction;
    x += shift*ux;
    z += shift*uz;
  }
  let low = Infinity, high = -Infinity;
  for (let t = 3*first; t < 3*end; t += 3) {
    const a = 3*indices[t], b = 3*indices[t+1], c = 3*indices[t+2];
    const u = vertices[b]-vertices[a], v = vertices[b+2]-vertices[a+2];
    const m = vertices[c]-vertices[a], n = vertices[c+2]-vertices[a+2];
    const det = u*n - v*m;
    if (Math.abs(det) < 1e-12) continue;
    const dx = x-vertices[a], dz = z-vertices[a+2];
    const i = (dx*n-dz*m) / det, j = (dz*u-dx*v) / det;
    if (i < -1e-5 || j < -1e-5 || i+j > 1.00001) continue;
    const y = vertices[a+1]*(1-i-j) + vertices[b+1]*i + vertices[c+1]*j;
    low = Math.min(low, y);
    high = Math.max(high, y);
  }
  return { x, z, low, high };
}

export function inside(query, {x, z, low, high}, belowTop = .45) {
  const min = low - .20, max = high - belowTop, pos = {x, y: (min+max)/2, z};
  const found = query.queryPolygons(pos, {x: .03, y: (max-min)/2 + .01, z: .03});
  if (!found.success || found.polyRefs.length >= 256) throw Error('Incomplete surface probe');
  for (const ref of found.polyRefs) {
    const hit = query.closestPointOnPoly(ref, pos);
    if (!hit.success) throw Error('Invalid polygon reference');
    const p = hit.closestPoint;
    if (Math.hypot(p.x-x, p.z-z) > .005 || p.y < min || p.y > max) continue;
    return [100*p.x, -100*p.z, 100*p.y];
  }
  return null;
}
