import { readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { resolve } from 'node:path';
import { init, exportNavMesh, importNavMesh, getNavMeshPositionsAndIndices, NavMeshQuery } from 'recast-navigation';
import { buildCheckedTiles } from './recast-tiles.mjs';
import { fillConvexSolids, reserveLowProps } from './recast-solids.mjs';
import { readDestructibles } from './destructible-sources.mjs';

const stage = resolve(process.env.GRAYBOX_RECAST_STAGE);
const out = resolve(process.env.GRAYBOX_NAV_SOURCE);
const geometry = JSON.parse(readFileSync(`${stage}/geometry-info.json`, 'utf8'));
const positions = readFileSync(`${stage}/positions.f32`);
const triangles = readFileSync(`${stage}/triangle-indices.u32`);
const vertices = new Float32Array(positions.buffer, positions.byteOffset, positions.byteLength / 4);
const indices = new Uint32Array(triangles.buffer, triangles.byteOffset, triangles.byteLength / 4);
const settings = JSON.parse(readFileSync(process.env.GRAYBOX_AGENT_SETTINGS, 'utf8'));
const { agent: gameAgent, cellSize, cellHeight } = settings;
const config = {
  cs: cellSize,
  ch: cellHeight,
  tileSize: 192,
  walkableHeight: Math.ceil(gameAgent.height_m / cellHeight),
  walkableRadius: Math.ceil(gameAgent.radius_m / cellSize),
  walkableClimb: Math.floor(gameAgent.max_step_m / cellHeight),
  walkableSlopeAngle: gameAgent.slope_degrees,
  minRegionArea: 4,
  mergeRegionArea: 12,
  maxSimplificationError: 1.3,
  detailSampleDist: 6,
  detailSampleMaxError: 1,
};
await init();
console.log(`Building Recast from ${geometry.triangles} collision triangles`);
if (vertices.length !== 3 * geometry.vertices || indices.length !== 3 * geometry.triangles)
  throw Error('Truncated collision geometry');
let raster = { vertices, indices, audit: null };
if (geometry.solid_ranges_hash) {
  const bytes = readFileSync(resolve(stage, 'solid-ranges.u32'));
  if (createHash('sha256').update(bytes).digest('hex') !== geometry.solid_ranges_hash ||
      bytes.length !== geometry.convex_parts * 8) throw Error('Solid primitive index mismatch');
  const ranges = new Uint32Array(bytes.buffer, bytes.byteOffset, bytes.length / 4);
  const props = readDestructibles(out, geometry);
  const reserve = props.length ? reserveLowProps(vertices, indices, ranges, props, config) : null;
  raster = fillConvexSolids(vertices, indices, ranges, config);
  if (reserve) raster.audit.destructible_reserve = reserve;
}
const { mesh, audit: tileAudit } = buildCheckedTiles(raster.vertices, raster.indices, config);
const [walkVertices, walkIndices] = getNavMeshPositionsAndIndices(mesh);
if (!walkIndices.length) throw new Error('No navigable triangles were produced');
const binary = exportNavMesh(mesh);
const verified = importNavMesh(binary).navMesh;
const [, reloadedIndices] = getNavMeshPositionsAndIndices(verified);
if (reloadedIndices.length !== walkIndices.length) throw new Error('Detour reload count mismatch');
writeFileSync(`${out}/walk-main.detour`, binary);

const query = new NavMeshQuery(verified);
const source = JSON.parse(readFileSync(`${out}/movement-links.json`, 'utf8'));
const links = new Map();
for (const node of source.nodes) {
  if (!node.xyz_cm) continue;
  if (node.region_id && !String(node.region_id).startsWith('100')) continue;
  if (node.mobile_regions?.length && !node.mobile_regions.some(v => v.startsWith('100'))) continue;
  const [x, y, z] = node.xyz_cm;
  const point = { x: x * .01, y: z * .01, z: -y * .01 };
  const nearest = query.findNearestPoly(point, { halfExtents: { x: 1.0, y: 1.25, z: 1.0 } });
  if (!nearest.success || !nearest.nearestRef) continue;
  const snap = nearest.nearestPoint;
  links.set(node.id, { id: node.id, polygon_ref: nearest.nearestRef, xyz_cm: [100*snap.x, -100*snap.z, 100*snap.y],
    offset_cm: 100 * Math.hypot(point.x-snap.x, point.y-snap.y, point.z-snap.z) });
}
const both = source.links.filter(link => links.has(link.from) && links.has(link.to));
writeFileSync(`${out}/movement-walk-anchors.json`, JSON.stringify({ nodes: [...links.values()], links: both }, null, 2));
const statistics = {
  coordinates: 'Recast (x,y,z) metres maps from Unreal centimetres as (X,Z,-Y) / 100',
  configured_agent: gameAgent,
  agent_assumptions: { height_m: config.walkableHeight * config.ch, radius_m: config.walkableRadius * config.cs, max_step_m: config.walkableClimb * config.ch, slope_degrees: config.walkableSlopeAngle },
  config, geometry, solid_fill: raster.audit, tile_audit: tileAudit,
  navmesh_vertices: walkVertices.length / 3, navmesh_triangles: walkIndices.length / 3,
  movement_nodes_snapped: links.size, movement_links_with_both_anchors: both.length,
  coverage: 'SP_OW_Main decoded and placed collision shapes, including verified FastGeo meshes where available. Missing collision and dynamic state are unresolved.',
};
writeFileSync(`${out}/walk-main-build.json`, JSON.stringify(statistics, null, 2));
console.log(JSON.stringify(statistics));
