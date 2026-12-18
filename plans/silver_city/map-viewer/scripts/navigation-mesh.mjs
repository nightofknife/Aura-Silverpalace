import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { init, importNavMesh, NavMeshQuery } from 'recast-navigation';
import { partition } from './portal-graph.mjs';
import { attachHooks, readHookSurvey } from './spline-hooks.mjs';

export function world([x, y, z]) {
  return { x: x * .01, y: z * .01, z: -y * .01 };
}
export const cm = ({ x, y, z }) => [100 * x, -100 * z, 100 * y];
export const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
const interpolate = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
export const xyz = p => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite);

export function readVaults(root, meshRevision) {
  const path = join(root, 'navigation-vaults.json');
  if (!existsSync(path)) return null;
  const data = JSON.parse(readFileSync(path, 'utf8'));
  const digest = createHash('sha256').update(meshRevision).update(JSON.stringify(data.survey))
    .update(JSON.stringify(data.crossings)).digest('hex');
  if (data.mesh_revision !== meshRevision || data.revision !== digest || data.verified !== false) {
    throw new Error('Vault candidate revision mismatch. Rebuild navigation-vaults.json');
  }
  return data;
}

export async function loadMesh(root, { vaults = true, splineHooks = true } = {}) {
  const index = JSON.parse(readFileSync(join(root, 'navigation-index.json')));
  const version = index.map_version;
  if (index.map_id !== 'SP_OW_Main' || !version) throw new Error('Invalid map index');
  await init();
  const bytes = readFileSync(join(root, 'walk-main.detour'));
  const anchors = readFileSync(join(root, 'navigation-anchors.json'));
  const hash = createHash('sha256').update(version).update(bytes).update(anchors).digest('hex');
  if (hash !== index.mesh_revision) throw new Error('Navigation mesh or anchor revision mismatch');
  const { navMesh } = importNavMesh(new Uint8Array(bytes));
  const mesh = new WalkMesh(navMesh, JSON.parse(anchors), {
    map_id: 'SP_OW_Main', map_version: version, mesh_revision: hash,
    coverage_complete: false, evidence: 'reconstructed_collision', agent: index.agent,
    default_route_style: index.default_route_style ?? 'short',
  });
  const candidates = vaults && readVaults(root, hash);
  mesh.defaultRouteStyle = mesh.meta.default_route_style;
  mesh.stablePathRevision = index.stable_path_revision ?? 1;
  if (candidates) mesh.attachVaults(candidates);
  const hooks = splineHooks && readHookSurvey(root, mesh.meta);
  if (hooks) attachHooks(mesh, hooks);
  return mesh;
}

export class WalkMesh {
  constructor(mesh, anchors, metadata, cellTiles = 4, speed = 450) {
    this.mesh = mesh;
    this.query = new NavMeshQuery(mesh, { maxNodes: 65535 });
    this.meta = metadata;
    this.speed = speed;
    Object.assign(this, partition(mesh, cellTiles, speed / 100));
    const nodes = new Map(anchors.nodes.map(n => [n.id, n]));
    this.links = new Map();
    this.splineHooks = new Map();
    this.unplacedHooks = [];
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
