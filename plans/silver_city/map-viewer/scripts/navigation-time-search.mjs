// Propose topologies in seconds, including shortcuts. The controller rollout
// chooses among them. Length and instantaneous gate costs are not final scores.
import { Heap } from './portal-graph.mjs';
import { options } from './navigation-search.mjs';
import { norm, at, clamp } from './navigation-clearance.mjs';

export const sprint = 701;
export const yawRate = 120;
const radians = Math.PI / 180;
export const azimuth = (a, b) => Math.atan2(b[1] - a[1], b[0] - a[0]) / radians;
export const turn = (a, b) => Math.abs(((((a - b) % 360) + 540) % 360) - 180);
export const exitYaw = (move) => {
  const axis = move.geometry?.exit_xy ?? move.forward_xy;
  return axis ? azimuth([0, 0], axis) : azimuth(move.trigger_cm, move.landing_cm);
};

export function validTimeOptions(req) {
  const number = (v) => v === undefined || Number.isFinite(v);
  return (
    [req.camera_yaw, req.camera_pitch, req.character_yaw].every(number) &&
    (req.rolling_walk === undefined || typeof req.rolling_walk === 'boolean') &&
    Math.abs(req.camera_pitch ?? 0) <= 90 &&
    (req.velocity_xy_cm_s === undefined ||
      (Array.isArray(req.velocity_xy_cm_s) &&
        req.velocity_xy_cm_s.length === 2 &&
        req.velocity_xy_cm_s.every(Number.isFinite))) &&
    (req.gait === undefined || ['Run', 'Sprint', 'Walk'].includes(req.gait)) &&
    (req.max_transfers === undefined || (Number.isSafeInteger(req.max_transfers) && req.max_transfers >= 0)) &&
    (req.allowed_links === undefined ||
      (Array.isArray(req.allowed_links) && req.allowed_links.every((k) => typeof k === 'string')))
  );
}

// Reverse distances on the small graph of enabled endpoints, with all walls
// removed. Straight-line distance to the goal alone overestimates a route
// which can take a fast lift or hook. Waiting is added in the forward pass.
function potential(goal, links, factor) {
  const secs = links.map((l) => norm(l.landing_cm, goal) / sprint);
  const open = new Set(links.keys());
  while (open.size) {
    let j = -1;
    for (const k of open) if (j < 0 || secs[k] < secs[j]) j = k;
    open.delete(j);
    const tail = secs[j] + links[j].seconds * factor;
    for (const k of open) secs[k] = Math.min(secs[k], norm(links[k].landing_cm, links[j].trigger_cm) / sprint + tail);
  }
  const useful = [];
  links.forEach((l, i) => {
    const tail = secs[i] + l.seconds * factor;
    if (tail < norm(l.trigger_cm, goal) / sprint) useful.push([l.trigger_cm, tail]);
  });
  return (p) => {
    let d = norm(p, goal) / sprint;
    for (const [q, t] of useful) if (t < d) d = Math.min(d, t + norm(p, q) / sprint);
    return d;
  };
}

// Candidate origins share a destination. Ignore walls, acceleration and device
// delays for ordering only. The normal plan still has to prove every route.
export function arrivalBounds(mesh, request) {
  const { origins_cm: origins, goal_cm: goal } = request;
  const valid = p => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);
  if (!valid(goal) || !Array.isArray(origins) || origins.length > 49 || !origins.every(valid)
      || !validTimeOptions(request)) return { status: 'invalid_request' };
  const opts = options(mesh, request);
  if (opts.status) return opts;
  const links = request.max_transfers === 0 ? [] : [...opts.outgoing.values()].flat().filter(
    l => !l.reason && (!request.allowed_links || request.allowed_links.includes(l.link_id)));
  const bound = potential(goal, links, 0);
  return { status: 'ok', seconds: origins.map(bound) };
}

function estimate(a, b, yaw) {
  const d = norm(a, b);
  const translation = Math.hypot(d, b[2] - a[2]) / sprint;
  if (d < 1) return translation;
  // Steering and forward travel overlap. Very short gates should not charge
  // the same steering time as a complete corner.
  const rotation = turn(yaw, azimuth(a, b)) / yawRate;
  return translation + Math.min(1, d / 300) * Math.max(0, rotation - translation * 0.5);
}

function directed(mesh, from, to, start, goal, request, opts, links, factor, roads=null) {
  const penalty = (a,b) => ((roads?.measure([a,b],140).road_cost_cm ?? 0) +
    (mesh.terrain?.cost(a,b) ?? 0))/sprint;
  const max = request.max_transfers ?? links.length;
  const remain = potential(goal, links, factor);
  const queue = new Heap(),
    visited = new Map();
  const byFrom = new Map();
  for (const l of links) {
    if (!byFrom.has(l.from)) byFrom.set(l.from, []);
    byFrom.get(l.from).push(l);
  }
  const gates = new Map();
  function open(id, p, yaw, time, prev, action) {
    // Keep the route preference out of the clock used by device cooldowns.
    const exposure = prev ? prev.exposure + penalty(prev.p, action?.trigger_cm ?? p) : 0;
    const cost = time + exposure;
    const count = (prev?.count ?? 0) + Number(!!action);
    // Keep a more expensive arrival if it still has a transfer available.
    const key = id + mesh.polys.length * (max < links.length ? count : 0);
    if (cost >= (visited.get(key)?.cost ?? Infinity) - 1e-7) return;
    const item = { id, p, yaw, time, prev, action, key, count, exposure, cost };
    visited.set(key, item);
    queue.push(item, cost + remain(p));
  }
  open(from, start, request.camera_yaw ?? azimuth(start, goal), 0);
  let last = null,
    total = Infinity;
  // The hierarchical connectivity search supplies another proposal on large
  // maps. Bound the local alternatives independently of mesh size.
  const budget = Math.min(mesh.polys.length, Math.max(2000, Math.ceil(norm(start, goal) * 1.5)));
  let expanded = 0;
  while (queue.entries.length && expanded < budget) {
    const { id: n, distance: priority } = queue.pop();
    if (priority >= total) break;
    if (visited.get(n.key) !== n) continue;
    expanded++;
    if (n.id === to) {
      const t = n.cost + estimate(n.p, goal, n.yaw) + penalty(n.p, goal);
      if (t < total) {
        last = n;
        total = t;
      }
      continue;
    }
    const poly = mesh.polys[n.id];
    for (const e of poly.outgoing) {
      if (opts.blocked.has(e.id) || (e.to === n.prev?.id && !n.action)) continue;
      if (!gates.has(n.id)) gates.set(n.id, mesh.polygon(n.id));
      const [a, b] = mesh.portal(e, gates.get(n.id)).endpoints_cm;
      const dx = b[0] - a[0],
        dy = b[1] - a[1];
      const t = clamp(((n.p[0] - a[0]) * dx + (n.p[1] - a[1]) * dy) / Math.max(1, dx * dx + dy * dy));
      // A portal is a continuous opening. Let long openings admit a cut
      // close to the incoming side, without steering at mesh centroids.
      const q = at(a, b, 0.16 + 0.68 * t);
      const yaw = norm(n.p, q) > 50 ? azimuth(n.p, q) : n.yaw;
      open(e.to, q, yaw, n.time + estimate(n.p, q, n.yaw), n);
    }
    if (n.count >= max) continue;
    for (const l of byFrom.get(n.id) ?? []) {
      const ready = Math.max(n.time + estimate(n.p, l.trigger_cm, n.yaw), l.ready);
      open(l.to, l.landing_cm, exitYaw(l), ready + l.seconds * factor, n, l);
    }
  }
  if (!last) return null;
  const ids = [],
    moves = [];
  for (let n = last; n; n = n.prev) {
    ids.push(n.id);
    if (n.action) moves.push({ ...n.action, offset: ids.length });
  }
  for (const m of moves) m.offset = ids.length - m.offset;
  return { ids: ids.reverse(), moves: moves.reverse() };
}

export function proposals(mesh, search, request, start, target, original, field) {
  const from = mesh.byRef.get(start.surface),
    to = mesh.byRef.get(target.surface);
  const opts = options(mesh, request);
  if (opts.status) return [];
  const allowed = (l) => !l.reason && (!request.allowed_links || request.allowed_links.includes(l.link_id));
  const links = [...opts.outgoing.values()].flat().filter(allowed);
  const candidates = [],
    seen = new Set();
  const via = request.via_devices ?? (request.via_device == null ? null : [request.via_device]);
  function add(route, source, avoid) {
    if (
      !route?.ids?.length ||
      route.moves.length > (request.max_transfers ?? Infinity) ||
      !route.moves.every(allowed)
    )
      return;
    const actions = route.moves.map((m) => m.link_id);
    if (
      new Set(actions).size !== actions.length ||
      (via && (via.length !== actions.length || via.some((k, i) => actions[i] !== k)))
    )
      return;
    const key = JSON.stringify([route.ids, actions]);
    if (!seen.has(key)) {
      seen.add(key);
      candidates.push({ ids: route.ids, moves: route.moves, source, avoid });
    }
  }
  add(original, 'portals');
  // A mesh route may be passable for a point yet require a turn sharper
  // than the actor can make. Branch on its tightest aperture without
  // banning that aperture on the original route or on later queries.
  const tight = [];
  let bottleneck,
    gap = Infinity;
  const jumps = new Set(original.moves.map((m) => m.offset));
  for (let i = 1; i < original.ids.length; i++) {
    if (jumps.has(i)) continue;
    const a = original.ids[i - 1],
      b = original.ids[i],
      gate = field.gate(a, b);
    if (!gate) continue;
    const opening = field.anchor(gate).gap;
    if (opening < sprint / 20) tight.push(mesh.polys[a].ref + '>' + mesh.polys[b].ref);
    if (opening < gap) {
      bottleneck = mesh.polys[a].ref + '>' + mesh.polys[b].ref;
      gap = opening;
    }
  }
  if (bottleneck && gap < sprint * 0.1) {
    // Try bypassing a whole run of turns which have less room than one
    // 20 Hz sprint tick. Keep the original proposal in competition.
    const disabled = [...opts.blocked, ...(tight.length ? tight : [bottleneck])];
    const bypass = search.find(from, to, { ...request, disabled });
    if (bypass.status === 'ok') add(bypass, 'bypass', disabled);
    else if (tight.length > 1) {
      const only = [...opts.blocked, bottleneck];
      add(search.find(from, to, { ...request, disabled: only }), 'bypass', only);
    }
  }
  if (via) {
    // Walking alternatives on both sides of mandatory transfers are
    // generated separately, retaining the actual directed links.
    return candidates;
  }
  const find = (ls, factor = 1) => directed(mesh, from, to, start.feet_cm, target.feet_cm, request, opts, ls, factor);
  if (original.moves.length) add(search.find(from, to, { disabled: request.disabled, capabilities: [] }), 'ground');
  add(find(links), 'time');
  if (field.roads) add(directed(mesh, from, to, start.feet_cm, target.feet_cm,
    request, opts, links, 1, field.roads), 'pedestrian');
  if (links.length && request.max_transfers !== 0) {
    // This pass deliberately overproposes shortcuts. The final estimate
    // charges every second of travel and any remaining cooldown.
    add(find(links, 0.35), 'shortcut');
    if (!candidates.some((c) => !c.moves.length)) add(find([]), 'walk');
  }
  return candidates;
}
