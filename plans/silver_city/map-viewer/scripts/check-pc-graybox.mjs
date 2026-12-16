import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { init, importNavMesh, NavMeshQuery, getNavMeshPositionsAndIndices } from 'recast-navigation';

const root = process.env.GRAYBOX_NAV_SOURCE;
const read = (name) => JSON.parse(readFileSync(`${root}/${name}.json`, 'utf8'));
const build = read('walk-main-build');
const review = read('generated-slab-review');
const graph = read('movement-links');
const anchors = read('movement-walk-anchors');
assert.equal(build.geometry.fastgeo.review_revision, review.revision);
assert.match(graph.source_packages['DT_ElevatorConfig.uasset']?.archive ?? '', /WindowsClient/);
assert(build.navmesh_triangles > 100_000);
assert(anchors.links.length > 100);
assert(build.slope_review.offline_route_checks.length >= 3);
await init();
const { navMesh } = importNavMesh(new Uint8Array(readFileSync(`${root}/walk-main.detour`)));
assert.equal(getNavMeshPositionsAndIndices(navMesh)[1].length / 3, build.navmesh_triangles);
const query = new NavMeshQuery(navMesh);
const samples = [
  ['vehicle_blocker', '7S0M65M0MLZ7TZZK0OTDEVHQB.umap'],
  ['air_wall', '0Z3YDL4PX6X3677VVV1CTJ50X.umap'],
].map(([category, cell]) => {
  const part = review.parts.find(row => row.category === category && row.map_cell.endsWith(cell));
  assert(part, `${category} PC asset is missing`);
  const [x, y, z] = part.representative_top_m;
  // Detour's bounding-volume search also returns neighbouring floors. Check
  // the actual closest point on every candidate against the same 50 cm box.
  const { success, polyRefs } = query.queryPolygons({ x, y, z }, { x: .5, y: .5, z: .5 });
  assert(success && polyRefs.length < 256);
  const offsets = polyRefs.map(ref => {
    const hit = query.closestPointOnPoly(ref, { x, y, z });
    assert(hit.success);
    const p = hit.closestPoint;
    return [p.x - x, p.y - y, p.z - z];
  });
  const nearbyAtCap = offsets.some(delta => delta.every(v => Math.abs(v) <= .5));
  return { category, cell, sampled_cap_m: [x, y, z], nearby_walk_face: nearbyAtCap,
    candidate_offsets_m: offsets };
});
for (const item of samples) assert(!item.nearby_walk_face, JSON.stringify(item));
const verified = { volume_caps: samples, connected_walk_anchors: anchors.links.length,
  slope_paths: build.slope_review.offline_route_checks.length };
build.pc_validation = verified;
writeFileSync(`${root}/walk-main-build.json`, JSON.stringify(build, null, 2) + '\n');
console.log(JSON.stringify(verified));
query.destroy();
navMesh.destroy();
