import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { scene } from './stable-fixtures.mjs';
import { attachHooks, hookRevision } from '../scripts/spline-hooks.mjs';
import { attachFixedHooks, fixedId, fixedRevision, fixedSources, fixedStop, insideApproach,
  projectFixedStop, validateFixedHooks } from '../scripts/fixed-hooks.mjs';

const { world: mesh, nav, req } = scene({
  from:[3,5], to:[43,5,6], rectangles:[[0,0,18,15], [28,0,46,15,6], [56,0,74,15,12]],
});
after(()=>mesh.close());
mesh.meta.mesh_revision = 'fixture';
function site(p) {
  const {status,surface,feet_cm} = mesh.locate(p);
  assert.equal(status,'ok');
  return {surface,feet_cm};
}
function fixture(id, origin, goal, observed=false) {
  const device = 'special:100:' + id;
  const trigger = site(origin), base = site(goal);
  const stop = projectFixedStop(mesh,trigger.feet_cm,goal);
  const landing = {surface:stop.surface,feet_cm:stop.feet_cm};
  if (observed) {
    trigger.observed_cm = trigger.feet_cm.slice();
    landing.observed_cm = landing.feet_cm.slice();
  }
  return {device, link_id:fixedId(device), trigger, landing, seconds:1.5,
    evidence:observed?'pc_observed':'estimated',
    observation:observed ? {client:'fixture',sha256:'b'.repeat(64)} : undefined,
    geometry:{aim_xyz_cm:[goal[0]-200,goal[1]+170,goal[2]+50],configured_target_cm:goal,
      sectors:[[-300,0,0,2*Math.PI]],check_distance_cm:null,
      base_feet_cm:base.feet_cm, base_surface:base.surface, expected_feet_cm:stop.expected_feet_cm}};
}
const a = fixture(15,[1100,700,0],[3400,700,600],true);
const b = fixture(16,[4000,700,600],[6200,700,1200]);
const sign = body => ({...body,revision:fixedRevision(body)});
const body = {schema:'silver_fixed_hooks.v1',...mesh.meta,hook_type:3,offset_cm:38,links:[a,b],unplaced:[],devices:2};
const data = sign(body);
const observed = {...req,fixed_hooks:'observed',route_style:'stable'};
const estimated = {...observed,goal_cm:[7000,700,1200],fixed_hooks:'estimated'};
const missing = nav.plan(observed);
attachFixedHooks(mesh,data);

test('type 3 only, full identity and revision, validate the computed offset not just the stored floor',()=>{
  const src = {kind:'SMHook',device:a.device,fields:{SMHook_Type:3,SMHook_SetupID:15,
    SMHook_DesiredLocation:[1,2,3],SMHook_HookableLocation:[0,1,1]}};
  const source = list=>fixedSources(JSON.stringify({unverified_candidates:list}));
  const other = [0,1,2,'3'].map(t=>({...src,fields:{...src.fields,SMHook_Type:t}}));
  assert.deepEqual([...source([src,...other,{...src,kind:'SMFP'}]).keys()],[a.device]);
  assert.throws(()=>source([src,src]),/Invalid type 3/);
  assert.equal(missing.status,'fixed_hooks_unavailable');
  assert.throws(()=>validateFixedHooks({...data,revision:'old'},mesh),/revision/);
  assert.throws(()=>validateFixedHooks(sign({...body,mesh_revision:'old'}),mesh),/revision/);
  assert.throws(()=>validateFixedHooks(sign({...body,hook_type:2}),mesh),/revision/);
  assert.throws(()=>validateFixedHooks(sign({...body,offset_cm:0}),mesh),/revision/);
  assert.throws(()=>validateFixedHooks(sign({...body,links:[a,a]}),mesh),/ID/);
  const invalid = structuredClone(body);
  invalid.links[1].landing.feet_cm = b.geometry.base_feet_cm;
  assert.throws(()=>validateFixedHooks(sign(invalid),mesh),/landing/);
  const wrongSide = structuredClone(body);
  wrongSide.links[1].geometry.sectors[0][0] *= -1;
  assert.throws(()=>validateFixedHooks(sign(wrongSide),mesh),/sector/);
});

test('authored approach cones are evaluated at the marker and respect an optional distance',()=>{
  const geometry = {aim_xyz_cm:[700,100,20], sectors:[[-300,0,0,1.840302]],check_distance_cm:500};
  assert.ok(insideApproach([350,100,20],geometry));
  assert.ok(!insideApproach([350,100,-336],geometry));
  assert.ok(!insideApproach([190,100,20],geometry));
  assert.ok(!insideApproach([960,100,20],geometry));
  geometry.sectors.push([300,0,0,Math.PI]);
  assert.ok(insideApproach([960,100,20],geometry));
});

test('horizontal compensation follows the origin, keeps base Z and does not jump a ledge',()=>{
  assert.deepEqual(fixedStop([0,0,-300],[300,400,490],500),[322.8,430.4,500]);
  assert.deepEqual(fixedStop([300,650,900],[300,400,490],500),[300,362,500]);
  assert.equal(fixedStop([10,10,0],[10,10,900],900),null);
  assert.equal(fixedStop([NaN,0,0],[1,0,0],1),null);
  assert.equal(projectFixedStop(mesh,[0,0,0],[3400,700,1200]),null);
  const edge = Array.from({length:100},(_,i)=>[1800-i,700,0]).find(p=>mesh.locate(p).status==='ok');
  assert.ok(edge);
  assert.equal(projectFixedStop(mesh,[500,700,0],edge),null);
  const across = projectFixedStop(mesh,[500,700,0],[945,700,0]);
  assert.ok(across);
  assert.notEqual(across.surface,site([945,700,0]).surface);
});

test('a fixed hook is one-way, independent of the walk cache and explicitly selected',()=>{
  assert.notEqual(nav.plan(req).status,'ok');
  assert.equal(nav.plan({...req,fixed_hooks:true}).status,'invalid_fixed_hooks');
  assert.equal(nav.plan({...observed,capabilities:[]}).status,'conditions_unmet');
  assert.equal(nav.plan({...observed,capabilities:['SMFP']}).status,'conditions_unmet');
  assert.equal(nav.plan({...observed,disabled:[a.link_id]}).status,'temporarily_blocked');
  assert.notEqual(nav.plan({...observed,feet_cm:req.goal_cm,goal_cm:req.feet_cm}).status,'ok');
  assert.notEqual(nav.plan({...estimated,fixed_hooks:'observed'}).status,'ok');
  const route = nav.plan({...observed,capabilities:['SMHook']});
  assert.equal(route.status,'ok');
  assert.ok(route.planning_only);
  const [walk,hook,tail] = route.segments;
  assert.deepEqual(route.segments.map(s=>s.kind),['walk','SMHook','walk']);
  assert.deepEqual(walk.end.aim_xyz_cm,a.geometry.aim_xyz_cm);
  assert.deepEqual(hook.trigger.feet_cm,a.trigger.feet_cm);
  assert.deepEqual(hook.configured_target_cm,[3400,700,600]);
  assert.deepEqual(hook.expected_feet_cm,[3438,700,a.geometry.base_feet_cm[2]]);
  assert.equal(hook.evidence,'pc_observed');
  assert.equal(hook.offset_cm,38);
  assert.equal(hook.hook_type,3);
  assert.equal(hook.fixed_hook_revision,data.revision);
  assert.ok(hook.planning_only && hook.recheck_before_use);
  assert.equal(hook.end.arrival,'relocalize');
  assert.deepEqual(tail.corners_cm[0],hook.end.feet_cm);
  assert.notEqual(nav.update({route_revision:route.route_revision,grounded:true,feet_cm:req.feet_cm,
    fixed_hooks:null}).status,'ok');
  assert.notEqual(nav.plan(req).status,'ok');
});

test('fresh link state overrides preview and never persists implicitly',()=>{
  const verified = {mesh_revision:'fixture',fixed_hook_revision:data.revision,verified:true,available:true,seconds:2};
  const grant = changes=>({...observed,capabilities:['SMHook'],link_states:{[a.link_id]:{...verified,...changes}}});
  assert.equal(nav.plan(grant({fixed_hook_revision:'old'})).status,'link_unverified');
  assert.equal(nav.plan(grant({available:false})).status,'temporarily_blocked');
  assert.equal(nav.plan({...req,link_states:{'made-up':verified}}).status,'invalid_link_state');
  const route = nav.plan({...grant({ready_in_ms:9000}),fixed_hooks:null});
  assert.equal(route.status,'ok');
  assert.equal(route.segments[1].planning_only,false);
  assert.equal(route.segments[0].estimated_seconds+route.segments[1].wait_seconds,9);
  assert.notEqual(nav.update({route_revision:route.route_revision,grounded:true,feet_cm:req.feet_cm}).status,'ok');
  assert.equal(nav.plan({...observed,fixed_hook_revision:'wrong'}).status,'fixed_hook_revision_mismatch');
  const r = nav.plan(observed);
  assert.equal(nav.update({route_revision:r.route_revision,grounded:true,feet_cm:req.feet_cm,
    fixed_hook_revision:'old'}).status,'relocalize');
});

test('only ground legs are walkable, reacquire the actual exit, drop stale updates',()=>{
  const route = nav.plan(estimated);
  assert.deepEqual(route.segments.map(s=>s.kind),['walk','SMHook','walk','SMHook','walk']);
  const rev = route.route_revision;
  assert.equal(nav.probe({route_revision:rev,feet_cm:a.landing.feet_cm}).status,'outside_corridor');
  const air = nav.update({route_revision:rev,grounded:false,feet_cm:a.geometry.aim_xyz_cm});
  assert.equal(air.pending_link,a.link_id);
  assert.equal(air.status,'airborne');
  const rest = nav.update({route_revision:rev,grounded:true,feet_cm:[3440,710,600]});
  assert.equal(rest.segments[1].link_id,b.link_id);
  assert.deepEqual(rest.segments[0].corners_cm[0],site([3440,710,600]).feet_cm);
  assert.equal(nav.update({route_revision:rev,grounded:true,feet_cm:req.feet_cm}).status,'discard_stale');
});

test('fixed and sliding hooks can be chained without sharing permissions, geometry or offset',()=>{
  const device = 'special:100:22', direction = 'A_to_B';
  const aim_xyz_cm = [4300,700,900], exit_cm = [6000,700,1500];
  const row = {device,direction,link_id:['SMFP',device,direction].join('|'),
    evidence:'estimated',seconds:4,trigger:b.trigger,landing:b.landing,
    geometry:{entry_cm:[4200,700,900],aim_xyz_cm,exit_cm,aim_distance_cm:100,exit_xy:[1,0],
      length_cm:1900,rail_cm:[aim_xyz_cm,exit_cm],contact_cm:b.landing.feet_cm}};
  const body = {schema:'silver_spline_hooks.v1',...mesh.meta,devices:1,links:[row],unplaced:[]};
  attachHooks(mesh,{...body,revision:hookRevision(body)});
  const request = {...estimated,fixed_hooks:'observed',spline_hooks:'estimated'};
  const r = nav.plan(request);
  assert.deepEqual(r.segments.map(s=>s.kind),['walk','SMHook','walk','SMFP','walk']);
  assert.equal(r.segments[3].offset_cm,undefined);
  assert.equal(r.segments[1].direction,undefined);
  assert.equal(nav.plan({...request,capabilities:['SMHook']}).status,'conditions_unmet');
});
