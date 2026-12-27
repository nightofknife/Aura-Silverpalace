// Oriented contact intervals use the near side of the actual PC capsule.
// Coordinates are the player's feet in world cm. No second radius expansion.
export function contactLines(survey, checks) {
  const { radius, threshold, height, step } = survey.settings;
  const open = checks.filter((c) =>
    c.decisions.some((d) => d.status === 'accepted' || d.status === 'short_unconfirmed')
  );
  const lines = [];
  for (const edge of survey.records) {
    const [x, y, z] = edge.anchor,
      [nx, ny] = edge.normal;
    for (const p of edge.proposals) {
      if (!open.some((a) => a.face === edge.face && a.physical_span[0] === p.lo && a.physical_span[1] === p.hi))
        continue;
      // Intervals stop on the tall side of the surveyed threshold. Preserve
      // the physical end at a real corner. A bisection is accurate to .025 cm.
      const lo = p.lo + (edge.context.some(([k, , b]) => k === 'walk' && Math.abs(b - p.lo) < 0.03) ? 0.03 : 0);
      const hi = p.hi - (edge.context.some(([k, a]) => k === 'walk' && Math.abs(a - p.hi) < 0.03) ? 0.03 : 0);
      const start = [x - nx * radius - ny * lo, y - ny * radius + nx * lo, z + edge.slope * lo];
      const length = hi - lo;
      if (
        lines.some(
          (l) =>
            Math.hypot(...l.start_cm.map((c, i) => c - start[i])) < 0.5 &&
            Math.abs(l.length_cm - length) < 0.5 &&
            l.normal[0] * nx + l.normal[1] * ny > 0.99999
        )
      )
        continue;
      lines.push({
        start_cm: start,
        normal: edge.normal,
        length_cm: length,
        slope: edge.slope,
        rise_range_cm: [p.hMin, p.hMax],
        face: edge.face,
      });
    }
  }
  return {
    schema: 'silver_step_contacts.v1',
    radius_cm: radius,
    height_cm: height,
    step_cm: threshold,
    cell_height_cm: step,
    lines,
  };
}

const vector = (p, n) => Array.isArray(p) && p.length === n && p.every(Number.isFinite);
const hash = (v) => typeof v === 'string' && /^[0-9a-f]{64}$/.test(v);
export function checkedContacts(data, step) {
  if (data === undefined) return null;
  if (
    data?.schema !== 'silver_step_contacts.v1' ||
    step !== 45 ||
    data.step_cm !== step ||
    data.radius_cm !== 42 ||
    data.height_cm !== 192 ||
    data.cell_height_cm !== 3 ||
    !hash(data.stage_sha256) ||
    !hash(data.base_detour_sha256) ||
    !hash(data.barriers_sha256) ||
    !Array.isArray(data.lines)
  )
    throw Error('Incompatible step contact survey');
  for (const row of data.lines) {
    if (
      !vector(row?.start_cm, 3) ||
      !vector(row.normal, 2) ||
      Math.abs(Math.hypot(...row.normal) - 1) > 1e-5 ||
      !Number.isFinite(row.length_cm) ||
      row.length_cm <= 0 ||
      !Number.isFinite(row.slope) ||
      !Number.isSafeInteger(row.face) ||
      row.face < 0 ||
      !vector(row.rise_range_cm, 2) ||
      row.rise_range_cm[0] <= step ||
      row.rise_range_cm[0] > row.rise_range_cm[1] ||
      row.rise_range_cm[1] > step + data.cell_height_cm
    )
      throw Error('Invalid step contact interval');
  }
  return data.lines;
}

// Only an inward crossing from the lower floor can hit the riser. Parallel,
// outward and endpoint-only touches remain legal, including an escape from contact.
export function firstStepContact(lines, a, b, history = []) {
  if (!lines?.length) return null;
  const dx = b[0] - a[0],
    dy = b[1] - a[1],
    dz = b[2] - a[2];
  let first = Infinity,
    hit = null;
  for (const line of lines) {
    const [nx, ny] = line.normal;
    const du = nx * dx + ny * dy;
    if (du <= 1e-6) continue;
    const ax = a[0] - line.start_cm[0],
      ay = a[1] - line.start_cm[1],
      u = nx * ax + ny * ay;
    if (u > 1e-5 || u + du <= 1e-5) continue;
    const f = Math.max(0, -u / du);
    if (f >= first) continue;
    const s = nx * (ay + f * dy) - ny * (ax + f * dx);
    if (s < -0.0001 || s > line.length_cm + 0.0001) continue;
    // At corners, overlapping Z bands must not close an adjacent upper tread.
    // A smooth profile may already be rising, so also check the incoming floor.
    const [hMin, hMax] = line.rise_range_cm,
      cap = line.start_cm[2] + s * line.slope;
    const lower = (g) => g >= Math.max(hMin * 0.5, hMin - 40) && g <= hMax + 40;
    if (!lower(cap - a[2] - f * dz) && !(dx * dx + dy * dy <= 80 * 80 && lower(cap - a[2]))) {
      // A rounded detail mesh can start to lift the feet before physical contact.
      // Use only contiguous inward samples on this walk, never an earlier route.
      let last = u,
        confirmed = false;
      for (let i = history.length - 1; i >= 0; --i) {
        const p = history[i][1];
        const depth = (p[0] - line.start_cm[0]) * nx + (p[1] - line.start_cm[1]) * ny;
        if (depth > last + 0.001 || depth < -84.01) break;
        if (depth < u - 0.001 && lower(cap - p[2])) {
          confirmed = true;
          break;
        }
        last = depth;
      }
      if (!confirmed) continue;
    }
    first = f;
    hit = { face: line.face, fraction: f, station_cm: s };
  }
  return hit;
}
