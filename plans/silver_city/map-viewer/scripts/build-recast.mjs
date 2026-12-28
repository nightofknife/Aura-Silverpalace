import { readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { resolve } from 'node:path';
import { init, exportNavMesh, importNavMesh, NavMeshQuery } from 'recast-navigation';
import { bakeConfig, buildCheckedTiles, countWalkTriangles } from './recast-tiles.mjs';
import { fillConvexSolids, reserveLowProps } from './recast-solids.mjs';
import { readDestructibles } from './destructible-sources.mjs';
import { appendTriangles, loadStepBarriers } from './step-barriers.mjs';
import { loadSupports } from './recast-supports.mjs';
import { propReserves } from './recast-prop-guards.mjs';
import { selectPlaneSupports } from './recast-plane-supports.mjs';
import { rebuildAffectedTiles } from './recast-incremental.mjs';

const stage = resolve(process.env.GRAYBOX_RECAST_STAGE);
const out = resolve(process.env.GRAYBOX_NAV_SOURCE);
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const settingsBytes = readFileSync(process.env.GRAYBOX_AGENT_SETTINGS);
const settings = JSON.parse(settingsBytes.toString('utf8').replace(/^\uFEFF/, ''));
const gameAgent = settings.agent;
const config = bakeConfig(settings);
const started = performance.now();
let last = -Infinity;
const progress = process.env.GRAYBOX_RECAST_PROGRESS === '1' ? event => {
  const now = performance.now();
  if (event.stage === 'tiles' && event.done && event.done !== event.total && now-last < 10000) return;
  last = now;
  console.error(JSON.stringify({ ...event, elapsed_s: Math.round((now-started)/1000),
    rss_mib: Math.round(process.memoryUsage.rss()/1048576) }));
} : undefined;
progress?.({ stage: 'read' });
const geometryBytes = readFileSync(`${stage}/geometry-info.json`);
const geometry = JSON.parse(geometryBytes);
const movement = readFileSync(`${out}/movement-links.json`);
const source = JSON.parse(movement);
const positions = readFileSync(`${stage}/positions.f32`);
const triangles = readFileSync(`${stage}/triangle-indices.u32`);
const vertices = new Float32Array(positions.buffer, positions.byteOffset, positions.byteLength / 4);
const indices = new Uint32Array(triangles.buffer, triangles.byteOffset, triangles.byteLength / 4);
// Hash unmodified input before raising any low props in the raster copy.
const inputs = {
  geometry_source: settings.geometry_source ?? null,
  settings_sha256: sha256(settingsBytes), geometry_sha256: sha256(geometryBytes),
  positions_sha256: sha256(positions), triangles_sha256: sha256(triangles),
  movement_links_sha256: sha256(movement),
};
await init();
console.log(`Building Recast from ${geometry.triangles} collision triangles`);
if (vertices.length !== 3 * geometry.vertices || indices.length !== 3 * geometry.triangles)
  throw Error('Truncated collision geometry');
const supportFile = process.env.GRAYBOX_SUPPORT_SURVEY;
const supports = supportFile ? loadSupports(resolve(supportFile), vertices, indices, geometry, settings.geometry_source) : null;
const barrierFile = process.env.GRAYBOX_STEP_BARRIERS;
const barriers = barrierFile ? loadStepBarriers(resolve(barrierFile), vertices, indices, geometry, config) : null;
const previous = process.env.GRAYBOX_RECAST_PREVIOUS;
const propFile = process.env.GRAYBOX_PROP_SURVEY;
const planeFile = process.env.GRAYBOX_PLANE_SUPPORTS;
if (planeFile && !(previous && propFile && supportFile))
  throw Error('Static ground recovery requires an immutable parent and measured support reference');
if (!!previous !== !!propFile || (propFile && !geometry.solid_ranges_hash))
  throw Error('A prop correction requires both a previous bake and a verified support survey');
let extra = null;
let raster = { vertices, indices, audit: null };
if (geometry.solid_ranges_hash) {
  progress?.({ stage: 'solids' });
  const bytes = readFileSync(resolve(stage, 'solid-ranges.u32'));
  if (sha256(bytes) !== geometry.solid_ranges_hash ||
      bytes.length !== geometry.convex_parts * 8) throw Error('Solid primitive index mismatch');
  const ranges = new Uint32Array(bytes.buffer, bytes.byteOffset, bytes.length / 4);
  if (propFile) extra = propReserves(previous, propFile, vertices, indices, ranges, inputs, config, barriers, supports);
  const props = readDestructibles(out, geometry);
  const reserve = props.length ? reserveLowProps(vertices, indices, ranges, props, config) : null;
  raster = fillConvexSolids(vertices, indices, ranges, config);
  if (reserve) raster.audit.destructible_reserve = reserve;
}
// Keep the raw triangle numbering and the convex filling pass independent of the corrections.
if (barriers) raster = appendTriangles(raster, barriers);
if (supports) raster = appendTriangles(raster, supports);
const recovered = planeFile ? selectPlaneSupports(previous, out, planeFile, supportFile, config, extra) : null;
const additions = recovered?.combined ?? extra?.packed;
if (additions) raster = appendTriangles(raster, { packed: additions });
progress?.({ stage: 'partition' });
const { mesh, audit: tileAudit } = extra
  ? rebuildAffectedTiles(previous, raster.vertices, raster.indices, config, additions, progress, inputs)
  : buildCheckedTiles(raster.vertices, raster.indices, config, progress);
progress?.({ stage: 'verify' });
const walkTriangles = countWalkTriangles(mesh);
if (!walkTriangles) throw new Error('No navigable triangles were produced');
const binary = exportNavMesh(mesh);
mesh.destroy();
const verified = importNavMesh(binary).navMesh;
if (countWalkTriangles(verified) !== walkTriangles) throw new Error('Detour reload count mismatch');
writeFileSync(`${out}/walk-main.detour`, binary);

const query = new NavMeshQuery(verified);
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
query.destroy();
verified.destroy();
writeFileSync(`${out}/movement-walk-anchors.json`, JSON.stringify({ nodes: [...links.values()], links: both }, null, 2));
const statistics = {
  coordinates: 'Recast (x,y,z) metres maps from Unreal centimetres as (X,Z,-Y) / 100',
  configured_agent: gameAgent,
  agent_assumptions: { height_m: config.walkableHeight * config.ch, radius_m: config.walkableRadius * config.cs, max_step_m: config.walkableClimb * config.ch, slope_degrees: config.walkableSlopeAngle },
  inputs, config, geometry, solid_fill: raster.audit, tile_audit: tileAudit,
  step_barriers: barriers?.audit ?? null, support_surfaces: supports?.audit ?? null,
  prop_reserves: extra?.audit ?? null,
  ...(recovered ? { plane_supports: recovered.audit } : {}),
  navmesh_vertices: walkTriangles * 3, navmesh_triangles: walkTriangles, detour_sha256: sha256(binary),
  movement_nodes_snapped: links.size, movement_links_with_both_anchors: both.length,
  coverage: 'SP_OW_Main decoded and placed collision shapes, including verified FastGeo meshes where available. Missing collision and dynamic state are unresolved.',
};
writeFileSync(`${out}/walk-main-build.json`, JSON.stringify(statistics, null, 2));
progress?.({ stage: 'done', triangles: walkTriangles, tiles: tileAudit.with_walk });
console.log(JSON.stringify(statistics));
