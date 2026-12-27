// Stability-first walking. The existing planner decides which directed actions
// are permitted. For each walk leg we can reroute through wider neighbouring
// streets, then steer through their clear space without changing floors.
import { Heap } from './portal-graph.mjs';
import { firstStepContact } from './step-contacts.mjs';
import { at, clamp, ClearanceField, exposure, norm, radius, room } from './navigation-clearance.mjs';
import { cm, distance, world } from './navigation-mesh.mjs';

// At a plaza, a distant wall on one side should not pull the route sideways.
// Extend the centring distance only on a sustained, two-sided boulevard.
function streetRadius(mesh, ids, start, end) {
  const length = norm(start,end);
  if (length < 1800) return radius;
  const nx = -(end[1]-start[1])/length, nz = -(end[0]-start[0])/length;
  const widths = [];
  for (let i=0; i<7; i++) {
    const t = (i+.5)/7;
    const face = mesh.polys[ids[Math.floor(t*ids.length)]];
    const pos = world(at(start,end,t));
    const p = ids.length < 7 ? mesh.query.closestPointOnPoly(face.ref, pos).closestPoint : face.point;
    if (!p) continue;
    const cast = sign => mesh.query.raycast(face.ref, p,
      { x: p.x+sign*nx*40, y: p.y, z: p.z+sign*nz*40 });
    const a = cast(-1), b = cast(1);
    if (!a.success || !b.success || !(a.t>0 && a.t<=1 && b.t>0 && b.t<=1)) continue;
    const u = a.hitNormal, v = b.hitNormal;
    const alignment = Math.abs(u.x*nx + u.z*nz);
    if (alignment < .88 || u.x*v.x + u.z*v.z > -.94) continue;
    widths.push((a.t+b.t)*4000*alignment);
  }
  if (widths.length < 4) return radius;
  widths.sort((a,b) => a-b);
  const median = widths[Math.floor(widths.length/2)];
  if (median < 2*radius || widths.filter(w=>Math.abs(w-median)<median*.2).length<4) return radius;
  return Math.min(1800, .65*median);
}

function projection(p, a, b) {
  const x = b[0]-a[0], y = b[1]-a[1];
  return clamp(((p[0]-a[0])*x+(p[1]-a[1])*y) / Math.max(1e-8, x*x+y*y));
}

function angle(a, b, c) {
  const x = b[0]-a[0], y = b[1]-a[1], u = c[0]-b[0], v = c[1]-b[1];
  if (x*x+y*y < .01 || u*u+v*v < .01) return 0;
  return Math.atan2(Math.abs(x*v-y*u), x*u+y*v);
}

function crossing(a, b, gate) {
  const x = b[0]-a[0], y = b[1]-a[1];
  const v = gate.a[0]-a[0], w = gate.a[1]-a[1];
  const den = x*gate.dy - y*gate.dx;
  if (Math.abs(den) < 1e-6) return null;
  return { line: (v*gate.dy-w*gate.dx)/den, edge: (v*y-w*x)/den };
}

// The most open point on a long shared edge can lie a long way down a
// different street. Let the search approach that edge at several positions.
function openings(field, gate) {
  if (gate.samples) return gate.samples;
  const { from, to } = gate;
  const { p, gap } = field.anchor(gate);
  const result = [{ from, to, p, gap }];
  const n = Math.min(8, Math.floor(norm(gate.a,gate.b)/480));
  for (let j = 1; j <= n; j++) {
    const point = at(gate.a,gate.b,j/(n+1));
    if (norm(point,p) > 70)
      result.push({ from, to, p: point, gap: room(field.nearby(from),point) });
  }
  gate.samples = result;
  return result;
}

// A* through physical portal openings. The state is an incoming portal, not
// just a polygon: entry from a side alley has a different next-turn cost.
function wider(field, ids, start, goal, sampled, terrainWeight=1) {
  const limit = Math.max(500, ids.length*20) * (sampled ? 3 : 1);
  if (ids.length < 3) return ids;
  const last = ids.at(-1);
  const heap = new Heap(), best = new Map();
  const initial = { to: ids[0] };
  best.set(initial, { p: start, value: 0, priority: 0, previous: null });
  heap.push(initial, 0);
  let expanded = 0, answer = null, cost = Infinity;
  while (heap.entries.length && expanded < limit) {
    const { id: entry, distance: priority } = heap.pop();
    if (priority >= cost) break;
    const state = best.get(entry);
    if (priority !== state.priority) continue;
    const { to: id } = entry;
    expanded++;
    const walls = field.nearby(id);
    if (id === last) {
      const sum = state.value + lineCost(field, walls, state.p, goal, 160, terrainWeight);
      if (sum < cost) {
        cost = sum;
        answer = state;
      }
      continue;
    }
    for (const gate of field.face(id).gates) {
      if (gate.to === entry.from) continue;
      for (const option of sampled ? openings(field, gate) : [gate]) {
        const { p, gap } = sampled ? option : field.anchor(gate);
        const turn = state.previous ? angle(state.previous.p, state.p, p) : 0;
        const value = state.value + lineCost(field, walls, state.p, p, 160, terrainWeight) +
          30*turn*turn + 12*(exposure(gap,field.reach)-1);
        if (value >= (best.get(option)?.value ?? Infinity)) continue;
        const score = value + norm(p, goal);
        best.set(option, { id: gate.to, p, value, priority: score, previous: state });
        heap.push(option, score);
      }
    }
  }
  if (!answer) return ids;
  const path = [];
  for (let n = answer; n.previous; n = n.previous) path.push(n.id);
  path.push(ids[0]);
  path.reverse();
  // Avoid advertising a loop caused by an unusual gate geometry.
  return new Set(path).size === path.length ? path : ids;
}

// Bound the search across a city. Pick open intermediate faces on the
// reference route instead of spending the entire expansion budget at the
// origin. The connecting faces, not their centroids, constrain the final line.
function streetCorridor(field, ids, start, goal, sampled = false) {
  if (ids.length <= 72) return wider(field, ids, start, goal, sampled);
  const result = [], indices = new Map();
  let first = 0, origin = start;
  while (first < ids.length-1) {
    let last = ids.length-1, end = goal;
    if (last-first > 56) {
      let best = -Infinity;
      for (let i = first+22; i <= first+42; i+=2) {
        const p = cm(field.mesh.polys[ids[i]].point);
        const score = room(field.nearby(ids[i]), p) - 3*Math.abs(i-first-32);
        if (score > best) { best = score; last = i; end = p; }
      }
    }
    const leg = ids.slice(first, last+1);
    for (const id of wider(field, leg, origin, end, sampled)) {
      if (indices.has(id)) {
        const at = indices.get(id);
        while (result.length > at+1) indices.delete(result.pop());
      } else {
        indices.set(id,result.length);
        result.push(id);
      }
    }
    first = last;
    origin = end;
  }
  return result;
}

function lineCost(field, walls, a, b, step = 90, terrainWeight=1) {
  const len = distance(a, b);
  if (len < .01) return 0;
  const n = Math.max(1, Math.ceil(len / step));
  let sum = 0;
  for (let i = 0; i < n; i++) {
    const p = at(a,b,(i+.5)/n);
    sum += exposure(room(walls,p),walls.reach) + (walls.roads ? walls.roads.penalty(p) : 0);
  }
  return len * sum / n + .8*Math.abs(a[2] - b[2]) + terrainWeight*(field.mesh.terrain?.cost(a,b) ?? 0);
}

// A straight chain of controls exactly down the middle of a lane is a
// local minimum for one-at-a-time relaxation. Start free controls in the
// lowest-cost part of the cross section. Sections are ordered relative to
// travel so tied shoulders choose a consistent side. Gates stay constrained.
function shoulder(walls, line, p, start, end) {
  const lane = walls.roads?.penalty(p);
  if (!lane || lane < 1) return p;
  // Crossing a lane briefly is intentional. Only break symmetry when
  // both the approach and departure run along the carriageway.
  if (norm(start,end)<600 || walls.roads.penalty(at(start,end,.12))<1 ||
      walls.roads.penalty(at(start,end,.88))<1) return p;
  const cost = q => exposure(room(walls,q), walls.reach) + walls.roads.penalty(q);
  const {a,b} = line;
  const n = Math.min(32, Math.ceil(norm(a,b)/80));
  let best = p, score = cost(p)-.15;
  for (let i=1; i<n; i++) {
    const q = at(a,b,i/n);
    const price = cost(q)+norm(p,q)/3000;
    if (price < score-1e-4) { score = price; best = q; }
  }
  return best;
}

// A free control inside a long face can slide normal to travel, even if the
// entire route is in one polygon. Do not constrain it to the triangulation's centre.
function section(points, p, a, b) {
  const len = norm(a, b);
  if (len < 1) return null;
  const u = [p[0]-(b[1]-a[1])/len, p[1]+(b[0]-a[0])/len];
  const hits = [];
  for (let i = 0; i < points.length; i++) {
    const m = points[i], n = points[(i+1)%points.length];
    const r = crossing(p, u, { a: m, dx: n[0]-m[0], dy: n[1]-m[1] });
    if (r && r.edge >= -1e-6 && r.edge <= 1.000001) hits.push(at(m,n,clamp(r.edge)));
  }
  if (hits.length < 2) return null;
  hits.sort((m,n) => (m[0]-n[0])*(u[0]-p[0]) + (m[1]-n[1])*(u[1]-p[1]));
  const lo = hits[0], hi = hits.at(-1);
  if (norm(lo,hi) < 1) return null;
  return { a: lo, b: hi, dx: hi[0]-lo[0], dy: hi[1]-lo[1] };
}

function initialNodes(field, ids, gates, start, end) {
  const result = [{ p: start, before: 0, after: 0 }];
  for (let i = 0; i < ids.length; i++) {
    const a = result.at(-1).p;
    const gate = gates[i];
    const b = gate ? field.anchor(gate).p : end;
    const risk = field.mesh.terrain?.cost(a,b);
    const n = risk ? Math.max(2,Math.ceil(norm(a,b)/220)) : Math.max(1,Math.ceil(norm(a,b)/320));
    for (let j = 1; j < n; j++) {
      const p = at(a, b, j/n);
      const line = section(field.face(ids[i]).points, p, a, b);
      if (line) {
        const seed = field.roads ? shoulder(field.nearby(ids[i]), line, p, a, b) : p;
        result.push({ p: seed, line, before: i, after: i });
      }
    }
    result.push({ p: b, line: gate, before: i, after: gate ? i+1 : i });
  }
  return result;
}

function relaxNodes(field, ids, nodes) {
  for (let pass = 0; pass < 6; pass++) {
    for (let j = 1; j < nodes.length-1; j++) {
      const i = pass % 2 ? nodes.length-1-j : j;
      const n = nodes[i], a = nodes[i-1].p, b = nodes[i+1].p;
      const w1 = field.nearby(ids[n.before]), w2 = field.nearby(ids[n.after]);
      const left = n.line.a, right = n.line.b;
      const length = norm(left, right);
      const hit = crossing(a, b, n.line);
      const t = projection(n.p, left, right);
      const step = Math.min(.25, 180/Math.max(1, length)) / (1 + pass*.7);
      const test = [t, t-step, t+step, t-step*.33, t+step*.33];
      if (hit && hit.line >= 0 && hit.line <= 1) test.push(hit.edge);
      if (pass < 2) test.push(.1,.25,.5,.75,.9);
      if (pass < 2 && field.mesh.terrain?.cost(a,b)) {
        const samples=Math.min(32,Math.ceil(length/75));
        for (let k=1;k<samples;k++) test.push(k/samples);
      }
      let best = Infinity;
      const inset = Math.min(.25, 6/Math.max(1, length));
      for (const value of test) {
        const p = at(left, right, Math.max(inset, Math.min(1-inset, value)));
        const turn = angle(a, p, b);
        const cost = lineCost(field, w1, a, p) + lineCost(field, w2, p, b) +
          50 * turn*turn + 18 * (exposure(room(w1,p),w1.reach)-1);
        if (cost < best) { best = cost; n.p = p; }
      }
    }
  }
}

// Moving just one control on a straight crossing leaves both of its neighbours
// aiming at the same raised strip. Seed a connected lateral alternative on the
// affected faces, then let the ordinary relaxation and chord checks refine it.
function seedTerrain(field, ids, nodes) {
  const terrain=field.mesh.terrain;
  if (!terrain) return;
  for (let i=1;i<nodes.length;i++) {
    if (!terrain.cost(nodes[i-1].p,nodes[i].p)) continue;
    let first=i-1, last=i;
    for (let d=0;first>0 && d<900;first--) d+=norm(nodes[first].p,nodes[first-1].p);
    for (let d=0;last+1<nodes.length && d<900;last++) d+=norm(nodes[last].p,nodes[last+1].p);
    let states=[{p:nodes[first].p,cost:0}];
    for (let j=first+1;j<=last;j++) {
      const {p,line,before}=nodes[j], options=[p];
      if (j!==last) {
        const n=Math.min(22,Math.ceil(norm(line.a,line.b)/85));
        for (let k=1;k<n;k++) options.push(at(line.a,line.b,k/n));
      }
      const walls=field.nearby(ids[before]);
      states=options.map(q=>{
        let best=Infinity, prev;
        for (const state of states) {
          const bend=state.prev ? angle(state.prev.p,state.p,q) : 0;
          const cost=state.cost+lineCost(field,walls,state.p,q,120)+45*bend*bend;
          if (cost<best) { best=cost; prev=state; }
        }
        return {p:q,cost:best,prev};
      });
    }
    let state=states[0];
    for (let j=last-1;j>first;j--) {
      state=state.prev;
      nodes[j].p=state.p;
    }
    i=last;
  }
}

// Enumerate all clipped gates crossed by a chord. Convexity proves that the
// portions between consecutive gates are on their designated walk faces.
export function chord(a, b, gates, visit) {
  let last = 0, p = a.p;
  for (let i = a.after; i < b.before; i++) {
    const gate = gates[i], hit = crossing(a.p, b.p, gate);
    if (!hit || hit.line < last - 1e-7 || hit.line > 1.0000001 ||
        hit.edge < -1e-7 || hit.edge > 1.0000001) return false;
    const q = at(gate.a, gate.b, clamp(hit.edge));
    if (visit && visit(i, p, q) === false) return false;
    p = q;
    last = hit.line;
  }
  return !visit || visit(b.before, p, b.p) !== false;
}

function simplify(field, ids, gates, nodes) {
  // A long shortcut may cut back into the inside of a bend. Price the entire
  // proposed chord in the same clearance field used during the search.
  const cost = new Float64Array(nodes.length).fill(Infinity);
  const prev = new Int32Array(nodes.length).fill(-1);
  cost[0] = 0;
  for (let i = 0; i < nodes.length-1; i++) {
    if (!Number.isFinite(cost[i])) continue;
    const a = nodes[i];
    for (let j = i+1; j < Math.min(nodes.length, i+14); j++) {
      const b = nodes[j];
      const turn = i ? angle(nodes[prev[i]].p, a.p, b.p) : 0;
      let sum = cost[i] + (i ? 8 + 55*turn*turn : 0);
      const valid = chord(a,b,gates,(face,p,q) => {
        sum += lineCost(field, field.nearby(ids[face]), p, q, 55);
        // Preserve the XYZ break at stairs or a crest, even when XY is straight.
        if (face !== b.before && Math.abs(q[2]-at(a.p,b.p,projection(q,a.p,b.p))[2]) > 32) return false;
        return sum < cost[j];
      });
      if (valid && sum < cost[j]) { cost[j] = sum; prev[j] = i; }
    }
  }
  const kept = [];
  for (let i = nodes.length-1; i >= 0; i = prev[i]) kept.push(nodes[i]);
  return { kept: kept.reverse(), cost: cost.at(-1) };
}

// Split an abrupt steering change in open space. Both new targets must
// lie on the same ordered run of polygons, with no new shortcut at a wall.
function roundTurns(field, ids, gates, nodes) {
  function point(a, b, t) {
    const p = at(a.p,b.p,t);
    let face = a.after;
    while (face < b.before) {
      const hit = crossing(a.p,b.p,gates[face]);
      if (!hit || Math.abs(hit.line-t)*norm(a.p,b.p) < 2) return null;
      if (hit.line > t) break;
      face++;
    }
    const ref = field.mesh.polys[ids[face]].ref;
    const hit = field.mesh.query.closestPointOnPoly(ref, world(p));
    if (!hit.success || !hit.isPointOverPoly || !Number.isFinite(hit.closestPoint.y) ||
        Math.abs(hit.closestPoint.y*100-p[2]) > 22) return null;
    p[2] = hit.closestPoint.y*100;
    return { p, before: face, after: face };
  }
  function minimum(a, b) {
    let gap = Infinity;
    const ok = chord(a,b,gates,(i,p,q) => {
      const walls = field.nearby(ids[i]);
      const n = Math.max(1, Math.ceil(norm(p,q)/25));
      for (let k = 0; k <= n; k++) gap = Math.min(gap,room(walls,at(p,q,k/n)));
      return Math.abs(q[2]-at(a.p,b.p,projection(q,a.p,b.p))[2]) <= 32;
    });
    return ok ? gap : -Infinity;
  }
  const result = [nodes[0]];
  for (let i = 1; i < nodes.length-1; i++) {
    const a = result.at(-1), b = nodes[i], c = nodes[i+1];
    const turn = angle(a.p,b.p,c.p);
    const u = norm(a.p,b.p), v = norm(b.p,c.p);
    const cut = Math.min(400, .4*u, .4*v);
    if (cut >= 100 && turn > Math.PI/5 && turn < Math.PI*2/3) {
      const p = point(a,b,1-cut/u), q = point(b,c,cut/v);
      if (p && q && chord(a,p,gates) && chord(q,c,gates)) {
        const original = Math.min(minimum(p,b), minimum(b,q));
        const terrain=field.mesh.terrain;
        if (original >= 150 && minimum(p,q) >= Math.min(original-1, 350) &&
            (!terrain || terrain.cost(p.p,q.p) <= terrain.cost(p.p,b.p)+terrain.cost(b.p,q.p))) {
          result.push(p,q);
          continue;
        }
      }
    }
    result.push(b);
  }
  result.push(nodes.at(-1));
  return result;
}

export function solve(field, ids, start, end) {
  const gates = ids.slice(1).map((id,i) => field.gate(ids[i],id));
  if (gates.some(gate => !gate)) return null;
  const nodes = initialNodes(field, ids, gates, start, end);
  seedTerrain(field,ids,nodes);
  relaxNodes(field, ids, nodes);
  let { kept, cost } = simplify(field, ids, gates, nodes);
  if (!Number.isFinite(cost) || kept.length < 2) return null;
  // Polygon corners are a coarse approximation on stairs and sloping ground.
  // Recover the height from the detail mesh on the selected floor.
  for (let i = 1; i < kept.length-1; i++) {
    const node = kept[i];
    // An exact point on a tile seam can be rejected by both incident faces
    // during a motion step. Shift steering targets slightly inside, without
    // changing either of the two adjacent portal sequences.
    if (node.before !== node.after) {
      for (const face of [node.after, node.before]) {
        const center = cm(field.mesh.polys[ids[face]].point);
        const t = Math.min(.2, 2 / Math.max(.01, norm(node.p, center)));
        const trial = { p: at(node.p, center, t), before: face, after: face };
        const terrain=field.mesh.terrain;
        if (terrain) {
          const cost=p=>terrain.cost(kept[i-1].p,p)+terrain.cost(p,kept[i+1].p);
          if (cost(trial.p)>cost(node.p)+1e-6) continue;
        }
        if (chord(kept[i-1], trial, gates) && chord(trial, kept[i+1], gates)) {
          Object.assign(node, trial);
          break;
        }
      }
    }
    const ref = field.mesh.polys[ids[node.after]].ref;
    const hit = field.mesh.query.closestPointOnPoly(ref, world(node.p));
    if (!hit.success || !Number.isFinite(hit.closestPoint.y) ||
        Math.hypot(hit.closestPoint.x*100-node.p[0], -hit.closestPoint.z*100-node.p[1]) > 1) return null;
    node.p = [node.p[0], node.p[1], 100*hit.closestPoint.y];
  }
  if (field.mesh.stablePathRevision >= 2) kept = roundTurns(field, ids, gates, kept);
  const cuts = [], checkpoints = [];
  let peak = 0, total = 0;
  for (let j = 0; j < kept.length; j++) {
    const node = kept[j];
    if (j && j+1 < kept.length)
      peak = Math.max(peak, angle(kept[j-1].p, node.p, kept[j+1].p));
    if (!j) continue;
    const valid = chord(kept[j-1], node, gates, (i, a, b) => {
      const walls = field.nearby(ids[i]);
      const length = distance(a, b);
      const n = Math.max(1, Math.ceil(length/35));
      for (let k = 0; k < n; k++)
        checkpoints.push({ d: total + length*k/n, room: room(walls, at(a,b,k/n)) });
      total += length;
      if (i < node.before || i < node.after) cuts[i] = b;
    });
    if (!valid) return null;
  }
  const trim = Math.min(180, total / 5);
  const gaps = checkpoints.filter(s => s.d >= trim && s.d <= total-trim).map(s => s.room);
  gaps.sort((a,b) => a-b);
  const metrics = {
    clearance_cap_cm: field.reach, endpoint_exclusion_cm: trim,
    ...(field.roads ? field.roads.measure(kept.map(n=>n.p)) : {}),
    ...(field.mesh.terrain?.measure(kept.map(n=>n.p)) ?? {}),
    minimum_margin_cm: gaps[0] ?? null, p10_margin_cm: gaps[Math.floor(gaps.length / 10)] ?? null,
    max_turn_degrees: peak * 180 / Math.PI,
  };
  return { ids, kept, gates, cuts, cost, metrics };
}

// Long routes are searched in blocks. A block endpoint can itself lie on
// a raised strip and force both adjacent searches onto it. Reopen a bounded
// span around the worst crossing without requiring that intermediate face.
export function terrainCorridor(field, guide) {
  const terrain=field.mesh.terrain;
  if (!terrain || !guide.metrics.terrain_cost_cm) return null;
  const {ids,kept,gates,cuts}=guide;
  const risk=new Float64Array(ids.length);
  for (let j=1;j<kept.length;j++) chord(kept[j-1],kept[j],gates,(i,a,b)=>{
    risk[i]+=terrain.cost(a,b);
  });
  let k=0;
  for (let i=1;i<risk.length;i++) if (risk[i]>risk[k]) k=i;
  if (!risk[k]) return null;
  const start=kept[0].p,end=kept.at(-1).p;
  const enter=i=>cuts[i-1]??start, leave=i=>cuts[i]??end;
  let first=k,last=k;
  for (let d=0;first>0 && d<1100 && k-first<28;) {
    first--; d+=norm(enter(first),leave(first));
  }
  for (let d=0;last+1<ids.length && d<1100 && last-k<28;) {
    last++; d+=norm(enter(last),leave(last));
  }
  const before=first ? at(enter(first),leave(first),.5) : start;
  const after=last+1<ids.length ? at(enter(last),leave(last),.5) : end;
  // Overweight the exposure only to propose a different branch. Both
  // branches are then shaped and compared at exactly the original weights.
  const detour=wider(field,ids.slice(first,last+1),before,after,true,3);
  if (detour.length===last-first+1 && detour.every((id,i)=>id===ids[first+i])) return null;
  const route=ids.slice(0,first).concat(detour,ids.slice(last+1));
  if (new Set(route).size!==route.length) return null;
  return route;
}

export function stablePath(mesh, original, start, goal, disabled, roads = null) {
  const ids = [], moves = [], guides = [];
  let offset = 0, origin = start;
  for (const action of [...original.moves, null]) {
    const end = action?.trigger_cm ?? goal;
    const base = original.ids.slice(offset, action?.offset);
    const field = new ClearanceField(mesh, disabled, streetRadius(mesh,base,origin,end), roads);
    const alt = streetCorridor(field, base, origin, end);
    const primary = solve(field, base, origin, end);
    const wide = alt.length === base.length && alt.every((id,i) => id === base[i]) ? null : solve(field, alt, origin, end);
    let guide = wide && (!primary || wide.cost < primary.cost) ? wide : primary;
    if (mesh.stablePathRevision >= 2 && base.length >= 3 && base.length <= 72 &&
        (!guide || guide.metrics.minimum_margin_cm < 300 || guide.metrics.max_turn_degrees > 40 ||
          guide.metrics.terrain_cost_cm > 0)) {
      const sampled = streetCorridor(field, base, origin, end, true);
      const same = path => sampled.length === path.length && sampled.every((id,i) => id === path[i]);
      if (!same(alt) && !same(base)) {
        const extra = solve(field, sampled, origin, end);
        if (extra && (!guide || extra.cost < guide.cost)) guide = extra;
      }
    }
    if (!guide) return null;
    const other=terrainCorridor(field,guide);
    if (other) {
      const trial=solve(field,other,origin,end);
      if (trial && trial.cost<guide.cost && !unstableStep(mesh,{guides:[trial]})) guide=trial;
    }
    guide.metrics.changed_corridor = guide !== primary;
    ids.push(...guide.ids);
    guides.push(guide);
    if (!action) break;
    moves.push({ ...action, offset: ids.length });
    offset = action.offset;
    origin = action.landing_cm;
  }
  return { ids, moves, guides, advance: 0 };
}

// Horizontal progress and floor heights are in world centimetres. Keep the
// previous step length of the trace so splitting a ledge into tiny samples
// cannot turn it into a legal step. A longer chord can follow a real grade.
// Detour height arithmetic near a tile edge can differ by a fraction of a mm.
export class GroundSteps {
  constructor(z, limit = 40) {
    this.limit = limit;
    this.history = [[0, z]];
    this.station = 0;
  }

  contact(lines, a, b) {
    if (!lines?.length) return null;
    const history = this.approach ??= [];
    while (history.length && (this.station-history[0][0] > 84.01 || history.length >= 64)) history.shift();
    const hit = firstStepContact(lines, a, b, history);
    if (history.at(-1)?.[0] !== this.station) history.push([this.station,a]);
    return hit;
  }

  accept(run, z) {
    const history = this.history;
    const change = Math.abs(z - history.at(-1)[1]);
    if (!Number.isFinite(run) || !Number.isFinite(z) || run < 0 || change > Math.max(this.limit, run) + .01) return false;
    if (!run && !change) return true;
    const end = this.station + run;
    while (history.length && end - history[0][0] > this.limit + .01) history.shift();
    for (const sample of history) {
      if (Math.abs(sample[1] - z) > this.limit + .01) return false;
    }
    history.push([end, z]);
    this.station = end;
    return true;
  }
}

// A convex polygon can conceal a steep detail triangle between two safe
// corners. Probe the chosen line on its own floor before publishing it.
// Keep the exclusion local to this request: a different line on this face
// can still be perfectly usable.
export function unstableStep(mesh, path) {
  if (!(mesh.stablePathRevision >= 2)) return null;
  const climb = 100 * (mesh.meta.agent?.max_step_m ?? .3);
  for (const { ids, kept } of path.guides) {
    const refs = ids.map(id => mesh.polys[id].ref);
    const allowed = new Set(refs);
    let ref = refs[0], pos = kept[0].p;
    const ground = new GroundSteps(pos[2], mesh.meta.walk_step_cm);
    for (let i = 1; i < kept.length; i++) {
      const a = kept[i-1].p, b = kept[i].p;
      const n = Math.max(1, Math.ceil(norm(a,b)/20));
      for (let k = 1; k <= n; k++) {
        const p = at(a,b,k/n);
        const step = mesh.query.moveAlongSurface(ref,world(pos),world(p),{ maxVisitedSize: 32 });
        let next = step.success && step.visited.length < 32 ? step.visited.at(-1) : null;
        const h = next ? mesh.query.getPolyHeight(next,step.resultPosition) : null;
        const hit = next && !h.success ? mesh.query.closestPointOnPoly(next,step.resultPosition) : null;
        let q = h?.success ? cm({ ...step.resultPosition, y: h.height }) : hit?.success ? cm(hit.closestPoint) : null;
        // Detour may report the neighbouring polygon at a target exactly
        // on a shared edge. Require the intended face to agree in all XYZ.
        if (q && !allowed.has(next) && k === n) {
          const intended = refs[kept[i].after];
          const other = mesh.query.closestPointOnPoly(intended,world(p));
          if (other.success && distance(q,cm(other.closestPoint)) <= .1) {
            next = intended;
            q = cm(other.closestPoint);
          }
        }
        const rise = q ? Math.abs(q[2]-pos[2]) : Infinity;
        const contact = q && ground.contact(mesh.stepContacts, pos, q);
        if (contact || !allowed.has(next) || !q || !q.every(Number.isFinite) ||
            norm(q,p) > .1 || rise > climb + .5*norm(pos,p) || !ground.accept(norm(pos,q), q[2])) {
          const index = Math.max(1, refs.indexOf(allowed.has(next) ? next : ref));
          const edge = mesh.polys[ids[index-1]].outgoing.find(e => e.to === ids[index]);
          return { gate: edge?.id, from_cm: pos, to_cm: q, rise_cm: Number.isFinite(rise) ? rise : null,
              ...(contact ? { step_contact: contact } : {}) };
        }
        ref = next;
        pos = q;
      }
    }
  }
  return null;
}

// Keep the selected line for live updates. If the observed foot is lateral to
// the old line, rejoin it on the present face before crossing another gate.
export function remainingLine(guide, advance, origin) {
  const { kept, gates, cuts } = guide;
  let i = 1;
  while (i < kept.length-1 && kept[i].after <= advance) {
    if (kept[i].before < advance) { i++; continue; }
    const a = kept[i-1].after === advance ? kept[i-1].p : cuts[advance-1];
    if (projection(origin, a, kept[i].p) < .9999 && norm(origin, kept[i].p) > 1) break;
    i++;
  }
  const points = [origin];
  const current = { p: origin, after: advance };
  if (!chord(current, kept[i], gates)) {
    const rejoin = cuts[advance];
    if (!rejoin) return null;
    points.push(rejoin);
  }
  for (; i < kept.length; i++) points.push(kept[i].p);
  return points.map(p => [...p]);
}

export function assignLine(walk, guide, advance, origin, speed) {
  const points = remainingLine(guide, advance, origin);
  if (!points) return false;
  walk.corners_cm = points;
  walk.length_cm = points.reduce((s,p,i) => i ? s + distance(points[i-1], p) : s, 0);
  walk.estimated_seconds = walk.length_cm / speed;
  walk.planned_stability = { ...guide.metrics };
  return true;
}
