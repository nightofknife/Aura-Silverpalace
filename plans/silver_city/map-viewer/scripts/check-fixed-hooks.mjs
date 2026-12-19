// Offline replay of all generated links and the PC field observations.
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { cm, distance, loadMesh } from './navigation-mesh.mjs';
import { NavigationPlanner } from './navigation-planner.mjs';
import { norm } from './navigation-clearance.mjs';

if (process.argv.length !== 4) throw Error('Expected a navigation directory and a report directory');
const dir = resolve(process.argv[3]);
mkdirSync(dir,{recursive:true});
const mesh = await loadMesh(resolve(process.argv[2]),{vaults:false});
const nav = new NavigationPlanner(mesh);
const save = (name,value) => writeFileSync(join(dir,name+'.json'),JSON.stringify(value,null,2)+'\n');
const report = { ...mesh.meta, observed:0, estimated:0, crossed_face:0, chosen:0, with_walks:0,
  unplaced:mesh.unplacedFixedHooks, links:[] };

// Extend the route to two real ground points, preferably about 10 m away.
function extend(id, anchor, before) {
  const choices = mesh.polys[id].region.members.map(i=>cm(mesh.polys[i].point));
  choices.sort((a,b)=>Math.abs(distance(a,anchor)-1000)-Math.abs(distance(b,anchor)-1000));
  for (const p of [...choices.slice(0,12), cm(mesh.polys[id].point)]) {
    const q = mesh.locate(p);
    if (q.status !== 'ok' || norm(q.feet_cm,anchor) < 10) continue;
    const walk = nav.plan({ feet_cm: before ? q.feet_cm : anchor, goal_cm: before ? anchor : q.feet_cm });
    if (walk.status === 'ok' && walk.segments[0].length_cm < 6000) return q.feet_cm;
  }
  return anchor;
}

try {
  assert.ok(mesh.meta.fixed_hook_revision);
  for (const link of mesh.fixedHooks.values()) {
    const { link_id, from, to, trigger_cm, landing_cm, configured_target_cm, expected_feet_cm, observation } = link;
    const fixed_hooks = observation ? 'observed' : 'estimated';
    report[observation ? 'observed' : 'estimated']++;
    if (mesh.polys[to].ref !== link.geometry.base_surface) report.crossed_face++;
    const origin = observation?.trigger_feet_cm ?? trigger_cm;
    const d = norm(configured_target_cm,origin);
    const xy = configured_target_cm.slice(0,2).map((v,i)=>v+38*(v-origin[i])/d);
    assert.ok(norm(xy,expected_feet_cm)<.001 && norm(xy,landing_cm)<.1);
    const direct = nav.plan({ feet_cm:origin, goal_cm:observation?.landing_feet_cm ?? landing_cm, fixed_hooks });
    assert.equal(direct.status,'ok',link_id);
    if (direct.segments.some(s=>s.link_id===link_id)) report.chosen++;
    const feet_cm = extend(from,trigger_cm,true), goal_cm = extend(to,landing_cm,false);
    const tour = nav.plan({ feet_cm, goal_cm, fixed_hooks, grounded:true, route_style:'stable' });
    const actions = tour.segments?.filter(s=>s.kind==='SMHook') ?? [];
    for (const action of actions) {
      assert.ok(action.planning_only && action.recheck_before_use && action.hook_type===3);
      assert.equal(action.fixed_hook_revision,mesh.meta.fixed_hook_revision);
      assert.equal(action.offset_cm,38);
    }
    const row = { link_id, evidence:link.evidence, status:tour.status, reason:tour.reason,
      direct:direct.segments.filter(s=>s.link_id).map(s=>s.link_id), actions:actions.map(a=>a.link_id),
      before_cm:tour.segments?.[0].length_cm, after_cm:tour.segments?.at(-1).length_cm,
      seconds:tour.estimated_seconds };
    report.links.push(row);
    if (row.before_cm > 0 && row.after_cm > 0 && row.actions.includes(link_id)) report.with_walks++;
    if (!observation) continue;
    assert.ok(norm(expected_feet_cm,observation.landing_feet_cm)<.01);
    assert.deepEqual(row.direct,[link_id]);
    assert.deepEqual(row.actions,[link_id]);
    assert.deepEqual(tour.segments.map(s=>s.kind),['walk','SMHook','walk']);
    const [approach,hook,tail] = tour.segments;
    assert.ok(Math.min(row.before_cm,row.after_cm)>100);
    assert.deepEqual(approach.end.aim_xyz_cm,hook.aim_xyz_cm);
    assert.deepEqual(tail.corners_cm[0],hook.end.feet_cm);
    let rev = tour.route_revision;
    for (const point of approach.corners_cm) {
      const next = nav.update({route_revision:rev,feet_cm:point,grounded:true,compact:true});
      assert.equal(next.status,'ok');
      assert.equal(next.segments[1].link_id,link_id);
      rev = next.route_revision;
    }
    const air = nav.update({route_revision:rev,grounded:false,feet_cm:hook.aim_xyz_cm});
    assert.equal(air.pending_link,link_id);
    const rest = nav.update({route_revision:rev,grounded:true,feet_cm:observation.landing_feet_cm});
    assert.equal(rest.status,'ok');
    assert.deepEqual(rest.segments.map(s=>s.kind),['walk']);
    assert.ok(rest.route_revision>rev);
    assert.equal(nav.update({route_revision:rev,grounded:true,feet_cm}).status,'discard_stale');
    assert.ok(!nav.plan({feet_cm,goal_cm,fixed_hooks,disabled:[link_id]}).segments?.some(s=>s.link_id===link_id));
    save('cross-'+link.setup_id,{tour,air,rest});
  }
  save('fixed-hook-check',report);
  const {links,unplaced,...counts}=report;
  console.log(JSON.stringify({ ...counts, total:links.length, unplaced:unplaced.length,
    extended:Object.fromEntries(Object.entries(Object.groupBy(links,r=>r.status)).map(([k,v])=>[k,v.length])),
    measured:links.filter(l=>l.evidence==='pc_observed') }));
} finally {
  mesh.close();
}
