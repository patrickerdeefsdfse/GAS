// Interpret only explicit mass concentrations in the source table and the same material scope.
const bound=/^(>=|<=|≥|≤|>|<)?\s*(\d+(?:\.\d+)?)\s*(%\s*(?:\(?[wm]\s*\/\s*[wm]\)?|wt\.?)?|wt\.?\s*%|mg\s*\/\s*kg|ppm)?$/i;

function endpoint(raw){
  const match=bound.exec(raw.normalize('NFKC').trim());
  if(!match)return null;
  return {op:match[1]||'',value:Number(match[2]),unit:(match[3]||'').replace(/[\s().]/g,'').toLowerCase()};
}

function scale(unit,massBasis){
  if(unit==='mg/kg'||unit==='ppm'&&massBasis)return 1;
  if(['wt%','%wt','%w/w','%m/m'].includes(unit)||unit==='%'&&massBasis)return 10000;
  return null;
}

export function compareMsdsContent(row,ppm){
  if(row.non_mass_basis)return {manual:true,text:'请核对原件含量单位和质量基准'};
  if(row.component_table||row.component)return {manual:true,text:'请确认报告部件和申报均质材料的对应关系'};
  if(typeof ppm!=='number'||!Number.isFinite(ppm)||ppm<0||ppm>1_000_000||!row.content)return null;
  const fields=row.content.split(/\s*(?:[-–—至到~]|\bto\b)\s*/i);
  if(fields.length>2)return null;
  const ends=fields.map(endpoint);
  if(ends.some(e=>!e))return null;
  const implied=ends.find(e=>e.unit)?.unit;
  const massBasis=row.mass_basis||ends.some(e=>['wt%','%wt','%w/w','%m/m'].includes(e.unit));
  if(ends.length===2&&ends.every(e=>e.unit)&&scale(ends[0].unit,massBasis)!==scale(ends[1].unit,massBasis))return null;
  const values=ends.map(e=>{
    const factor=scale(e.unit||implied,massBasis);
    return factor===null?null:Number((e.value*factor).toPrecision(15));
  });
  if(values.some(v=>v===null||v>1_000_000))return {manual:true,text:'请核对原件含量单位和质量基准'};
  const allowed=(op,value)=>({
    '':ppm===value,'>':ppm>value,'<':ppm<value,'≥':ppm>=value,'<=':ppm<=value,'≤':ppm<=value,'>=':ppm>=value
  })[op];
  let fits;
  if(ends.length===1){
    fits=allowed(ends[0].op,values[0]);
  }else{
    if(values[0]>values[1]||!['','>','>=','≥'].includes(ends[0].op)||!['','<','<=','≤'].includes(ends[1].op))return null;
    fits=allowed(ends[0].op||'>=',values[0])&&allowed(ends[1].op||'<=',values[1]);
  }
  const exact=ends.length===1&&!ends[0].op;
  return {mismatch:!fits,text:fits?(exact?'申报含量与原文相同':'申报含量在原文范围内'):(exact?'申报含量与原文不同':'申报含量在原文范围外')};
}
