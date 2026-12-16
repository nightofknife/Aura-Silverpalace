// Single-file offline bundle. Keep the original map viewer and its dist intact.
import { build } from 'esbuild';
import { readFileSync, writeFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';

const [root, modelFile, out] = process.argv.slice(2);
const here = dirname(fileURLToPath(import.meta.url)),
  src = join(here, '../src');
const baked = join(root, '.work/recast');
const model = JSON.parse(readFileSync(modelFile));
const info = JSON.parse(readFileSync(join(root, 'walk-main-build.json')));
const index = JSON.parse(readFileSync(join(root, 'navigation-index.json')));
if (index.mesh_revision !== model.map.mesh_revision || index.collision_triangles !== info.geometry.triangles)
  throw Error('World build mismatch');
const blocks = {};
function block(key, bytes) {
  blocks[key] = gzipSync(bytes, { level: 3 }).toString('base64');
}
block('toc', readFileSync(join(root, 'walk-main.detour')));
block('model', readFileSync(modelFile));
const points = readFileSync(join(baked, 'positions.f32'));
const tris = readFileSync(join(baked, 'triangle-indices.u32'));
if (points.length !== info.geometry.vertices * 12 || tris.length !== index.collision_triangles * 12)
  throw Error('Collision geometry size');
block('positions', points);
block('indices', tris);
const { outputFiles } = await build({
  entryPoints: [join(src, 'motion-world.js')],
  bundle: true,
  write: false,
  minify: true,
  format: 'iife',
  target: 'es2022',
  legalComments: 'inline',
});
const template = readFileSync(join(src, 'motion-world.html'), 'utf8');
const html = template
  .replace('/*STYLE*/', () => readFileSync(join(src, 'motion-world.css'), 'utf8'))
  .replace('/*BLOCKS*/', () => JSON.stringify(blocks))
  .replace('/*APP*/', () => outputFiles[0].text.replaceAll('</script', '<\\/script'));
writeFileSync(out, html);
console.log('Wrote', Math.round(Buffer.byteLength(html) / 1024 / 1024), 'MiB', index.mesh_revision);
