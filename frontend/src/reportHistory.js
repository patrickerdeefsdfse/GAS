// Material revisions still identify submissions and signed evidence. Report versions
// count only successive changes of the original within each document type.
export function reportHistory(reports) {
  const byKind=new Map();
  for(const row of reports){
    if(!byKind.has(row.kind))byKind.set(row.kind,new Map());
    const revisions=byKind.get(row.kind);
    const prev=revisions.get(row.revision);
    // Same current file per revision as core.latest(), including date corrections.
    if(!prev||(row.issued||'')>(prev.issued||'')||((row.issued||'')===(prev.issued||'')&&row.id>prev.id))
      revisions.set(row.revision,row);
  }
  const history=[];
  for(const revisions of byKind.values()){
    const versions=[];
    for(const row of [...revisions.values()].sort((a,b)=>a.revision-b.revision)){
      if(row.sha&&versions[versions.length-1]?.sha===row.sha)versions.pop();
      versions.push({...row,report_version:versions.length+1});
    }
    history.push(...versions.reverse());
  }
  return history;
}

export function retainedExtras(files=[]) {
  const slots=new Map();
  for(const row of files){
    if(row.slot==='primary')continue;
    const key=JSON.stringify([row.kind,row.revision,row.slot]);
    if(!slots.has(key)||slots.get(key).version<row.version)slots.set(key,row);
  }
  const seen=new Set();
  return [...slots.values()].sort((a,b)=>b.revision-a.revision).filter(row=>{
    const key=JSON.stringify([row.kind,row.sha]);
    if(!row.sha||seen.has(key))return false;
    seen.add(key);
    return true;
  });
}

const labels={supplier_name:'供应商名称（报告所列）',sample_name:'测试样品名称',material_name:'原材料名称',sample_model:'样品型号'};
const canonical=text=>text.normalize('NFKC').trim().replace(/\s+/g,' ');
export function compareIdentity(from,to){
  const sampleMissing=Object.keys(labels).slice(1).every(key=>!from[key]&&!to[key]);
  return Object.entries(labels).flatMap(([key,field])=>{
    const before=from[key],after=to[key];
    if(!before&&!after&&key!=='supplier_name'&&!(sampleMissing&&key==='sample_name'))return [];
    const delta=!before||!after?'待核对':canonical(before)===canonical(after)?'相同':'有变化';
    return [{field,before,after,delta}];
  });
}
