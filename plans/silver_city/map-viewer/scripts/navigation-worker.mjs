// Local JSON lines over stdin/stdout. No networking, input control or game state reads.
import { createInterface } from 'node:readline';
import { loadMesh } from './navigation-mesh.mjs';
import { NavigationPlanner } from './navigation-planner.mjs';
import { describeHook } from './spline-hooks.mjs';

const mesh = await loadMesh(process.argv[2]);
const planner = new NavigationPlanner(mesh);
const send = value => process.stdout.write(JSON.stringify(value) + '\n');
const info = { ...mesh.meta, polygons: mesh.polys.length, regions: mesh.regions.size,
  spline_hook_directions: mesh.splineHooks.size, unplaced_spline_directions: mesh.unplacedHooks.length,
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
      for (const link of mesh.splineHooks.values()) {
        if (mesh.polys[link.from].region === p.region) links.push(describeHook(mesh, link));
      }
      const entrances = p.region.portals.flatMap(id => mesh.polys[id].outgoing
        .filter(e => mesh.entrances.has(e.id)).map(e => mesh.portal(e)));
      return planner.result('ok', { region: p.region.id, links, entrances,
        vault_ids: mesh.vaultsByRegion.get(p.region.id) ?? [] });
    }
    case 'spline_hooks': {
      if (!mesh.meta.spline_hook_revision) return planner.result('spline_hooks_unavailable');
      const id = args.setup_id;
      if (id !== undefined && (!Number.isSafeInteger(id) || id <= 0)) return planner.result('invalid_request');
      const links = [...mesh.splineHooks.values()].filter(l => id === undefined || l.setup_id === id)
        .map(l => describeHook(mesh, l, id !== undefined));
      const unplaced = mesh.unplacedHooks.filter(l => id === undefined || l.device.endsWith(':' + id));
      return planner.result(links.length || unplaced.length ? 'ok' : 'unknown_connection', { links, unplaced });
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
    case 'plan': return planner.plan(args);
    case 'probe': return planner.probe(args);
    case 'update': return planner.update(args);
    case 'cancel': return planner.cancel();
    default: return planner.result('invalid_request');
  }
}

try {
  for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
    try {
      send(dispatch(JSON.parse(line)));
    } catch (error) {
      planner.cancel();
      send(planner.result('planner_error', { reason: error.message }));
    }
  }
} finally {
  mesh.close();
}
