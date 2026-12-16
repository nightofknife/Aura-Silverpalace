import * as THREE from 'three';
import { LineSegmentsBVH, acceleratedRaycast } from 'three-mesh-bvh';

export const names = { planter: '花坛', pot: '花盆', fence: '围栏', wall: '墙体', other: '其他碰撞' };
export const profile = row => row.profile === 'over' ? '越过障碍' : '上下台面';
export const color = '#ff829d';
const view = ([x, y, z]) => new THREE.Vector3(x / 100, z / 100, -y / 100);
export function midpoint(row) {
  const center = view(row.a.feet_cm).lerp(view(row.b.feet_cm), .5);
  center.y = row.crest_z_cm / 100 + .24;
  return center;
}

// A schematic arch, deliberately independent of any assumed jump duration or trajectory.
function arch(row) {
  const a = view(row.a.feet_cm), b = view(row.b.feet_cm);
  a.y += .08;
  b.y += .08;
  const left = a.clone().lerp(b, .24), right = a.clone().lerp(b, .76);
  left.y = right.y = row.crest_z_cm / 100 + .18;
  return [a, left, midpoint(row), right, b];
}

export class VaultLines {
  constructor(scene) {
    this.lines = new THREE.LineSegments(new THREE.BufferGeometry(),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: .94, depthWrite: false }));
    this.lines.renderOrder = 6;
    this.lines.raycast = acceleratedRaycast;
    this.lines.visible = false;
    scene.add(this.lines);
  }

  set(rows, visible) {
    this.lines.visible = visible && rows.length > 0;
    if (!this.lines.visible || rows === this.rows) return;
    this.rows = rows;
    const data = new Float32Array(rows.length * 24);
    let at = 0;
    for (const row of rows) {
      const path = arch(row);
      for (let i = 1; i < path.length; i++) {
        path[i - 1].toArray(data, at);
        path[i].toArray(data, at + 3);
        at += 6;
      }
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(data, 3));
    geo.boundsTree = new LineSegmentsBVH(geo, { indirect: true });
    this.lines.geometry.dispose();
    this.lines.geometry = geo;
  }

  pick(ray, distance, collision) {
    if (!this.lines.visible) return;
    ray.params.Line.threshold = THREE.MathUtils.clamp(distance * .005, .05, .6);
    const hit = ray.intersectObject(this.lines, false)[0];
    if (!hit || (collision && hit.distance > collision.distance + .16)) return;
    const row = this.rows[Math.floor(hit.index / 8)];
    return { type: 'vault', row, position: midpoint(row) };
  }
}

export function highlight(group, row) {
  const path = arch(row);
  const curve = new THREE.CatmullRomCurve3(path);
  const line = new THREE.Mesh(new THREE.TubeGeometry(curve, 28, .035, 6, false),
    new THREE.MeshBasicMaterial({ color: '#ff99b4', depthTest: false, transparent: true }));
  line.renderOrder = 10;
  group.add(line);
  for (const [point, tint] of [[path[0], '#ffda76'], [path.at(-1), '#71effe']]) {
    const pin = new THREE.Mesh(new THREE.SphereGeometry(.105, 12, 8),
      new THREE.MeshBasicMaterial({ color: tint, depthTest: false, transparent: true }));
    pin.position.copy(point);
    pin.renderOrder = 11;
    group.add(pin);
  }
}

export function drawPlan(map, rows, selected) {
  const { ctx, width, height } = map;
  const segment = row => {
    const a = map.project(view(row.a.feet_cm)), b = map.project(view(row.b.feet_cm));
    if (Math.max(a[0], b[0]) < 0 || Math.min(a[0], b[0]) > width ||
        Math.max(a[1], b[1]) < 0 || Math.min(a[1], b[1]) > height) return;
    ctx.moveTo(...a);
    ctx.lineTo(...b);
  };
  ctx.strokeStyle = color;
  ctx.beginPath();
  for (const row of rows) segment(row);
  ctx.stroke();
  if (selected) {
    ctx.lineWidth = 4;
    ctx.beginPath();
    segment(selected);
    ctx.stroke();
    ctx.lineWidth = 1;
  }
}

export function pickPlan(map, rows, px, py) {
  let picked, best = 36;
  for (const row of rows) {
    const [x, y] = map.project(view(row.a.feet_cm)), [u, v] = map.project(view(row.b.feet_cm));
    const t = THREE.MathUtils.clamp(((px - x) * (u - x) + (py - y) * (v - y)) /
      ((u - x) ** 2 + (v - y) ** 2), 0, 1);
    const d = (px - x - t * (u - x)) ** 2 + (py - y - t * (v - y)) ** 2;
    if (d < best) { picked = row; best = d; }
  }
  if (picked) return { type: 'vault', row: picked, position: midpoint(picked) };
}
