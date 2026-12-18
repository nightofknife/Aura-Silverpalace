import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { scene } from './stable-fixtures.mjs';
import { attachHooks, hookRevision, validateHooks } from '../scripts/spline-hooks.mjs';

// Three islands. The first connection was observed in one direction only.
// The return lands two metres from the original departure on the first island.
const { world: mesh, nav, req } = scene({
  from: [3, 5], to: [43, 5, 6],
  rectangles: [[0,0,18,15], [28,0,46,15,6], [56,0,74,15,2]],
});
after(() => mesh.close());
mesh.meta.mesh_revision = 'mesh';
const stand = p => {
  const { status, surface, feet_cm } = mesh.locate(p);
  assert.equal(status, 'ok');
  return { surface, feet_cm, observed_cm: [...feet_cm] };
};
const A = stand([1100,700,0]), B = stand([3400,700,600]), C = stand([6200,700,200]);
function row(id, direction, trigger, landing, measured = false) {
  const device = 'special:100:' + id, link_id = ['SMFP',device,direction].join('|');
  const d = Math.sign(landing.feet_cm[0] - trigger.feet_cm[0]);
  const above = ([x,y,z],dx) => [x+dx*d,y,z+400];
  const entry_cm = above(trigger.feet_cm, 400), aim_xyz_cm = above(trigger.feet_cm, 500);
  const exit_cm = above(landing.feet_cm, -450);
  return { link_id, device, direction, trigger, landing, seconds: 5,
    evidence: measured ? 'pc_observed' : 'estimated',
    observation: measured ? { client: 'fixture', sha256: 'a'.repeat(64) } : undefined,
    geometry: { aim_xyz_cm, aim_distance_cm: 100, entry_cm, exit_cm, exit_xy: [d,0],
      contact_cm: landing.feet_cm, length_cm: 1600, rail_cm: [aim_xyz_cm, exit_cm] } };
}
const ab = row(10,'A_to_B',A,B,true), ba = row(10,'B_to_A',B,stand([1300,700,0]));
const bc = row(11,'A_to_B',stand([4000,700,600]),C);
const sign = body => ({ ...body, revision: hookRevision(body) });
const base = { schema: 'silver_spline_hooks.v1', ...mesh.meta, links: [ab,ba,bc], unplaced: [], devices: 2 };
const survey = sign(base);
const verified = { verified: true, available: true, mesh_revision: 'mesh',
  spline_hook_revision: survey.revision, seconds: 5 };
const observed = { ...req, spline_hooks: 'observed', route_style: 'stable' };
const reverse = { ...observed, feet_cm: req.goal_cm, goal_cm: req.feet_cm };
const beforeBuild = nav.plan(observed);
attachHooks(mesh, survey);

test('declared mode needs a matching survey, correct ground and endpoint-only geometry', () => {
  assert.equal(beforeBuild.status, 'spline_hooks_unavailable');
  assert.throws(() => validateHooks({ ...survey, links: [] }, mesh), /revision/);
  assert.throws(() => validateHooks(sign({ ...base, mesh_revision: 'new' }), mesh), /revision/);
  assert.throws(() => validateHooks(sign({ ...base, links: [ab,ab] }), mesh), /direction/);
  const bad = structuredClone(base);
  bad.links[0].geometry.aim_distance_cm = 800;
  assert.throws(() => validateHooks(sign(bad), mesh), /geometry/);
  const aerial = structuredClone(base);
  aerial.links[0].trigger.feet_cm[2] += 400;
  assert.throws(() => validateHooks(sign(aerial), mesh), /anchor/);
});

test('walk cache stays separate, return and unmeasured routes require explicit selection', () => {
  assert.notEqual(nav.plan(req).status, 'ok');
  assert.equal(nav.plan({ ...observed, spline_hooks: 'middle' }).status, 'invalid_spline_hooks');
  assert.notEqual(nav.plan(reverse).status, 'ok');
  const back = nav.plan({ ...reverse, spline_hooks: 'estimated' });
  assert.equal(back.segments[1].link_id, ba.link_id);
  assert.equal(back.segments[1].evidence, 'estimated');
  assert.deepEqual(back.segments[1].end.feet_cm, ba.landing.feet_cm);
  assert.notDeepEqual(back.segments[1].end.feet_cm, A.feet_cm);
  assert.equal(nav.plan({ ...observed, capabilities: [] }).status, 'conditions_unmet');
  assert.equal(nav.plan({ ...observed, disabled: [ab.link_id] }).status, 'temporarily_blocked');
  assert.equal(nav.plan({ ...observed, disabled: [ba.link_id] }).status, 'ok');
  assert.notEqual(nav.plan(req).status, 'ok');
});

test('multiple transfers split ground legs, probe stops at the first exit, landing is replanned', () => {
  const route = nav.plan({ ...observed, goal_cm: [7000,700,200], spline_hooks: 'estimated' });
  assert.equal(route.status, 'ok');
  assert.equal(route.planning_only, true);
  assert.deepEqual(route.segments.map(s => s.kind), ['walk','SMFP','walk','SMFP','walk']);
  const [walk, action, next, transfer] = route.segments;
  assert.equal(action.direction, 'A_to_B');
  assert.equal(action.planning_only, true);
  assert.equal(action.recheck_before_use, true);
  assert.equal(action.evidence, 'pc_observed');
  assert.equal(action.link_id, ab.link_id);
  assert.equal(transfer.link_id, bc.link_id);
  assert.deepEqual(walk.end.aim_xyz_cm, ab.geometry.aim_xyz_cm);
  assert.deepEqual(walk.corners_cm.at(-1), A.feet_cm);
  assert.deepEqual(next.corners_cm[0], B.feet_cm);
  assert.deepEqual(next.corners_cm.at(-1), bc.trigger.feet_cm);
  assert.equal(action.end.arrival, 'relocalize');
  assert.equal(route.estimated_seconds, route.segments.reduce((t,s) => t+s.estimated_seconds, 0));
  const route_revision = route.route_revision;
  assert.equal(nav.probe({ route_revision, feet_cm: B.feet_cm }).status, 'outside_corridor');
  const air = nav.update({ route_revision, grounded: false, feet_cm: ab.geometry.aim_xyz_cm });
  assert.equal(air.pending_link, ab.link_id);
  assert.equal(air.status, 'airborne');
  const landed = nav.update({ route_revision, grounded: true, feet_cm: B.feet_cm });
  assert.equal(landed.segments[1].link_id, bc.link_id);
  assert.ok(landed.route_revision > route_revision);
  assert.equal(nav.update({ route_revision, grounded: true, feet_cm: A.feet_cm }).status, 'discard_stale');
});

test('an explicit state takes priority over a preview, and refresh cannot inherit a permit', () => {
  const grant = state => ({ ...req, capabilities: ['SMFP'], link_states: { [ab.link_id]: state } });
  assert.equal(nav.plan(grant({ ...verified, spline_hook_revision: 'stale' })).status, 'link_unverified');
  assert.equal(nav.plan({ ...observed, ...grant({ ...verified, available: false }) }).status, 'temporarily_blocked');
  const route = nav.plan(grant({ ...verified, ready_in_ms: 12000 }));
  assert.equal(route.status, 'ok');
  assert.equal(route.segments[1].planning_only, false);
  assert.equal(route.segments[0].estimated_seconds + route.segments[1].wait_seconds, 12);
  assert.notEqual(nav.update({ route_revision: route.route_revision, grounded: true, feet_cm: A.feet_cm }).status, 'ok');
  const fresh = nav.plan(observed);
  const old = nav.update({ route_revision: fresh.route_revision, grounded: true,
    feet_cm: A.feet_cm, spline_hook_revision: 'other' });
  assert.equal(old.status, 'relocalize');
  assert.equal(nav.plan({ ...observed, spline_hook_revision: 'other' }).status, 'spline_hook_revision_mismatch');
});
