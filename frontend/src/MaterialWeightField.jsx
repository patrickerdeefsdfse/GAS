import React,{useId} from 'react';
import {decode,formatGrams,terms} from './domain';
import {useSupplierText} from './SupplierLanguage';

export function WeightPreview({taskLinks,entries}){
  const t=useSupplierText();
  // Material details list only one material, sometimes on other items. Only the
  // current task has the complete set of positions for this supplier and item.
  if(!Array.isArray(taskLinks)||!entries.length)return null;
  const additions=entries.map(r=>Number(r.weight)*({g:1,kg:1000,mg:.001})[r.unit]);
  if(additions.some(g=>!Number.isFinite(g)||g<=0))return null;
  const remaining=taskLinks.filter(r=>!entries.some(e=>e.mode===String(r.id)));
  const positions=path=>JSON.stringify(decode(path,[]).map(step=>step.name));
  const duplicate=entries.some(e=>remaining.some(r=>r.material===e.material&&
    positions(r.path)===JSON.stringify(e.path.map(step=>step.name.trim()))));
  if(duplicate)return <p className="hint" role="status">{t('已有相同使用位置，请先核对。')}</p>;
  const weights=[...remaining.map(r=>r.grams),...additions];
  const total=weights.every(g=>Number.isFinite(g)&&g>0)?weights.reduce((sum,g)=>sum+g,0):null;
  return <p className="hint" role="status">{t('当前物料保存后预计合计')} · <strong>
    {Number.isFinite(total)?formatGrams(total):t('待核实')}</strong></p>;
}

export default function MaterialWeightField({value,onChange,grams=false,required=false}) {
  const t=useSupplierText(),note=useId();
  return <div className="material-weight-field">
    <label>{t(terms.totalWeight)}{grams?' (g)':''}
      <input type="number" step="any" min="0" required={required} value={value??''}
        aria-describedby={note} onChange={e=>onChange(e.target.value)}/>
    </label>
    <small id={note}>{t('注意：各均质材料重量之和与物料实际重量的偏差不得超过 5%。')}</small>
  </div>;
}
