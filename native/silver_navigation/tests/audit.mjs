// Independent oracle. Read only finished routes. Do not invoke the native
// candidate generator, the user's client, or a navigation control session.
import {readFileSync, writeFileSync} from 'node:fs';
import {loadMesh} from '../../../plans/silver_city/map-viewer/scripts/navigation-mesh.mjs';
import {ClearanceField} from '../../../plans/silver_city/map-viewer/scripts/navigation-clearance.mjs';
import {unstableStep} from '../../../plans/silver_city/map-viewer/scripts/navigation-stable.mjs';
import {traceFailure, heightsFor} from '../../../plans/silver_city/map-viewer/scripts/navigation-time.mjs';
import {fileURLToPath} from 'node:url';
const root=fileURLToPath(new URL('../../../plans/silver_city/data/extracted/pc-1.0.0.28/navigation-walk-v9/',import.meta.url));
const mesh=await loadMesh(root,{vaults:false,splineHooks:false,fixedHooks:false});
const cases=JSON.parse(readFileSync(new URL('./cases.json',import.meta.url)));
if (cases.revision!==mesh.meta.mesh_revision || !mesh.terrain || !mesh.roads) throw Error('Map revision mismatch');
function audit(row){
  const {walk, corridor, result}=row;
  if(!walk||!result?.trace)return {ok:false,reason:row.reason||'no trace'};
  const ids=corridor.map(ref=>mesh.byRef.get(ref));
  if(ids.some(i=>i===undefined))return {ok:false,reason:'unknown surface'};
  const kept=walk.points.map(p=>{
    const hit=mesh.locate(p,{xy:.5,z:.6});
    const after=hit.status==='ok'?corridor.indexOf(hit.surface):-1;
    return {p,after,before:after};
  });
  const guide={ids,kept};
  const field=new ClearanceField(mesh,[],undefined,mesh.roads);
  const envelope={field,margin:field.reach,slack:field.reach};
  const fault=traceFailure(mesh,guide,result.trace,new Set(),null,envelope);
  const step=unstableStep(mesh,{guides:[guide]});
  const profile=heightsFor(mesh,guide);
  const points=[kept[0].p];
  for(let i=0;i<result.trace.length;i+=3)points.push(result.trace.slice(i,i+3));
  const end=points.at(-1),goal=kept.at(-1).p;
  const xy=Math.hypot(end[0]-goal[0],end[1]-goal[1]),z=Math.abs(end[2]-goal[2]);
  return {ok:result.status==='reached'&&!step&&!fault&&!!profile&&xy<=walk.radius+.01&&z<=walk.tolerance+.01,
    fault,step,profile:!!profile,xy,z,clearance_cm:envelope.margin,slack_cm:envelope.slack,
    closest:envelope.closest,narrowest:envelope.narrowest,
    ...mesh.roads.measure(points),...mesh.terrain.measure(points)};
}
try{
  for(const path of process.argv.slice(2)){
    const data=JSON.parse(readFileSync(path));
    if(data.mesh_revision!==cases.revision)throw Error('Wrong replay mesh');
    const records=data.rows.map(r=>({suite:r.suite,n:r.n,variant:r.variant??0,index:r.index??0,...audit(r)}));
    const errors=records.filter(x=>!x.ok);
    console.log(path,records.length,'failed',errors.length,JSON.stringify(errors.slice(0,3)).slice(0,600));
    writeFileSync(path.replace(/\.json$/,'.audit.json'),JSON.stringify(records,null,2)+'\n');
  }
}finally{mesh.close();}
