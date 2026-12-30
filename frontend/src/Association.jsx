import React,{useState} from 'react';
import {api,decode,pathLabel,terms} from './domain';
import {Btn,Field,RowEditor,SearchTable,ErrorText,useApp} from './ui';
import {useSupplierText} from './SupplierLanguage';
import {statusName} from './TaskCenter';
import MaterialWeightField,{WeightPreview} from './MaterialWeightField';

function selection(links,mode,item) {
  const row=links.find(r=>String(r.id)===mode);
  const parts=decode(row?.path,[]);
  const multiplier=parts.reduce((total,part)=>total*(part.qty??1),row?.quantity??1);
  const weight=row?.weight==null?'':Number((row.weight*multiplier).toPrecision(15));
  return {mode,item:row?.item||item||'',quantity:1,weight,unit:row?.unit||'g',path:parts.map(part=>({name:part.name,qty:1}))};
}
export function firstAssociation(links,item,linkId,optional) {
  const rows=item?links.filter(r=>r.item===item):links;
  const mode=linkId!=null?String(linkId):optional?'':rows.length===1?String(rows[0].id):rows.length?'':'new';
  return selection(links,mode,item);
}
export function readAssociation(value,links,required=false) {
  if(!value.mode) {if(required) throw Error('请选择使用位置。');return {};}
  const item=value.item.trim();
  const path=value.path.map(s=>({name:(s.name||'').trim(),qty:Number(s.qty)}));
  if(!item || !(Number(value.quantity)>0 && Number(value.weight)>0)) throw Error('请填写物料编码，均质材料使用总重量须大于零。');
  if(path.some(s=>!s.name || !(s.qty>0))) throw Error('请填写子部件名称，部件倍数须大于零。');
  const linkId=value.mode==='new'?null:Number(value.mode);
  const duplicate=links.find(r=>r.item===item && r.id!==linkId &&
    JSON.stringify(decode(r.path,[]).map(s=>s.name))===JSON.stringify(path.map(s=>s.name)));
  if(duplicate) throw Error('该子部件已有使用位置 #'+duplicate.id+'，请选择该记录编辑。');
  const previous=links.find(row=>row.id===linkId);
  if(previous) {
    const shown=selection(links,value.mode,item);
    if(item===shown.item && value.unit===shown.unit && Number(value.weight)===shown.weight && JSON.stringify(path)===JSON.stringify(shown.path))
      return {item,quantity:previous.quantity,weight:previous.weight,unit:previous.unit,path:decode(previous.path,[]),link_id:linkId};
  }
  return {item,quantity:Number(value.quantity),weight:Number(value.weight),unit:value.unit,path,...(linkId?{link_id:linkId}:{})};
}
export function AssociationEditor({links,item,optional=false,value,onChange,task,createOnly=false}) {
  const t=useSupplierText();
  const rows=item?links.filter(r=>r.item===item):links;
  const options=[...(optional||rows.length>1?[['',optional?'仅更新材料资料':'请选择使用位置']]:[]),
    ...rows.map(r=>[String(r.id),t('编辑')+' #'+r.id+' · '+r.item+' · '+pathLabel(r.path)]),['new','新增使用位置']];
  const change=(k,v)=>onChange({...value,[k]:v});
  return <>{!createOnly&&<Field label={terms.location} options={options} value={value.mode} required={!optional} onChange={m=>{
    const next=selection(links,m,item);
    if(task&&next.mode&&!next.path.length) next.path=[{name:'',qty:1}];
    onChange(next);
  }}/>}
    {value.mode&&<><div className="grid"><Field label="物料编码" value={value.item} required readOnly={Boolean(item)||value.mode!=='new'} onChange={v=>change('item',v)}/>
      <MaterialWeightField value={value.weight} required onChange={v=>change('weight',v)}/>
      <Field label={terms.weightUnit} options={['g','mg','kg']} value={value.unit} onChange={v=>change('unit',v)}/></div>
      <details key={value.mode} open={Boolean(task)||value.path.length>0||undefined}><summary>{t(task?'子部件名称':'子部件层级（可选）')}</summary>
        <RowEditor specs={[[ 'name',terms.subpart,{}]]}
          rows={value.path} defaults={{name:'',qty:1}} change={v=>change('path',v)}/></details></>}</>;
}
export function LinkForm({detail,item,link_id,task,taskLinks}) {
  const t=useSupplierText();
  const {refresh,open,close}=useApp(), links=detail.links;
  const createOnly=detail.material.state==='REVIEW';
  const [value,change]=useState(()=>{
    const v=createOnly?selection(links,'new',item):firstAssociation(links,item,link_id,false);
    if(task&&v.mode&&!v.path.length) v.path=[{name:'',qty:1}];
    return v;
  }),[error,showError]=useState(''),[busy,working]=useState(false);
  async function submit(e) {
    e.preventDefault();if(busy)return;working(true);showError('');
    try {
      if(task&&!value.path.length) throw Error('请填写子部件名称。');
      const result=await api('/api/action/link',{material:detail.material.id,...readAssociation(value,links,true),...(task?{task:task.id}:{})});
      await refresh();
      if(task)close();
      else open('material',{material:detail.material.id,notice:result.valid_revision===0?'关联变更已保存，待内部复核。':'使用位置已保存。'});
    }catch(err){showError(err.message)}finally{working(false)}
  }
  return <form onSubmit={submit}><AssociationEditor {...{links,item,value,task,createOnly}} onChange={change}/>
    {task&&value.mode&&<WeightPreview taskLinks={taskLinks} entries={[{...value,material:detail.material.id}]}/>}
    <ErrorText error={error}/><button disabled={busy}>{t('保存使用位置')}</button></form>;
}
export function PickLinkMaterial(props) {
  const {data,open}=useApp();return <SearchTable rows={data.materials.filter(r=>r.state!=='REVIEW').map(row=>({...row,flow_status:statusName(row)}))}
    cols={['id','name','supplier','flow_status']}
    columnLabels={{id:terms.materialCode,name:terms.materialName,supplier:terms.reportingSupplier,flow_status:terms.flowStatus}}
    actions={r=><Btn link onClick={()=>open('link',{...props,material:r.id})}>维护使用位置</Btn>}/>;
}
