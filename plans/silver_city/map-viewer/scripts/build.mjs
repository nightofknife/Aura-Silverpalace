import { build } from 'esbuild';
import { init, importNavMesh, getNavMeshPositionsAndIndices } from 'recast-navigation';
import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync, mkdirSync, mkdtempSync, rmSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';
import { readVaults } from './navigation-mesh.mjs';
import { readHookSurvey } from './spline-hooks.mjs';
import { readFixedSurvey } from './fixed-hooks.mjs';

const project = fileURLToPath(new URL('../', import.meta.url));
const pc = process.argv.includes('--pc');
const edition = pc ? 'pc-1.0.0.25' : 'android-launch';
const source = process.env.GRAYBOX_NAV_SOURCE ? resolve(process.env.GRAYBOX_NAV_SOURCE)
  : fileURLToPath(new URL(`../../data/extracted/${edition}/navigation/`, import.meta.url));
const tempRoot = resolve(tmpdir());
const temp = mkdtempSync(join(tempRoot, 'silver-city-viewer-'));
const json = (path) => JSON.parse(readFileSync(path, 'utf8'));
const pack = (typedArray) => gzipSync(typedArray, { level: 5 }).toString('base64');

function weldPositions(positions, indices) {
  const unique = new Float32Array(positions.length);
  const remap = new Uint32Array(positions.length / 3);
  const seen = new Map();
  let written = 0;
  for (let offset = 0; offset < positions.length; offset += 3) {
    const key = `${positions[offset]},${positions[offset + 1]},${positions[offset + 2]}`;
    let index = seen.get(key);
    if (index === undefined) {
      index = written / 3;
      seen.set(key, index);
      unique[written++] = positions[offset];
      unique[written++] = positions[offset + 1];
      unique[written++] = positions[offset + 2];
    }
    remap[offset / 3] = index;
  }
  return [unique.subarray(0, written), Uint32Array.from(indices, (index) => remap[index])];
}

function inMainWorld(object) {
  const region = String(object.region_id ?? '');
  if (region) return region.startsWith('100');
  if (object.id?.startsWith('special:100') || object.device?.startsWith('special:100')) return true;
  return object.mobile_regions?.some((id) => String(id).startsWith('100')) === true;
}

function movementData(hooks, fixed) {
  const graph = json(join(source, 'movement-links.json'));
  const anchors = json(join(source, 'movement-walk-anchors.json'));
  const splineData = json(join(source, 'movement-splines.json'));
  const nodes = new Map(graph.nodes.filter((node) => node.xyz_cm).map((node) => [node.id, node]));
  const anchored = new Map(anchors.nodes.map((node) => [node.id, node]));
  const grouped = new Map();
  const allPoints = new Map();

  for (const edge of [...graph.links, ...graph.geometric_links]) {
    const entry = nodes.get(edge.from);
    const exit = nodes.get(edge.to);
    if (!entry || !exit || (!inMainWorld(entry) && !inMainWorld(exit))) continue;
    allPoints.set(entry.id, entry);
    allPoints.set(exit.id, exit);
    const link = { ...edge, state: edge.requires_runtime_validation ? 'geometry' : 'config' };
    if (edge.kind === 'duct_spline' && splineData[edge.spline]) {
      const spline = splineData[edge.spline];
      link.controlPoints = spline.points;
      link.splineTransform = spline.transform;
    }
    if (!grouped.has(entry.id)) grouped.set(entry.id, []);
    grouped.get(entry.id).push(link);
  }

  const markers = Array.from(grouped, ([id, links]) => ({ ...allPoints.get(id), links,
    state: links.some((link) => link.state === 'config') ? 'config' : 'geometry' }));
  const candidates = new Map();
  for (const raw of graph.unverified_candidates) {
    if (!raw.device || grouped.has(raw.device)) continue;
    const entry = nodes.get(raw.device);
    if (!inMainWorld(raw) && !inMainWorld(entry ?? {})) continue;
    const xyz = raw.xyz_cm ?? entry?.xyz_cm;
    if (!xyz) continue;
    const candidate = { ...candidates.get(raw.device), ...raw };
    candidates.set(raw.device, {
      ...candidate, id: raw.device, xyz_cm: raw.fields?.[`${raw.kind}_TriggerLocation`] ?? xyz,
      kind: entry?.kind ?? candidate.kind, source: entry?.source ?? candidate.source, links: [], state: 'unverified',
    });
  }
  for (const row of [...(hooks?.links ?? []), ...(fixed?.links ?? [])]) {
    // A departure stance can be metres from a return landing on the same platform.
    candidates.delete(row.device);
    const sliding = !!row.direction;
    const key = row.device + ':' + (row.direction ?? 'type3');
    const from = key + ':start', to = key + ':end';
    const state = row.evidence === 'pc_observed' ? 'observed' : 'geometry';
    const base = { kind: sliding ? 'SMFP' : 'SMHook', direction: row.direction, device: row.device, state };
    const link = { ...base, from, to, seconds: row.seconds, aim: row.geometry.aim_xyz_cm,
      client: row.observation?.client, ...(sliding
        ? { rail: row.geometry.rail_cm, source: 'navigation-spline-hooks.json' }
        : { target: row.geometry.configured_target_cm, offset: fixed.offset_cm, source: 'navigation-fixed-hooks.json' }) };
    const entry = { ...base, id: from, xyz_cm: row.trigger.feet_cm, surface: row.trigger.surface, links: [link] };
    markers.push(entry);
    allPoints.set(from, entry);
    allPoints.set(to, { ...base, id: to, xyz_cm: row.landing.feet_cm, surface: row.landing.surface });
  }
  markers.push(...candidates.values());
  for (const [id, marker] of candidates) allPoints.set(id, marker);
  return { markers, nodes: Object.fromEntries(allPoints), anchors: Object.fromEntries(anchored) };
}

try {
  execFileSync(process.env.GRAYBOX_PYTHON || 'python', [join(project, 'scripts/export-graybox.py'), join(source, 'collision-and-walk.sqlite3'), temp], { stdio: 'inherit' });
  await init();
  const { navMesh } = importNavMesh(new Uint8Array(readFileSync(join(source, 'walk-main.detour'))));
  const [positions, indices] = getNavMeshPositionsAndIndices(navMesh);
  navMesh.destroy();
  const [displayPositions, displayIndices] = weldPositions(positions, indices);
  const buildData = json(join(source, 'walk-main-build.json'));
  if (indices.length !== buildData.navmesh_triangles * 3) throw new Error('步行网格三角形数与烘焙记录不符');
  const collision = json(join(temp, 'collision.json'));
  if (collision.fastgeo && collision.fastgeo.sourceTriangles !== buildData.geometry.fastgeo?.triangles) {
    throw new Error('灰盒中的 FastGeo 版本与步行网格使用的碰撞版本不一致');
  }
  const reviewPath = join(source, 'generated-slab-review.json');
  const review = existsSync(reviewPath) ? json(reviewPath) : null;
  if (review && (buildData.geometry.fastgeo?.review_revision !== review.revision || collision.fastgeo?.reviewRevision !== review.revision)) {
    throw new Error('灰盒与步行网格未使用同一份碰撞体审核清单');
  }
  if (review?.layers) collision.bounds = buildData.geometry.bounds;
  const meshLookup = pack(Buffer.from(JSON.stringify({ parts: collision.parts, sources: collision.sources })));
  delete collision.parts;
  delete collision.sources;
  const packReviewLayer = (layer) => ({ count: layer.count, wires: pack(new Float32Array(layer.wire_positions)) });
  const reviewLayers = review?.layers ?? (review ? { slab: review } : {});
  const indexPath = join(source, 'navigation-index.json');
  const index = pc && existsSync(indexPath) ? json(indexPath) : null;
  const showVaults = pc && existsSync(join(source, 'navigation-vaults.json'));
  if (showVaults && !index?.mesh_revision) throw Error('Build the navigation index before displaying vaults');
  const vaults = showVaults ? readVaults(source, index.mesh_revision) : null;
  // The standalone graybox can be built before navigation_coverage.py.
  if (collision.destructibles?.sha256 !== buildData.geometry.destructibles?.sha256 ||
      (index && collision.destructibles?.sha256 !== index.destructibles?.sha256))
    throw Error('Destructible display data does not match this PC navigation revision');
  const version = index?.map_version ?? source.match(/pc-(\d+\.\d+\.\d+\.\d+)(?:[/\\]|$)/i)?.[1];
  const model = {
    vaults: vaults && pack(Buffer.from(JSON.stringify(vaults.crossings))),
    map: 'SP_OW_Main', sourceLabel: pc ? `PC ${version ?? '版本未标记'} 数据` : '安卓开服数据', collision, meshLookup,
    mesh_revision: index?.mesh_revision,
    collisionPositions: pack(readFileSync(join(temp, 'collision-vertices.bin'))),
    collisionIndices: pack(readFileSync(join(temp, 'collision-indices.bin'))),
    navPositions: pack(displayPositions), navIndices: pack(displayIndices),
    review: Object.fromEntries(Object.entries(reviewLayers).map(([key, layer]) => [key, packReviewLayer(layer)])),
    build: buildData, movement: movementData(index && readHookSurvey(source, index), index && readFixedSurvey(source, index)),
  };
  const { outputFiles } = await build({ entryPoints: [join(project, 'src/viewer.js')], bundle: true, format: 'iife',
    legalComments: 'inline', minify: true, target: 'es2022', write: false });
  const html = readFileSync(join(project, 'src/index.html'), 'utf8');
  const css = readFileSync(join(project, 'src/style.css'), 'utf8');
  const output = process.env.GRAYBOX_VIEWER_OUTPUT ? resolve(process.env.GRAYBOX_VIEWER_OUTPUT)
    : pc ? join(project, 'dist', 'pc') : join(project, 'dist');
  mkdirSync(output, { recursive: true });
  const escaped = JSON.stringify(model).replaceAll('<', '\\u003c');
  const page = html.replace('<!-- STYLE -->', () => `<style>${css}</style>`)
    .replace('<!-- MODEL -->', () => `<script type="application/json" id="model-data">${escaped}</script>`)
    .replace('<!-- VIEWER -->', () => `<script>${outputFiles[0].text.replaceAll('</script', '<\\/script')}</script>`);
  writeFileSync(join(output, 'index.html'), page);
  console.log(`${join(output, 'index.html')} — ${model.collision.triangles} collision triangles, ${indices.length / 3} walk triangles, ${model.movement.markers.length} device markers`);
} finally {
  if (dirname(resolve(temp)) === tempRoot) rmSync(temp, { recursive: true, force: true });
}
