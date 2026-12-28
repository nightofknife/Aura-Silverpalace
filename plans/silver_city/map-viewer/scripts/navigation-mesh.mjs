import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { init, importNavMesh, NavMeshQuery } from 'recast-navigation';
import { partition } from './portal-graph.mjs';
import { filterCrossFloorSeams } from './navigation-seams.mjs';
import { checkedContacts } from './step-contacts.mjs';
import { attachRoads } from './navigation-roads.mjs';
import { attachTerrain } from './navigation-terrain.mjs';
import { attachHooks, readHookSurvey } from './spline-hooks.mjs';
import { attachFixedHooks, readFixedSurvey } from './fixed-hooks.mjs';

export function world([x, y, z]) {
  return { x: x * .01, y: z * .01, z: -y * .01 };
}
export const cm = ({ x, y, z }) => [100 * x, -100 * z, 100 * y];
export const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
const interpolate = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
export const xyz = p => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);

// Source checkouts compress the two largest assets. Local exports and the desktop bundle use raw files.
function readMeshAsset(path, optional = false) {
  if (existsSync(path)) return readFileSync(path);
  if (optional && !existsSync(path + '.gz')) return null;
  return gunzipSync(readFileSync(path + '.gz'));
}

export function readVaults(root, meshRevision) {
  const path = join(root, 'navigation-vaults.json');
  const bytes = readMeshAsset(path, true);
  if (!bytes) return null;
  const data = JSON.parse(bytes.toString('utf8'));
  const digest = createHash('sha256').update(meshRevision).update(JSON.stringify(data.survey))
    .update(JSON.stringify(data.crossings)).digest('hex');
  if (data.mesh_revision !== meshRevision || data.revision !== digest || data.verified !== false) {
    throw new Error('Vault candidate revision mismatch. Rebuild navigation-vaults.json');
  }
  return data;
}

export async function loadMesh(root, { vaults = true, splineHooks = true, fixedHooks = true, terrain } = {}) {
  const index = JSON.parse(readFileSync(join(root, 'navigation-index.json')));
  const version = index.map_version;
  if (index.map_id !== 'SP_OW_Main' || !version) throw new Error('Invalid map index');
  await init();
  const bytes = readMeshAsset(join(root, 'walk-main.detour'));
  const anchors = readFileSync(join(root, 'navigation-anchors.json'));
  const hash = createHash('sha256').update(version).update(bytes).update(anchors).digest('hex');
  if (hash !== index.mesh_revision) throw new Error('Navigation mesh or anchor revision mismatch');
  const { navMesh } = importNavMesh(new Uint8Array(bytes));
  if (index.stable_path_revision >= 3 && measuredStepCm(index.agent) === 45) {
    try {
      filterCrossFloorSeams(navMesh, bytes);
    } catch (error) {
      navMesh.destroy();
      throw error;
    }
  }
  const mesh = new WalkMesh(navMesh, JSON.parse(anchors), {
    map_id: 'SP_OW_Main', map_version: version, mesh_revision: hash,
    coverage_complete: false, evidence: 'reconstructed_collision', agent: index.agent,
    default_route_style: index.default_route_style ?? 'short',
  });
  const candidates = vaults && readVaults(root, hash);
  mesh.defaultRouteStyle = mesh.meta.default_route_style;
  attachRoads(mesh);
  attachTerrain(mesh,index.step_barriers?.stage_sha256,terrain);
  mesh.stablePathRevision = index.stable_path_revision ?? 1;
  if (candidates) mesh.attachVaults(candidates);
  const hooks = splineHooks && readHookSurvey(root, mesh.meta);
  if (hooks) attachHooks(mesh, hooks);
  const fixed = fixedHooks && readFixedSurvey(root, mesh.meta);
  if (fixed) attachFixedHooks(mesh, fixed, readFixedSurvey(root, mesh.meta, fixed));
  else if (fixedHooks && existsSync(join(root, 'navigation-fixed-hooks-type2.json')))
    throw Error('Missing base fixed hook survey');
  for (const name of ['ascent','descent']) {
    const file = join(root, 'navigation-rapid-' + name + 's.json');
    if (existsSync(file)) mesh.attachRapids(readFileSync(file),name);
  }
  return mesh;
}

// The PC walking trials calibrated this capsule and climb as a set.
// Old bakes retain their original vertical checks and endpoint tolerances.
export function measuredStepCm(agent) {
  return agent && Math.abs(agent.radius_m - .42) < 1e-6 && Math.abs(agent.height_m - 1.92) < 1e-6 &&
    Math.abs(agent.max_step_m - .45) < 1e-6 ? 45 : undefined;
}

export class WalkMesh {
  constructor(mesh, anchors, metadata, cellTiles = 4, speed = 450) {
    this.mesh = mesh;
    this.query = new NavMeshQuery(mesh, { maxNodes: 65535 });
    const step = measuredStepCm(metadata.agent);
    this.stepContacts = checkedContacts(anchors.step_contacts, step);
    this.meta = step ? { ...metadata, walk_step_cm: step, step_contact_count: this.stepContacts?.length ?? 0 } : metadata;
    this.speed = speed;
    Object.assign(this, partition(mesh, cellTiles, speed / 100));
    const nodes = new Map(anchors.nodes.map(n => [n.id, n]));
    this.links = new Map();
    this.splineHooks = new Map();
    this.unplacedHooks = [];
    this.fixedHooks = new Map();
    this.unplacedFixedHooks = [];
    this.ascents = new Map();
    this.unplacedAscents = [];
    this.descents = new Map();
    this.unplacedDescents = [];
    this.vaults = new Map();
    this.vaultsByRegion = new Map();
    for (const row of anchors.links) {
      const a = nodes.get(row.from), b = nodes.get(row.to);
      const from = this.byRef.get(a.polygon_ref >>> 0), to = this.byRef.get(b.polygon_ref >>> 0);
      if (from === undefined || to === undefined || !xyz(a.xyz_cm) || !xyz(b.xyz_cm)) {
        throw new Error('Invalid anchor for ' + row.from);
      }
      const link_id = row.id ?? [row.kind, row.from, row.to].join('|');
      if (this.links.has(link_id)) throw new Error('Duplicate link ' + link_id);
      this.links.set(link_id, { link_id, kind: row.kind, from, to, trigger_cm: a.xyz_cm, landing_cm: b.xyz_cm,
        trigger_offset_cm: a.offset_cm, landing_offset_cm: b.offset_cm, source: row.source, evidence: row.evidence,
        source_trigger: anchors.source_nodes?.[row.from], source_landing: anchors.source_nodes?.[row.to],
        schedule_period_s: row.period_seconds, scheduled_travel_s: row.arrival_to_arrival_seconds });
    }
    this.entrances = new Map();
    const register = id => {
      const p = this.polys[id];
      if (p.portal >= 0) return;
      p.portal = p.region.portals.length;
      p.region.portals.push(id);
    };
    for (const p of this.polys) {
      for (const e of p.outgoing) {
        const next = this.polys[e.to];
        e.id = p.ref + '>' + next.ref;
        if (p.region === next.region) continue;
        this.entrances.set(e.id, e);
        register(e.from);
        register(e.to);
      }
    }
    for (const link of this.links.values()) {
      register(link.from);
      register(link.to);
    }
    for (const r of this.regions.values()) {
      for (const id of r.portals) this.polys[id].entryTable = this.localTree(id);
    }
  }

  descentStand(link, row) {
    const [x,y,z] = link.source_trigger.xyz_cm;
    const [dx,dy] = row.forward_xy;
    const [ex,,ez] = row.trigger_extent_cm;
    const source = this.polys[link.from].ref;
    // Approach on the inside of the upper floor. Never target the lower
    // exit with W and never walk past the lip to look for the trigger.
    for (const fraction of [.60,.50,.70]) {
      const d = ex * fraction;
      const hit = this.locate([x-dx*d, y-dy*d, z-ez], {xy:.1,z:45});
      if (hit.status !== 'ok' || Math.abs(hit.feet_cm[2]-link.trigger_cm[2]) > 35) continue;
      if (hit.surface !== source) {
        const a = world(link.trigger_cm), b = world(hit.feet_cm);
        const ray = this.query.raycast(source,a,b);
        const step = this.query.moveAlongSurface(source,a,b,{ maxVisitedSize:32 });
        if (!ray.success || !(ray.t >= 1) || !step.success || step.visited.at(-1) !== hit.surface) continue;
      }
      return hit;
    }
    return null;
  }

  attachRapids(bytes, name) {
    const down = name === 'descent';
    const kind = down ? 'SMRapidDescent' : 'SMRapidAscent';
    const index = down ? this.descents : this.ascents;
    const unplaced = down ? this.unplacedDescents : this.unplacedAscents;
    const version = 'rapid_' + name + '_revision';
    const data = JSON.parse(bytes);
    if (data.schema !== 'silver_rapid_' + name + 's.v1' ||
        ['map_id','map_version','mesh_revision'].some(k => data[k] !== this.meta[k]))
      throw Error('Rapid ' + name + ' survey revision mismatch');
    const revision = createHash('sha256').update(bytes).digest('hex');
    for (const link of this.links.values()) {
      if (link.kind !== kind) continue;
      const a = link.source_trigger, b = link.source_landing;
      const device = a?.id?.replace(/:trigger$/, '');
      const row = data.entries[device];
      if (!row || !device || b?.id !== device + ':target' || a.instance_id !== b.instance_id ||
          a.interacting_object_id !== b.interacting_object_id || !xyz(a.xyz_cm) || !xyz(b.xyz_cm) ||
          (!down && (!Number.isFinite(row.trigger_radius_cm) || row.trigger_radius_cm <= 0 || row.trigger_radius_cm > 1000)))
        throw Error('Invalid rapid movement survey entry ' + device);
      if (down) {
        const [x,y] = a.xyz_cm, [u,v] = b.xyz_cm, d = Math.hypot(u-x,v-y);
        if (!xyz(row.trigger_extent_cm) || !row.trigger_extent_cm.every(n=>n>0 && n<=1000) ||
            !Number.isFinite(row.auto_trigger_threshold) || row.auto_trigger_threshold <= 0 || row.auto_trigger_threshold > 1 ||
            !Array.isArray(row.forward_xy) || row.forward_xy.length !== 2 || !row.forward_xy.every(Number.isFinite) ||
            d < 1 || Math.hypot(row.forward_xy[0]-(u-x)/d,row.forward_xy[1]-(v-y)/d) > .001)
          throw Error('Invalid descent trigger ' + device);
      }
      const stand = down && !row.reason && this.descentStand(link,row);
      if (row.reason || down && !stand) {
        unplaced.push({ device, setup_id:a.instance_id, link_id:link.link_id, reason:row.reason ?? 'unsupported_stance' });
        continue;
      }
      const observation = row.observation;
      if ((link.landing_cm[2]-link.trigger_cm[2])*(down?-1:1) <= 0 ||
          Math.hypot(link.landing_cm[0]-b.xyz_cm[0],link.landing_cm[1]-b.xyz_cm[1]) > 35 ||
          (observation && (!(observation.seconds > 0) || !Number.isFinite(observation.seconds) ||
            !xyz(observation.landing_feet_cm) || !xyz(observation.trigger_feet_cm) ||
            this.locate(observation.landing_feet_cm).surface !== this.polys[link.to].ref)))
        throw Error('Invalid rapid movement landing ' + device);
      const [x,y,z] = a.xyz_cm;
      // PC 30138's UI point is 120 cm ahead and 30 cm above the box centre.
      // Aim there from the inner stand. The marker itself can be over empty space.
      const marker = down ? [x+120*row.forward_xy[0], y+120*row.forward_xy[1], z+30] : [x,y,z+130];
      if (down && observation?.marker_cm && (!xyz(observation.marker_cm) ||
          distance(observation.marker_cm,marker) > 1))
        throw Error('Mismatched descent prompt ' + device);
      if (down && observation) {
        const landing = this.locate(observation.landing_feet_cm);
        if (!Number.isFinite(observation.forward_offset_cm) || Math.abs(observation.forward_offset_cm)>100 ||
            distance(landing.feet_cm,link.landing_cm)>105) throw Error('Invalid descent exit ' + device);
        // Only this device uses its field exit. The activation-time forecast
        // also accounts for the actual lateral entry offset on that surface.
        link.base_landing_cm = link.landing_cm;
        link.landing_cm = landing.feet_cm;
        link.landing_offset_cm = distance(landing.feet_cm,b.xyz_cm);
      }
      Object.assign(link, { setup_id:a.instance_id, device, template_id:a.interacting_object_id,
        ...(down ? {
          from:this.byRef.get(stand.surface), trigger_cm:stand.feet_cm,
          trigger_offset_cm:distance(stand.feet_cm, a.xyz_cm), trigger_center_cm:a.xyz_cm,
          trigger_extent_cm:row.trigger_extent_cm, forward_xy:row.forward_xy,
          auto_trigger_threshold:row.auto_trigger_threshold,
        } : { trigger_radius_cm:row.trigger_radius_cm }),
        aim_xyz_cm:observation?.marker_cm ?? marker,
        configured_target_cm:b.xyz_cm,
        observation, evidence:observation ? 'pc_observed' : 'estimated',
        estimated_seconds:observation?.seconds ?? (down ? 5 : 6.071343), [version]:revision });
      index.set(link.link_id,link);
    }
    if (index.size+unplaced.length !== Object.keys(data.entries).length)
      throw Error('Incomplete rapid movement index');
    this.meta[version] = revision;
  }

  attachVaults(data) {
    this.meta.vault_revision = data.revision;
    for (const row of data.crossings) {
      for (const [id, start, end] of [[row.ab, row.a, row.b], [row.ba, row.b, row.a]]) {
        const from = this.byRef.get(start.surface), to = this.byRef.get(end.surface);
        if (from === undefined || to === undefined || from === to || this.vaults.has(id) || this.links.has(id)) {
          throw new Error('Invalid vault endpoint ' + id);
        }
        const link = { link_id: id, kind: 'vault', from, to, trigger_cm: start.feet_cm,
          landing_cm: end.feet_cm, evidence: 'geometry_only', geometry: row };
        this.vaults.set(id, link);
        const region = this.polys[from].region.id;
        if (!this.vaultsByRegion.has(region)) this.vaultsByRegion.set(region, []);
        this.vaultsByRegion.get(region).push(id);
      }
    }
  }

  region(surface) {
    const p = this.polys[this.byRef.get(surface)];
    if (!p) return { status: 'unknown_surface' };
    const faces = p.region.members.map(id => {
      const polygon = this.polygon(id);
      return { ...polygon, exits: this.polys[id].outgoing.map(e => this.portal(e, polygon)) };
    });
    return { status: 'ok', region: p.region.id, faces };
  }

  surfaces(feet, { surface, xy = 0.5, z = 100000 } = {}) {
    if (!xyz(feet) || !Number.isFinite(xy) || xy < 0 || xy > 1000 ||
        !Number.isFinite(z) || z < 0 || z > 100000) {
      return { status: 'invalid_coordinate' };
    }
    const point = world(feet);
    const h = Math.max(.01, xy / 100);
    const found = this.query.queryPolygons(point, { x: h, y: Math.max(.1, z / 100), z: h });
    if (!found.success || found.polyRefs.length >= 256) return { status: 'coverage_unknown' };
    const candidates = [];
    for (const value of found.polyRefs) {
      const ref = value >>> 0, id = this.byRef.get(ref);
      if (id === undefined || (surface !== undefined && surface !== ref)) continue;
      const hit = this.query.closestPointOnPoly(ref, point);
      if (!hit.success) continue;
      const position = cm(hit.closestPoint);
      const offset = position.map((v, i) => v - feet[i]);
      if (Math.hypot(...offset.slice(0, 2)) > xy + 1e-5 || Math.abs(offset[2]) > z + 1e-5) continue;
      candidates.push({ surface: ref, region: this.polys[id].region.id, feet_cm: position,
        requested_cm: feet, offset_cm: offset, error_cm: Math.hypot(...offset) });
    }
    if (!candidates.length) return { status: 'outside_coverage', requested_cm: feet, surface };
    candidates.sort((a, b) => a.error_cm - b.error_cm || a.surface - b.surface);
    return { status: 'ok', candidates };
  }

  // Resolve height on the detail mesh. A shared boundary is one choice only
  // when the two faces are actually joined at the standing position.
  locate(feet, { surface, previous, xy = 0.5, z = 45 } = {}) {
    if (z > 1000) return { status: 'invalid_coordinate' };
    const found = this.surfaces(feet, { surface, xy, z });
    if (found.status !== 'ok') return found;
    const { candidates } = found;
    const near = candidates.filter(c => c.error_cm <= candidates[0].error_cm + 0.5);
    const preferred = near.find(c => c.surface === previous) ?? near[0];
    const reached = new Set([preferred.surface]);
    for (const ref of reached) {
      for (const edge of this.polys[this.byRef.get(ref)].outgoing) {
        const other = this.polys[edge.to].ref;
        if (near.some(c => c.surface === other)) reached.add(other);
      }
    }
    if (reached.size !== near.length) return { status: 'surface_ambiguous', candidates: near };
    return { status: 'ok', ...preferred };
  }

  polygon(id) {
    const { ref, region, tileIndex, polyIndex } = this.polys[id];
    const tile = this.mesh.getTile(tileIndex);
    const poly = tile.polys(polyIndex);
    const vertices_cm = Array.from({ length: poly.vertCount() }, (_, i) => {
      const v = 3 * poly.verts(i);
      return cm({ x: tile.verts(v), y: tile.verts(v + 1), z: tile.verts(v + 2) });
    });
    return { surface: ref, region: region.id, vertices_cm };
  }

  portal(edge, face = this.polygon(edge.from)) {
    const vertices = face.vertices_cm;
    const a = vertices[edge.side], b = vertices[(edge.side + 1) % vertices.length];
    return { id: edge.id, from: face.surface, to: this.polys[edge.to].ref,
      entrance: this.entrances.has(edge.id), endpoints_cm: [interpolate(a, b, edge.low), interpolate(a, b, edge.high)] };
  }

  walk(ids, start, end, compact = false) {
    const corridor = ids.map(id => this.polys[id].ref);
    const polygons = compact ? undefined : ids.map(id => this.polygon(id));
    const shared_edges = compact ? undefined : ids.slice(1).map((to, i) => {
      const edge = this.polys[ids[i]].outgoing.find(e => e.to === to);
      return this.portal(edge, polygons[i]);
    });
    const straight = this.query.findStraightPath(world(start), world(end.feet_cm), corridor,
      { maxStraightPathPoints: ids.length + 2 });
    try {
      if (!straight.success || !straight.straightPathCount) return null;
      const points = straight.straightPath;
      const corners_cm = Array.from({ length: straight.straightPathCount }, (_, i) =>
        cm({ x: points.get(3 * i), y: points.get(3 * i + 1), z: points.get(3 * i + 2) }));
      if (distance(corners_cm.at(-1), end.feet_cm) > 0.5) return null;
      const length_cm = corners_cm.reduce((s, p, i) => i ? s + distance(p, corners_cm[i - 1]) : s, 0);
      return { kind: 'walk', corridor, polygons, shared_edges, corners_cm, end,
        length_cm, estimated_seconds: length_cm / this.speed };
    } finally {
      straight.straightPath.destroy();
      straight.straightPathFlags.destroy();
      straight.straightPathRefs.destroy();
    }
  }

  close() {
    this.query.destroy();
    this.mesh.destroy();
  }
}
