// At PC world coordinates a float32 position can move to the other side
// of a shared edge on conversion to metres. This tolerance is only for
// proving ownership of the start point. Never move the chord or widen a gate.
const EDGE_CM = 0.02;

function insidePortal(mesh, from, to, point) {
  return mesh.polys[from].outgoing.some((edge) => {
    if (edge.to !== to) return false;
    const [a, b] = mesh.portal(edge).endpoints_cm;
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const x = point.x * 100 - a[0], y = -point.z * 100 - a[1];
    const length = Math.hypot(dx, dy);
    const along = (dx * x + dy * y) / length;
    return along > EDGE_CM && along < length - EDGE_CM && Math.abs(dx * y - dy * x) <= EDGE_CM * length;
  });
}

function samePoint(a, b) {
  return 100 * Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z) <= EDGE_CM;
}

// moveAlongSurface may slide along a wall, so its list of neighbours alone
// cannot prove the straight line is legal. Intersect every subsequent gate
// in order, inside both clipped spans, and check the detail floors agree.
function crossing(mesh, before, after, start, end, previous) {
  const from = mesh.byRef.get(before), to = mesh.byRef.get(after);
  if (from === undefined || to === undefined) return null;
  for (const edge of mesh.polys[from].outgoing) {
    if (edge.to !== to) continue;
    const [a, b] = mesh.portal(edge).endpoints_cm;
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const side = (p) => (p.x * 100 - a[0]) * dy - (-p.z * 100 - a[1]) * dx;
    const f = side(start), t = f / (f - side(end));
    if (!(t > previous && t < 1)) continue;
    const p = {
      x: start.x + (end.x - start.x) * t,
      y: start.y + (end.y - start.y) * t,
      z: start.z + (end.z - start.z) * t,
    };
    if (!insidePortal(mesh, from, to, p) || !insidePortal(mesh, to, from, p)) continue;
    const u = mesh.query.closestPointOnPoly(before, p), v = mesh.query.closestPointOnPoly(after, p);
    if (u.success && v.success && samePoint(u.closestPoint, v.closestPoint) &&
        100 * Math.hypot(u.closestPoint.x - p.x, u.closestPoint.z - p.z) <= EDGE_CM &&
        100 * Math.hypot(v.closestPoint.x - p.x, v.closestPoint.z - p.z) <= EDGE_CM) return t;
  }
  return null;
}

// The caller already checked directed closures for every visited face.
// A zero-length hit without a normal can mean that Detour could not clip
// the initial polygon. Recheck the exact forward chord from its neighbour
// only if the same ordered sequence of open portals can be proven again.
export function clearWalkChord(mesh, ref, start, end, visited) {
  const query = mesh.query;
  const ray = query.raycast(ref, start, end);
  if (!ray.success) return false;
  if (ray.t >= 0.9999) return true;
  const n = ray.hitNormal;
  if (ray.t !== 0 || !n || n.x !== 0 || n.y !== 0 || n.z !== 0 ||
      visited.length < 2 || visited.length >= 32 || visited[0] !== ref ||
      new Set(visited).size !== visited.length) return false;

  const next = visited[1], from = mesh.byRef.get(ref), to = mesh.byRef.get(next);
  if (from === undefined || to === undefined ||
      !insidePortal(mesh, from, to, start) || !insidePortal(mesh, to, from, start)) return false;

  // Detail heights need not follow the straight interpolation of portal Z.
  const a = query.closestPointOnPoly(ref, start), b = query.closestPointOnPoly(next, start);
  if (!a.success || !b.success || !samePoint(a.closestPoint, start) || !samePoint(b.closestPoint, start) ||
      !samePoint(a.closestPoint, b.closestPoint)) return false;
  let last = 0;
  for (let i = 2; i < visited.length; i++) {
    last = crossing(mesh, visited[i - 1], visited[i], start, end, last);
    if (last === null) return false;
  }
  const goal = query.closestPointOnPoly(visited.at(-1), end);
  if (!goal.success || !goal.isPointOverPoly) return false;
  const retry = query.raycast(next, start, end);
  if (!retry.success || !(retry.t >= 1)) return false;
  const step = query.moveAlongSurface(next, start, end, { maxVisitedSize: visited.length });
  return step.success && step.visited.length === visited.length - 1 &&
    step.visited.every((face, i) => face === visited[i + 1]) &&
    100 * Math.hypot(step.resultPosition.x - end.x, step.resultPosition.z - end.z) <= EDGE_CM;
}
