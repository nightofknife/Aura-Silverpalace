import assert from 'node:assert/strict';
import { test } from 'node:test';
import { scene, cases } from './stable-fixtures.mjs';

const street = {from:[5,14], to:[42,14], rectangles:[[0,0,48,28]]};
const box = (x,y,z=100) => ({pose:[x,y,z,0], extent:[375,510,-95,95],round:0,padding:38,escape:false});

function run(spec, verify) {
  const {world,nav,req} = scene(spec);
  try {
    const route = nav.plan(req);
    assert.equal(route.status,'ok');
    const args = {route_revision:route.route_revision, feet_cm:req.feet_cm, joins:[route.target.feet_cm],
      obstacles:[box(2100,1400)],radius_cm:42,height_cm:192};
    verify(nav,args,route);
  } finally { world.close(); }
}

test('steers well outside the shoulder and returns to the original walk with an isolated token', () => {
  run(street, (nav, args, route) => {
    const before = nav.active;
    const result = nav.localBypass(args);
    assert.equal(result.status,'ok',JSON.stringify(result));
    assert.equal(result.route_revision,route.route_revision);
    assert.equal(nav.active,before);
    assert.deepEqual(result.points_cm.at(-1),route.target.feet_cm);
    assert.equal(result.points_cm.length,result.heights_cm.length+1);
    const side = result.points_cm.findIndex(p=>Math.abs(p[1]-1400)>590);
    assert.ok(side>0);
    let start = result.points_cm[0];
    let localOnly = false;
    for (const [i,end] of result.points_cm.slice(1).entries()) {
      const row = result.heights_cm[i];
      assert.equal(row[0],start[2]);
      assert.equal(row.at(-1),end[2]);
      const trace = row.slice(1).map((z,k)=>[start[0]+(end[0]-start[0])*(k+1)/(row.length-1),
        start[1]+(end[1]-start[1])*(k+1)/(row.length-1),z]);
      const query = {route_revision:result.route_revision,feet_cm:start,traces:[trace.flat()]};
      assert.equal(nav.localWalk({...query,local_token:result.local_token}).status,'ok');
      if (nav.localWalk(query).status==='blocked') localOnly = true;
      start = end;
    }
    assert.ok(localOnly);
    assert.equal(nav.localWalk({route_revision:result.route_revision, local_token:result.local_token+1}).status,'discard_stale');
    assert.equal(nav.localBypass({...args,local_token:999}).status,'discard_stale');
    nav.cancel();
    assert.equal(nav.localBypass(args).status,'discard_stale');
  });
});

test('an already occupied bound permits outward escape only when explicitly marked approximate', () => {
  run(street, (nav,args) => {
    const obstacle=box(780,1400);
    const occupied={...args,obstacles:[obstacle]};
    assert.equal(nav.localBypass(occupied).reason,'occupied_start');
    const result=nav.localBypass({...occupied,obstacles:[{...obstacle,escape:true}]});
    assert.equal(result.status,'ok',JSON.stringify(result));
    assert.ok(result.points_cm[1][0] < args.feet_cm[0]);
  });
});

test('a closed narrow strip, blocked final goal and invalid dimensions cannot publish connectors', () => {
  run(cases.narrow, (nav,args,route) => {
    assert.equal(nav.localBypass({...args,obstacles:[box(1050,120)]}).status,'blocked');
    assert.equal(nav.localBypass({...args,obstacles:[box(2200,120)]}).reason,'no_clear_join');
    assert.equal(nav.localBypass({...args,obstacles:[{...box(1050,120),round:380}]}).status,'invalid_request');
    assert.equal(nav.localBypass({...args,joins:[[NaN,0,0]]}).status,'invalid_request');
    assert.equal(nav.revision,route.route_revision);
  });
});

test('clearances and joins respect the current floor even below an overlapping bridge', () => {
  run(cases.bridge, (nav,args,route) => {
    const clear = nav.localBypass({...args,obstacles:[box(1100,100,720)]});
    assert.equal(clear.status,'ok');
    assert.ok(clear.points_cm.every(p=>Math.abs(p[2])<40));
    const other=nav.localBypass({...args,joins:[route.target.feet_cm.map((v,i)=>i===2?v+600:v)]});
    assert.equal(other.status,'blocked');
  });
});
