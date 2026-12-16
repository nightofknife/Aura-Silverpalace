// Read-only vertical probes of decoded convex props against two offline PC meshes.
// All geometry here is Recast XYZ metres, with Y up. The report uses world cm.
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { init } from 'recast-navigation';
import { column, inside, loadArray, prepare } from './obstacle-probes.mjs';

const root = process.env.GRAYBOX_NAV_SOURCE;
const baseline = process.argv[2];
const read = (r, name) => JSON.parse(readFileSync(join(r, name), 'utf8'));
await init();
const fg = join(root, 'fastgeo-main');
const meta = read(fg, 'model.json');
const vertices = loadArray(fg, 'positions.f32', Float32Array);
const indices = loadArray(fg, 'indices.u32', Uint32Array);
if (vertices.length !== 3 * meta.vertices || indices.length !== 3 * meta.triangles)
  throw Error('Invalid FastGeo array sizes');

const now = prepare(root), old = baseline && prepare(baseline);
if (old && (old.info.map_version !== now.info.map_version || old.info.map_id !== now.info.map_id))
  throw Error('Expected two revisions of the same PC map');


const groups = {
  flowerpot: /_Flowerpot_/i,
  flowerbed: /_FlowerBed_/i,
  tree: /_Tree_/i,
  shrub: /_Shrub_/i,
  lamp: /_StreetLamp_/i,
};
const counters = Object.fromEntries(Object.keys(groups).map(name => [name,
  { total: new Set(), tested: new Set(), columns: 0, before: new Set(), after: new Set() }]));
let first = 0;
const conflicts = [];
for (const [end, placement, cell, , name, instance, , kind] of meta.parts) {
  const begin = first;
  first = end;
  const group = Object.keys(groups).find(key => groups[key].test(name));
  if (!group || meta.profiles[placement] === 'BlockVehicle') continue;
  const c = counters[group];
  c.total.add(placement);
  if (kind === 'ChaosTriangleMesh') continue;
  const sample = column(vertices, indices, begin, end);
  if (sample.high - sample.low < .60) continue;
  c.tested.add(placement);
  c.columns++;
  if (old && inside(old.query, sample)) c.before.add(placement);
  const point = inside(now.query, sample);
  if (!point) continue;
  c.after.add(placement);
  conflicts.push({group, name, placement, instance, cell: meta.sources[cell].split('/').at(-1),
    feet_cm: point, low_cm: sample.low*100, high_cm: sample.high*100});
}
const summary = {};
for (const [key, c] of Object.entries(counters)) {
  summary[key] = { placements: c.total.size, tested: c.tested.size, columns: c.columns,
    previous_inside: old ? c.before.size : null, current_inside: c.after.size };
}
const report = { map_version: now.info.map_version, mesh_revision: now.info.mesh_revision,
  previous_revision: old?.info.mesh_revision, summary, conflicts,
  criteria: 'One vertical line at the projected vertex mean of each convex part spanning >=60 cm. Ground within 0.5 cm XY and from 20 cm below the lower intersection to 45 cm below the upper intersection.' };
writeFileSync(join(root, 'obstacle-probes.json'), JSON.stringify(report, null, 2));
console.log(JSON.stringify(summary));
for (const item of [now, old]) if (item) { item.query.destroy(); item.mesh.destroy(); }
