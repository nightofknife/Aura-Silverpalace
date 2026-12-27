// Cheap PC walking estimate used only to allocate simulation slots. The
// controller owns gait, steering and stopping. Never publish this as an ETA.
import { at, norm } from './navigation-clearance.mjs';
import { azimuth, sprint, turn } from './navigation-time-search.mjs';

// cm, seconds, degrees. Measured PC turn rate and straight speed bands from
// pc_gaits.py. Room includes one input interval at the higher speed.
const turnRate = 100;
const run = 450, walk = 150;
const sprintToRun = 160, sprintToWalk = 190;
const spacing = 100;

// Resample in horizontal distance. Otherwise adding vertices to the exact
// same straight changes its apparent speed, especially at a curve join.
export function walkingSeconds(line, yaw) {
  const { kept, length } = line;
  if (length < .1) return 0;
  const count = Math.max(1, Math.ceil(length / spacing));
  const step = length / count;
  const bands = new Float64Array(count).fill(sprint);
  let index = 1, cursor = 0, previous = kept[0].p, heading;
  let seconds = 0;
  for (let i = 0; i < count; i++) {
    const station = (i + 1) * step;
    let a = kept[index - 1].p, b = kept[index].p, d = norm(a, b);
    while (index < kept.length - 1 && cursor + d < station) {
      cursor += d;
      a = b;
      b = kept[++index].p;
      d = norm(a, b);
    }
    const t = d > 0 ? Math.min(1, (station - cursor) / d) : 1;
    const p = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
    const angle = azimuth(previous, p);
    if (i === 0) {
      // Ignore heading changes achievable during the initial forward stride.
      seconds += Math.max(0, turn(yaw, angle) / turnRate - step / sprint);
    } else {
      const rotation = turn(heading, angle) / turnRate;
      if (rotation > step / sprint) {
        const band = rotation > step / run ? walk : run;
        const room = band === walk ? sprintToWalk : sprintToRun;
        // Merge overlapping braking windows instead of charging each corner
        // separately. Extremely sharp corners also require time to pivot.
        for (let k = Math.max(0, i - Math.ceil(room / step)); k <= i; k++) {
          bands[k] = Math.min(bands[k], band);
        }
        seconds += Math.max(0, rotation - step / walk);
      }
    }
    heading = angle;
    previous = p;
  }
  for (let i = 0; i < count; i++) {
    seconds += step / bands[i];
    if (i && bands[i] !== bands[i - 1]) seconds += .05;
  }
  return seconds;
}

// The lane field is three-dimensional. On a long chord the detail floor can
// diverge from linear Z enough to look like a different road or overpass.
// Reuse the checked height rows for finalists, without more mesh queries.
export function profileRoadCost(line, roads) {
  if (!roads || !line.heights) return line.metrics.road_cost_cm ?? 0;
  if (line.profileRoad !== undefined) return line.profileRoad;
  const points = [line.kept[0].p];
  for (const [i, row] of line.heights.entries()) {
    const a = line.kept[i].p, b = line.kept[i + 1].p;
    for (let k = 1; k < row.length; k++) {
      const p = at(a, b, k / (row.length - 1));
      p[2] = row[k];
      points.push(p);
    }
  }
  line.profileRoad = roads.measure(points).road_cost_cm;
  return line.profileRoad;
}

export function screenCost(line, yaw) {
  const { minimum_margin_cm: gap, terrain_cost_cm: terrain = 0, road_cost_cm: road = 0 } = line.metrics;
  const seconds = walkingSeconds(line, yaw);
  // Apply the same units as the final ranking, conservatively allowing for
  // drift between commands. This estimate never overrides a failed sweep.
  return seconds + (terrain + (line.profileRoad ?? road)) / sprint +
    8 * Math.max(0, 1 - (gap - sprint / 60) / 48) ** 2;
}

// Preserve at least one unmodified competitor. Simulate the two strongest
// different approaches to a bend, deferring dominated or duplicate paths.
export function screenWalks(pool, yaw, cap, prepare, roads = null) {
  const costs = new Map(pool.map(g => [g, screenCost(g, yaw)]));
  const sorted = [...pool].sort((a, b) => costs.get(a) - costs.get(b));
  const first = [], tested = new Set();
  const take = line => {
    if (tested.has(line) || first.length >= cap) return false;
    tested.add(line);
    if (!prepare(line)) return false;
    if (roads) {
      profileRoadCost(line, roads);
      costs.set(line, screenCost(line, yaw));
    }
    first.push(line);
    return true;
  };
  sorted.filter(g => !g.curve).some(take);
  if (first.length === 1 && first[0].source === 'direct' && first[0].metrics.minimum_margin_cm > 65 &&
      !first[0].metrics.terrain_cost_cm && !(first[0].profileRoad ?? first[0].metrics.road_cost_cm)) return first;
  const curves = sorted.filter(g => g.curve);
  curves.some(take);
  // Never let two seemingly fast wall grazes displace a route with a
  // full tick of nominal margin before the real actor is run.
  if (first.length && first.every(g => g.metrics.minimum_margin_cm < sprint / 60))
    sorted.filter(g => g.metrics.minimum_margin_cm >= sprint / 60).some(take);
  const best = first.length ? Math.min(...first.map(g => costs.get(g))) : Infinity;
  const room = Math.max(1, best * .08);
  for (const option of sorted) {
    if (tested.has(option)) continue;
    if (first.length >= Math.min(3, cap)) break;
    if (first.length >= 2 && costs.get(option) > best + room) break;
    if (first.length >= 2 && first.some(g => g.ids === option.ids && !!g.curve === !!option.curve)) continue;
    take(option);
  }
  return first;
}
