// Directed fixed-hook actions. Only type 3 compensates for stance. No game input.
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { world, xyz, distance } from './navigation-mesh.mjs';
import { norm } from './navigation-clearance.mjs';

export const FIXED_OFFSET_CM = 38;
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
export const fixedRevision = body => sha(JSON.stringify(body));
export function fixedId(device, type = 3) {
  if (type !== 2 && type !== 3) throw Error('Unsupported fixed hook type');
  return 'SMHook|' + device + '|type' + type;
}

// Treat each ValidSteradian Vector4 as a cone axis and solid angle (sr).
// This is an offline stance filter only. A selected live prompt still takes precedence.
export function insideApproach(origin, { aim_xyz_cm, sectors, check_distance_cm }) {
  const [x,y,z] = origin.map((v,i)=>v-aim_xyz_cm[i]);
  const d = Math.hypot(x,y,z);
  if (d < .01 || (check_distance_cm != null && d > check_distance_cm)) return false;
  return sectors.some(([a,b,c,omega]) =>
    (a*x+b*y+c*z)/(Math.hypot(a,b,c)*d) >= 1-omega/(2*Math.PI)-1e-6);
}

// The endpoint is measured from DesiredLocation, not the camera, the visible
// marker, or the first sample with grounded=true. Keep the two heights separate.
export function fixedStop(origin, target, floorZ) {
  if (!xyz(origin) || !xyz(target) || !Number.isFinite(floorZ)) return null;
  const d = norm(origin, target);
  if (d < .01) return null;
  return [target[0] + FIXED_OFFSET_CM * (target[0]-origin[0])/d,
    target[1] + FIXED_OFFSET_CM * (target[1]-origin[1])/d, floorZ];
}

export function projectFixedStop(mesh, origin, target, base = mesh.locate(target), type = 3) {
  if (base.status !== 'ok' || !xyz(origin) || !xyz(target)) return null;
  // Type 2 models the first supported landing. Any drift before a settled
  // observation is measured independently when the route is resumed.
  if (type === 2) return { expected_feet_cm: base.feet_cm.slice(), surface: base.surface, feet_cm: base.feet_cm };
  if (type !== 3) return null;
  const expected_feet_cm = fixedStop(origin, target, base.feet_cm[2]);
  if (!expected_feet_cm) return null;
  const hit = mesh.locate(expected_feet_cm, { xy: .1, z: 20 });
  if (hit.status !== 'ok') return null;
  // The JS raycast reports t but no visited polygons. Pair its straight-line
  // wall check with a surface walk that verifies the actual destination layer.
  if (hit.surface !== base.surface) {
    const a = world(base.feet_cm), b = world(hit.feet_cm);
    const ray = mesh.query.raycast(base.surface,a,b);
    if (!ray.success || !(ray.t >= 1)) return null;
    const step = mesh.query.moveAlongSurface(base.surface,a,b,{ maxVisitedSize: 32 });
    if (!step.success || step.visited.length >= 32 || step.visited.at(-1) !== hit.surface ||
        Math.hypot(step.resultPosition.x-b.x,step.resultPosition.z-b.z) > .001) return null;
  }
  return { expected_feet_cm, surface: hit.surface, feet_cm: hit.feet_cm };
}

export function fixedSources(bytes, type = 3) {
  if (type !== 2 && type !== 3) throw Error('Unsupported fixed hook type');
  const sources = new Map();
  for (const row of JSON.parse(bytes).unverified_candidates) {
    if (row.kind !== 'SMHook' || row.fields?.SMHook_Type !== type) continue;
    const { device, fields } = row;
    const aim_xyz_cm = fields.SMHook_HookableLocation, configured_target_cm = fields.SMHook_DesiredLocation;
    if (!/^special:100\d*:[1-9]\d*$/.test(device) || sources.has(device) ||
        Number(device.split(':').at(-1)) !== fields.SMHook_SetupID || !xyz(aim_xyz_cm) || !xyz(configured_target_cm))
      throw Error('Invalid type ' + type + ' fixed hook ' + device);
    sources.set(device, { aim_xyz_cm, configured_target_cm });
  }
  return sources;
}

function checkSurvey({ revision, ...body }, meta, base = null) {
  const type = base ? 2 : 3;
  if (body.schema !== (base ? 'silver_fixed_hooks_type2.v1' : 'silver_fixed_hooks.v1') || body.map_id !== meta.map_id ||
      body.map_version !== meta.map_version || body.mesh_revision !== meta.mesh_revision ||
      body.hook_type !== type || body.offset_cm !== (base ? 0 : FIXED_OFFSET_CM) || revision !== fixedRevision(body) ||
      (base && (!base.revision || body.base_revision !== base.revision ||
         body.movement_sha256 !== base.movement_sha256 || !(body.devices > 0))) ||
      !Array.isArray(body.links) || !Array.isArray(body.unplaced) || body.devices !== body.links.length + body.unplaced.length)
    throw Error('Fixed hook survey revision mismatch. Rebuild navigation-fixed-hooks.json');
}

export function readFixedSurvey(root, meta, base = null) {
  const path = join(root, base ? 'navigation-fixed-hooks-type2.json' : 'navigation-fixed-hooks.json');
  if (!existsSync(path)) return null;
  const data = JSON.parse(readFileSync(path));
  checkSurvey(data, meta, base);
  const bytes = readFileSync(join(root, 'movement-links.json'));
  if (data.movement_sha256 !== sha(bytes)) throw Error('Fixed hook movement source mismatch');
  const sources = fixedSources(bytes, data.hook_type);
  for (const row of [...data.links, ...data.unplaced]) {
    const src = sources.get(row.device);
    if (!src || (row.geometry && (distance(src.aim_xyz_cm, row.geometry.aim_xyz_cm) > .001 ||
        distance(src.configured_target_cm, row.geometry.configured_target_cm) > .001)))
      throw Error('Fixed hook configuration mismatch ' + row.device);
    sources.delete(row.device);
  }
  if (sources.size) throw Error('Incomplete fixed hook survey');
  return data;
}

export function validateFixedHooks(data, mesh, baseSurvey = null) {
  checkSurvey(data, mesh.meta, baseSurvey);
  const type = data.hook_type;
  const ids = new Set();
  for (const { device, link_id } of [...data.links, ...data.unplaced]) {
    if (!/^special:100\d*:[1-9]\d*$/.test(device) || link_id !== fixedId(device, type) || ids.has(link_id) ||
        mesh.links.has(link_id) || mesh.vaults.has(link_id)) throw Error('Invalid fixed hook ID ' + link_id);
    ids.add(link_id);
  }
  for (const { link_id, trigger, landing, geometry: g, seconds, observation, evidence } of data.links) {
    if (!Number.isFinite(seconds) || seconds <= 0 || !['estimated','pc_observed'].includes(evidence) ||
        (evidence === 'pc_observed') !== !!observation || (type === 2 && observation &&
          (!xyz(observation.first_ground_cm) || observation.activation !== 'F' || observation.presses !== 1)) ||
        (observation && (!observation.client || !/^[a-f0-9]{64}$/.test(observation.sha256))) ||
        !g || ![g.aim_xyz_cm,g.configured_target_cm,g.base_feet_cm,g.expected_feet_cm].every(xyz) ||
        !Array.isArray(g.sectors) || !g.sectors.every(s => Array.isArray(s) && s.length === 4 &&
          s.every(Number.isFinite) && s[3] > 0 && s[3] <= 4*Math.PI && Math.hypot(...s.slice(0,3)) > .01) ||
        (g.check_distance_cm != null && !(Number.isFinite(g.check_distance_cm) && g.check_distance_cm > 0)))
      throw Error('Invalid fixed hook geometry ' + link_id);
    for (const a of [trigger,landing]) {
      if (!a || !xyz(a.feet_cm) || !mesh.byRef.has(a.surface) ||
          mesh.locate(a.feet_cm, { surface: a.surface, xy: .1, z: 1 }).status !== 'ok' ||
          (observation && (!xyz(a.observed_cm) || mesh.locate(a.observed_cm).surface !== a.surface ||
            ((a === trigger || type === 3) && norm(a.feet_cm, a.observed_cm) > .5) ||
            Math.abs(a.feet_cm[2]-a.observed_cm[2]) > 45)))
        throw Error('Invalid fixed hook anchor ' + link_id);
    }
    if (observation && type === 2) {
      const contact = observation.first_ground_cm;
      if (mesh.locate(contact).surface !== landing.surface || norm(contact,landing.feet_cm) > 35 ||
          Math.abs(contact[2]-landing.feet_cm[2]) > 20 || norm(contact,landing.observed_cm) > 42 ||
          Math.abs(landing.observed_cm[2]-landing.feet_cm[2]) > 20)
        throw Error('Invalid fixed hook first ground or slide ' + link_id);
    }
    if ((!observation || type === 2) && !insideApproach(trigger.feet_cm,g)) throw Error('Outside fixed hook sector ' + link_id);
    const base = mesh.locate(g.configured_target_cm);
    const stop = projectFixedStop(mesh, observation ? trigger.observed_cm : trigger.feet_cm, g.configured_target_cm, base, type);
    if (!stop || base.surface !== g.base_surface || distance(base.feet_cm,g.base_feet_cm) > .01 ||
        trigger.surface === landing.surface || stop.surface !== landing.surface ||
        distance(stop.feet_cm,landing.feet_cm) > .01 || distance(stop.expected_feet_cm,g.expected_feet_cm) > .001)
      throw Error('Invalid fixed hook landing ' + link_id);
  }
}

export function attachFixedHooks(mesh, survey, supplement = null) {
  validateFixedHooks(survey, mesh);
  if (supplement) {
    validateFixedHooks(supplement, mesh, survey);
    const devices = new Set([...survey.links, ...survey.unplaced].map(r => r.device));
    if ([...supplement.links, ...supplement.unplaced].some(r => devices.has(r.device)))
      throw Error('Ambiguous fixed hook device');
  }
  // The supplemental revision covers the exact base revision. Both types
  // must agree on a single active revision, including after a handoff.
  mesh.fixedHooks.clear();
  mesh.meta.fixed_hook_revision = supplement?.revision ?? survey.revision;
  mesh.unplacedFixedHooks = [...survey.unplaced, ...(supplement?.unplaced ?? [])];
  for (const group of supplement ? [survey, supplement] : [survey]) for (const row of group.links) {
    const { link_id, device, trigger, landing, evidence, geometry, observation } = row;
    mesh.fixedHooks.set(link_id, {
      link_id, kind: 'SMHook', hook_type: group.hook_type, device, setup_id: Number(device.split(':').at(-1)),
      from: mesh.byRef.get(trigger.surface), to: mesh.byRef.get(landing.surface),
      trigger_cm: trigger.feet_cm, landing_cm: landing.feet_cm, aim_xyz_cm: geometry.aim_xyz_cm,
      configured_target_cm: geometry.configured_target_cm, offset_cm: group.offset_cm,
      expected_feet_cm: geometry.expected_feet_cm, evidence, geometry, estimated_seconds: row.seconds,
      observation: observation && { ...observation, trigger_feet_cm: trigger.observed_cm,
        landing_feet_cm: landing.observed_cm },
      fixed_hook_revision: mesh.meta.fixed_hook_revision,
    });
  }
}
