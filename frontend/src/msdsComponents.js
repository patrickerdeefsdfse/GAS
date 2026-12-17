// MSDS tables often put the percent sign only in the column heading.
// Keep the printed precision and never rescale a value below one.
export function exactPercent(content) {
  const match=/^(\d+(?:\.\d+)?|\.\d+)\s*(?:%|wt\.?\s*%|%\s*wt\.?|%\s*\(?\s*(?:w\s*\/\s*w|m\s*\/\s*m)\s*\)?)?$/i.exec(String(content??'').normalize('NFKC').trim());
  return match&&Number(match[1])<=100?match[1]:'';
}

// A single numeric suggestion can be edited before submission. Never turn a
// range, volume ratio, bound, or conflicting reading into a mass percentage.
function suggestedPercent(row) {
  if(row.non_mass_basis||row.issues?.some(issue=>/不一致|冲突|体积|體積|摩尔|莫耳|ppm|mg\/kg|vol(?:ume)?\s*%/i.test(issue)))return '';
  return exactPercent(row.content);
}

function withoutOrigin(row) {
  const {originalName,originalContent,originalSha,...manual}=row;
  return manual;
}

export function restoreMsdsComponent(saved,sha,key) {
  const {original_name,original_content,original_sha,from_draft,...row}=saved;
  const component={...row,fromDraft:from_draft,_key:key};
  // Older automatic rows were cleared on replacement. Older manually edited rows had no such guarantee.
  if(!sha||!(original_sha===sha||!original_sha&&from_draft))return component;
  return {...component,originalName:original_name||undefined,originalContent:original_content||undefined,originalSha:sha};
}

export function changeMsdsSource(previous,restored,resolve) {
  const manual=previous.filter(row=>!row.fromDraft);
  const casOf=row=>resolve(row.cas||'')||row.cas;
  const originals=new Map(restored.filter(row=>row.originalSha&&casOf(row)&&casOf(row)!=='/').map(row=>[casOf(row),row]));
  const retained=manual.map(row=>{
    const stored=originals.get(casOf(row));
    if(!stored)return withoutOrigin(row);
    return {...row,originalName:stored.originalName,originalContent:stored.originalContent,originalSha:stored.originalSha};
  });
  const taken=new Set(manual.map(casOf));
  const automatic=restored.filter(row=>row.fromDraft&&!taken.has(casOf(row)));
  if(automatic.length)return [...retained.filter(row=>row.cas||String(row.percent??'')!==''||row.remark),...automatic];
  return retained.length?retained:[{}];
}

const normalized=value=>String(value??'').normalize('NFKC').replace(/\s+/g,'');

export function mergeMsdsComponents(previous,result,part,resumed,resolve,newKey,{restoreOnly=false}={}) {
  const grouped=result.records.some(row=>row.component);
  const matches=new Map();
  for(const row of result.records) {
    // A slash can stand for several distinct constituents; only an actual CAS identifies a row.
    if(!row.cas||row.cas==='/'||grouped&&(!part||row.component!==part))continue;
    const content=normalized(row.content);
    if(!matches.has(row.cas))matches.set(row.cas,{row,content});
    else {
      const prior=matches.get(row.cas);
      if(prior&&(prior.content!==content||suggestedPercent(prior.row)!==suggestedPercent(row)))matches.set(row.cas,null);
    }
  }
  const origin=row=>({originalName:row.name||undefined,originalContent:String(row.content??'')||'待核实',originalSha:result.source_sha});
  const casOf=row=>resolve(row.cas||'')||row.cas;
  if(restoreOnly) {
    // A saved quotation alone has no unit/conflict metadata. Recheck it
    // against the same PDF and never recreate rows the user removed.
    return previous.map(row=>{
      if(!row.fromDraft||row.percentEdited||String(row.percent??'').trim()||
         !row.originalSha||row.originalSha!==result.source_sha)return row;
      const match=matches.get(casOf(row));
      if(!match||match.content!==normalized(row.originalContent))return row;
      const percent=suggestedPercent(match.row);
      return percent?{...row,percent}:row;
    });
  }
  const retained=previous.filter(row=>!row.fromDraft||resumed&&!matches.has(casOf(row))).map(row=>{
    const cas=casOf(row),match=matches.get(cas);
    if(match) {
      const blank=String(row.percent??'').trim()===''&&!row.percentEdited;
      return {...row,...origin(match.row),...(blank?{percent:suggestedPercent(match.row)}:{})};
    }
    if(resumed&&!matches.has(cas)&&row.originalSha===result.source_sha)return row;
    return withoutOrigin(row);
  });
  const seen=new Set(retained.map(casOf));
  const added=[...matches.values()].filter(match=>match&&!seen.has(match.row.cas)).map(({row})=>({
    cas:row.cas,percent:suggestedPercent(row),...origin(row),fromDraft:true,_key:newKey()
  }));
  if(added.length)return [...retained.filter(row=>row.cas||String(row.percent??'')!==''||row.remark),...added];
  return retained.length?retained:[{}];
}
