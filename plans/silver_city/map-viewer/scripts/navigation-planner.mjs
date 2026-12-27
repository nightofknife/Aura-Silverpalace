import { PortalSearch } from './navigation-search.mjs';
import { firstStepContact } from './step-contacts.mjs';
import { assignLine, stablePath, unstableStep } from './navigation-stable.mjs';
import { timePlan, traceFailure, heightsFor } from './navigation-time.mjs';
import { arrivalBounds, exitYaw, validTimeOptions } from './navigation-time-search.mjs';
import { isDeepStrictEqual } from 'node:util';
import { localSearch } from './navigation-local-search.mjs';

const validTolerance = v => Number.isFinite(v) && v >= 0;
const isNames = v => Array.isArray(v) && v.every(s => typeof s === 'string');
const revisions = ['map_id', 'map_version', 'mesh_revision', 'spline_hook_revision', 'fixed_hook_revision',
  'rapid_ascent_revision', 'rapid_descent_revision'];
const zone = (surface, feet_cm, arrival, radius_xy_cm = 35, tolerance_z_cm = 20) =>
  ({ surface, feet_cm, arrival, radius_xy_cm, tolerance_z_cm, require_grounded: true });

function nextRequest(request, observation) {
  const next = { ...request, ...structuredClone(observation), surface: observation.surface,
    feet_cm: observation.feet_cm, link_states: observation.link_states ?? {} };
  delete next.landing_token;
  if ('goal_cm' in observation && !('goal_surface' in observation)) delete next.goal_surface;
  return next;
}

function crossing(a, b, [c, d]) {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const ex = d[0] - c[0], ey = d[1] - c[1];
  const ax = c[0] - a[0], ay = c[1] - a[1];
  const det = dx * ey - dy * ex;
  if (Math.abs(det) < 1e-8) return null;
  const u = (ax * dy - ay * dx) / det;
  return u >= -1e-7 && u <= 1 + 1e-7 ? (ax * ey - ay * ex) / det : null;
}

// One planner owns one active route. The expensive, immutable mesh can be shared.
export class NavigationPlanner {
  constructor(mesh) {
    this.mesh = mesh;
    this.search = new PortalSearch(mesh);
    this.revision = 0;
    this.active = null;
    this.landingSerial = 0;
    this.localSerial = 0;
    this.locals = new Map();
  }

  result(status, extra = {}) {
    return { ...this.mesh.meta, route_revision: this.revision, status, ...extra };
  }

  check(req) {
    for (const key of revisions) {
      if (req[key] !== undefined && req[key] !== this.mesh.meta[key]) return key + '_mismatch';
    }
    if (req.avoid_roads !== undefined && typeof req.avoid_roads !== 'boolean') return 'invalid_request';
    if (req.grounded === false) return 'airborne';
    if (req.grounded !== undefined && req.grounded !== true) return 'grounding_unknown';
    if (req.route_style !== undefined && !['stable', 'short', 'fastest'].includes(req.route_style)) return 'invalid_route_style';
    if (req.route_style === 'fastest' && (!validTimeOptions(req) ||
        (req.motion_candidates !== undefined && (!Number.isSafeInteger(req.motion_candidates) ||
          req.motion_candidates<1 || req.motion_candidates>32)))) return 'invalid_request';
    if (req.spline_hooks != null && !['observed','estimated'].includes(req.spline_hooks)) return 'invalid_spline_hooks';
    if (req.spline_hooks && !this.mesh.meta.spline_hook_revision) return 'spline_hooks_unavailable';
    if (req.fixed_hooks != null && !['observed','estimated'].includes(req.fixed_hooks)) return 'invalid_fixed_hooks';
    if (req.fixed_hooks && !this.mesh.meta.fixed_hook_revision) return 'fixed_hooks_unavailable';
    if (req.rapid_ascents != null && !['observed','estimated'].includes(req.rapid_ascents)) return 'invalid_rapid_ascents';
    if (req.rapid_ascents && !this.mesh.meta.rapid_ascent_revision) return 'rapid_ascents_unavailable';
    if (req.rapid_descents != null && !['observed','estimated'].includes(req.rapid_descents)) return 'invalid_rapid_descents';
    if (req.rapid_descents && !this.mesh.meta.rapid_descent_revision) return 'rapid_descents_unavailable';
    if (req.via_device != null && typeof req.via_device !== 'string') return 'invalid_request';
    if (req.via_devices != null && (req.via_device != null || !isNames(req.via_devices) ||
        !req.via_devices.length || req.via_devices.length > 100 ||
        new Set(req.via_devices).size !== req.via_devices.length)) return 'invalid_request';
    if (!isNames(req.disabled ?? []) || !isNames(req.capabilities ?? [])) return 'invalid_request';
    for (const [key, state] of Object.entries(req.link_states ?? {})) {
      if ((!this.mesh.links.has(key) && !this.mesh.vaults.has(key) &&
          !this.mesh.splineHooks.has(key) && !this.mesh.fixedHooks.has(key)) ||
          !state || !isNames(state.requires ?? [])) return 'invalid_link_state';
    }
    return null;
  }

  materialize(start, target, path, request, compact = false) {
    const segments = [];
    let leg = 0;
    let seconds = 0, offset = 0, origin = start.feet_cm;
    for (const move of [...path.moves, null]) {
      const end = move ? zone(this.mesh.polys[move.from].ref, move.trigger_cm, 'trigger') : target;
      if (move?.aim_xyz_cm) end.aim_xyz_cm = move.aim_xyz_cm;
      const walk = this.mesh.walk(path.ids.slice(offset, move?.offset), origin, end, compact);
      if (!walk) return this.result('coverage_unknown', { reason: 'incomplete_corridor' });
      if (path.guides && !assignLine(walk, path.guides[leg], leg ? 0 : path.advance, origin, this.mesh.speed))
        return this.result('coverage_unknown', { reason: 'invalid_stable_corridor' });
      // Short routes and an updated first chord may not share the sampled guide.
      if (this.mesh.stepContacts?.length && (!path.guides || (!leg && path.advance))) {
        for (let i=1; i<walk.corners_cm.length; ++i) {
          const hit = firstStepContact(this.mesh.stepContacts,walk.corners_cm[i-1],walk.corners_cm[i]);
          if (hit) return this.result('coverage_unknown', {reason:'step_contact',detail:hit});
          if (path.guides) break;
        }
      }
      if (path.motion) {
        const guide=path.guides[leg];
        const remaining=walk.corners_cm.reduce((d,p,i)=>i?d+Math.hypot(
          p[0]-walk.corners_cm[i-1][0],p[1]-walk.corners_cm[i-1][1]):d,0);
        const changed=!leg && (path.advance || !isDeepStrictEqual(guide.kept[0].p,origin));
        walk.motion={...guide.motion,partial:!!changed};
        walk.estimated_seconds=changed && guide.length>0 ?
          guide.motion.seconds*remaining/guide.length : guide.motion.seconds;
      }
      leg++;
      segments.push(walk);
      seconds += walk.estimated_seconds;
      if (!move) break;
      const wait = Math.max(0, move.ready - seconds);
      const landing = zone(this.mesh.polys[move.to].ref, move.landing_cm, 'relocalize');
      segments.push({ kind: move.kind, link_id: move.link_id, from_surface: end.surface,
        ...(move.aim_xyz_cm ? { device: move.device, setup_id: move.setup_id,
          aim_xyz_cm: move.aim_xyz_cm, evidence: move.evidence, observation: move.observation,
          planning_only: move.planning_only === true } : {}),
        ...(move.kind === 'SMFP' ? { direction: move.direction, spline_hook_revision: move.spline_hook_revision } : {}),
        ...(move.kind === 'SMRapidAscent' && move.rapid_ascent_revision ? {
          trigger_radius_cm:move.trigger_radius_cm, template_id:move.template_id,
          configured_target_cm:move.configured_target_cm, rapid_ascent_revision:move.rapid_ascent_revision } : {}),
        ...(move.kind === 'SMRapidDescent' && move.rapid_descent_revision ? {
          trigger_center_cm:move.trigger_center_cm, trigger_extent_cm:move.trigger_extent_cm,
          forward_xy:move.forward_xy, auto_trigger_threshold:move.auto_trigger_threshold, template_id:move.template_id,
          configured_target_cm:move.configured_target_cm, rapid_descent_revision:move.rapid_descent_revision } : {}),
        ...(move.kind === 'SMHook' ? { hook_type: move.hook_type, fixed_hook_revision: move.fixed_hook_revision,
          configured_target_cm: move.configured_target_cm, expected_feet_cm: move.expected_feet_cm,
          offset_cm: move.offset_cm } : {}),
        geometry: move.geometry,
        to_surface: landing.surface, trigger: end, end: landing, wait_seconds: wait,
        estimated_seconds: wait + move.seconds, recheck_before_use: true });
      seconds += wait + move.seconds;
      origin = move.landing_cm;
      offset = move.offset;
    }
    this.active = { request, start: structuredClone(start), target: structuredClone(target), path };
    return this.result('ok', { compact, instance_id: request.instance_id ?? null, visit_id: request.visit_id ?? null,
      start, target, segments, estimated_seconds: seconds,
      ...(path.motion ? {cost_model:'pc_actor',motion:path.motion} : {cost_model:'estimated',walk_speed_cm_s:this.mesh.speed}),
      ...(path.moves.some(m => m.planning_only) ? { planning_only: true } : {}),
      route_style: path.motion ? 'fastest' : path.guides ? 'stable' : 'short' });
  }

  arrivalBounds(request) {
    const error = this.check(request);
    if (error) return this.result(error);
    const summary = arrivalBounds(this.mesh, request);
    return this.result(summary.status, summary);
  }

  // The travel selector must not replace a real walk, its suspended landing
  // token, or its route revision while comparing alternative arrival points.
  preview(request) {
    const candidate = new NavigationPlanner(this.mesh);
    const summarize = result => {
      if (result.finish) return { walks: result.walks, probe: result.probe,
        finish: reply => summarize(result.finish(reply)) };
      return this.result(result.status, { preview: true, reason: result.reason, endpoint: result.endpoint,
        estimated_seconds: result.estimated_seconds, cost_model: result.cost_model,
        links: result.segments?.filter(s => s.kind !== 'walk').map(s => s.link_id) });
    };
    return summarize(candidate.plan(request));
  }

  plan(request) {
    this.locals.clear();
    this.active = null;
    this.revision++;
    const error = this.check(request);
    if (error) return this.result(error);
    const { feet_cm, goal_cm, surface, goal_surface, radius_xy_cm = 35, tolerance_z_cm = 40 } = request;
    if (![radius_xy_cm, tolerance_z_cm].every(validTolerance)) return this.result('invalid_tolerance');
    const start = this.mesh.locate(feet_cm, { surface });
    if (start.status !== 'ok') return this.result(start.status, { endpoint: 'start', detail: start });
    const goal = this.mesh.locate(goal_cm, { surface: goal_surface, xy: request.goal_snap_xy_cm ?? 0.5,
      z: request.goal_snap_z_cm ?? 45 });
    if (goal.status !== 'ok') return this.result(goal.status, { endpoint: 'goal', detail: goal });
    const target = { ...zone(goal.surface, goal.feet_cm, 'settled', radius_xy_cm, tolerance_z_cm),
      requested_cm: goal_cm, offset_cm: goal.offset_cm, region: goal.region };
    const route = this.search.find(this.mesh.byRef.get(start.surface), this.mesh.byRef.get(goal.surface), request);
    if (route.status !== 'ok') return this.result(route.status, route);
    const style = request.route_style ?? this.mesh.defaultRouteStyle ?? 'short';
    if (style === 'fastest') return timePlan(this,start,target,request,route);
    let chosen = route;
    if (style === 'stable') {
      const cached = this.stableCache;
      const roads = request.avoid_roads === false ? null : this.mesh.roads ?? null;
      if (cached?.route === route && cached.roads === roads && isDeepStrictEqual(cached.origin, start.feet_cm) &&
          isDeepStrictEqual(cached.destination, target.feet_cm)) {
        chosen = cached.path;
      } else {
        const disabled = [...(request.disabled ?? [])];
        let topology = route;
        for (let retry = 0; ; retry++) {
          chosen = stablePath(this.mesh, topology, start.feet_cm, target.feet_cm, disabled, roads);
          if (roads && (!chosen || unstableStep(this.mesh, chosen) ||
              chosen.guides.some(g => !heightsFor(this.mesh, g))))
            chosen = stablePath(this.mesh, topology, start.feet_cm, target.feet_cm, disabled);
          if (!chosen) break;
          const fault = unstableStep(this.mesh, chosen);
          if (!fault) {
            if (retry) for (const guide of chosen.guides) guide.metrics.surface_retries = retry;
            break;
          }
          if (retry >= 2 || !fault.gate || disabled.includes(fault.gate))
            return this.result('coverage_unknown', { reason: 'unstable_surface', detail: fault });
          disabled.push(fault.gate);
          topology = this.search.find(this.mesh.byRef.get(start.surface), this.mesh.byRef.get(goal.surface),
            { ...request, disabled });
          if (topology.status !== 'ok')
            return this.result('coverage_unknown', { reason: 'unstable_surface', detail: fault });
        }
        if (chosen) this.stableCache = { route, roads, origin: [...start.feet_cm],
          destination: [...target.feet_cm], path: chosen };
      }
    }
    if (!chosen) return this.result('coverage_unknown', { reason: 'invalid_stable_corridor' });
    return this.materialize(start, target, chosen, structuredClone(request));
  }

  cancel() {
    this.locals.clear();
    this.active = null;
    this.revision++;
    return this.result('cancelled');
  }

  // Only a live route or its outstanding landing token may read precomputed
  // heights. Never trust a caller's copy of a previous profile.
  walkHeights({route_revision, landing_token, points, corridor}) {
    if (route_revision!==this.revision) return this.result('discard_stale');
    const staged=landing_token!=null && this.active?.landing?.token===landing_token;
    const route=staged ? this.active.landing.candidate : this.active;
    const guide=route?.path.guides?.find(g=>g.heights && isDeepStrictEqual(points,g.kept.map(n=>n.p)) &&
      isDeepStrictEqual(corridor,g.ids.map(i=>this.mesh.polys[i].ref)));
    if (route?.suspended || !guide || route.path.advance)
      return this.result('profile_unavailable');
    return this.result('ok',{heights:guide.heights});
  }

  // A local bend may leave the original polygons, but may never cross
  // a wall, change floors or use a disabled portal. It must return to
  // the active walk before any device. Never publish a new revision.
  localBypass(args) {
    if (args.route_revision !== this.revision) return this.result('discard_stale');
    const overlay = this.locals.get(args.local_token);
    if (args.local_token != null && (overlay?.active !== this.active || overlay?.revision !== this.revision))
      return this.result('discard_stale');
    const blockRoute = request => new NavigationPlanner(this.mesh).plan(request);
    const {status,refs,...detail} = localSearch(this.mesh,this.active,args.local_token ? overlay?.refs : null,args,blockRoute);
    if (status !== 'ok') return this.result(status,detail);
    if (args.local_token) for (const ref of overlay.refs) refs.add(ref);
    // A later observation can revoke a proposal while it is being solved.
    // Keep the preceding controller token valid until the neutral handoff.
    const token = ++this.localSerial;
    this.locals.set(token, {active:this.active, revision:this.revision, refs});
    if (this.locals.size > 16) this.locals.delete(this.locals.keys().next().value);
    return this.result('ok',{...detail, local_token:token});
  }

  localWalk({route_revision, feet_cm, traces, costs_cm, local_token}) {
    if (route_revision !== this.revision) return this.result('discard_stale');
    const current = this.active;
    const overlay = this.locals.get(local_token);
    if (local_token != null && (overlay?.active !== current || overlay?.revision !== route_revision))
      return this.result('discard_stale');
    const point = p => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);
    if (!current || current.suspended || !point(feet_cm) || !Array.isArray(traces) ||
        !traces.length || traces.length > 16 || traces.some(t => !Array.isArray(t) ||
          t.length < 6 || t.length % 3 || t.length > 480 || !t.every(Number.isFinite)))
      return this.result('invalid_request');
    if (costs_cm !== undefined && (!Array.isArray(costs_cm) || costs_cm.length !== traces.length ||
        !costs_cm.every(Number.isFinite))) return this.result('invalid_request');
    const start = this.mesh.locate(feet_cm);
    if (start.status !== 'ok') return this.result('outside_coverage');
    const {ids, moves} = current.path;
    const walk = ids.slice(0, moves[0]?.offset);
    const disabled = new Set(current.request.disabled);
    const validEnd = ref => walk.includes(this.mesh.byRef.get(ref)) || overlay?.refs.has(ref);
    const order = costs_cm && this.mesh.roads && traces.length > 1 ?
      this.mesh.roads.rank(start.feet_cm, traces, costs_cm) : traces.keys();
    for (const index of order) {
      const trace = traces[index];
      const cursor = {p:start.feet_cm, ref:start.surface, heights:[]};
      if (traceFailure(this.mesh, null, trace, disabled, cursor)) continue;
      if (!validEnd(cursor.ref)) {
        const end = this.mesh.locate(cursor.p, {xy:.15, z:.5});
        if (end.status !== 'ok' || !validEnd(end.surface)) continue;
      }
      return this.result('ok', {index, heights_cm:cursor.heights});
    }
    return this.result('blocked');
  }

  // A surveyed walk may consist of separately planned flights. Sweep one
  // connected piece without authorising any jump between those pieces.
  groundTrace({route_revision, points}) {
    if (route_revision !== this.revision) return this.result('discard_stale');
    const current = this.active;
    if (!current || current.suspended || !Array.isArray(points) ||
        !points.length || points.length > 161 ||
        points.some(p => !Array.isArray(p) || p.length !== 3 || !p.every(Number.isFinite)))
      return this.result('invalid_request');
    const first = this.mesh.locate(points[0], {z:40});
    if (first.status !== 'ok') return this.result('blocked');
    const cursor = {p:first.feet_cm, ref:first.surface, heights:[first.feet_cm[2]]};
    const fault = traceFailure(this.mesh, null, points.slice(1).flat(), new Set(current.request.disabled), cursor);
    if (fault || cursor.heights.some((h,i) => Math.abs(points[i][2]-h) > 40))
      return this.result('blocked');
    const last = this.mesh.polys[this.mesh.byRef.get(cursor.ref)];
    return this.result('ok', {heights_cm:cursor.heights, start_region:first.region, end_region:last.region.id});
  }

  validateTrace({route_revision,leg,trace}) {
    if (route_revision!==this.revision) return this.result('discard_stale');
    const current=this.active;
    if (!current || current.suspended || !Number.isSafeInteger(leg) ||
        leg<0 || leg>current.path.moves.length) return this.result('invalid_request');
    const {ids,moves}=current.path;
    const start=leg ? moves[leg-1].landing_cm : current.start.feet_cm;
    const corridor=ids.slice(leg ? moves[leg-1].offset : 0,moves[leg]?.offset);
    const fault=traceFailure(this.mesh,{ids:corridor,kept:[{p:start}]},trace,new Set(current.request.disabled));
    return fault ? this.result('blocked',fault) : this.result('ok');
  }

  // Each Detour polygon is convex. A chord must cross every clipped portal
  // in order and terminate on the specified layer before the first action.
  probe({ route_revision, feet_cm, surface }) {
    if (route_revision !== this.revision) return this.result('discard_stale');
    if (!this.active) return this.result('no_active_route');
    if (this.active.suspended) return this.result(this.active.suspended);
    const { start, path } = this.active;
    const hit = this.mesh.locate(feet_cm, { surface });
    if (hit.status !== 'ok') return this.result(hit.status, { detail: hit });
    const refs = [start.surface];
    let last = 0;
    // Detour stores metres as float32. At world coordinates near 2 km, a
    // snapped start on a gate may round a fraction of a millimetre past it.
    const tolerance = .03 / Math.max(1, Math.hypot(hit.feet_cm[0]-start.feet_cm[0], hit.feet_cm[1]-start.feet_cm[1]));
    const limit = path.moves[0]?.offset ?? path.ids.length;
    for (let i = 1; i < limit && refs.at(-1) !== hit.surface; i++) {
      const p = this.mesh.polys[path.ids[i - 1]];
      const edge = p.outgoing.find(e => e.to === path.ids[i]);
      const t = crossing(start.feet_cm, hit.feet_cm, this.mesh.portal(edge).endpoints_cm);
      if (t === null || t < last - tolerance || t > 1 + tolerance) break;
      refs.push(this.mesh.polys[edge.to].ref);
      last = Math.max(last, t);
    }
    if (refs.at(-1) !== hit.surface) return this.result('outside_corridor', { traversed: refs });
    return this.result('ok', { traversed: refs, target: hit, evidence: 'static_walk_only' });
  }

  // Build the post-flight path on an isolated planner sharing the immutable mesh.
  // Keep the current action suspended until a real grounded update arrives.
  prepareLanding({ route_revision, link_id, feet_cm, ...changes }) {
    if (route_revision !== this.revision) return this.result('discard_stale');
    const current = this.active;
    const move = current?.path.moves[0];
    if (current?.suspended !== 'airborne' || !move || link_id !== move.link_id ||
        !Array.isArray(changes.disabled) || !changes.disabled.includes(link_id) ||
        Object.keys(changes.link_states ?? {}).length) return this.result('invalid_request');
    current.landing = null;
    const hit = this.mesh.locate(feet_cm);
    if (hit.surface !== this.mesh.polys[move.to].ref)
      return this.result('landing_surface_mismatch');
    const request = nextRequest(current.request, { ...changes, route_revision, feet_cm, grounded:true });
    if (request.route_style==='fastest') Object.assign(request,exitPose(move,changes));
    const preview = new NavigationPlanner(this.mesh);
    const stage = result => {
      if (result.finish) return {walks:result.walks,probe:result.probe,finish:scores=>stage(result.finish(scores))};
      if (result.status !== 'ok') return this.result(result.status);
      if (this.active !== current || this.revision !== route_revision) return this.result('discard_stale');
      if (preview.active.start.surface !== this.mesh.polys[move.to].ref)
        return this.result('landing_surface_mismatch');
      const token = ++this.landingSerial;
      current.landing = { token, link_id, candidate:preview.active };
      // Snapshot queries (including height samples) still use the parent revision.
      return { ...result, route_revision:this.revision, landing_token:token, preview:true };
    };
    const suffix = !this.check(request) && timedSuffix(current,request,hit);
    if (suffix) {
      const ready=preview.materialize(hit,current.target,suffix,request);
      if (ready.status==='ok') return stage(ready);
    }
    return stage(preview.plan(request));
  }

  update(observation) {
    if (observation.route_revision !== this.revision) return this.result('discard_stale');
    if (!this.active) return this.result('no_active_route');
    const { request, start, path, target } = this.active;
    for (const key of [...revisions, 'instance_id', 'visit_id']) {
      const expected = this.mesh.meta[key] ?? request[key];
      if (observation[key] !== undefined && observation[key] !== expected) {
        this.cancel();
        return this.result('relocalize', { reason: key + '_changed' });
      }
    }
    if (observation.grounded !== true) {
      this.active.suspended = observation.grounded === false ? 'airborne' : 'grounding_unknown';
      return this.result(this.active.suspended,
        { last_surface: start.surface, pending_link: path.moves[0]?.link_id });
    }
    const next = nextRequest(request, observation);
    if (this.active.suspended==='airborne' && path.moves.length && next.route_style==='fastest')
      Object.assign(next,exitPose(path.moves[0],observation));
    const prepared = this.active.landing;
    if (this.active.suspended === 'airborne' && prepared && observation.landing_token === prepared.token &&
        prepared.link_id === path.moves[0]?.link_id && !next.replan) {
      const staged = prepared.candidate;
      const expected = { ...staged.request, feet_cm:next.feet_cm };
      if (isDeepStrictEqual(expected, next)) {
        const hit = this.mesh.locate(next.feet_cm);
        const a = staged.start.feet_cm, b = hit.feet_cm;
        if (hit.status === 'ok' && hit.surface === staged.start.surface &&
            Math.hypot(a[0]-b[0],a[1]-b[1]) <= 35 && Math.abs(a[2]-b[2]) <= 20) {
          // Reclip the first chord against the actual origin and all its gates.
          const result = this.materialize(hit, staged.target, staged.path, next);
          if (result.status === 'ok') {
            this.revision++;
            return { ...result, route_revision:this.revision, landing_token:prepared.token };
          }
        }
      }
    }
    // Availability and remaining cooldown are observations, never permanent grants.
    if (this.active.suspended || observation.replan || !isDeepStrictEqual(request.link_states ?? {}, next.link_states) ||
        ['disabled', 'capabilities', 'goal_cm', 'goal_surface', 'goal_snap_xy_cm', 'goal_snap_z_cm',
          'radius_xy_cm', 'tolerance_z_cm', 'route_style', 'spline_hooks', 'fixed_hooks', 'rapid_ascents',
          'rapid_descents', 'via_device', 'via_devices', 'allowed_links', 'max_transfers', 'motion_candidates',
          'avoid_roads', 'rolling_walk']
          .some(k => !isDeepStrictEqual(request[k], next[k]))) return this.plan(next);
    const current = this.mesh.locate(next.feet_cm, { surface: next.surface, previous: start.surface });
    if (current.status !== 'ok') return this.plan(next);
    const id = this.mesh.byRef.get(current.surface);
    // Never jump across a hairpin or a pending off-mesh action on an XY match.
    const advanced = path.ids.indexOf(id);
    if (advanced < 0 || advanced >= (path.moves[0]?.offset ?? path.ids.length)) return this.plan(next);
    // One input frame can traverse several short faces at a rounded corner.
    // Only retain the version when the actual chord crosses all intervening gates.
    if (advanced > 1 && (!path.guides || this.probe({ route_revision: this.revision,
      feet_cm: current.feet_cm, surface: current.surface }).status !== 'ok')) return this.plan(next);
    const tail = !advanced ? path : { ...path, ids: path.ids.slice(advanced), advance: (path.advance ?? 0) + advanced,
      moves: path.moves.map(move => ({ ...move, offset: move.offset - advanced })) };
    this.active = null;
    return this.materialize(current, target, tail, next, observation.compact === true);
  }
}

function exitPose(move,observation) {
  const yaw=observation.camera_yaw ?? exitYaw(move);
  return {camera_yaw:yaw, character_yaw:observation.character_yaw ?? yaw,
    camera_pitch:observation.camera_pitch ?? 0, velocity_xy_cm_s:observation.velocity_xy_cm_s ?? [0,0],
    gait:observation.gait ?? 'Run'};
}

// A frozen suffix can be reused during the transfer only with the same
// endpoints, scope and predicted pose. Never carry a live link-state grant
// across a device or publish a suffix before the actual landing check.
function timedSuffix(current, next, hit) {
  const {path,request}=current;
  const first=path.moves[0];
  if (!path.motion || next.route_style!=='fastest' || next.replan ||
      Object.keys(request.link_states??{}).length || Object.keys(next.link_states??{}).length ||
      !isDeepStrictEqual(hit.feet_cm,first.landing_cm)) return null;
  const moves=path.moves.slice(1).map(m=>({...m,offset:m.offset-first.offset}));
  const guards=['goal_cm','goal_surface','goal_snap_xy_cm','goal_snap_z_cm','radius_xy_cm',
    'tolerance_z_cm','instance_id','visit_id','allowed_links','motion_candidates','avoid_roads','rolling_walk',...revisions];
  if (guards.some(k=>!isDeepStrictEqual(next[k],request[k]))) return null;
  const permissions=['capabilities','spline_hooks','fixed_hooks','rapid_ascents','rapid_descents'];
  if (permissions.some(k=>!isDeepStrictEqual(next[k],request[k])) &&
      (moves.length || next.capabilities?.length!==0)) return null;
  const disabled=new Set([...(request.disabled??[]),first.link_id]);
  if (!isDeepStrictEqual(disabled,new Set(next.disabled)) || next.via_device!=null ||
      !isDeepStrictEqual(request.via_devices?.slice(1)??[],next.via_devices??[]) ||
      (next.max_transfers??Infinity)<moves.length ||
      (next.max_transfers??Infinity)>(request.max_transfers??Infinity)) return null;
  const guides=path.guides.slice(1), pose=guides[0].motion.pose;
  if (!isDeepStrictEqual(pose,[next.camera_yaw,next.camera_pitch,next.character_yaw,
      ...next.velocity_xy_cm_s,next.gait])) return null;
  const {actor,simulator,character}=path.motion;
  return {ids:path.ids.slice(first.offset),moves,guides,advance:0,
    motion:{actor,simulator,character,candidates:0,cached:guides.length,rounds:0,
      reused_suffix:true,predicted_arrival:true}};
}
