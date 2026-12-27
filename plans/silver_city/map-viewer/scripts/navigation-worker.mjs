// Local JSON lines over stdin/stdout. No networking, input control or game state reads.
import { createInterface } from 'node:readline';
import { loadMesh } from './navigation-mesh.mjs';
import { NavigationPlanner } from './navigation-planner.mjs';
import { describeHook } from './spline-hooks.mjs';
import { fixedId, projectFixedStop } from './fixed-hooks.mjs';

const mesh = await loadMesh(process.argv[2]);
const planner = new NavigationPlanner(mesh);
const send = value => process.stdout.write(JSON.stringify(value) + '\n');
const info = { ...mesh.meta, road_network: mesh.roadInfo, polygons: mesh.polys.length, regions: mesh.regions.size,
  spline_hook_directions: mesh.splineHooks.size, unplaced_spline_directions: mesh.unplacedHooks.length,
  fixed_hook_links: mesh.fixedHooks.size, unplaced_fixed_hooks: mesh.unplacedFixedHooks.length,
  rapid_ascent_links: mesh.ascents.size, unplaced_ascents: mesh.unplacedAscents.length,
  rapid_descent_links: mesh.descents.size, unplaced_descents: mesh.unplacedDescents.length,
  directed_entrances: mesh.entrances.size, link_count: mesh.links.size, directed_vault_candidates: mesh.vaults.size };
send(info);
function dispatch({ op, ...args }) {
  switch (op) {
    case 'surfaces':
    case 'locate': {
      const error = planner.check(args);
      if (error) return planner.result(error);
      const hit = mesh[op](args.feet_cm, { surface: args.surface, previous: args.previous,
        xy: args.snap_xy_cm, z: args.snap_z_cm });
      return planner.result(hit.status, hit);
    }
    case 'connections': {
      const p = mesh.polys[mesh.byRef.get(args.surface)];
      if (!p) return planner.result('unknown_surface');
      const links = [...mesh.links.values()].filter(e => mesh.polys[e.from].region === p.region)
        .map(({ from, to, ...link }) => ({ ...link, from_surface: mesh.polys[from].ref,
          to_surface: mesh.polys[to].ref, verified: false }));
      for (const catalog of [mesh.splineHooks,mesh.fixedHooks]) {
        for (const link of catalog.values()) {
          if (mesh.polys[link.from].region === p.region) links.push(describeHook(mesh, link));
        }
      }
      const entrances = p.region.portals.flatMap(id => mesh.polys[id].outgoing
        .filter(e => mesh.entrances.has(e.id)).map(e => mesh.portal(e)));
      return planner.result('ok', { region: p.region.id, links, entrances,
        vault_ids: mesh.vaultsByRegion.get(p.region.id) ?? [] });
    }
    case 'rapid_descents':
    case 'rapid_ascents': {
      const down = op === 'rapid_descents';
      if (!(down ? mesh.meta.rapid_descent_revision : mesh.meta.rapid_ascent_revision))
        return planner.result(op + '_unavailable');
      const id = args.setup_id;
      if (id !== undefined && (!Number.isSafeInteger(id) || id <= 0)) return planner.result('invalid_request');
      const matches = l => id === undefined || l.setup_id === id;
      const links = [...(down ? mesh.descents : mesh.ascents).values()].filter(matches).map(l=>describeHook(mesh,l));
      const unplaced = (down ? mesh.unplacedDescents : mesh.unplacedAscents).filter(matches);
      return planner.result(links.length || unplaced.length ? 'ok' : 'unknown_connection', { links, unplaced });
    }
    case 'fixed_hooks':
    case 'spline_hooks': {
      const fixed = op === 'fixed_hooks';
      if (!(fixed ? mesh.meta.fixed_hook_revision : mesh.meta.spline_hook_revision))
        return planner.result(op + '_unavailable');
      const id = args.setup_id;
      if (id !== undefined && (!Number.isSafeInteger(id) || id <= 0)) return planner.result('invalid_request');
      const catalog = fixed ? mesh.fixedHooks : mesh.splineHooks;
      const links = [...catalog.values()].filter(l => id === undefined || l.setup_id === id)
        .map(l => describeHook(mesh, l, id !== undefined));
      const unplaced = (fixed ? mesh.unplacedFixedHooks : mesh.unplacedHooks)
        .filter(l => id === undefined || l.device.endsWith(':' + id));
      return planner.result(links.length || unplaced.length ? 'ok' : 'unknown_connection', { links, unplaced });
    }
    case 'fixed_landing': {
      const error = planner.check(args);
      if (error) return planner.result(error);
      if (!mesh.meta.fixed_hook_revision) return planner.result('fixed_hooks_unavailable');
      if (typeof args.device !== 'string') return planner.result('invalid_request');
      const link = mesh.fixedHooks.get(fixedId(args.device)) ?? mesh.fixedHooks.get(fixedId(args.device, 2));
      if (!link) return planner.result('unknown_connection');
      if (args.hook_type !== undefined && args.hook_type !== link.hook_type)
        return planner.result('hook_type_mismatch');
      const start = mesh.locate(args.feet_cm);
      if (start.status !== 'ok') return planner.result(start.status, { endpoint: 'start', detail: start });
      const stop = projectFixedStop(mesh, args.feet_cm, link.configured_target_cm, undefined, link.hook_type);
      if (!stop) return planner.result('unsupported_offset');
      return planner.result('ok', { prediction_only: true, device: link.device, link_id: link.link_id,
        hook_type: link.hook_type, aim_xyz_cm: link.aim_xyz_cm, origin_cm: args.feet_cm,
        configured_target_cm: link.configured_target_cm, offset_cm: link.offset_cm,
        expected_feet_cm: stop.expected_feet_cm, expected_surface: stop.surface, landing_cm: stop.feet_cm });
    }
    case 'vault': {
      const link = mesh.vaults.get(args.link_id);
      if (!link) return planner.result('unknown_connection');
      const { from, to, ...details } = link;
      return planner.result('ok', { ...details, verified: false,
        from_surface: mesh.polys[from].ref, to_surface: mesh.polys[to].ref });
    }
    case 'region': {
      const result = mesh.region(args.surface);
      return planner.result(result.status, result);
    }
    case 'arrival_bounds': return planner.arrivalBounds(args);
    case 'preview': return planner.preview(args);
    case 'plan': return planner.plan(args);
    case 'walk_heights': return planner.walkHeights(args);
    case 'validate_trace': return planner.validateTrace(args);
    case 'local_walk': return planner.localWalk(args);
    case 'local_bypass': return planner.localBypass(args);
    case 'ground_trace': return planner.groundTrace(args);
    case 'probe': return planner.probe(args);
    case 'prepare_landing': {
      // A speculative failure cannot cancel the still-suspended real route.
      try { return planner.prepareLanding(args); }
      catch (error) { return planner.result('preview_failed', { reason:error.message }); }
    }
    case 'update': return planner.update(args);
    case 'cancel': return planner.cancel();
    default: return planner.result('invalid_request');
  }
}

// A PC model evaluation and its response are one locked Python RPC. Nothing
// else can replace the active plan between these two local pipe messages.
let pending, speculative = false;
try {
  for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
    try {
      const data=JSON.parse(line);
      if (!pending) speculative = data.op === 'preview' || data.op === 'arrival_bounds';
      if (pending && data.op==='motion_probe') {
        send({clear:pending.probe(data.index,data.trace)});
        continue;
      }
      const job=pending;
      pending=null;
      if (job && data.op!=='motion_scores') throw Error('Expected controller predictions');
      const result=job ? job.finish(data) : dispatch(data);
      if (result.finish) {
        pending=result;
        send({status:'motion_scoring',walks:result.walks});
      } else send(result);
    } catch (error) {
      pending=null;
      if (!speculative) planner.cancel();
      send(planner.result('planner_error', { reason: error.message }));
    }
  }
} finally {
  mesh.close();
}
