// Export the exact V9 mesh used by the guide, including on a clean checkout.
import { readFileSync, writeFileSync } from 'node:fs';
import { gunzipSync } from 'node:zlib';
import { getNavMeshPositionsAndIndices, importNavMesh, init } from 'recast-navigation';

const [file, folder] = process.argv.slice(2);
const data = readFileSync(file);
await init();
const { navMesh } = importNavMesh(file.endsWith('.gz') ? gunzipSync(data) : data);
const [positions, indices] = getNavMeshPositionsAndIndices(navMesh);
navMesh.destroy();
writeFileSync(folder + '/vertices', Float32Array.from(positions));
writeFileSync(folder + '/faces', Uint32Array.from(indices));
