import { Heap } from './portal-graph.mjs';
import { cm, distance } from './navigation-mesh.mjs';

// All links are directed. Configuration establishes a candidate, never permission.
function options(mesh, request) {
  const blocked = new Set(request.disabled ?? []);
  const affected = new Set();
  for (const id of blocked) {
    if (mesh.links.has(id) || mesh.vaults.has(id) || mesh.splineHooks.has(id) || mesh.entrances.has(id)) continue;
    const p = mesh.polys[mesh.byRef.get(Number(id.split('>')[0]))];
    if (!p?.outgoing.some(e => e.id === id)) return { status: 'unknown_connection', id };
    affected.add(p.region);
  }
  const capabilities = new Set(request.capabilities ?? []);
  const outgoing = new Map();
  // Add optional endpoints to this request only. Cached walking portals never
  // contain a speculative jump, or an implicitly granted return direction.
  const extra = new Map();
  const links = [...mesh.links.values()];
  const add = link => {
    links.push(link);
    const p = mesh.polys[link.from];
    if (p.portal >= 0) return;
    if (!extra.has(p.region)) extra.set(p.region, new Set());
    extra.get(p.region).add(link.from);
  };
  for (const key of Object.keys(request.link_states ?? {})) {
    const direction = mesh.vaults.get(key) ?? mesh.splineHooks.get(key);
    if (direction) add(direction);
  }
  if (request.spline_hooks === 'estimated' || request.spline_hooks === 'observed') {
    for (const link of mesh.splineHooks.values()) {
      if (request.link_states?.[link.link_id] !== undefined) continue;
      if (request.spline_hooks === 'observed' && link.evidence !== 'pc_observed') continue;
      add({ ...link, planning_only: true });
    }
  }
  let usable = 0;
  for (const link of links) {
    const state = request.link_states?.[link.link_id];
    let reason = null;
    if (link.planning_only) {
      if (blocked.has(link.link_id)) reason = 'temporarily_blocked';
      else if (request.capabilities !== undefined && !capabilities.has(link.kind)) reason = 'conditions_unmet';
    } else if (!state || state.verified !== true || state.mesh_revision !== mesh.meta.mesh_revision ||
        (link.kind === 'SMFP' && (!mesh.meta.spline_hook_revision ||
          state.spline_hook_revision !== mesh.meta.spline_hook_revision)) ||
        (link.kind === 'vault' && (!mesh.meta.vault_revision || state.vault_revision !== mesh.meta.vault_revision)) ||
        !Number.isFinite(state.seconds) || state.seconds <= 0) reason = 'link_unverified';
    else if (blocked.has(link.link_id) || state.available === false) reason = 'temporarily_blocked';
    else if (state.available !== true || !capabilities.has(link.kind) ||
        !(state.requires ?? []).every(c => capabilities.has(c)) ||
        !Number.isFinite(state.ready_in_ms ?? 0) || (state.ready_in_ms ?? 0) < 0) reason = 'conditions_unmet';
    if (!reason) usable++;
    const { from, to, trigger_cm, landing_cm } = link;
    if (!outgoing.has(from)) outgoing.set(from, []);
    outgoing.get(from).push({ ...link, reason, seconds: reason ? 0 : (state?.seconds ?? link.estimated_seconds),
      ready: reason ? 0 : (state?.ready_in_ms ?? 0) / 1000,
      approach: distance(cm(mesh.polys[from].point), trigger_cm) / mesh.speed,
      departure: distance(cm(mesh.polys[to].point), landing_cm) / mesh.speed });
  }
  return { blocked, affected, outgoing, usable, extra };
}

export class PortalSearch {
  constructor(mesh) {
    this.mesh = mesh;
    this.walkOnly = options(mesh, {});
  }

  find(start, goal, request) {
    // Cache only the topology. Project both endpoints and rerun the funnel on every call.
    const staticWalk = !request.spline_hooks && !request.disabled?.length && !Object.keys(request.link_states ?? {}).length;
    if (staticWalk && this.cached?.start === start && this.cached.goal === goal) return this.cached.route;
    const opts = staticWalk ? this.walkOnly : options(this.mesh, request);
    if (opts.status) return opts;
    const route = this.search(start, goal, opts, false);
    if (route) {
      const result = { status: 'ok', ...route };
      if (staticWalk) this.cached = { start, goal, route: result };
      return result;
    }
    // Diagnose only restrictions that occur on a complete directed witness path.
    // A nearby blocked gate on an unrelated island explains nothing.
    // Prefer a known connection over a hypothetical shortcut when both
    // explain a failure. Never return a diagnostic route as executable.
    const hasStates = Object.keys(request.link_states ?? {}).length > 0;
    let witness;
    if (opts.blocked.size || hasStates) {
      witness = this.search(start, goal, opts, 'verified');
    }
    witness ??= this.search(start, goal, opts, 'all');
    if (!witness) return { status: this.mesh.meta.coverage_complete ? 'unreachable' : 'coverage_unknown',
      reason: 'no_directed_path', from_region: this.mesh.polys[start].region.id, to_region: this.mesh.polys[goal].region.id };
    const rejected = witness.moves.filter(m => m.reason).map(m => ({ id: m.link_id, reason: m.reason }));
    for (let i = 1; i < witness.ids.length; i++) {
      const id = this.mesh.polys[witness.ids[i - 1]].ref + '>' + this.mesh.polys[witness.ids[i]].ref;
      if (opts.blocked.has(id) && !witness.moves.some(m => m.offset === i)) {
        rejected.push({ id, reason: 'temporarily_blocked' });
      }
    }
    return { status: rejected.some(r => r.reason === 'link_unverified') ? 'link_unverified' :
      rejected[0]?.reason ?? 'coverage_unknown', rejected };
  }

  search(start, goal, opts, relaxed) {
    const { polys, speed } = this.mesh;
    const target = polys[goal];
    const blocked = relaxed ? null : opts.blocked;
    const scratch = new Map();
    const tree = id => {
      const p = polys[id];
      if ((blocked && opts.affected.has(p.region)) || (id !== goal && !p.entryTable)) {
        if (!scratch.has(id)) scratch.set(id, this.mesh.localTree(id, true, blocked));
        return scratch.get(id);
      }
      if (p.entryTable) return p.entryTable;
      if (this.lastGoal !== id) {
        this.lastTree = this.mesh.localTree(id);
        this.lastGoal = id;
      }
      return this.lastTree;
    };
    const tail = tree(goal);
    const best = new Map(), heap = new Heap();
    // The Euclidean bound applies to walking only. Even one shortcut can invalidate it.
    const heuristic = relaxed || opts.usable ? () => 0 : id => {
      const a = polys[id].point, b = target.point;
      return Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z) * 100 / speed;
    };
    function relax(id, time, from, local, move) {
      if (!Number.isFinite(time) || time >= (best.get(id)?.time ?? Infinity)) return;
      const priority = time + heuristic(id);
      best.set(id, { time, priority, from, local, move });
      heap.push(id, priority);
    }
    relax(start, 0);
    while (heap.entries.length) {
      const { id, distance: priority } = heap.pop();
      const step = best.get(id);
      if (priority !== step.priority) continue;
      if (id === goal) {
        const ids = [goal], moves = [];
        for (let at = goal; at !== start;) {
          const { from, local, move } = best.get(at);
          if (move) moves.push({ ...move, reverseOffset: ids.length });
          if (local) {
            const path = [];
            for (let i = from; i !== at; i = local.next[polys[i].local]) {
              if (i < 0 || path.length >= local.next.length) throw new Error('Incomplete connector');
              path.push(i);
            }
            ids.push(...path.reverse());
          } else ids.push(from);
          at = from;
        }
        for (const m of moves) m.offset = ids.length - m.reverseOffset;
        return { ids: ids.reverse(), moves: moves.reverse() };
      }
      const p = polys[id];
      if (p.region === target.region) relax(goal, step.time + tail.cost[p.local], id, tail);
      const extra = opts.extra.get(p.region);
      for (const to of extra ? [...p.region.portals, ...extra] : p.region.portals) {
        if (to === id || to === goal) continue;
        const table = tree(to);
        relax(to, step.time + table.cost[p.local], id, table);
      }
      for (const edge of p.outgoing) {
        if (polys[edge.to].region !== p.region && !blocked?.has(edge.id)) {
          relax(edge.to, step.time + edge.cost, id);
        }
      }
      for (const move of opts.outgoing.get(id) ?? []) {
        if (!relaxed && move.reason) continue;
        if (relaxed === 'verified' && move.reason === 'link_unverified') continue;
        const atTrigger = step.time + move.approach;
        relax(move.to, Math.max(atTrigger, move.ready) + move.seconds + move.departure, id, null, move);
      }
    }
    return null;
  }
}
