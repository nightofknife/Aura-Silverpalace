// Usage: node build-spline-hooks.mjs <navigation> <source with .work/logic>
// This adds a separate endpoint survey. Neither Detour nor its anchors are rewritten.
import { execFileSync } from 'node:child_process';
import { readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadMesh, distance, world } from './navigation-mesh.mjs';
import { ClearanceField, room } from './navigation-clearance.mjs';
import { hookRevision, validateHooks } from './spline-hooks.mjs';

if (process.argv.length !== 4) throw Error('Expected a navigation directory and a source navigation directory');
const root = resolve(process.argv[2]);
const source = resolve(process.argv[3]);
const plan = fileURLToPath(new URL('../../', import.meta.url));
const read = name => JSON.parse(readFileSync(join(plan, '../../docs/research', name)));
const paths = JSON.parse(execFileSync(process.env.GRAYBOX_PYTHON || 'python', [
  '-B', '-X', 'utf8', join(plan, 'reproduction/python/export_hook_index.py'), root, source, '--routes',
], { maxBuffer: 16*1024*1024 }));
const mesh = await loadMesh(root, { vaults: false, splineHooks: false, fixedHooks: false });
if (paths.schema !== 'silver_hook_paths.v1' || paths.mesh_revision !== mesh.meta.mesh_revision ||
    paths.map_version !== mesh.meta.map_version || paths.map_id !== mesh.meta.map_id)
  throw Error('Hook paths and walk map disagree');

// Reuse individual PC observations only on the exact field mesh.
// Measured standing and landing feet are independent; do not swap them on reversal.
const out = read('pc-linear-hook.json'), back = read('pc-linear-hook-return.json');
const fieldRuns = read('pc-linear-hook-30073.json').runs;
const samples = [
  { match: out.before.map_match, direction: out.slide.direction, start: out.before.feet_cm,
    contact: out.timeline.first_ground.feet_cm, stop: out.timeline.settled, surface: out.exit.stop_floor,
    client: out.client, sha256: out.sha256['after.jsonl'] },
  { match: back.input.map_match, direction: back.trajectory.direction, start: back.forecast.expected_origin_feet_cm,
    contact: back.trajectory.contact.feet_cm, stop: back.trajectory.settled, surface: back.measured.stop_surface,
    client: back.forecast.client, sha256: back.sha256['after.jsonl'] },
  ...fieldRuns.map(s => {
    if (!s.measured_check?.position_ok || !s.settled.grounded || !s.settled.stationary || s.settled.busy ||
        s.map_match.mesh_revision !== s.mesh_revision || s.map_match.device !== s.device ||
        s.link_id !== ['SMFP', s.device, s.direction].join('|') || !s.direction_windows ||
        s.forecast.expected_surface !== s.actual_stop_surface) throw Error('Invalid PC spline observation');
    return { match: s.map_match, direction: s.direction, start: s.before.feet_cm,
      contact: s.first_ground.feet_cm, stop: { feet_cm: s.settled.feet_cm, t_ms: s.settled.elapsed_ms },
      surface: s.actual_stop_surface, client: s.client, sha256: s.sha256['after.jsonl'] };
  }),
];
const flight = out.replay.states[0];
const model = {
  // Approximate other lines using the outbound release. No height offset from
  // the training platform is carried across the map.
  release_cm: out.exit.b_to_free_xy_cm,
  drop_cm: out.before.map_match.track.b_cm[2] - flight.feet_cm[2],
  speed_cm_s: out.exit.speed_xy_cm_s, vz_cm_s: flight.v_cm_s[2],
  gravity_cm_s2: out.replay.prediction.gravity_cm_s2, coast_cm: out.exit.post_ground_drift_xy_cm,
  cable_cm_s: 800, latch_s: .88, exit_s: .55, settle_s: .27,
  min_height_cm: 235, max_height_cm: 700, trigger_clearance_cm: 45, landing_clearance_cm: 25,
};
const field = new ClearanceField(mesh, [], 200);
const margin = hit => room(field.nearby(mesh.byRef.get(hit.surface)), hit.feet_cm);
const round = x => Math.round(x * 1000) / 1000;
const location = hit => ({ surface: hit.surface, feet_cm: hit.feet_cm, margin_cm: round(margin(hit)) });
const shift = ([x,y,z], [dx,dy], d, lateral = 0) => [x + dx*d - dy*lateral, y + dy*d + dx*lateral, z];
function column(p) {
  const hit = mesh.surfaces(p, { z: model.max_height_cm });
  if (hit.status !== 'ok') return null;
  const below = hit.candidates.filter(c => c.feet_cm[2] < p[2]);
  if (!below.length) return null;
  // Reject an ambiguous column instead of silently choosing a different layer.
  const high = Math.max(...below.map(c => c.feet_cm[2]));
  if (p[2] - high < model.min_height_cm) return null;
  const best = mesh.locate([p[0],p[1],high], { z: 1 });
  return best.status === 'ok' ? best : null;
}

function stage(path) {
  const entry = path.points_cm[0], toward = path.points_cm[1];
  const x = entry[0]-toward[0], y = entry[1]-toward[1], n = Math.hypot(x,y);
  if (n < .01) return null;
  const outward = [x/n, y/n];
  let best = null, score = -Infinity;
  // Only ground in front of this end; never introduce a stop along the cable.
  for (const d of [475, 425, 525, 375, 575, 625, 675, 325]) {
    for (const side of [0, -75, 75, -150, 150]) {
      const hit = column(shift(entry, outward, d, side));
      if (!hit) continue;
      const value = margin(hit);
      if (value < model.trigger_clearance_cm) continue;
      const cost = Math.min(value, 180) - .28*Math.abs(d-475) - .4*Math.abs(side);
      if (cost > score) { best = hit; score = cost; }
    }
  }
  return best && location(best);
}

function touchdown(path) {
  const tip = path.points_cm.at(-1), dir = path.exit_xy;
  if (!dir) return null;
  const height = t => tip[2] - model.drop_cm + model.vz_cm_s*t - .5*model.gravity_cm_s2*t*t;
  const point = t => shift(tip, dir, model.release_cm + t*model.speed_cm_s);
  // The surface can begin beyond a gap. Only accept a crossing bracketed
  // above and below by the same local walkable layer, never the ground far below.
  let prev;
  for (let i = 0; height(i/50) >= tip[2] - model.max_height_cm - 40; i++) {
    const t = i/50, hit = column(point(t));
    if (hit && height(t) <= hit.feet_cm[2]) {
      if (!prev || Math.abs(prev.feet_cm[2]-hit.feet_cm[2]) > 30) return null;
      let left = t-.02, right = t, contact = hit;
      for (let k = 0; k < 10; k++) {
        const mid = (left + right) / 2;
        const floor = column(point(mid));
        if (!floor || Math.abs(floor.feet_cm[2] - hit.feet_cm[2]) > 30) return null;
        if (height(mid) <= floor.feet_cm[2]) { right = mid; contact = floor; }
        else left = mid;
      }
      if (Math.abs(height(right)-contact.feet_cm[2]) > 2) return null;
      const stop = column(shift(point(right), dir, model.coast_cm));
      if (!stop || Math.abs(stop.feet_cm[2]-contact.feet_cm[2]) > 30 ||
          margin(stop) < model.landing_clearance_cm) return null;
      const ray = mesh.query.raycast(contact.surface, world(contact.feet_cm), world(stop.feet_cm));
      if (!ray.success || ray.t < 1) return null;
      return { stop: location(stop), contact_cm: contact.feet_cm, fall_s: right };
    }
    prev = hit;
  }
  return null;
}

function measured(p, surface) {
  const hit = mesh.locate(p);
  if (hit.status !== 'ok' || (surface !== undefined && hit.surface !== surface))
    throw Error('Field observation cannot be placed on its original walk map');
  return { ...location(hit), observed_cm: p };
}

function buildLink(device, direction, path) {
  const link_id = ['SMFP', device, direction].join('|');
  const missing = reason => ({ link_id, device, direction, reason });
  const { length_cm, points_cm, exit_xy } = path;
  if (!exit_xy) return missing('vertical_exit');
  const sample = samples.find(s => s.match.device === device && s.direction === direction &&
    s.match.mesh_revision === mesh.meta.mesh_revision);
  const aim_distance_cm = sample ? sample.match.track[direction === 'A_to_B' ? 'from_a_cm' : 'from_b_cm']
    : path.aim_distance_cm;
  const i = Math.floor((sample ? aim_distance_cm : path.aim_key_cm) * (points_cm.length-1) / length_cm);
  const aim_xyz_cm = sample ? sample.match.track.attach_cm : path.aim_xyz_cm;
  const trigger = sample ? measured(sample.start) : stage(path);
  if (!trigger) return missing('no_endpoint_stand');
  const landing = sample ? { stop: measured(sample.stop.feet_cm, sample.surface), contact_cm: sample.contact }
    : touchdown(path);
  if (!landing) return missing('no_supported_landing');
  if (trigger.surface === landing.stop.surface) return missing('same_walk_face');
  if (sample && (distance(sample.match.track[direction === 'A_to_B' ? 'a_cm' : 'b_cm'], points_cm[0]) > 1 ||
      distance(sample.match.track[direction === 'A_to_B' ? 'b_cm' : 'a_cm'], points_cm.at(-1)) > 1))
    throw Error('Field and configuration endpoints disagree');
  const seconds = sample ? sample.stop.t_ms / 1000 : model.latch_s + (length_cm - aim_distance_cm) /
    model.cable_cm_s + model.exit_s + landing.fall_s + model.settle_s;
  const evidence = sample ? 'pc_observed' : 'estimated';
  return { link_id, device, direction, trigger, landing: landing.stop, seconds, evidence,
    observation: sample && { client: sample.client, sha256: sample.sha256 },
    geometry: { aim_xyz_cm, aim_distance_cm, entry_cm: points_cm[0], exit_cm: points_cm.at(-1),
      exit_xy, length_cm, contact_cm: landing.contact_cm, rail_cm: [aim_xyz_cm, ...points_cm.slice(i+1)] } };
}

try {
  const links = [], unplaced = [];
  for (const [device, pathsForDevice] of Object.entries(paths.entries)) {
    for (const [direction, path] of Object.entries(pathsForDevice)) {
      const row = buildLink(device, direction, path);
      (row.reason ? unplaced : links).push(row);
    }
  }
  if (links.filter(l => l.observation).length !== samples.filter(s => s.match.mesh_revision === mesh.meta.mesh_revision).length)
    throw Error('Missing or duplicate field direction on this mesh');
  const body = { schema: 'silver_spline_hooks.v1', map_id: paths.map_id, map_version: paths.map_version,
    mesh_revision: paths.mesh_revision, movement_sha256: paths.movement_sha256,
    source_bundle: paths.source_bundle, devices: Object.keys(paths.entries).length, model, links, unplaced };
  const data = { ...body, revision: hookRevision(body) };
  validateHooks(data, mesh);
  const file = join(root, 'navigation-spline-hooks.json');
  const tmp = file + '.' + process.pid + '.tmp';
  writeFileSync(tmp, JSON.stringify(data), { flag: 'wx' });
  renameSync(tmp, file);
  console.log(JSON.stringify({ file, devices: body.devices, directions: links.length + unplaced.length,
    linked: links.length, observed: links.filter(l => l.observation).length, unplaced: unplaced.length,
    revision: data.revision }));
} finally {
  mesh.close();
}
