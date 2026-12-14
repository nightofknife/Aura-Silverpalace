import { readFileSync, writeFileSync } from 'node:fs';
import { init, importNavMesh, getNavMeshPositionsAndIndices, NavMeshQuery } from 'recast-navigation';


const root = process.env.GRAYBOX_NAV_SOURCE;
const metaPath = `${root}/walk-main-build.json`;
const meta = JSON.parse(readFileSync(metaPath, 'utf8'));
const review = JSON.parse(readFileSync(`${root}/generated-slab-review.json`, 'utf8'));
if (meta.geometry.fastgeo.review_revision !== review.revision) throw Error('Wrong slab exclusion revision');

await init();
const { navMesh } = importNavMesh(new Uint8Array(readFileSync(`${root}/walk-main.detour`)));
const query = new NavMeshQuery(navMesh);
const [pos, index] = getNavMeshPositionsAndIndices(navMesh);
const histogram = { below_5: 0, '5_to_15': 0, '15_to_30': 0, '30_to_44': 0, over_44_detail: 0 };
const routes = [];
const area = [];
const std = (a,b) => Math.hypot(a.x-b.x,a.y-b.y,a.z-b.z);
const vec = ([x,y,z]) => ({x,y,z});
for (let j=0; j<index.length; j+=3) {
  const i=index[j]*3, k=index[j+1]*3, l=index[j+2]*3;
  const u=[pos[k]-pos[i],pos[k+1]-pos[i+1],pos[k+2]-pos[i+2]];
  const v=[pos[l]-pos[i],pos[l+1]-pos[i+1],pos[l+2]-pos[i+2]];
  const y=u[2]*v[0]-u[0]*v[2];
  const slope=Math.atan2(Math.hypot(u[1]*v[2]-u[2]*v[1],u[0]*v[1]-u[1]*v[0]),Math.abs(y))*180/Math.PI;
  histogram[slope<5?'below_5':slope<15?'5_to_15':slope<30?'15_to_30':slope<=44?'30_to_44':'over_44_detail']++;
  if (slope >= 12 && slope <= 43.5 && Math.abs(y) > 1.5) area.push([i,k,l,slope]);
}
for (const [i,k,l,slope] of area) {
  const point = (a,b,c) => [0,1,2].map(axis=>pos[i+axis]*a+pos[k+axis]*b+pos[l+axis]*c);
  const lo = vec(point(.80,.10,.10));
  const hi = vec(point(.10,.45,.45));
  if (Math.abs(lo.y-hi.y)<.45 || std(lo,hi)<1.6) continue;
  if (routes.some(example=>std(example.start,lo)<25)) continue;
  const route = query.computePath(lo,hi,{halfExtents:{x:.24,y:.55,z:.24}});
  if (!route.success || route.path.length<2 || std(route.path.at(-1),hi)>.20) continue;
  routes.push({start:lo, end:hi, slope_degrees:Math.round(slope*100)/100, vertical_change_m:Math.round(100*Math.abs(lo.y-hi.y))/100});
  if(routes.length>=6)break;
}
const reviewed = review.parts.filter((row) => !row.category || row.category === 'slab').sort((a,b)=>b.projected_area_m2-a.projected_area_m2).slice(0,10).map((row)=>{
  const center=vec(row.representative_top_m);
  const test=query.findNearestPoly(center,{halfExtents:{x:.75,y:.65,z:.75}});
  return {asset:row.asset, tested_at_m:center, nearby_walk_face:Boolean(test.success && test.nearestRef)};
});
if (reviewed.filter(x=>x.nearby_walk_face).length>2 || routes.length<3) throw Error(JSON.stringify({routes, reviewed}));
meta.slope_review={faces:histogram, offline_route_checks:routes, large_slab_top_checks:reviewed};
writeFileSync(metaPath, JSON.stringify(meta,null,2)+'\n');
console.log(JSON.stringify({faces:histogram, slopeRouteCount:routes.length,
  testedInclines:routes.map(row=>row.slope_degrees), remainingAtSlabTop:reviewed.filter(row=>row.nearby_walk_face).length,
  totalSlabTopsChecked:reviewed.length, anchoredLinks:meta.movement_links_with_both_anchors}));
