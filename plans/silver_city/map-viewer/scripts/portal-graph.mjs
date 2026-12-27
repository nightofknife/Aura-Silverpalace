// Shared by the offline benchmark and the continuous planner.
export class Heap {
  entries = [];

  push(id, distance) {
    const entry = { id, distance };
    let i = this.entries.length;
    this.entries.push(entry);
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (this.entries[parent].distance <= distance) break;
      this.entries[i] = this.entries[parent];
      i = parent;
    }
    this.entries[i] = entry;
  }

  pop() {
    const first = this.entries[0];
    const last = this.entries.pop();
    if (this.entries.length === 0) return first;
    let i = 0;
    while (2 * i + 1 < this.entries.length) {
      let child = 2 * i + 1;
      if (child + 1 < this.entries.length && this.entries[child + 1].distance < this.entries[child].distance) child++;
      if (this.entries[child].distance >= last.distance) break;
      this.entries[i] = this.entries[child];
      i = child;
    }
    this.entries[i] = last;
    return first;
  }
}

export function partition(navMesh, cellTiles, walkSpeed) {
  const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
  const polys = [];
  const byRef = new Map();
  for (let index = 0; index < navMesh.getMaxTiles(); index++) {
    const tile = navMesh.getTile(index);
    const header = tile.header();
    if (!header) continue;
    const base = navMesh.getPolyRefBase(tile);
    const cell = `${Math.floor(header.x() / cellTiles)},${Math.floor(header.y() / cellTiles)}`;
    for (let i = 0; i < header.polyCount(); i++) {
      const polygon = tile.polys(i);
      if (polygon.getType() !== 0 || !polygon.flags()) continue;
      const ref = (base + i) >>> 0;
      const point = { x: 0, y: 0, z: 0 };
      const count = polygon.vertCount();
      for (let j = 0; j < count; j++) {
        const v = polygon.verts(j) * 3;
        point.x += tile.verts(v) / count;
        point.y += tile.verts(v + 1) / count;
        point.z += tile.verts(v + 2) / count;
      }
      const refs = [];
      for (let at = polygon.firstLink() >>> 0; at !== 0xffffffff;) {
        const link = tile.links(at);
        if (link.side() === 0xff || link.bmax() > link.bmin()) {
          refs.push({ ref: link.ref() >>> 0, side: link.edge(), low: link.side() === 0xff ? 0 : link.bmin() / 255,
            high: link.side() === 0xff ? 1 : link.bmax() / 255 });
        }
        at = link.next() >>> 0;
      }
      byRef.set(ref, polys.length);
      // Resolve these neighbour references after all polygon IDs are known.
      // Keep the same object layout on dense bakes (deleting a temporary
      // property here would put every polygon into dictionary mode in V8).
      polys.push({ ref, point, cell, tileIndex: index, polyIndex: i, outgoing: refs, incoming: [],
        portal: -1, region: null, local: -1 });
    }
  }
  const parent = Int32Array.from(polys, (_, i) => i);
  function root(i) {
    while (parent[i] !== i) {
      parent[i] = parent[parent[i]];
      i = parent[i];
    }
    return i;
  }
  for (const [from, polygon] of polys.entries()) {
    const refs = polygon.outgoing;
    polygon.outgoing = [];
    for (const { ref, side, low, high } of refs) {
      const to = byRef.get(ref);
      if (to === undefined || to === from) continue;
      const next = polys[to];
      const edge = { from, to, side, low, high, id: undefined, cost: Math.max(.001, dist(polygon.point, next.point) / walkSpeed), movement: null };
      polygon.outgoing.push(edge);
      next.incoming.push(edge);
      if (polygon.cell === next.cell) parent[root(from)] = root(to);
    }

  }
  const regions = new Map();
  for (const [id, polygon] of polys.entries()) {
    const group = root(id);
    if (!regions.has(group)) regions.set(group, { id: polys[group].ref, members: [], portals: [] });
    polygon.region = regions.get(group);
    polygon.local = polygon.region.members.length;
    polygon.region.members.push(id);
  }

  function localTree(goal, reversed = true, blocked = null) {
    const destination = polys[goal];
    const region = destination.region;
    const cost = new Float64Array(region.members.length).fill(Infinity);
    const next = new Int32Array(region.members.length).fill(-1);
    const work = new Heap();
    cost[destination.local] = 0;
    work.push(goal, 0);
    while (work.entries.length) {
      const { id, distance } = work.pop();
      const at = polys[id];
      if (cost[at.local] !== distance) continue;
      for (const edge of reversed ? at.incoming : at.outgoing) {
        const nextId = reversed ? edge.from : edge.to;
        const p = polys[nextId];
        if (edge.movement || p.region !== region || blocked?.has(edge.id)) continue;
        const proposal = distance + edge.cost;
        if (proposal >= cost[p.local]) continue;
        cost[p.local] = proposal;
        next[p.local] = id;
        work.push(nextId, proposal);
      }
    }
    return { cost, next };
  }

  return { polys, byRef, regions, localTree };
}
