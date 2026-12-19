// Offline acceptance against the actual PC mesh. Never sends an input.
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { cm, distance, loadMesh } from './navigation-mesh.mjs';
import { NavigationPlanner } from './navigation-planner.mjs';

if (process.argv.length !== 4) throw Error('Expected a navigation directory and a separate report directory');
const dir = resolve(process.argv[3]);
mkdirSync(dir, { recursive: true });
const mesh = await loadMesh(resolve(process.argv[2]), { vaults: false });
const nav = new NavigationPlanner(mesh);
const save = (name, obj) => writeFileSync(join(dir, name + '.json'), JSON.stringify(obj, null, 2) + '\n');
const summary = { ...mesh.meta, observed: 0, estimated: 0, with_walks: 0, alternate: 0, walking_only: 0,
  steps: 0, rejected: mesh.unplacedHooks, directions: [] };

// Select actual feet on each side, independently of any hook. Prefer a different
// polygon, falling back to an interior point of this polygon on tiny platforms.
function approach(id, point, before) {
  const region = mesh.polys[id].region;
  const points = region.members.map(i => ({ i, p: cm(mesh.polys[i].point) }));
  points.sort((a,b) => distance(b.p,point) - distance(a.p,point));
  for (const {i,p} of [...points.slice(0,12), { i:id, p:cm(mesh.polys[id].point) }]) {
    const hit = mesh.locate(p, { surface: mesh.polys[i].ref });
    if (hit.status !== 'ok' || distance(hit.feet_cm, point) < 10) continue;
    const route = nav.plan({ feet_cm: before ? hit.feet_cm : point, goal_cm: before ? point : hit.feet_cm });
    if (route.status === 'ok' && route.segments[0].length_cm < 6000) return hit.feet_cm;
  }
  return point;
}

try {
  assert.ok(mesh.meta.spline_hook_revision);
  for (const link of mesh.splineHooks.values()) {
    const { direction, link_id, trigger_cm, landing_cm, evidence } = link;
    const observed = evidence === 'pc_observed';
    summary[observed ? 'observed' : 'estimated']++;
    const spline_hooks = observed ? 'observed' : 'estimated';
    const ends = { feet_cm: trigger_cm, goal_cm: landing_cm, grounded:true };
    const walk = nav.plan(ends);
    if (walk.status === 'ok') summary.walking_only++;
    const route = nav.plan({ ...ends, spline_hooks });
    assert.equal(route.status, 'ok', link_id);
    const used = route.segments.filter(s => s.kind === 'SMFP');
    if (used[0]?.link_id !== link_id) summary.alternate++;
    for (const action of used) {
      assert.equal(action.planning_only, true);
      assert.equal(action.recheck_before_use, true);
      assert.equal(action.spline_hook_revision, mesh.meta.spline_hook_revision);
    }
    const a = approach(link.from,trigger_cm,true), b = approach(link.to,landing_cm,false);
    const tour = nav.plan({ feet_cm:a, goal_cm:b, spline_hooks, grounded:true });
    const row = { link_id, direction, evidence, walking_only: walk.status, direct: used.map(l => l.link_id),
      with_approaches: tour.status, actions: tour.segments?.filter(s=>s.kind==='SMFP').map(l=>l.link_id) };
    summary.directions.push(row);
    if (tour.status === 'ok' && tour.segments[0].length_cm > 0 && tour.segments.at(-1).length_cm > 0 &&
        row.actions.includes(link_id)) summary.with_walks++;
    if (observed) {
      assert.equal(tour.status, 'ok');
      assert.deepEqual(row.actions, [link_id]);
      assert.equal(tour.segments.length, 3);
      save('cross-' + link.setup_id + '-' + direction, tour);
      if (link.setup_id === 10179) save('cross-' + direction, tour);
      const [first, action, last] = tour.segments;
      assert.deepEqual(action.aim_xyz_cm, first.end.aim_xyz_cm);
      assert.deepEqual(first.corners_cm.at(-1), action.trigger.feet_cm);
      assert.deepEqual(last.corners_cm[0], action.end.feet_cm);
      assert.ok(first.length_cm > 100 && last.length_cm > 100);
      let rev = tour.route_revision;
      for (const feet_cm of first.corners_cm) {
        const step = nav.update({ route_revision:rev, grounded:true, feet_cm, compact:true });
        assert.equal(step.status, 'ok');
        assert.equal(step.segments[1]?.link_id, link_id);
        rev = step.route_revision;
        summary.steps++;
      }
      const suspended = nav.update({ route_revision:rev, grounded:false, feet_cm:action.aim_xyz_cm });
      assert.equal(suspended.pending_link, link_id);
      const rest = nav.update({ route_revision:rev, grounded:true, feet_cm:action.end.feet_cm });
      assert.deepEqual(rest.segments.map(s => s.kind), ['walk']);
      assert.ok(rest.route_revision > rev);
      assert.equal(nav.update({ route_revision:rev, grounded:true, feet_cm:a }).status, 'discard_stale');
      const blocked = nav.plan({ ...ends, spline_hooks, disabled:[link_id] });
      assert.ok(!blocked.segments?.some(s => s.link_id === link_id));
    }
  }
  save('spline-hook-check', summary);
  const { directions, rejected, ...stats } = summary;
  console.log({ ...stats, directions: directions.length, unplaced: rejected.length });
} finally {
  mesh.close();
}
