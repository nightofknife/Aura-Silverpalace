// node build-fixed-hooks.mjs <navigation> <source with .work/logic>
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { distance, loadMesh } from './navigation-mesh.mjs';
import { ClearanceField, norm, room } from './navigation-clearance.mjs';
import { fixedId, fixedRevision, fixedSources, FIXED_OFFSET_CM, insideApproach, projectFixedStop,
  validateFixedHooks } from './fixed-hooks.mjs';

if (process.argv.length !== 4) throw Error('Expected a PC navigation directory and a source directory');
const root = resolve(process.argv[2]);
const raw = readFileSync(join(root,'movement-links.json'));
const sources = fixedSources(raw);
const exporter = fileURLToPath(new URL('../../reproduction/python/export_hook_index.py',import.meta.url));
const config = JSON.parse(execFileSync(process.env.GRAYBOX_PYTHON || 'python',
  ['-B','-X','utf8',exporter,root,resolve(process.argv[3]),'--fixed-routes']));
if (!sources.size || config.schema !== 'silver_fixed_paths.v1' || sources.size !== Object.keys(config.entries).length ||
    config.movement_sha256 !== createHash('sha256').update(raw).digest('hex'))
  throw Error('Type 3 source configuration mismatch');
const samples = [30071, 30026, 30059].map(id => JSON.parse(readFileSync(
  new URL('../../../../docs/research/pc-fixed-hook-' + id + '.json', import.meta.url))));
const mesh = await loadMesh(root, { vaults: false, splineHooks: false, fixedHooks: false });
const field = new ClearanceField(mesh, [], 180);
const margin = hit => room(field.nearby(mesh.byRef.get(hit.surface)),hit.feet_cm);
function anchor(hit, observed_cm) {
  return { surface: hit.surface, feet_cm: hit.feet_cm, margin_cm: Math.round(margin(hit)*100)/100, observed_cm };
}

// These are search windows for a single preview stance, not trigger conditions.
// Look outwards from the ledge on the marker side, over the nearest lower floor.
const model = { lateral_step_cm: 50, angular_step_deg: 7.5, half_angle_deg: 60, preferred_xy_cm: 550,
  min_rise_cm: 180, max_rise_cm: 1000, min_aim_xy_cm: 250, max_aim_distance_cm: 1100,
  trigger_clearance_cm: 45, landing_clearance_cm: 25, overhead_s: .5, speed_cm_s: 960 };
function stages(source) {
  const { configured_target_cm: target, aim_xyz_cm: aim } = source;
  const axes = source.sectors.filter(([x,y])=>Math.hypot(x,y)>.01);
  const headings = axes.map(([x,y])=>Math.atan2(y,x));
  if (!headings.length && norm(aim,target) >= 1)
    headings.push(Math.atan2(aim[1]-target[1],aim[0]-target[0]));
  const candidates = [];
  // Sample around HookableLocation. DesiredLocation is on the far side of
  // the ledge and can be several metres away from the aiming point.
  for (const facing of headings) for (let deg = -model.half_angle_deg; deg <= model.half_angle_deg; deg += model.angular_step_deg) {
    const angle = facing + deg*Math.PI/180;
    for (let d = model.min_aim_xy_cm; d <= model.max_aim_distance_cm; d += model.lateral_step_cm) {
      const p = [aim[0]+d*Math.cos(angle),aim[1]+d*Math.sin(angle),target[2]];
      const col = mesh.surfaces(p,{ z: model.max_rise_cm });
      if (col.status !== 'ok') continue;
      const below = col.candidates.filter(c => c.feet_cm[2] <= p[2]+45);
      if (!below.length) continue;
      const high = Math.max(...below.map(c=>c.feet_cm[2]));
      if (p[2]-high < model.min_rise_cm) continue;
      const hit = mesh.locate([p[0],p[1],high], { z: 1 });
      if (hit.status !== 'ok' || distance(hit.feet_cm,aim) > model.max_aim_distance_cm ||
          !insideApproach(hit.feet_cm,source)) continue;
      const gap = margin(hit);
      if (gap < model.trigger_clearance_cm) continue;
      const value = gap - .25*Math.abs(d-model.preferred_xy_cm) - 1.5*Math.abs(deg);
      candidates.push({hit,value});
    }
  }
  return candidates.sort((a,b)=>b.value-a.value).map(c=>c.hit);
}

function build(device, source) {
  const key = { device, link_id: fixedId(device) };
  const missing = reason => ({ ...key, reason });
  const sample = samples.find(s=>s.device === device && s.mesh_revision === mesh.meta.mesh_revision);
  const { aim_xyz_cm: aim, configured_target_cm: target } = source;
  const base = mesh.locate(target);
  if (base.status !== 'ok') return missing(base.status === 'outside_coverage'
    ? (mesh.surfaces(target).status === 'ok' ? 'height_unresolved' : 'no_surface') : base.status);
  const before = sample?.before, after = sample?.settled;
  if (sample && (sample.hook_type !== 3 || sample.map_id !== mesh.meta.map_id ||
      sample.map_version !== mesh.meta.map_version || !after.stationary || !after.grounded ||
      distance(before.aim_cm,aim) > .01 || distance(before.configured_target_cm,target) > .01 ||
      before.expected_surface !== base.surface)) throw Error('Field observation mismatch ' + device);
  const candidates = sample ? [mesh.locate(before.feet_cm)] : stages(source);
  if (!candidates.length) return missing('no_supported_stance');
  if (sample && (candidates[0].status !== 'ok' || candidates[0].surface !== before.surface))
    throw Error('Field stance mismatch ' + device);
  let start, stop, reason = 'unsupported_offset';
  for (const candidate of candidates) {
    const hit = projectFixedStop(mesh, before?.feet_cm ?? candidate.feet_cm, target, base);
    if (!hit) continue;
    if (hit.surface === candidate.surface) { reason = 'same_walk_face'; continue; }
    if (!sample && margin(hit) < model.landing_clearance_cm) { reason = 'landing_near_edge'; continue; }
    start = candidate;
    stop = hit;
    break;
  }
  if (!stop) return missing(reason);
  if (sample && (stop.surface !== sample.actual_stop_surface || norm(stop.expected_feet_cm,after.feet_cm) > .1 ||
      Math.abs(stop.expected_feet_cm[2]-after.feet_cm[2]) > 20)) throw Error('Field stop mismatch ' + device);
  return { ...key, trigger: anchor(start,before?.feet_cm), landing: anchor(stop,after?.feet_cm),
    evidence: sample ? 'pc_observed' : 'estimated',
    seconds: sample ? after.elapsed_ms / 1000 : model.overhead_s + distance(start.feet_cm,target)/model.speed_cm_s,
    observation: sample && { client: sample.client, sha256: sample.sha256['after.jsonl'] },
    geometry: { ...source, base_surface: base.surface, base_feet_cm: base.feet_cm, expected_feet_cm: stop.expected_feet_cm } };
}

try {
  if (['map_id','map_version','mesh_revision'].some(k=>mesh.meta[k]!==config[k]))
    throw Error('Fixed hook map mismatch');
  const links = [], unplaced = [];
  for (const [device, source] of sources) {
    const entry = config.entries[device];
    if (!entry || distance(entry.aim_xyz_cm,source.aim_xyz_cm) > .001 ||
        distance(entry.configured_target_cm,source.configured_target_cm) > .001)
      throw Error('Fixed hook coordinates changed ' + device);
    const row = build(device,entry);
    (row.reason ? unplaced : links).push(row);
  }
  const observed = links.filter(row=>row.observation).length;
  if (observed !== samples.filter(s=>s.mesh_revision === mesh.meta.mesh_revision).length)
    throw Error('Missing type 3 observation on the field map');
  const { map_id, map_version, mesh_revision } = mesh.meta;
  const body = { schema:'silver_fixed_hooks.v1', map_id, map_version, mesh_revision, hook_type:3,
    movement_sha256: config.movement_sha256, source_bundle: config.source_bundle, devices:sources.size,
    offset_cm:FIXED_OFFSET_CM, model, links, unplaced };
  const data = { ...body, revision: fixedRevision(body) };
  validateFixedHooks(data,mesh);
  const file = join(root,'navigation-fixed-hooks.json');
  const tmp = file + '.' + process.pid + '.tmp';
  writeFileSync(tmp,JSON.stringify(data),{flag:'wx'});
  renameSync(tmp,file);
  console.log(JSON.stringify({ file, devices:body.devices, linked:links.length, observed,
    unplaced:Object.fromEntries(Object.entries(Object.groupBy(unplaced,r=>r.reason)).map(([k,v])=>[k,v.length])),
    revision:data.revision }));
} finally {
  mesh.close();
}
