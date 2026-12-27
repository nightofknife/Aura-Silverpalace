// Detour connects neighbouring tile edges using their coarse endpoints.
// On stacked floors the actual detail boundaries can be metres apart.
// Run once on a private PC import, before partition() publishes any edge.
import { Raw } from 'recast-navigation';
const STEP_CM = 45,
  HEIGHT_CM = 192,
  HEIGHT_EPS_CM = 0.01;
const endLink = 0xffffffff,
  eps = 1e-7; // metres
function assert(ok, message) {
  if (!ok) throw Error('Detour seam audit: ' + message);
}
function interval(a, b, lo = 'lo', hi = 'hi') {
  return [Math.max(a[lo], b[lo]), Math.min(a[hi], b[hi])];
}
const order = (x, y) => (x <= y ? [x, y] : [y, x]);
function chain(tile, poly) {
  const result = [];
  for (let i = poly.firstLink() >>> 0; i !== endLink;) {
    assert(
      i < tile.header().maxLinkCount() && result.length < tile.header().maxLinkCount(),
      'invalid linked edge chain'
    );
    const l = tile.links(i);
    result.push({ i, to: l.ref() >>> 0, edge: l.edge(), side: l.side(), start: l.bmin(), end: l.bmax() });
    i = l.next() >>> 0;
  }
  return result;
}
function descriptor(mesh, ref) {
  const hit = mesh.getTileAndPolyByRef(ref),
    { tile, poly } = hit;
  assert(hit.success && poly.flags() && poly.getType() === 0, 'not an active walk polygon');
  const num = ref - (mesh.getPolyRefBase(tile) >>> 0);
  assert(num >= 0 && num < tile.header().polyCount(), 'invalid tile offset');
  const pts = [];
  for (let i = 0; i < poly.vertCount(); i++) pts.push([0, 1, 2].map((n) => tile.verts(poly.verts(i) * 3 + n)));
  const details = tile.detailMeshes(num);
  for (let i = 0; i < details.vertCount(); i++)
    pts.push([0, 1, 2].map((n) => tile.detailVerts((details.vertBase() + i) * 3 + n)));
  const boundary = [];
  for (let i = 0; i < details.triCount(); i++) {
    const start = (details.triBase() + i) * 4,
      flags = tile.detailTris(start + 3);
    for (let k = 0; k < 3; k++) {
      if (!((flags >> (2 * k)) & 1)) continue;
      const a = pts[tile.detailTris(start + k)],
        b = pts[tile.detailTris(start + ((k + 1) % 3))];
      boundary.push([a, b]);
    }
  }
  return { ref, tile, poly, pts, boundary, chain: chain(tile, poly) };
}
function edge(row, to) {
  const rows = row.chain.filter((l) => l.to === to && l.side !== 255);
  if (rows.length !== 1) return null;
  const link = rows[0];
  if (![0, 2, 4, 6].includes(link.side) || link.end <= link.start) return null;
  const axis = link.side === 0 || link.side === 4 ? 0 : 2,
    along = 2 - axis;
  const first = row.pts[link.edge],
    last = row.pts[(link.edge + 1) % row.poly.vertCount()];
  const level = first[axis],
    a = first[along],
    b = last[along];
  if (Math.abs(level - last[axis]) > eps || Math.abs(b - a) <= eps) return null;
  const [lo, hi] = order(a, b);
  const [clipLo, clipHi] = order(a + ((b - a) * link.start) / 255, a + ((b - a) * link.end) / 255);
  const segments = [];
  for (const [p, q] of row.boundary) {
    if (Math.max(Math.abs(p[axis] - level), Math.abs(q[axis] - level)) > eps) continue;
    const [l, r] = order(p[along], q[along]);
    if (Math.min(r, hi) - Math.max(l, lo) < eps) continue;
    const left = p[along] < q[along] ? p : q,
      right = left === p ? q : p;
    segments.push({ l, r, h0: left[1], h1: right[1] });
  }
  segments.sort((p, q) => p.l - q.l);
  if (!segments.length || Math.abs(segments[0].l - lo) > eps || Math.abs(segments.at(-1).r - hi) > eps)
    return null;
  for (let i = 1; i < segments.length; i++) {
    const prev = segments[i - 1],
      next = segments[i];
    if (Math.abs(prev.r - next.l) > eps || Math.abs(prev.h1 - next.h0) > eps) return null;
  }
  return { row, link, axis, along, level, lo, hi, clipLo, clipHi, segments };
}
const height = (seg, t) => seg.h0 + ((t - seg.l) / (seg.r - seg.l)) * (seg.h1 - seg.h0);
// A sign change admits a legal local crossing, even between two steep endpoints.
function extrema(a, b) {
  if (
    !a ||
    !b ||
    a.axis !== b.axis ||
    Math.abs(a.link.side - b.link.side) !== 4 ||
    Math.abs(a.level - b.level) > eps
  )
    return null;
  const [lo, hi] = interval(a, b),
    [clipLo, clipHi] = interval(a, b, 'clipLo', 'clipHi');
  if (hi - lo <= eps || clipHi - clipLo <= eps) return null;
  let last = lo,
    low = Infinity,
    high = -Infinity,
    pieces = 0;
  for (const s of a.segments)
    for (const t of b.segments) {
      const l = Math.max(lo, s.l, t.l),
        r = Math.min(hi, s.r, t.r);
      if (r - l <= eps) continue;
      if (Math.abs(l - last) > eps) return null;
      const x = height(s, l) - height(t, l),
        y = height(s, r) - height(t, r);
      low = Math.min(low, x, y);
      high = Math.max(high, x, y);
      pieces++;
      last = r;
    }
  if (!pieces || Math.abs(last - hi) > eps) return null;
  return {
    lo,
    hi,
    clipLo,
    clipHi,
    min: 100 * (low * high <= 0 ? 0 : Math.min(Math.abs(low), Math.abs(high))),
    max: 100 * Math.max(Math.abs(low), Math.abs(high)),
    pieces,
  };
}
function covered(spans, start, end, l, r) {
  let reached = start;
  for (const row of [...spans].sort((a, b) => a[l] - b[l])) {
    if (row[l] > reached + eps) break;
    reached = Math.max(reached, row[r]);
  }
  return reached >= end - eps;
}

// The immutable MSET v1 export provides a cheap index of border polygons.
// Every proposed neighbour and detail segment is rechecked through Detour.
// Unknown file layouts fall back to scanning every polygon through the API.
function borderIndex(bytes) {
  if (
    typeof bytes?.readUInt32LE !== 'function' || bytes.length < 40 ||
    bytes.readUInt32LE(0) !== 0x4d534554 || bytes.readUInt32LE(4) !== 1
  ) return null;
  const result = new Map();
  let pos = 40;
  for (let i = 0, n = bytes.readUInt32LE(8); i < n; i++) {
    if (pos + 108 > bytes.length) return null;
    const base = bytes.readUInt32LE(pos), header = pos + 8;
    pos = header + bytes.readUInt32LE(pos + 4);
    if (pos > bytes.length || bytes.readUInt32LE(header) !== 0x444e4156 ||
        bytes.readUInt32LE(header + 4) !== 7) return null;
    // Detour v7 stores a 100-byte tile header, float32 XYZ vertices,
    // then 32-byte dtPoly records with six 16-bit neighbour slots.
    const count = bytes.readUInt32LE(header + 24);
    const vertexCount = bytes.readUInt32LE(header + 28);
    const start = header + 100 + 12 * vertexCount;
    if (start + count*32 > pos || result.has(base)) return null;
    const border = [];
    for (let j = 0, p = start; j < count; j++, p += 32) {
      const vertices = bytes[p+30];
      if (vertices < 3 || vertices > 6) return null;
      for (let e = 0; e < vertices; e++) {
        if (bytes.readUInt16LE(p+16+2*e) & 0x8000) {
          border.push(j);
          break;
        }
      }
    }
    result.set(base, { count, border });
  }
  return pos === bytes.length ? result : null;
}

// A covered alternative must use the same polygon edge over a non-empty
// fraction of the opening. Exclude ordinary single portals and T-junctions.
function findCandidates(mesh, bytes) {
  const index = borderIndex(bytes);
  const overlap = new Set(),
    pairs = [];
  for (let i = 0; i < mesh.getMaxTiles(); i++) {
    const tile = mesh.getTile(i),
      header = tile.header();
    if (!header) continue;
    const base = mesh.getPolyRefBase(tile) >>> 0,
      n = header.polyCount();
    const item = index?.get(base);
    const borderList = item?.count === n ? item.border : null;
    for (let k = 0, length = borderList?.length ?? n; k < length; k++) {
      const j = borderList?.[k] ?? k;
      const node = tile.raw.get_polys(j);
      let border = false;
      for (let e = 0, length = node.get_vertCount(); e < length; e++) {
        if (node.get_neis(e) & 0x8000) {
          border = true;
          break;
        }
      }
      if (!border) continue;
      const ls = chain(tile, tile.polys(j)).filter((v) => v.side !== 255 && v.end > v.start);
      if (ls.length < 2) continue;
      const from = base + j;
      for (const a of ls) {
        if (!ls.some((b) => a.edge === b.edge && a.to !== b.to && a.start < b.end && a.end > b.start)) continue;
        if (overlap.has(a.to + '>' + from)) pairs.push([a.to, from]);
        else overlap.add(from + '>' + a.to);
      }
    }
  }
  return pairs;
}

// Only immutable observations are used during proof. Alternate partners
// are themselves near-level over the full shared interval.
function prove(mesh, candidates) {
  const cache = new Map();
  const desc = (ref) => {
    if (!cache.has(ref)) cache.set(ref, descriptor(mesh, ref));
    return cache.get(ref);
  };
  function alternatives(a, b, pair) {
    const spans = [];
    for (const link of a.row.chain) {
      if (link.to === b.row.ref || link.edge !== a.link.edge || link.side !== a.link.side) continue;
      const span = extrema(edge(a.row, link.to), edge(desc(link.to), a.row.ref));
      if (span && span.max <= STEP_CM + HEIGHT_EPS_CM && span.hi > pair.lo && span.lo < pair.hi)
        spans.push(span);
    }
    // Both the true open interval and the opening after quantizing link
    // bounds to bytes must be covered, potentially by several neighbours.
    return (
      covered(spans, pair.lo, pair.hi, 'lo', 'hi') &&
      covered(spans, pair.clipLo, pair.clipHi, 'clipLo', 'clipHi')
    );
  }
  const remove = [];
  for (const [ref, to] of candidates) {
    const a = edge(desc(ref), to),
      b = edge(desc(to), ref),
      pair = extrema(a, b);
    // Require more than an entire capsule of separation, not merely
    // a rise above the measured climb. Preserve any uncertain link.
    if (!pair || !(pair.min > HEIGHT_CM + HEIGHT_EPS_CM)) continue;
    if (alternatives(a, b, pair) && alternatives(b, a, pair)) remove.push([ref, to]);
  }
  return remove;
}
function verifyTile(tile) {
  const h = tile.header(),
    n = h.maxLinkCount();
  const seen = new Uint8Array(n);
  let used = 0,
    free = 0;
  for (let j = 0; j < h.polyCount(); j++) {
    const p = tile.polys(j);
    for (let k = p.firstLink() >>> 0; k !== endLink;) {
      assert(k < n && !seen[k], 'duplicate active link');
      seen[k] = 1;
      used++;
      const link = tile.links(k);
      assert(link.ref() && link.edge() < p.vertCount(), 'invalid active link');
      k = link.next() >>> 0;
    }
  }
  for (let k = tile.linksFreeList() >>> 0; k !== endLink;) {
    assert(k < n && !seen[k], 'free-list cycle or alias');
    seen[k] = 2;
    free++;
    k = tile.links(k).next() >>> 0;
  }
  assert(used + free === n, 'orphaned link slot');
  return { used, free };
}

// The public WebIDL types expose dtPoly.firstLink, dtLink.next and
// dtMeshTile.linksFreeList. Retain the order of every other neighbour.
// Never alter vertices, adjacency flags, references or serialized data.
function detach(tile, poly, targets) {
  const original = chain(tile, poly);
  const stay = original.filter((l) => !targets.has(l.to)),
    drop = original.filter((l) => targets.has(l.to));
  assert(
    stay.length > 0 && drop.length === targets.size && drop.every((l) => l.side !== 255),
    'unexpected seam candidates'
  );
  poly.raw.set_firstLink(stay[0].i);
  for (let i = 0; i < stay.length; i++) tile.links(stay[i].i).raw.set_next(stay[i + 1]?.i ?? endLink);
  for (const link of drop) {
    tile.links(link.i).raw.set_next(tile.linksFreeList());
    tile.raw.set_linksFreeList(link.i);
  }
  const after = chain(tile, poly);
  assert(
    after.length === stay.length && after.every((l, i) => l.i === stay[i].i && l.to === stay[i].to),
    'inconsistent Detour link removal'
  );
}

export function filterCrossFloorSeams(mesh, bytes) {
  // No address arithmetic or heap views. An incompatible binding must
  // fail the import before a partially filtered graph can be used.
  for (const [name, method] of [
    ['dtPoly', 'set_firstLink'],
    ['dtPoly', 'get_neis'],
    ['dtLink', 'set_next'],
    ['dtMeshTile', 'set_linksFreeList'],
  ]) {
    if (typeof Raw.Module?.[name]?.prototype?.[method] !== 'function')
      throw Error('Missing published Detour binding ' + name + '.' + method);
  }
  const candidates = findCandidates(mesh, bytes);
  const pairs = prove(mesh, candidates);
  const targets = new Map(),
    tiles = new Map();
  for (const [a, b] of pairs) {
    for (const [from, to] of [
      [a, b],
      [b, a],
    ]) {
      if (!targets.has(from)) targets.set(from, new Set());
      targets.get(from).add(to);
    }
  }
  for (const [ref, remove] of targets) {
    const { tile, poly } = mesh.getTileAndPolyByRef(ref);
    const key = mesh.getPolyRefBase(tile);
    if (!tiles.has(key)) tiles.set(key, { tile, before: verifyTile(tile), count: 0 });
    detach(tile, poly, remove);
    tiles.get(key).count += remove.size;
  }
  for (const { tile, before, count } of tiles.values()) {
    const after = verifyTile(tile);
    assert(
      before.used - after.used === count && after.free - before.free === count,
      'Detour free link count mismatch'
    );
  }
  return { candidate_pairs: candidates.length, removed_pairs: pairs.length, modified_tiles: tiles.size };
}
