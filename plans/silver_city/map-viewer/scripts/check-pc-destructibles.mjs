// Offline intersection probes for the intact props. Use the *new* triangle
// positions to ask the same question of the old and the new walk surfaces.
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join } from 'node:path';
import { init } from 'recast-navigation';
import { column, inside, loadArray, prepare } from './obstacle-probes.mjs';
import { readDestructibles } from './destructible-sources.mjs';

const root = process.env.GRAYBOX_NAV_SOURCE;
const baseline = process.argv[2];
const stage = process.env.GRAYBOX_RECAST_STAGE ?? join(root, '.work/recast');
const info = JSON.parse(readFileSync(join(stage, 'geometry-info.json')));
assert.deepEqual(info, JSON.parse(readFileSync(join(root, 'walk-main-build.json'))).geometry);
const props = readDestructibles(root, info);
assert.ok(props.length);
const vertices = loadArray(stage, 'positions.f32', Float32Array);
const indices = loadArray(stage, 'triangle-indices.u32', Uint32Array);
const solids = loadArray(stage, 'solid-ranges.u32', Uint32Array);
assert.equal(vertices.length, info.vertices * 3);
assert.equal(indices.length, info.triangles * 3);
assert.equal(createHash('sha256').update(solids).digest('hex'), info.solid_ranges_hash);

await init();
const current = prepare(root), old = baseline && prepare(baseline);
assert.deepEqual(current.info.destructibles, info.destructibles);
if (old) {
  assert.equal(current.info.map_version, old.info.map_version);
  assert.equal(current.info.map_id, old.info.map_id);
}
const summary = {}, conflicts = [], previouslyInside = [];
let cursor = 0;
while (cursor < solids.length && solids[cursor] < props[0].first_triangle) cursor += 2;
for (const prop of props) {
  const { id, name, template, rotation_deg: [, yaw] } = prop;
  const group = summary[template] ??= { name, placements: 0, parts: 0, columns: 0,
    previous_inside: old ? 0 : null, current_inside: 0 };
  group.placements++;
  let before = false, after = false;
  assert.equal(solids[cursor], prop.first_triangle);
  for (const kind of prop.primitives) {
    const first = solids[cursor++], end = solids[cursor++];
    assert.ok(first < end && end <= prop.end_triangle);
    group.parts++;
    const fractions = /_Fence_Destruction_/i.test(name) ? [.08, .25, .5, .75, .92] : [.5];
    for (const f of fractions) {
      const sample = column(vertices, indices, first, end, f, yaw*Math.PI/180);
      assert.ok(Number.isFinite(sample.high - sample.low) && sample.high > sample.low, 'Invalid column ' + id);
      group.columns++;
      if (old && !before && inside(old.query, sample, .20)) before = true;
      const hit = inside(current.query, sample, .20);
      if (hit) {
        after = true;
        conflicts.push({ id, template, kind, fraction: f, feet_cm: hit, low_cm: 100*sample.low, high_cm: 100*sample.high });
      }
    }
  }
  assert.equal(solids[cursor-1], prop.end_triangle);
  if (before) { group.previous_inside++; previouslyInside.push(id); }
  if (after) group.current_inside++;
}
const totals = Object.values(summary).reduce((acc, item) => {
  for (const key of ['placements', 'parts', 'columns', 'previous_inside', 'current_inside'])
    acc[key] = item[key] === null ? null : (acc[key] ?? 0) + item[key];
  return acc;
}, {});
assert.equal(totals.parts, info.shape_counts.destructible_shapes);
const report = { map_version: current.info.map_version, mesh_revision: current.info.mesh_revision,
  previous_revision: old?.info.mesh_revision, summary, totals, conflicts, previously_inside: previouslyInside,
  criteria: 'Vertical line through each convex part centre, plus 8%, 25%, 75%, 92% on each rail. Walk surface within 0.5 cm XY from 20 cm below the base to 20 cm below the top. Intact state assumed.' };
writeFileSync(join(root, 'destructible-probes.json'), JSON.stringify(report, null, 2));
console.log(JSON.stringify(totals));
for (const item of [current, old]) if (item) { item.query.destroy(); item.mesh.destroy(); }
if (conflicts.length) process.exitCode = 1;
