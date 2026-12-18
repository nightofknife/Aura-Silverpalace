// Optional directed links between two *ground* polygons. The cable, aim target
// and measured feet remain distinct. No gameplay action is authorized here.
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const xyz = p => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);
const gap = (a, b) => Math.hypot(...a.map((v, i) => v - b[i]));
export const hookRevision = body => sha(JSON.stringify(body));

function checkSurvey({ revision, ...data }, meta) {
  if (data.schema !== 'silver_spline_hooks.v1' || data.map_id !== meta.map_id ||
      data.map_version !== meta.map_version || data.mesh_revision !== meta.mesh_revision ||
      revision !== hookRevision(data) || !Array.isArray(data.links) || !Array.isArray(data.unplaced))
    throw Error('Spline hook survey revision mismatch. Rebuild navigation-spline-hooks.json');
}

export function validateHooks(data, mesh) {
  checkSurvey(data, mesh.meta);
  const keys = new Set(), devices = new Set();
  for (const row of [...data.links, ...data.unplaced]) {
    const id = row.link_id;
    if (!/^special:\d+:[1-9]\d*$/.test(row.device) || !['A_to_B','B_to_A'].includes(row.direction) ||
        id !== ['SMFP',row.device,row.direction].join('|') ||
        keys.has(id) || mesh.links.has(id) || mesh.vaults.has(id)) throw Error('Invalid spline direction ' + id);
    keys.add(id);
    devices.add(row.device);
  }
  if (devices.size !== data.devices) throw Error('Incomplete hook survey');
  for (const row of data.links) {
    const g = row.geometry;
    if (!Number.isFinite(row.seconds) || row.seconds <= 0 || !['estimated','pc_observed'].includes(row.evidence) ||
        (row.evidence === 'pc_observed') !== !!row.observation ||
        (row.observation && (!row.observation.client || !/^[a-f0-9]{64}$/.test(row.observation.sha256))) ||
        !g || ![g.entry_cm,g.aim_xyz_cm,g.exit_cm,g.contact_cm].every(xyz) ||
        !Number.isFinite(g.length_cm) || g.length_cm <= 0 || !Number.isFinite(g.aim_distance_cm) ||
        g.aim_distance_cm < 0 || g.aim_distance_cm > Math.min(250, g.length_cm * .2) ||
        gap(g.aim_xyz_cm, g.entry_cm) > g.aim_distance_cm + 2 ||
        !Array.isArray(g.exit_xy) || g.exit_xy.length !== 2 || !g.exit_xy.every(Number.isFinite) ||
        Math.abs(Math.hypot(...g.exit_xy)-1) > .001 ||
        !Array.isArray(g.rail_cm) || g.rail_cm.length < 2 || !g.rail_cm.every(xyz) ||
        gap(g.rail_cm[0],g.aim_xyz_cm) > .1 || gap(g.rail_cm.at(-1),g.exit_cm) > .1)
      throw Error('Invalid spline geometry ' + row.link_id);
    for (const anchor of [row.trigger, row.landing]) {
      if (!anchor || !xyz(anchor.feet_cm) || !mesh.byRef.has(anchor.surface) ||
          (row.observation && (!xyz(anchor.observed_cm) ||
            Math.hypot(anchor.feet_cm[0]-anchor.observed_cm[0], anchor.feet_cm[1]-anchor.observed_cm[1]) > .5 ||
            Math.abs(anchor.feet_cm[2]-anchor.observed_cm[2]) > 45)) ||
          mesh.locate(anchor.feet_cm, { surface: anchor.surface, xy: .1, z: 1 }).status !== 'ok')
        throw Error('Invalid spline ground anchor ' + row.link_id);
    }
    if (row.trigger.surface === row.landing.surface) throw Error('Identical spline surfaces ' + row.link_id);
  }
}

export function readHookSurvey(root, meta) {
  const path = join(root, 'navigation-spline-hooks.json');
  if (!existsSync(path)) return null;
  const data = JSON.parse(readFileSync(path));
  if (data.movement_sha256 !== sha(readFileSync(join(root, 'movement-links.json'))))
    throw Error('Spline movement source mismatch');
  checkSurvey(data, meta);
  return data;
}

export function attachHooks(mesh, survey) {
  validateHooks(survey, mesh);
  mesh.meta.spline_hook_revision = survey.revision;
  mesh.unplacedHooks = survey.unplaced;
  for (const row of survey.links) {
    const { link_id, device, direction, evidence, geometry, trigger, landing, observation } = row;
    mesh.splineHooks.set(link_id, {
      link_id, kind: 'SMFP', device, direction, setup_id: Number(device.split(':').at(-1)),
      from: mesh.byRef.get(trigger.surface), to: mesh.byRef.get(landing.surface),
      trigger_cm: trigger.feet_cm, landing_cm: landing.feet_cm, aim_xyz_cm: geometry.aim_xyz_cm,
      evidence, geometry, estimated_seconds: row.seconds,
      observation: observation && { ...observation, trigger_feet_cm: trigger.observed_cm,
        landing_feet_cm: landing.observed_cm },
      spline_hook_revision: survey.revision,
    });
  }
}

export function describeHook(mesh, link, full = false) {
  const { from, to, geometry, ...details } = link;
  return { ...details, from_surface: mesh.polys[from].ref, to_surface: mesh.polys[to].ref,
    verified: false, recheck_before_use: true, ...(full ? { geometry } : {}) };
}
