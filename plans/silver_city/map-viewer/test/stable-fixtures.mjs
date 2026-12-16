import { init } from 'recast-navigation';
import { buildCheckedTiles } from '../scripts/recast-tiles.mjs';
import { WalkMesh } from '../scripts/navigation-mesh.mjs';
import { NavigationPlanner } from '../scripts/navigation-planner.mjs';
await init();

// Two rounded islands alternate from opposite sides of a broad street.
// Short horizontal strips make the concave boundary explicit to Recast.
function roundedStreet() {
  const rectangles = [];
  for (let i = 0; i < 250; i++) {
    const y = i / 5, mid = y + .1;
    const left = mid <= 17 ? 4 : mid < 21 ? Math.sqrt(16-(mid-17)**2) : 0;
    if (mid > 9 && mid < 18) {
      rectangles.push([left,y,16-Math.sqrt(4.5**2-(mid-13.5)**2),y+.2]);
    } else if (mid > 27 && mid < 37) {
      rectangles.push([32+Math.sqrt(25-(mid-32)**2),y,46,y+.2]);
    } else if (mid >= 37 && mid < 41) {
      const w = Math.sqrt(16-(mid-37)**2);
      rectangles.push([0,y,21-w,y+.2], [21+w,y,46,y+.2]);
    } else rectangles.push([left,y,46,y+.2]);
  }
  return rectangles;
}

// Rectangles in world XY metres, optional floor height. The walkable strips
// meet at seams so both alternative corridors and internal tile joins matter.
export const cases = {
  rounded: { from: [40,4.4], to: [7,45], rectangles: roundedStreet() },
  bends: { from: [47, 3], to: [5, 45], rectangles: [
    [10,0,50,10], [10,10,20,19], [10,19,50,27], [40,27,50,41], [3,41,50,51],
  ] },
  fork: { from: [4,6], to: [42,6], rectangles: [
    [0,0,46,3], [0,3,8,18], [38,3,46,18], [0,18,46,28],
  ] },
  nearWall: { from: [2,1], to: [48,1], rectangles: [[0,0,50,10]] },
  narrow: { from: [2,1.2], to: [22,1.2], rectangles: [[0,0,24,2.5]] },
  bridge: { from: [2,1], to: [48,1], rectangles: [[0,0,50,10], [0,0,50,2,6], [0,5,50,10,6]] },
};

export function scene(spec, tileSize = 48) {
  const vertices = [], indices = [];
  for (const [x,y,u,v,h=0] of spec.rectangles) {
    const i = vertices.length / 3;
    vertices.push(x,h,-v, x,h,-y, u,h,-y, u,h,-v);
    indices.push(i,i+1,i+2, i,i+2,i+3);
  }
  const mesh = buildCheckedTiles(vertices, indices, { cs: .2, ch: .1, tileSize,
    walkableRadius: 2, walkableHeight: 15, walkableClimb: 3, minRegionArea: 2, mergeRegionArea: 4 }).mesh;
  const world = new WalkMesh(mesh, { nodes: [], links: [] }, { map_id: 'test', map_version: 'synthetic' }, 2);
  const nav = new NavigationPlanner(world);
  const pt = ([x,y,h=0]) => [100*x, 100*y, 100*h];
  const req = { feet_cm: pt(spec.from), goal_cm: pt(spec.to), grounded: true };
  return { world, nav, req };
}
