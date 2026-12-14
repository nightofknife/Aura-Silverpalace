// Batch Oodle (Kraken) decompression bridge for tools/pak.
//
//   node oodle.mjs <manifest.json>
//
// manifest: { "input": path, "output": path,
//             "jobs": [ { "offset": n, "size": n, "raw": n } ] }
// Each job slices `size` bytes at `offset` from input, decompresses to `raw`
// bytes and appends the result to output in job order.
//
// result:   { "ok": true, "results": [ { "raw": n, "ok": bool, "error": str } ] }
import { readFileSync, writeFileSync } from 'node:fs';
import { decompress } from 'ooz-wasm';

const manifestPath = process.argv[2];
if (!manifestPath) {
  console.error('usage: node oodle.mjs <manifest.json>');
  process.exit(2);
}

const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
const input = readFileSync(manifest.input);
const chunks = [];
const results = [];

for (const job of manifest.jobs) {
  const slice = input.subarray(job.offset, job.offset + job.size);
  try {
    const out = decompress(slice, job.raw);
    if (out.byteLength !== job.raw) {
      throw new Error(`size ${out.byteLength} != ${job.raw}`);
    }
    chunks.push(Buffer.from(out));
    results.push({ raw: out.byteLength, ok: true, error: '' });
  } catch (error) {
    const zero = Buffer.alloc(job.raw);
    chunks.push(zero);
    results.push({ raw: 0, ok: false, error: String(error && error.message || error) });
  }
}

writeFileSync(manifest.output, Buffer.concat(chunks));
writeFileSync(manifestPath + '.result.json', JSON.stringify({ ok: true, results }));
