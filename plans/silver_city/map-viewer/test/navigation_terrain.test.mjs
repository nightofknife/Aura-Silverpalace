import assert from 'node:assert/strict';
import { readFileSync,readdirSync } from 'node:fs';
import { test } from 'node:test';
import { gunzipSync,gzipSync } from 'node:zlib';
import { classify, settings, survey } from '../scripts/build-terrain.mjs';
import { TerrainField, attachTerrain, decodeTerrain } from '../scripts/navigation-terrain.mjs';
import { cases, scene } from './stable-fixtures.mjs';
import { traceFailure } from '../scripts/navigation-time.mjs';

const agent={radius_m:.42,height_m:1.92,max_step_m:.45};
const opts=settings(agent);
const lip=[[0,200,45],[0,-200,45],'compound',45,65,10];

test('raw support distinguishes a compound descent, an isolated strip, and a normal terrace',()=>{
  const compound=classify(u=>u<0?0:u<35?-45:-65,opts);
  assert.deepEqual(compound,{kind:'compound',first:45,total:65});
  assert.equal(classify(u=>u<-250 || u>0?-45:0,opts).kind,'strip');
  assert.equal(classify(u=>u>0?-45:0,opts),null);
  assert.equal(classify(u=>-Math.floor((u+26)/26)*18,opts),null);
  assert.equal(classify(u=>u<0?0:-30-u*.2,opts),null);
  assert.equal(classify(u=>u>30?NaN:u>0?-45:0,opts),null);
  assert.equal(classify(u=>u>0?-75:0,opts),null);
});

// Unsmoothed Recast stage, in metres. A 35 cm tread is narrower than the
// capsule radius. A probe only at 42 cm would misread a single 65 cm wall.
function rawStage(buried=false) {
  const vertices=[],indices=[];
  function triangle(a,b,c) {
    for(const [x,y,z] of [a,b,c]) {
      indices.push(vertices.length/3);
      vertices.push(x/100,z/100,-y/100);
    }
  }
  function support(x0,x1,z) {
    const a=[x0,-250,z],b=[x1,-250,z],c=[x1,250,z],d=[x0,250,z];
    triangle(a,b,c); triangle(a,c,d);
  }
  triangle([0,200,45],[0,-200,45],[0,-200,0]);
  support(-500,0,45);
  support(0,35,0);
  support(35,500,-20);
  if (buried) support(-500,500,80);
  return {v:Float32Array.from(vertices),f:Uint32Array.from(indices),geometry:{bounds:[[-5,-1,-3],[5,1,3]]}};
}

test('the survey uses topmost collision support at the lip, not model names',()=>{
  const {edges}=survey(rawStage(),opts);
  assert.deepEqual(edges,[[...lip.slice(0,5),0]]);
  assert.equal(survey(rawStage(true),opts).edges.length,0);
});

test('terrain cost is directional, finite, floor-aware and invariant to trace subdivisions',()=>{
  const field=new TerrainField([lip,[...lip.slice(0,5),11]],opts);
  const a=[-500,0,45],b=[500,0,-20];
  const full=field.cost(a,b);
  assert.ok(full>field.cost(b,a) && field.cost(b,a)>0);
  assert.equal(full,new TerrainField([lip],opts).cost(a,b));
  assert.ok(Math.abs(full-field.cost(a,[0,0,12.5])-field.cost([0,0,12.5],b))<1e-6);
  assert.deepEqual(field.measure([a,b]),{terrain_cost_cm:Math.round(full),drops:2,max_drop_cm:65});
  assert.equal(field.cost([-500,0,350],[500,0,350]),0);
  assert.equal(field.cost([-500,300,0],[500,300,0]),0);
  assert.equal(field.cost(a,a),0);
  assert.equal(field.cost([-4800,0,0],[4800,0,0]).toFixed(5),full.toFixed(5));
});

test('overlay is bound to map, revision, raw stage and capsule',()=>{
  const meta={map_id:'map',map_version:'version',mesh_revision:'mesh',agent};
  const bytes=gzipSync(JSON.stringify({...meta,schema:'silver_terrain.v1',stage_sha256:'stage',
    options:opts,counts:{strip:0,compound:1},edges:[lip]}));
  assert.equal(decodeTerrain(bytes,meta,'stage').info.compound,1);
  for (const bad of [{map_id:'alt'},{map_version:'alt'},{mesh_revision:'alt'},{agent:{...agent,radius_m:.3}}])
    assert.throws(()=>decodeTerrain(bytes,{...meta,...bad},'stage'),/mismatch/);
  assert.throws(()=>decodeTerrain(bytes,meta,'other'),/mismatch/);
  const mesh={meta};
  attachTerrain(mesh,'stage',new URL('./non-existent-terrain.json.gz',import.meta.url));
  assert.deepEqual(mesh.meta.terrain,{available:false,reason:'missing'});
  assert.equal(mesh.terrain,undefined);
  attachTerrain(mesh,'stage',false);
  assert.equal(mesh.meta.terrain,undefined);
});

test('shipped terrain overlays self-load only under their matching revision',()=>{
  const dir=new URL('../../data/terrain/',import.meta.url);
  const files=readdirSync(dir).filter(name=>name.endsWith('.json.gz'));
  assert.ok(files.length);
  for (const name of files) {
    const raw=readFileSync(new URL(name,dir));
    const {map_id,map_version,mesh_revision,stage_sha256,counts}=JSON.parse(gunzipSync(raw));
    assert.equal(name,mesh_revision+'.json.gz');
    const mesh={meta:{map_id,map_version,mesh_revision,agent}};
    attachTerrain(mesh,stage_sha256,new URL(name,dir));
    assert.equal(mesh.meta.terrain.available,true);
    assert.equal(mesh.terrain.count,counts.strip+counts.compound);
    assert.ok(counts.profiles>=counts.candidates && counts.compound>0 && counts.strip>0);
    mesh.meta.mesh_revision='other';
    attachTerrain(mesh,stage_sha256,new URL(name,dir));
    assert.equal(mesh.meta.terrain.available,false);
    assert.equal(mesh.terrain,undefined);
  }
});

function trace(points) {
  const out=[];
  for (let j=1;j<points.length;j++) {
    const a=points[j-1],b=points[j];
    const n=Math.ceil(Math.hypot(b[0]-a[0],b[1]-a[1])/30);
    for (let k=1;k<=n;k++) out.push(...a.map((v,i)=>v+(b[i]-v)*k/n));
  }
  return out;
}

test('a lateral alternative wins on an open floor, while an unavoidable lip stays traversable',()=>{
  for (const [spec,avoid] of [[{...cases.nearWall,from:[2,5],to:[48,5]},true],[cases.narrow,false]]) {
    const {world,nav,req}=scene(spec);
    try {
      const x=(req.feet_cm[0]+req.goal_cm[0])/2, y=req.feet_cm[1];
      world.terrain=new TerrainField([[[x,y+100,45],[x,y-100,45],'compound',45,65,1]],opts);
      for (const route_style of ['stable','fastest']) {
        let route=nav.plan({...req,route_style,motion_candidates:4});
        while (route.finish) {
          const results=route.walks.map(w=>({status:'reached',seconds:8,trace:trace(w.points)}));
          route=route.finish({results,actor:'test',simulator:'test',cached:0});
        }
        assert.equal(route.status,'ok');
        const walk=route.segments[0], risk=world.terrain.measure(walk.corners_cm);
        assert.equal(risk.terrain_cost_cm===0,avoid,JSON.stringify(walk.corners_cm));
        assert.equal(walk.planned_stability.terrain_cost_cm,risk.terrain_cost_cm);
        const cursor={refs:new Set()};
        assert.equal(traceFailure(world,nav.active.path.guides[0],trace(walk.corners_cm),new Set(),cursor),null);
        assert.ok(cursor.refs.has(route.start.surface) && cursor.refs.has(route.target.surface));
        if (route_style==='fastest') {
          assert.equal(route.estimated_seconds,8);
          assert.equal(route.motion.terrain_penalty_seconds===0,avoid);
          assert.equal(route.motion.road_penalty_seconds,undefined);
        }
      }
    } finally { world.close(); }
  }
});

test('multiple compound edges can change the corridor without opening a disabled portal',()=>{
  const {world,nav,req}=scene(cases.fork);
  try {
    world.stablePathRevision=3;
    const edges=Array.from({length:6},(_,i)=>{
      const x=1000+500*i;
      return [[x,2900,45],[x,1650,45],'compound',45,65,i];
    });
    world.terrain=new TerrainField(edges,opts);
    const run=disabled=>nav.plan({...req,disabled,route_style:'stable'}).segments[0];
    const bypass=run([]);
    assert.equal(bypass.planned_stability.terrain_cost_cm,0);
    assert.ok(bypass.corners_cm.some(p=>p[1]<300));
    const disabled=[];
    for (const p of world.polys) for (const edge of p.outgoing) {
      const next=world.polys[edge.to];
      if (p.point.x<23 && next.point.x>=23 && p.point.z>-10) disabled.push(edge.id);
    }
    assert.ok(disabled.length>0);
    const through=run(disabled);
    assert.ok(through.corners_cm.some(p=>p[1]>2000));
    assert.ok(through.shared_edges.every(e=>!disabled.includes(e.id)));
    assert.ok(through.planned_stability.terrain_cost_cm>0);
  } finally { world.close(); }
});
