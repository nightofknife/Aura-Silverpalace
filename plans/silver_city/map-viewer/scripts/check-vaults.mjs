import assert from 'node:assert/strict';
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { loadMesh, world, cm, distance } from './navigation-mesh.mjs';
import { NavigationPlanner } from './navigation-planner.mjs';

const root = process.env.GRAYBOX_NAV_SOURCE;
const mesh = await loadMesh(root);
const nav = new NavigationPlanner(mesh);
const count = {}, placements = new Set(), flowerbeds = new Set(), destructibles = new Set();
let largestError = 0, low = 0, direct = 0, example;
for (const [key, link] of mesh.vaults) {
  const row = link.geometry;
  const forward = key === row.ab;
  const target = mesh.vaults.get(forward ? row.ba : row.ab);
  assert.equal(target.from, link.to);
  assert.equal(target.to, link.from);
  assert.equal(link.evidence, 'geometry_only');
  assert.ok(!mesh.links.has(key));
  const p = mesh.polys[link.from];
  assert.ok(mesh.vaultsByRegion.get(p.region.id).includes(key));
  const hit = mesh.query.closestPointOnPoly(p.ref, world(link.trigger_cm));
  assert.ok(hit.success);
  largestError = Math.max(largestError, distance(cm(hit.closestPoint), link.trigger_cm));
  if (!forward) continue;
  const kind = row.category;
  count[kind] ??= { over: 0, ledge: 0 };
  count[kind][row.profile]++;
  if (row.destructible_id != null) {
    assert.equal(row.destructible_id, row.placement);
    destructibles.add(row.destructible_id);
  } else if (row.placement >= 0) placements.add(row.placement);
  if (kind === 'planter') flowerbeds.add(row.placement);
  if (row.clearance_cm < 150) low++;
  if (p.outgoing.some(e => e.to === link.to)) direct++;
  if (!example && kind === 'planter' && row.profile === 'over' && row.a.room_cm >= 150 &&
      row.b.room_cm >= 150 && row.clearance_cm >= 300) example = row;
}
assert.ok(largestError < 1);
assert.ok(example);
const request = { feet_cm: example.a.feet_cm, goal_cm: example.b.feet_cm,
  surface: example.a.surface, goal_surface: example.b.surface, capabilities: ['vault'] };
const normal = nav.plan(request);
assert.ok(!normal.segments?.some(s => s.kind === 'vault'));
const unverified = nav.plan({ ...request, link_states: { [example.ab]: { available: true } } });
assert.ok(!unverified.segments?.some(s => s.kind === 'vault'));
const report = { mesh_revision: mesh.meta.mesh_revision, vault_revision: mesh.meta.vault_revision,
  crossings: mesh.vaults.size / 2, directions: mesh.vaults.size, by_category: count,
  fastgeo_placements: placements.size, planter_placements: flowerbeds.size,
  destructible_placements: destructibles.size,
  overhead_below_150_cm: low, adjacent_faces: direct, max_endpoint_error_cm: largestError,
  sample: example, sample_walk_status: normal.status, verified: 0 };
writeFileSync(join(root, 'vault-check.json'), JSON.stringify(report, null, 2));
console.log(JSON.stringify(report));
mesh.close();
