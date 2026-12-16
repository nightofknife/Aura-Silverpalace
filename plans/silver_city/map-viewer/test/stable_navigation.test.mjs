import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cases, scene } from './stable-fixtures.mjs';
import { world as point } from '../scripts/navigation-mesh.mjs';

function sample(nav, mesh, req, expectedFloor = 0) {
  const route = nav.plan({ ...req, route_style: 'stable' });
  assert.equal(route.status, 'ok');
  const walk = route.segments[0], line = walk.corners_cm;
  assert.equal(route.route_style, 'stable');
  assert.deepEqual(line[0], route.start.feet_cm);
  assert.deepEqual(line.at(-1), route.target.feet_cm);
  assert.equal(walk.shared_edges.length+1, walk.corridor.length);
  let current = route.start;
  const points = [];
  for (let i = 1; i < line.length; i++) {
    const a = line[i-1], b = line[i];
    const n = Math.ceil(Math.hypot(b[0]-a[0], b[1]-a[1])/16);
    for (let j = 1; j <= n; j++) {
      const xyz = a.map((v,k) => v + (b[k]-v)*j/n);
      const hit = mesh.locate(xyz, { previous: current.surface });
      assert.equal(hit.status, 'ok', JSON.stringify({ xyz, hit }));
      assert.ok(Math.abs(hit.feet_cm[2]-expectedFloor)<20);
      assert.ok(walk.corridor.includes(hit.surface), hit.surface);
      const move = mesh.query.moveAlongSurface(current.surface, point(current.feet_cm), point(xyz), { maxVisitedSize: 20 });
      assert.ok(move.success && move.visited.length);
      assert.ok(Math.hypot(move.resultPosition.x*100-xyz[0], -move.resultPosition.z*100-xyz[1]) < .1,
        JSON.stringify({current, xyz, move, hit}));
      points.push(hit.feet_cm);
      current = hit;
    }
  }
  return { route, walk, points };
}

test('continuous bends keep a margin, preserve endpoints and turn in stages', () => {
  for (const tileSize of [32, 48, 96]) {
    const { world, nav, req } = scene(cases.bends, tileSize);
    try {
      const { walk, points } = sample(nav, world, req);
      const metric = walk.planned_stability;
      assert.ok(metric.minimum_margin_cm > 200, JSON.stringify(metric));
      assert.ok(metric.max_turn_degrees < 60, JSON.stringify(metric));
      const middle = points.filter(([x,y]) => x>2300 && x<3500 && y>1800 && y<2900);
      assert.ok(middle.length > 50 && middle.every(p => Math.abs(p[1]-2300)<100));
      assert.ok(points.some(([x,y]) => x>4300 && x<4700 && y>3100 && y<3500));
    } finally { world.close(); }
  }
});

test('chooses the broad branch, uses the narrow one when the broad branch is closed', () => {
  const { world, nav, req } = scene(cases.fork);
  try {
    const short = nav.plan({ ...req, route_style: 'short' });
    const { walk } = sample(nav,world,req);
    assert.ok(short.segments[0].corners_cm.some(p => p[1]<300));
    assert.ok(walk.corners_cm.some(p => p[1]>2000));
    assert.ok(walk.length_cm > short.segments[0].length_cm);
    assert.equal(walk.planned_stability.changed_corridor, true);
    const disabled = [];
    for (const p of world.polys) {
      for (const e of p.outgoing) {
        const next = world.polys[e.to];
        if (p.point.x < 23 && next.point.x >= 23 && p.point.z < -18) disabled.push(e.id);
      }
    }
    assert.ok(disabled.length);
    const detour = sample(nav,world,{...req,disabled}).walk;
    assert.ok(detour.corners_cm.some(p => p[1]<300));
    assert.ok(detour.shared_edges.every(e => !disabled.includes(e.id)));
    assert.equal(nav.plan({...req,route_style:'else'}).status,'invalid_route_style');
  } finally { world.close(); }
});

test('wall-side endpoints merge into the middle, ignoring the upper floor', () => {
  for (const spec of [cases.nearWall, cases.bridge]) {
    const { world, nav, req } = scene(spec);
    try {
      const { points } = sample(nav,world,req);
      const middle = points.filter(p => p[0]>1000 && p[0]<4000);
      assert.ok(middle.length && middle.every(p=>Math.abs(p[1]-500)<60));
    } finally { world.close(); }
  }
});

test('the only narrow alley remains traversable', () => {
  const { world, nav, req } = scene(cases.narrow);
  try {
    const {walk} = sample(nav,world,req);
    assert.ok(walk.length_cm < 2020);
    assert.ok(walk.planned_stability.minimum_margin_cm < 100);
  } finally { world.close(); }
});

test('a broad avenue stays near its midline across different internal tile grids', () => {
  for (const tileSize of [32, 96, 220]) {
    const { world, nav, req } = scene({ from:[2,1], to:[88,1], rectangles:[[0,0,90,24]] },tileSize);
    try {
      const {walk, points} = sample(nav,world,req);
      assert.ok(walk.planned_stability.clearance_cap_cm > 1100);
      const middle = points.filter(p => p[0] > 2500 && p[0] < 6500);
      assert.ok(middle.length && middle.every(p => Math.abs(p[1]-1200)<125));
    } finally { world.close(); }
  }
});

test('rounded islands follow the open lanes and keep away from both inside turns', () => {
  const { world, nav, req } = scene(cases.rounded);
  try {
    const {walk,points} = sample(nav,world,req);
    assert.ok(walk.planned_stability.minimum_margin_cm > 300);
    assert.ok(walk.planned_stability.max_turn_degrees < 40);
    assert.ok(points.some(([x,y]) => x<900 && y>1250 && y<1500));
    assert.ok(points.some(([x,y]) => x>4000 && y>3150 && y<3300));
  } finally { world.close(); }
});

test('same-corridor updates keep the chosen line and a style change invalidates the old revision', () => {
  const { world, nav, req } = scene(cases.bends);
  try {
    world.defaultRouteStyle = 'stable';
    const route = nav.plan(req);
    assert.equal(route.route_style,'stable');
    const revision = route.route_revision;
    const walk = route.segments[0];
    let current = route.start;
    for (let i=1;i<walk.corners_cm.length;i++) {
      const p = walk.corners_cm[i-1], q = walk.corners_cm[i];
      const n = Math.ceil(Math.hypot(q[0]-p[0], q[1]-p[1])/12);
      for(let j=1;j<=n;j++) {
        const xyz = p.map((v,k)=>v+(q[k]-v)*j/n);
        current = world.locate(xyz, {previous: current.surface});
        const previous = nav.active.start;
        const result = nav.update({route_revision:revision,feet_cm:current.feet_cm,grounded:true,compact:true});
        assert.equal(result.status,'ok');
        assert.equal(result.route_revision,revision, JSON.stringify({xyz, previous, current, i, j, remaining:walk.corridor.slice(walk.corridor.indexOf(previous.surface), walk.corridor.indexOf(previous.surface)+5)}));
        assert.equal(result.segments[0].polygons,undefined);
        assert.deepEqual(result.segments[0].corners_cm.at(-1),route.target.feet_cm);
        assert.equal(result.route_style,'stable');
      }
    }
    const changed = nav.update({...req,route_style:'short',route_revision:revision});
    assert.ok(changed.route_revision>revision && changed.route_style==='short');
    assert.equal(nav.probe({route_revision:revision,feet_cm:req.goal_cm}).status,'discard_stale');
  } finally { world.close(); }
});

test('multi-sample streets keep the floor and an active route through wide and constrained turns', () => {
  for (const spec of [cases.rounded, cases.bends, cases.fork, cases.bridge, cases.narrow]) {
    const { world, nav, req } = scene(spec);
    try {
      world.stablePathRevision = 2;
      const { walk, points, route } = sample(nav,world,req);
      if (spec === cases.rounded) assert.ok(walk.planned_stability.minimum_margin_cm > 300);
      if (spec === cases.fork) assert.ok(walk.corners_cm.some(p => p[1]>2000));
      for (const feet_cm of points) {
        const step = nav.update({ route_revision: route.route_revision, grounded: true, compact: true, feet_cm });
        assert.equal(step.status,'ok');
        assert.equal(step.route_revision,route.route_revision);
      }
    } finally { world.close(); }
  }
});

test('an unresolvable detail step does not authorize a disconnected floor or poison the next request', () => {
  const { world, nav, req } = scene(cases.narrow, 192);
  try {
    world.stablePathRevision = 2;
    const original = world.query.getPolyHeight.bind(world.query);
    world.query.getPolyHeight = (ref, pos) => pos.x > 10 && pos.x < 12
      ? { success: true, height: 3 } : original(ref,pos);
    const failed = nav.plan({ ...req, route_style:'stable' });
    assert.equal(failed.status,'coverage_unknown');
    assert.equal(failed.reason,'unstable_surface');
    assert.equal(nav.active,null);
    world.query.getPolyHeight = original;
    assert.equal(nav.plan({ ...req, route_style:'stable' }).status,'ok');
  } finally { world.close(); }
});
