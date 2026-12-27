// Local escape on connected walk surfaces. The grid is an exploration tool:
// every retained chord is swept again at the same spacing as the controller.
// Dynamic predictions are rechecked by the PC observer before any movement.
import { Heap } from './portal-graph.mjs';
import { ClearanceField, at, norm, room } from './navigation-clearance.mjs';
import { traceFailure } from './navigation-time.mjs';

const tuple = (v,n) => Array.isArray(v) && v.length === n && v.every(Number.isFinite);
const directions = [[1,0],[0,1],[-1,0],[0,-1],[1,1],[1,-1],[-1,1],[-1,-1]];
const maxDistance = 12000;

function footprint(body, radius, height) {
  const {pose, extent, round, padding, escape} = body ?? {};
  if (!tuple(pose,4) || !tuple(extent,4) || !Number.isFinite(round) || round < 0 ||
      round > Math.min(...extent.slice(0,2))+.001 || !Number.isFinite(padding) ||
      padding < 0 || padding > 500 || extent[3] < extent[2] || typeof escape !== 'boolean') return null;
  const [x,y,z,yaw] = pose, [w,h,lo,hi] = extent;
  const c = Math.cos(yaw*Math.PI/180), s = Math.sin(yaw*Math.PI/180);
  const low = z+lo-height-8, high = z+hi+8;
  const size = Math.hypot(w,h)+radius+padding;
  return {x,y,size,escape, gap(p) {
    if (p[2]<low || p[2]>high) return Infinity;
    const dx = p[0]-x, dy = p[1]-y;
    const u = Math.abs(c*dx+s*dy)-w+round, v = Math.abs(c*dy-s*dx)-h+round;
    return Math.hypot(Math.max(0,u), Math.max(0,v)) + Math.min(0,Math.max(u,v))-round-radius-padding;
  }};
}

// Signed distance to a convex footprint is 1-Lipschitz. Guard the entire
// interval between probes, including a very thin wall or a rounded corner.
// An already occupied approximate outer box may only be exited outwards.
function gaps(shapes, a, b, distance) {
  let margin = Infinity;
  for (const shape of shapes) {
    if (Math.abs(shape.x-b[0])>shape.size+distance+300 ||
        Math.abs(shape.y-b[1])>shape.size+distance+300) continue;
    const after = shape.gap(b);
    if (after < distance+3) {
      const before = shape.gap(a);
      if (before <= 0) {
        if (!shape.escape || after < before + .04*distance ||
            shape.gap(at(a,b,.01)) < before-.001) return -Infinity;
      } else if (after <= 0 || before+after <= distance+.01) return -Infinity;
    }
    margin = Math.min(margin,Math.max(0,after));
  }
  return margin;
}

function bend(a,b,c) {
  if (!a) return 0;
  const denom = norm(a,b)*norm(b,c);
  if (denom < .01) return 0;
  const cos = ((b[0]-a[0])*(c[0]-b[0])+(b[1]-a[1])*(c[1]-b[1]))/denom;
  return Math.max(0,1-cos)*62;
}

// Each state carries its own surface, including for bridges over roads.
// A cheap exploratory edge cannot authorize the final path. The final pass
// preserves step history and the exact list of visited polygons across bends.
function segment(ctx, node, target, collect = null) {
  const {mesh, disabled, field, shapes} = ctx;
  const start = node.p, run = norm(start,target), count = Math.max(1,Math.ceil(run/(collect ? 25 : 40)));
  const cursor = collect ?? {p:start,ref:node.ref};
  const heights = collect ? [start[2]] : null;
  const stride = run/count;
  let cost = 0, minGap = Infinity;
  for (let k=1; k<=count; ++k) {
    const prior = cursor.p, q = at(start,target,k/count);
    q[2] = prior[2];
    if (traceFailure(mesh,null,q,disabled,cursor)) return null;
    const p = cursor.p;
    const gap = gaps(shapes,prior,p,stride);
    if (gap === -Infinity) return null;
    const wall = room(field.nearby(mesh.byRef.get(cursor.ref)),p);
    const roomLeft = Math.min(gap,wall);
    minGap = Math.min(minGap,roomLeft);
    const squeeze = Math.max(0,1-roomLeft/210);
    cost += stride * (1 + squeeze*squeeze*2.8 + (mesh.roads ? .28*mesh.roads.penalty(p) : 0));
    if (heights) heights.push(p[2]);
  }
  cost += mesh.terrain?.cost(start,cursor.p) ?? 0;
  return {p:cursor.p,ref:cursor.ref,cost,heights,minGap};
}

function finish(ctx, node, goal) {
  const chain = [];
  for (let n=node; n; n=n.prev) chain.push(n);
  chain.reverse();
  const cursor = {p:chain[0].p, ref:chain[0].ref, refs:new Set([chain[0].ref])};
  const points_cm = [cursor.p], heights_cm = [];
  let margin = Infinity, i = 0;
  while (i<chain.length-1) {
    let j = Math.min(i+20,chain.length-1);
    // Keep open bends instead of collapsing the solution against a wall.
    for (; j>i+1; --j) {
      const next = segment(ctx, chain[i], chain[j].p);
      if (next && Math.abs(next.p[2]-chain[j].p[2])<=10 &&
          next.cost <= (chain[j].g-chain[i].g)*1.04+6 &&
          next.minGap+8 >= Math.min(85,chain[i].minGap,chain[j].minGap)) break;
    }
    const step = segment(ctx,chain[i],chain[j].p,cursor);
    if (!step || Math.abs(step.p[2]-chain[j].p[2])>10) return null;
    points_cm.push(step.p);
    heights_cm.push(step.heights);
    margin = Math.min(margin,step.minGap);
    i = j;
  }
  if (!ctx.onWalk(cursor.ref,cursor.p) || Math.abs(cursor.p[2]-goal.p[2])>12) return null;
  return {points_cm,heights_cm,refs:cursor.refs,goal:goal.index,margin_cm:margin,
    terrain:ctx.mesh.terrain?.measure(points_cm)};
}

function search(ctx, start, goals, scale, budget) {
  const queue = new Heap(), best = new Map();
  const h = p => {
    let min = Infinity;
    for (const goal of goals) min = Math.min(min, norm(goal.p,p)+goal.penalty);
    return min;
  };
  function offer(node) {
    const key = node.x+','+node.y+','+node.ref;
    if (best.get(key)?.g <= node.g+.01) return;
    node.key = key;
    best.set(key,node);
    queue.push(node, node.g+1.2*h(node.p));
  }
  offer({...start, g:0, x:0,y:0, distance:0, minGap:Infinity});
  const end = ctx.expanded+budget;
  while (queue.entries.length && ctx.expanded<end) {
    const current = queue.pop().id;
    if (best.get(current.key) !== current) continue;
    ctx.expanded++;
    const {p,x,y,prev} = current;
    for (const goal of goals) {
      const d = norm(p,goal.p);
      if (d>scale*2.2 || Math.abs(p[2]-goal.p[2])>d+45) continue;
      const link = segment(ctx,current,goal.p);
      if (!link || Math.abs(link.p[2]-goal.p[2])>12) continue;
      const tail = d < .01 ? current : {...link,g:current.g+link.cost,prev:current};
      if (!tail.prev) continue;
      const route = finish(ctx,tail,goal);
      if (route) return route;
    }
    for (const [dx,dy] of directions) {
      const nx=x+dx, ny=y+dy;
      if (prev && nx===prev.x && ny===prev.y) continue;
      const q = [start.p[0]+nx*scale,start.p[1]+ny*scale,p[2]];
      const distance = current.distance+norm(p,q);
      if (distance>maxDistance || norm(start.p,q)>8500) continue;
      const turn = bend(prev?.p,p,q);
      const other = best.get(nx+','+ny+','+current.ref);
      if (other && other.g <= current.g+norm(p,q)+turn) continue;
      const next = segment(ctx,current,q);
      if (next) offer({...next,x:nx,y:ny,distance,prev:current,g:current.g+next.cost+turn});
    }
  }
  return null;
}

// When the blockage closes an entire street, let the portal graph pick
// another block. Closures here belong to this one query. The answer still
// needs the same continuous, directed ground and occupancy proof.
function aroundBlock(ctx,start,goals,plan) {
  const {mesh,shapes,field} = ctx;
  const closed = new Set(ctx.disabled);
  const seen = new Set([mesh.byRef.get(start.ref)]);
  for (const id of seen) {
    for (const gate of field.face(id).gates) {
      if (Math.min(norm(start.p,gate.a),norm(start.p,gate.b))>3700) continue;
      seen.add(gate.to);
      if (seen.size>5000) return null;
      // A corner of a blocked item touching a long portal does not close
      // the entire street. Convexity certifies gates covered at both ends.
      if (shapes.some(o=>o.gap(gate.a)<5 && o.gap(gate.b)<5))
        closed.add(mesh.polys[id].ref+'>'+mesh.polys[gate.to].ref);
    }
  }
  if (closed.size===ctx.disabled.size) return null;
  for (const goal of goals.slice(-3).reverse()) {
    const result = plan({feet_cm:start.p,goal_cm:goal.p,capabilities:[],grounded:true,
      disabled:[...closed],route_style:'stable'});
    if (result.status!=='ok' || result.segments.length!==1 || result.segments[0].length_cm>33000) continue;
    const {corners_cm} = result.segments[0];
    const cursor = {p:start.p,ref:start.ref,refs:new Set([start.ref])};
    const points_cm = [start.p], heights_cm = [];
    let margin = Infinity, valid = true;
    for (const p of corners_cm.slice(1)) {
      const edge = segment(ctx,cursor,p,cursor);
      if (!edge || Math.abs(edge.p[2]-p[2])>12) { valid = false; break; }
      margin = Math.min(margin,edge.minGap);
      heights_cm.push(edge.heights);
      points_cm.push(edge.p);
    }
    if (valid && ctx.onWalk(cursor.ref,cursor.p) && Math.abs(cursor.p[2]-goal.p[2])<=12)
      return {points_cm,heights_cm,refs:cursor.refs,goal:goal.index,margin_cm:margin,
        terrain:mesh.terrain?.measure(points_cm),closed_portals:closed.size-ctx.disabled.size};
  }
  return null;
}

export function localSearch(mesh, current, overlay, args, blockRoute) {
  const {feet_cm,joins,obstacles,radius_cm,height_cm} = args;
  if (!current || current.suspended || !tuple(feet_cm,3) || !Array.isArray(joins) ||
      !joins.length || joins.length>40 || joins.some(p=>!tuple(p,3)) || !Array.isArray(obstacles) ||
      obstacles.length>256 || !Number.isFinite(radius_cm) || !Number.isFinite(height_cm) ||
      !(radius_cm>0 && radius_cm<=200 && height_cm>0 && height_cm<=500)) return {status:'invalid_request'};
  const shapes = obstacles.map(b=>footprint(b,radius_cm,height_cm));
  if (shapes.some(v=>!v)) return {status:'invalid_request'};
  const hit = mesh.locate(feet_cm,{xy:.5,z:40});
  if (hit.status!=='ok') return {status:'outside_coverage'};
  const walk = new Set(current.path.ids.slice(0,current.path.moves[0]?.offset).map(i=>mesh.polys[i].ref));
  if (overlay) for (const id of overlay) walk.add(id);
  const disabled = new Set(current.request.disabled);
  const onWalk = (ref,p)=>walk.has(ref) || walk.has(mesh.locate(p,{xy:.15,z:.5}).surface);
  const ctx = {mesh, disabled, onWalk, shapes, field:new ClearanceField(mesh,disabled,235), expanded:0};
  const start = {p:hit.feet_cm,ref:hit.surface};
  if (shapes.some(s=>!s.escape && s.gap(start.p)<=0))
    return {status:'blocked',reason:'occupied_start',expanded:0};
  const goals = [];
  for (const [index,p] of joins.entries()) {
    if (norm(start.p,p)>23500 || shapes.some(s=>s.gap(p)<2)) continue;
    const hit = mesh.locate(p,{xy:.5,z:12});
    if (hit.status==='ok' && walk.has(hit.surface)) goals.push({index,p,penalty:index*20});
  }
  if (!goals.length) return {status:'blocked', reason:'no_clear_join', expanded:0};
  const near = goals.filter(g=>norm(start.p,g.p)<=8500);
  for (const [scale,budget] of [[100,3200],[45,1450]]) {
    if (!near.length) break;
    const route = search(ctx,start,near,scale,budget);
    if (route) return {status:'ok', ...route, expanded:ctx.expanded, grid_cm:scale};
  }
  const street = blockRoute && aroundBlock(ctx,start,goals,blockRoute);
  if (street) return {status:'ok',...street,expanded:ctx.expanded,grid_cm:null};
  return {status:'blocked',reason:'no_connected_bypass',expanded:ctx.expanded};
}
