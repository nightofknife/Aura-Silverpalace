// Recast rasterizes triangle shells. Terrain inside a wide, tall solid can
// otherwise survive as a separate walkable island. Slice each known convex
// primitive independently. These extra downward faces never enter raycasts,
// the viewer's source mesh or the vault survey.
// Each destructible primitive has private stage vertices. Operate on the
// in-memory bake copy only. A low cap near the climb limit can quantize to
// a stair and be promoted by Recast's low-hanging obstacle filter. Reserve
// three height cells for quantization, a recessed base and one blocking cell.
export function reserveLowProps(vertices, indices, ranges, props, { ch, walkableClimb }) {
  const minHeight = ch * (walkableClimb + 3);
  if (!(minHeight > 0) || ranges.length % 2) throw Error('Invalid prop height reserve');
  let cursor = 0, lifted = 0, maxLift = 0;
  while (cursor < ranges.length && ranges[cursor] < props[0]?.first_triangle) cursor += 2;
  for (const prop of props) {
    if (ranges[cursor] !== prop.first_triangle) throw Error('Missing destructible primitive');
    for (let part = 0; part < prop.primitives.length; part++) {
      const first = ranges[cursor++], end = ranges[cursor++];
      if (!(first < end && end <= prop.end_triangle)) throw Error('Invalid destructible primitive');
      const ids = new Set(indices.subarray(3*first, 3*end));
      let lo = Infinity, hi = -Infinity;
      for (const id of ids) {
        const y = vertices[3*id+1];
        lo = Math.min(lo, y);
        hi = Math.max(hi, y);
      }
      const height = hi-lo;
      if (!(height > 0)) throw Error('Degenerate destructible solid');
      if (height >= minHeight) continue;
      for (const id of ids) {
        const y = 3*id+1;
        vertices[y] = lo + (vertices[y]-lo)*minHeight/height;
      }
      maxLift = Math.max(maxLift, minHeight-height);
      lifted++;
    }
    if (ranges[cursor-1] !== prop.end_triangle) throw Error('Incomplete destructible primitive range');
  }
  return { lifted, min_height_m: minHeight, max_lift_m: maxLift };
}

function turn(a, b, c) {
  return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]);
}

function section(vertices, indices, start, end, y) {
  const points = [];
  for (let i = start; i < end; i += 3) {
    let a = 3*indices[i+2];
    for (let k = 0; k < 3; k++) {
      const b = 3*indices[i+k];
      const ya = vertices[a+1], yb = vertices[b+1];
      if ((ya < y) !== (yb < y)) {
        const t = (y - ya) / (yb - ya);
        const x = vertices[a] + t*(vertices[b]-vertices[a]);
        const z = vertices[a+2] + t*(vertices[b+2]-vertices[a+2]);
        points.push([Math.fround(x), Math.fround(z)]);
      }
      a = b;
    }
  }
  // Monotone chain in XZ. Positive winding in XZ is downward in Recast.
  points.sort((a, b) => a[0]-b[0] || a[1]-b[1]);
  const hull = [];
  for (const p of points) {
    while (hull.length >= 2 && turn(hull.at(-2), hull.at(-1), p) <= 0) hull.pop();
    hull.push(p);
  }
  const lower = hull.length;
  for (let i = points.length - 2; i >= 0; i--) {
    const p = points[i];
    while (hull.length > lower && turn(hull.at(-2), hull.at(-1), p) <= 0) hull.pop();
    hull.push(p);
  }
  hull.pop();
  return hull;
}

function expand(buffer, required) {
  if (buffer.length >= required) return buffer;
  const copy = new buffer.constructor(Math.max(4096, required, Math.ceil(buffer.length * 1.35)));
  copy.set(buffer);
  return copy;
}

export function fillConvexSolids(vertices, indices, ranges, { ch, walkableHeight }) {
  const gap = ch * (walkableHeight - 2);
  if (!(gap > 0) || ranges.length % 2 !== 0) throw Error('Invalid solid-fill parameters');
  let xyz = vertices, faces = indices, nv = xyz.length, nf = faces.length;
  let previous = 0, filled = 0, slices = 0;
  for (let i = 0; i < ranges.length; i += 2) {
    const start = 3*ranges[i], end = 3*ranges[i+1];
    if (start < previous || end <= start || end > indices.length) throw Error('Bad primitive face range');
    previous = end;
    let lo = Infinity, hi = -Infinity;
    for (let j = start; j < end; j++) {
      const y = vertices[3*indices[j]+1];
      lo = Math.min(lo, y);
      hi = Math.max(hi, y);
    }
    if (hi-lo <= gap) continue;
    const n = Math.ceil((hi-lo)/gap);
    const before = nf;
    for (let j = 1; j < n; j++) {
      const y = Math.fround(lo+(hi-lo)*j/n);
      const hull = section(vertices, indices, start, end, y);
      if (hull.length < 3) continue;
      const first = nv / 3;
      xyz = expand(xyz, nv + 3*hull.length);
      faces = expand(faces, nf + 3*(hull.length-2));
      for (const [x, z] of hull) {
        xyz[nv++] = x; xyz[nv++] = y; xyz[nv++] = z;
      }
      for (let t = 2; t < hull.length; t++) {
        faces[nf++] = first; faces[nf++] = first+t-1; faces[nf++] = first+t;
      }
      slices++;
    }
    if (nf > before) filled++;
  }
  return { vertices: xyz.subarray(0, nv), indices: faces.subarray(0, nf),
    audit: { gap_m: gap, filled, slices, added_faces: (nf-indices.length)/3 } };
}
