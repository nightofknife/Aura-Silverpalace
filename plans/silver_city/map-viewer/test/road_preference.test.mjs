import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import { attachRoads, RoadField } from '../scripts/navigation-roads.mjs';
import { scene, cases } from './stable-fixtures.mjs';

const avenue = { from:[2,8], to:[48,8], rectangles:[[0,0,50,16]] };
const lane = [[0,800,0],[5000,800,0]];
const pc = { map_id:'SP_OW_Main', map_version:'1.0.0.28' };

test('road distance follows actual turns, ramps and floors, including negative world coordinates', () => {
  const line = [[-1000,-500,0], [0,-500,200], [0,500,200]];
  const field = new RoadField([line]);
  assert.equal(field.distance([-500,-500,100]), 0);
  assert.equal(field.distance([-500,-500,201]), 410);
  assert.equal(field.distance([-200,100,200]), 200);
  assert.equal(field.distance([-500,0,100]), 410);
  assert.equal(field.penalty([0,100,400]), 0);
  assert.ok(field.penalty([0,100,200]) > field.penalty([120,100,200]));
  assert.deepEqual(field.measure(line), new RoadField([line,line]).measure(line));
});

test('a short crossing stays legal and is cheaper than following the lane', () => {
  const roads = new RoadField([lane]);
  const across = roads.measure([[2500,0,0],[2500,1600,0]], 10);
  assert.equal(across.lane_cm,400);
  assert.ok(across.road_cost_cm < roads.measure(lane).road_cost_cm/5);
  const {world, nav, req} = scene(cases.narrow);
  try {
    world.roads = new RoadField([[[0,120,0],[2400,120,0]]]);
    const route = nav.plan({...req,route_style:'stable'});
    assert.equal(route.status,'ok');
    assert.ok(route.segments[0].planned_stability.lane_cm > 1900);
  } finally { world.close(); }
});

test('both stable and timed walks can leave the centre of a wide lane on different tile grids', () => {
  for (const size of [48,96,256]) {
    const {world,nav,req} = scene(avenue,size);
    try {
      world.roads = new RoadField([lane]);
      const stable = extra => nav.plan({...req,route_style:'stable',...extra}).segments[0];
      const direct = stable({avoid_roads:false});
      assert.equal(world.roads.measure(direct.corners_cm).lane_cm,4600);
      const walk = stable({});
      assert.ok(walk.planned_stability.lane_cm < 1150);
      assert.ok(walk.planned_stability.minimum_margin_cm > 245);
      assert.deepEqual(walk.corners_cm[0],direct.corners_cm[0]);
      assert.deepEqual(walk.corners_cm.at(-1),direct.corners_cm.at(-1));
      assert.deepEqual(stable({avoid_roads:false}).corners_cm,direct.corners_cm);
      assert.deepEqual(stable({avoid_roads:true}).corners_cm,walk.corners_cm);
      assert.equal(nav.plan({...req,route_style:'short'}).segments[0].corners_cm.length,2);
      const timed = nav.plan({...req,route_style:'fastest',rolling_walk:true});
      assert.ok(timed.walks.every(w=>w.rolling));
      assert.ok(timed.walks.some(w=>world.roads.measure(w.points).lane_cm<1150));
    } finally { world.close(); }
  }
});

function replay(walk) {
  const trace = [];
  for(let i=1;i<walk.points.length;i++) {
    const a=walk.points[i-1], b=walk.points[i];
    const n=Math.ceil(Math.hypot(b[0]-a[0],b[1]-a[1])/25);
    for(let j=1;j<=n;j++) trace.push(...a.map((v,k)=>v+(b[k]-v)*j/n));
  }
  return {status:'reached',trace,seconds:walk.points.length===2 ? 7 : 9};
}

test('the slower shoulder can beat a fast road, exposure is never added to ETA', () => {
  const {world,nav,req} = scene(avenue,96);
  try {
    world.roads = new RoadField([lane]);
    const timed = {...req,route_style:'fastest'};
    const run = opt => {
      let result = nav.plan({...timed,...opt});
      while(result.walks) result=result.finish({results:result.walks.map(replay),actor:'mock',simulator:'test',cached:0});
      assert.equal(result.status,'ok');
      return result;
    };
    const a=run({avoid_roads:false});
    const b=run({rolling_walk:true});
    assert.equal(a.estimated_seconds,7);
    assert.equal(b.estimated_seconds,9);
    assert.ok(b.motion.road_penalty_seconds>0);
    assert.equal(b.motion.rolling_walk,true);
    assert.ok(b.segments[0].motion.lane_cm < 1150);
    assert.equal(run({avoid_roads:false}).estimated_seconds,7);
    for(const bad of [{avoid_roads:1},{rolling_walk:'false'}])
      assert.equal(nav.plan({...timed,...bad}).status,'invalid_request');
  } finally { world.close(); }
});

test('local ranking can prefer the equally clear sidewalk but cannot bypass a wall or alter the revision', () => {
  const {world,nav,req} = scene(avenue,96);
  try {
    world.roads = new RoadField([lane]);
    const r = nav.plan({...req,route_style:'short'});
    const [x,y,z] = r.start.feet_cm;
    const traces = [0,400].map(side=>Array.from({length:60},(_,i)=>
      [x+(i+1)*30,y+side*Math.sin(Math.PI*(i+1)/60),z]).flat());
    const args = {route_revision:r.route_revision, feet_cm:r.start.feet_cm, traces};
    assert.equal(nav.localWalk(args).index,0);
    assert.equal(nav.localWalk({...args,costs_cm:[0,5]}).index,1);
    assert.equal(nav.localWalk({...args,costs_cm:[0,150]}).index,0);
    assert.equal(nav.localWalk({...args,costs_cm:[0]}).status,'invalid_request');
    assert.equal(nav.localWalk({...args,costs_cm:[0,NaN]}).status,'invalid_request');
    traces[1][61] = 2150;
    assert.equal(nav.localWalk({...args,costs_cm:[0,5]}).index,0);
    assert.equal(nav.revision,r.route_revision);
  } finally { world.close(); }
});

test('changing the traffic policy invalidates the active corridor even at identical feet', () => {
  const {world,nav,req}=scene(avenue);
  try {
    world.roads=new RoadField([lane]);
    const first=nav.plan({...req,route_style:'stable',avoid_roads:false});
    const next=nav.update({...req,route_revision:first.route_revision,avoid_roads:true});
    assert.equal(next.status,'ok');
    assert.ok(next.route_revision>first.route_revision);
    assert.ok(next.segments[0].planned_stability.lane_cm<1150);
    const repeated=nav.update({...req,route_revision:next.route_revision});
    assert.equal(repeated.route_revision,next.route_revision);
  } finally { world.close(); }
});

test('missing road data and other maps cannot create lane constraints', () => {
  const missing={meta:pc};
  attachRoads(missing,new URL('./absent-road-index.npz',import.meta.url));
  assert.equal(missing.roadInfo.reason,'missing');
  assert.equal(missing.roads,undefined);
  const other={meta:{...pc,map_id:'different'}};
  attachRoads(other);
  assert.equal(other.roads,undefined);
});

test('PC lane pack matches independent XYZ samples and excludes tram tracks', {
  skip:!existsSync(new URL('../../data/traffic/sp_ow_main.npz',import.meta.url))
}, () => {
  const data={meta:pc};
  attachRoads(data);
  assert.equal(data.roadInfo.lanes,650);
  for (const p of [[67437.9,26536.6,36060.8],[104340.6,33371.1,33434.7],[49331.8,127485.2,32960]])
    assert.ok(data.roads.distance(p)<3.01);
  assert.equal(data.roads.penalty([185252.6,24362.2,32100.6]),0);
  const different={meta:{...pc,map_version:'1.0.0.25'}};
  attachRoads(different);
  assert.equal(different.roadInfo.available,false);
  assert.equal(different.roads,undefined);
});
