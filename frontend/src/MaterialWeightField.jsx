import React,{useId} from 'react';
import {terms} from './domain';
import {useSupplierText} from './SupplierLanguage';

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
