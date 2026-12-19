// CPU-only geometry and controller ranking. No interaction state is inferred
// from a prediction and no estimated transfer is made executable here.
import { at, norm, room, ClearanceField } from './navigation-clearance.mjs';
import { cm, world } from './navigation-mesh.mjs';
import { stablePath, unstableStep } from './navigation-stable.mjs';
import { azimuth, exitYaw, proposals, sprint } from './navigation-time-search.mjs';
import { compensate, joinLines, lines } from './navigation-time-lines.mjs';

// Exactly the samples consumed by the PC follower: retain the route's
// vertices, get heights separately, fail ambiguous layers and non-walk steps.
export function heightsFor(mesh, guide) {
  const allowed = new Set(guide.ids.map((id) => mesh.polys[id].ref));
  const result = [];
  function sample(a, b, count, refine) {
    const z = [a[2]],
      spacing = norm(a, b) / count;
    for (let i = 1; i <= count; i++) {
      const p = at(a, b, i / count);
      p[2] = z.at(-1);
      const hit = mesh.locate(p, { xy: 0.5, z: 25 });
      if (refine && hit.status === 'outside_coverage') return sample(a, b, count * 2, false);
      if (hit.status !== 'ok' || !allowed.has(hit.surface) || norm(hit.feet_cm, p) > 0.5) return null;
      if (i === count && Math.abs(hit.feet_cm[2] - b[2]) > 0.5) return null;
      const height = i === count ? b[2] : hit.feet_cm[2];
      if (Math.abs(height - p[2]) > Math.max(spacing, 20)) return null;
      z.push(height);
    }
    return z;
  }
  for (let i = 1; i < guide.kept.length; i++) {
    const a = guide.kept[i - 1].p,
      b = guide.kept[i].p;
    const d = norm(a, b);
    if (d === 0) {
      if (guide.kept.length !== 2 || Math.abs(a[2] - b[2]) > 0.5) return null;
      continue;
    }
    const row = sample(a, b, Math.ceil(d / 25), true);
    if (!row) return null;
    result.push(row);
  }
  return result;
}

// Sweep the simulated feet, including coasting. A line that is legal only for
// its geometric centre cannot win by predicting a shortcut through a corner.
export function traceFailure(mesh, guide, trace, disabled, cursor = null, envelope = null) {
  if (!Array.isArray(trace) || trace.length % 3) return { reason: 'trace' };
  let p = cursor?.p ?? guide.kept[0].p,
    ref = cursor?.ref ?? mesh.polys[guide.ids[0]].ref;
  for (let i = 0; i < trace.length; i += 3) {
    const q = [trace[i], trace[i + 1], trace[i + 2]];
    const fail = (reason) => ({ reason, frame: (cursor?.samples ?? 0) + i / 3, feet_cm: q, surface: ref });
    if (!q.every(Number.isFinite) || norm(p, q) > 80) return fail('step_size');
    const x = world(p),
      y = world(q);
    const step = mesh.query.moveAlongSurface(ref, x, y, { maxVisitedSize: 32 });
    if (!step.success || !step.visited.length || step.visited.length >= 32 || norm(q, cm(step.resultPosition)) > 0.15)
      return fail('wall');
    const next = step.visited.at(-1);
    // Stepping into an adjacent walkable polygon is legal. The actual
    // segment must still clear all walls and directed closures on this floor.
    if (step.visited.length > 1) {
      let prev = ref;
      for (const id of step.visited) {
        if (disabled.has(prev + '>' + id)) return fail('closed_portal');
        prev = id;
      }
      const ray = mesh.query.raycast(ref, x, y);
      if (!ray.success || !(ray.t >= 0.9999)) return fail('blocked_chord');
    }
    const h = mesh.query.closestPointOnPoly(next, step.resultPosition);
    if (!h.success || Math.abs(100 * h.closestPoint.y - q[2]) > 45) return fail('floor');
    if (envelope) {
      const near = envelope.field.nearby(mesh.byRef.get(next));
      const stepCm = norm(p, q);
      const count = Math.max(1, Math.ceil(stepCm / 5));
      for (let k = 1; k <= count; k++) {
        const sample = at(p, q, k / count);
        const margin = room(near, sample);
        if (margin < envelope.margin) {
          envelope.margin = margin;
          envelope.narrowest = sample;
        }
        // Sweep between decisions as well. One 60 Hz physics tick at
        // the current speed covers a third of this 20 Hz chord.
        const slack = margin - stepCm / 3;
        if (slack < envelope.slack) {
          envelope.slack = slack;
          envelope.closest = sample;
        }
      }
    }
    ref = next;
    p = [q[0], q[1], 100 * h.closestPoint.y];
  }
  if (cursor) {
    Object.assign(cursor, { p, ref, samples: (cursor.samples ?? 0) + trace.length / 3 });
    return null;
  }
  if (!guide.ids.includes(mesh.byRef.get(ref))) {
    // The final position can be exactly on a shared edge. Compare with
    // Detour's actual localization on this floor, as the drive does.
    const hit = mesh.locate(p, { xy: 0.15, z: 0.5 });
    if (hit.status !== 'ok' || !guide.ids.includes(mesh.byRef.get(hit.surface)))
      return { reason: 'end_surface', surface: ref, feet_cm: p };
  }
  return null;
}

function deviceTarget(move) {
  if (!move) return undefined;
  const { kind, trigger_cm, aim_xyz_cm, trigger_radius_cm, trigger_center_cm, trigger_extent_cm, forward_xy } = move;
  return {
    kind,
    trigger: { feet_cm: trigger_cm, radius_xy_cm: 35, tolerance_z_cm: 20 },
    aim_xyz_cm,
    trigger_radius_cm,
    trigger_center_cm,
    trigger_extent_cm,
    forward_xy,
  };
}

function startPose(req, prior, a, b) {
  if (prior) {
    const yaw = exitYaw(prior);
    return [yaw, 0, yaw, 0, 0, 'Run'];
  }
  const yaw = req.camera_yaw ?? azimuth(a, b);
  return [
    yaw,
    req.camera_pitch ?? 0,
    req.character_yaw ?? yaw,
    ...(req.velocity_xy_cm_s ?? [0, 0]),
    req.gait ?? 'Run',
  ];
}

function shortlist(mesh, choices, cap) {
  // Reserve a place for the unmodified reference and a different corridor.
  // Rank the remaining geometries cheaply before running the actual network.
  const list = [],
    used = new Set();
  function take(c) {
    if (!c || list.length >= cap || used.has(c)) return;
    used.add(c);
    if (unstableStep(mesh, { guides: [c] })) return;
    const heights = heightsFor(mesh, c);
    if (!heights) return;
    c.heights = heights;
    list.push(c);
  }
  // Narrow turns often clip a wall, while a straight gap can be traversed
  // at full speed. Only proposal order uses this approximation.
  const order = (c) =>
    c.preview + (Math.max(0, 35 - c.metrics.minimum_margin_cm) / 35) * Math.min(2, c.metrics.max_turn_degrees / 25);
  choices.sort((a, b) => order(a) - order(b));
  const alt = new Set();
  for (const c of choices) {
    const key = c.ids.join(',');
    if (!alt.has(key) && list.length < Math.min(cap, 3)) {
      take(c);
      if (list.at(-1) === c) alt.add(key);
    }
  }
  take(choices.find((c) => c.reference));
  for (const c of choices) {
    if (list.length === cap) break;
    if (!list.some((x) => Math.abs(x.preview - c.preview) < 0.06 && x.source === c.source)) take(c);
  }
  return list;
}

function stableSeed(mesh, search, group, disabled) {
  const { a, b, corridors } = group;
  const { ids } = corridors.values().next().value;
  let topology = { ids, moves: [] };
  const avoid = [...disabled];
  for (let i = 0; i < 3; i++) {
    const path = stablePath(mesh, topology, a, b, avoid);
    if (!path) return null;
    const bad = unstableStep(mesh, path);
    if (!bad) return path.guides[0];
    if (!bad.gate || avoid.includes(bad.gate) || i === 2) return null;
    avoid.push(bad.gate);
    topology = search.find(ids[0], ids.at(-1), { capabilities: [], disabled: avoid });
    if (!topology.ids) return null;
  }
  return null;
}

function estimate(group, selected) {
  const results = group.candidates.map((id) => selected[id]).filter(Boolean);
  const valid = results.filter((r) => r.status === 'reached');
  return valid.sort(
    (a, b) => Number(a.timing_slack_cm < 0) - Number(b.timing_slack_cm < 0) || a.seconds - b.seconds
  )[0];
}

// A leg is shared by all complete routes with identical ingress and egress.
function segments(topologies, request, start, target) {
  const groups = new Map(),
    alternatives = new Map();
  for (const route of topologies) {
    let offset = 0,
      a = start.feet_cm,
      prior = null;
    const legs = [];
    for (const move of [...route.moves, null]) {
      const b = move?.trigger_cm ?? target.feet_cm;
      const ids = route.ids.slice(offset, move?.offset);
      const pose = startPose(request, prior, a, b);
      const name = JSON.stringify([prior?.link_id, move?.link_id]);
      if (!groups.has(name)) groups.set(name, { a, b, move, pose, corridors: new Map(), candidates: [] });
      const group = groups.get(name);
      if (!group.corridors.has(ids.join(','))) group.corridors.set(ids.join(','), { ids, avoid: route.avoid });
      legs.push(group);
      if (!move) break;
      prior = move;
      offset = move.offset;
      a = move.landing_cm;
    }
    alternatives.set(JSON.stringify(route.moves.map((m) => m.link_id)), { legs, moves: route.moves });
  }
  return { groups, alternatives };
}

function initialLines(mesh, search, group, field, disabled, request) {
  const { corridors, a, b, pose } = group;
  // The old line is just a competitor. New chords and time-directed
  // topologies need not share its width, shape or portal sequence.
  const reference = stableSeed(mesh, search, group, disabled);
  if (reference) corridors.set(reference.ids.join(','), { ids: reference.ids, reference });
  for (const alternative of [...corridors.values()]) {
    if (!alternative.avoid || alternative.ids.length < 3) continue;
    const path = stablePath(mesh, { ids: alternative.ids, moves: [] }, a, b, alternative.avoid);
    const detour = path?.guides[0];
    if (detour && !corridors.get(detour.ids.join(','))?.reference)
      corridors.set(detour.ids.join(','), { ids: detour.ids, reference: detour, bypass: true });
  }
  const pool = [];
  for (const item of corridors.values()) {
    const generated = lines(field, item.ids, a, b, pose[0], item.reference);
    for (const c of generated) {
      c.reference = !!item.reference && c.source === 'reference';
      c.bypass = item.bypass;
      pool.push(c);
    }
  }
  group.pool = pool;
  const cap = request.motion_candidates ?? (norm(a, b) > 20000 ? 2 : 3);
  const first = shortlist(mesh, pool, cap);
  if (cap > 1 && !first.some((c) => c.bypass) && pool.some((c) => c.bypass)) {
    const alt = shortlist(
      mesh,
      pool.filter((c) => c.bypass),
      1
    );
    if (alt.length) first.splice(cap - 1, 1, alt[0]);
  }
  return first;
}

// Immutable input only. Retain geometry per mesh, never the selected link,
// permission, controller score, active revision, or clearance of a prediction.
// A different approach can still reuse the walks after a fixed device exit.
const lineCaches = new WeakMap();
const nodeBudget = 60000;
function candidateLines(mesh, search, group, field, disabled, request) {
  const { a, b, pose, corridors } = group;
  const key = JSON.stringify([
    mesh.meta.mesh_revision,
    mesh.stablePathRevision,
    a, b, pose[0], request.motion_candidates, [...disabled],
    [...corridors.values()].map(({ ids, avoid }) => [ids, avoid]),
  ]);
  let cache = lineCaches.get(mesh);
  if (!cache) {
    cache = { entries: new Map(), nodes: 0 };
    lineCaches.set(mesh, cache);
  }
  const { entries } = cache;
  const found = entries.get(key);
  if (found) {
    entries.delete(key);
    entries.set(key, found);
    // Selection writes heights/motion and recovery tracks candidates by
    // identity. Keep aliases within one job, never between planning jobs.
    const { first, pool, additional } = structuredClone(found);
    for (const id of additional) corridors.set(id, {});
    group.pool = pool;
    group.cached = true;
    return first;
  }
  const original = new Set(corridors.keys());
  const first = initialLines(mesh, search, group, field, disabled, request);
  const pool = group.pool;
  const nodes = pool.reduce((n, g) => n + g.ids.length + g.kept.length +
    (g.heights?.reduce((total, row) => total + row.length, 0) ?? 0), 0);
  if (first.length && nodes <= nodeBudget / 2) {
    while (entries.size >= 48 || cache.nodes + nodes > nodeBudget) {
      const oldest = entries.keys().next().value;
      cache.nodes -= entries.get(oldest).nodes;
      entries.delete(oldest);
    }
    const additional = [...corridors.keys()].filter((id) => !original.has(id));
    entries.set(key, structuredClone({ first, pool, additional, nodes }));
    cache.nodes += nodes;
  }
  return first;
}

function addScores({ mesh, guides, blocked, disabled, field, trials, rejected, scored }, results) {
  const offset = scored.length;
  const reject = (why) => {
    rejected[why] = (rejected[why] ?? 0) + 1;
    return null;
  };
  const batch = results.map((result, j) => {
    const i = offset + j;
    const trial = {
      source: guides[i].source,
      length_cm: Math.round(guides[i].length),
      seconds: result?.seconds,
      status: result?.status,
      peak_cm: result?.peak_cm,
    };
    trials.push(trial);
    if (blocked.has(i)) {
      trial.fault = blocked.get(i);
      return reject(trial.fault.reason);
    }
    if (result?.status !== 'reached' || !Number.isFinite(result.seconds) || result.seconds < 0)
      return reject(result?.status ?? 'invalid');
    const envelope = { field, margin: field.reach, slack: field.reach };
    const fault = traceFailure(mesh, guides[i], result.trace, disabled, null, envelope);
    if (fault) {
      trial.fault = fault;
      return reject(fault.reason);
    }
    const { trace, ...stats } = result;
    trial.clearance_cm = Math.round(envelope.margin * 100) / 100;
    trial.timing_slack_cm = Math.round(envelope.slack * 100) / 100;
    if (trial.timing_slack_cm < 0) {
      trial.close_pass_cm = envelope.closest;
      trial.narrowest_cm = envelope.narrowest;
    }
    return { ...stats, index: i, clearance_cm: trial.clearance_cm, timing_slack_cm: trial.timing_slack_cm };
  });
  scored.push(...batch);
}

function rankChains(alternatives, scored) {
  const ranking = [];
  for (const { legs, moves } of alternatives.values()) {
    const picked = legs.map((g) => estimate(g, scored));
    if (picked.some((x) => !x)) continue;
    let seconds = 0;
    for (const [i, r] of picked.entries()) {
      seconds += r.seconds;
      if (i < moves.length) seconds = Math.max(seconds, moves[i].ready) + moves[i].seconds;
    }
    ranking.push({ seconds, moves, picked });
  }
  ranking.sort((a, b) => a.seconds - b.seconds);
  return ranking;
}

function recover(group, { mesh, field, search, disabled, rounds, guides, trials }) {
  const past = group.candidates.map((i) => guides[i]);
  const faults = group.candidates.filter((i) => trials[i].fault?.feet_cm);
  const { a, b, pose } = group;
  const pool = group.pool.filter((c) => !past.includes(c));
  const fallback = [];
  const repaired = [];
  if (faults.length) {
    const where = (i) => norm(a, trials[i].fault.feet_cm);
    faults.sort((i, j) => where(i) - where(j));
    // If a repair got past the first obstruction, correct its next
    // collision, not the old obstruction on a discarded trajectory.
    // Frame order matters for hairpins which end near the origin.
    const advanced = faults
      .filter((i) => guides[i].source === 'compensated')
      .sort((i, j) => trials[j].fault.frame - trials[i].fault.frame);
    const failure = advanced[0] ?? faults.find((i) => where(i) < 700) ?? faults.at(-1);
    for (const gain of [1.3, 2.8]) {
      const alt = compensate(field, guides[failure], trials[failure].fault.feet_cm, pose[0], gain);
      if (alt) repaired.push(alt);
    }
    if (where(faults.at(-1)) - where(faults[0]) > 500) {
      const joint = joinLines(field, guides[faults.at(-1)], guides[faults[0]], pose[0]);
      if (joint) fallback.push(joint);
    }
    if (rounds === 2) {
      for (const id of [faults.at(-1), faults[0]]) {
        const guide = guides[id],
          p = trials[id].fault.feet_cm;
        let best = Infinity,
          gate;
        guide.cuts.forEach((q, i) => {
          const d = norm(p, q) + Math.abs(p[2] - q[2]);
          if (d < best) {
            gate = mesh.polys[guide.ids[i]].ref + '>' + mesh.polys[guide.ids[i + 1]].ref;
            best = d;
          }
        });
        if (!gate) continue;
        const changed = search.find(guide.ids[0], guide.ids.at(-1), {
          capabilities: [],
          disabled: [...disabled, gate],
        });
        if (changed.status !== 'ok' || group.corridors.has(changed.ids.join(','))) continue;
        group.corridors.set(changed.ids.join(','), changed);
        fallback.push(...lines(field, changed.ids, a, b, pose[0]));
        break;
      }
    }
  }
  const reserved = pool.filter((c) => c.reference);
  const backup = shortlist(mesh, fallback, 1);
  if (repaired.length) backup.push(...shortlist(mesh, repaired, 2));
  if (reserved.length) backup.push(...shortlist(mesh, reserved, 1));
  const extra = shortlist(
    mesh,
    pool.filter((c) => !backup.includes(c)),
    Math.max(0, 3 - backup.length)
  );
  return backup.concat(extra);
}

function expand(ctx, incumbent, enqueue) {
  const { mesh, field, rounds, groups, guides, trials, scored, alternatives } = ctx;
  const unresolved = new Set();
  if (rounds === 1) {
    // If the fastest cut is exposed to a one-frame contact, offer
    // a small local correction before falling back to a slower line.
    for (const group of groups.values()) {
      const quickest = group.candidates
        .filter((i) => scored[i]?.status === 'reached')
        .sort((i, j) => scored[i].seconds - scored[j].seconds)[0];
      const near = trials[quickest]?.close_pass_cm;
      if (near) {
        // If the only successes are timing-sensitive, also time the
        // untouched corridor. It may already be faster than the repair.
        const exposed = !group.candidates.some((i) => scored[i]?.timing_slack_cm >= 0);
        const baseline = group.pool.find((c) => c.reference);
        if (exposed && baseline && !group.candidates.some((i) => guides[i] === baseline))
          enqueue(group, shortlist(mesh, [baseline], 1));
        let alt = compensate(field, guides[quickest], near, group.pose[0], 1.3);
        const other = trials[quickest].narrowest_cm;
        if (other && norm(near, other) > 650)
          alt = compensate(field, alt ?? guides[quickest], other, group.pose[0], 1.3) ?? alt;
        if (alt) enqueue(group, shortlist(mesh, [alt], 1));
      }
    }
  }
  for (const { legs, moves } of alternatives.values()) {
    const lower = legs.reduce((sum, g, i) => sum + norm(g.a, g.b) / sprint + (moves[i]?.seconds ?? 0), 0);
    if (lower >= incumbent) continue;
    for (const group of legs) {
      if (!group.candidates.some((i) => scored[i]?.status === 'reached')) unresolved.add(group);
    }
  }
  for (const group of unresolved) {
    enqueue(group, recover(group, ctx));
  }
}

// Suspended, private exchange within one serialized worker RPC. Only the
// selected route is ever installed on the public navigation session.
export function timePlan(planner, start, target, request, original) {
  const begin = performance.now();
  const { mesh, search, revision } = planner;
  const field = new ClearanceField(mesh, request.disabled);
  const topologies = proposals(mesh, search, request, start, target, original, field);
  const topologyMs = performance.now() - begin;
  if (!topologies.length) return planner.result('conditions_unmet', { reason: 'transfer_scope' });
  const { groups, alternatives } = segments(topologies, request, start, target);
  const disabled = new Set(request.disabled ?? []),
    walks = [],
    guides = [];
  function enqueue(group, batch) {
    const { pose, move } = group;
    for (const g of batch) {
      group.candidates.push(guides.length);
      guides.push(g);
      walks.push({
        points: g.kept.map((n) => n.p),
        heights: g.heights,
        pose,
        radius: move ? 35 : target.radius_xy_cm,
        tolerance: move ? 20 : target.tolerance_z_cm,
        device: deviceTarget(move),
      });
    }
  }
  for (const group of groups.values()) enqueue(group, candidateLines(mesh, search, group, field, disabled, request));
  if (!walks.length) return planner.result('coverage_unknown', { reason: 'no_ground_profile' });
  const rejected = {},
    trials = [],
    scored = [],
    cursors = new Map(),
    blocked = new Map();
  let geometryMs = performance.now() - begin - topologyMs;
  function probe(index, trace) {
    const id = scored.length + index;
    if (!Number.isSafeInteger(index) || index < 0 || id >= walks.length) return false;
    if (!cursors.has(id)) cursors.set(id, {});
    const fault = traceFailure(mesh, guides[id], trace, disabled, cursors.get(id));
    if (fault) blocked.set(id, fault);
    return !fault;
  }
  let cached = 0,
    rounds = 0;
  function finish(reply) {
    if (planner.revision !== revision) return planner.result('discard_stale');
    if (reply.error) return planner.result('model_unavailable', { reason: reply.error });
    const offset = scored.length;
    if (!Array.isArray(reply.results) || reply.results.length !== walks.length - offset)
      return planner.result('planner_error', { reason: 'invalid_motion_scores' });
    cached += reply.cached ?? 0;
    rounds++;
    addScores({ mesh, guides, blocked, disabled, field, trials, rejected, scored }, reply.results);
    // Only expand failed walks. Retain successful suffixes and measured
    // scores; a long, uncompetitive detour should not force more rollouts.
    const ranking = rankChains(alternatives, scored);
    if (rounds < 3 && request.motion_candidates === undefined) {
      const again = performance.now();
      const incumbent = ranking[0]?.seconds ?? Infinity;
      expand(
        { mesh, field, search, disabled, rounds, groups, guides, trials, scored, alternatives },
        incumbent,
        enqueue
      );
      geometryMs += performance.now() - again;
      if (walks.length > scored.length) return { walks: walks.slice(scored.length), probe, finish };
    }
    if (!ranking.length)
      return planner.result('coverage_unknown', {
        reason: 'no_feasible_prediction',
        rejected,
        scored: walks.length,
        trials,
      });
    const chosen = ranking[0];
    const path = { ids: [], moves: [], guides: [], advance: 0 };
    for (const [i, record] of chosen.picked.entries()) {
      const guide = guides[record.index];
      const { index, ...stats } = record;
      guide.motion = { ...stats, source: guide.source, pose: walks[index].pose };
      path.guides.push(guide);
      path.ids.push(...guide.ids);
      if (i < chosen.moves.length) path.moves.push({ ...chosen.moves[i], offset: path.ids.length });
    }
    path.motion = {
      actor: reply.actor,
      simulator: reply.simulator,
      character: reply.character,
      candidates: walks.length,
      cached,
      rounds,
      topologies: topologies.length,
      chains: alternatives.size,
      early_rejections: blocked.size,
      topology_ms: Math.round(topologyMs),
      geometry_cached: [...groups.values()].filter((g) => g.cached).length,
      geometry_ms: Math.round(geometryMs),
      search_ms: Math.round(performance.now() - begin),
      predicted_arrival: true,
      rejected,
      trials,
      options: ranking.map((x) => ({ links: x.moves.map((m) => m.link_id), seconds: x.seconds })),
    };
    return planner.materialize(start, target, path, structuredClone(request));
  }
  return { walks, probe, finish };
}
