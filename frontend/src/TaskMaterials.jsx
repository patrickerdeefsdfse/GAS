import React,{useState} from 'react';
import {api,localMinute,reportLibraryStatus,terms} from './domain';
import {Btn,Panel,SearchTable,useApp} from './ui';
import {useSupplierText} from './SupplierLanguage';
import {statusName} from './TaskCenter';

function BulkAssociations({task,materials}) {
  const {data,refresh}=useApp(),t=useSupplierText();
  const [mode,setMode]=useState('select'),[query,search]=useState(''),[itemQuery,searchItems]=useState('');
  const [source,setSource]=useState(''),[chosen,choose]=useState({}),[extra,setExtra]=useState([]);
  const [busy,setBusy]=useState(false),[message,setMessage]=useState('');
  const targets=data.tasks.filter(r=>r.id!==task.id&&r.item!==task.item&&r.supplier===task.supplier&&r.state==='OPEN'&&r.received&&r.kind!=='环保调查');
  const sources=[...new Set(materials.flatMap(m=>(m.linked_items||[]).map(i=>i.code)))].filter(item=>item!==task.item);
  const historical=data.tasks.filter(r=>r.supplier===task.supplier&&r.structure_approved_at&&r.id!==task.id);
  const match=(text,search)=>String(text).toLowerCase().includes(search.trim().toLowerCase());
  function update(id,field,value){choose(prev=>({...prev,[id]:{...prev[id],[field]:value}}));}
  function toggle(row){
    choose(prev=>{const next={...prev};if(next[row.id])delete next[row.id];
      else next[row.id]={weight:'',part:''};return next;});
  }
  async function submit(){
    if(busy)return;
    const tasks=[task.id,...extra],entries=Object.entries(chosen).map(([material,{part,weight}])=>({
      material,path:[{name:part.trim(),qty:1}],weight:Number(weight),unit:'g'}));
    if(mode!=='select'?!source:!entries.length||entries.some(e=>!(e.weight>0)||!e.path[0].name)){
      setMessage(t('请选择来源，或为所选材料填写子部件名称和正数重量。'));return;
    }
    setBusy(true);setMessage('');
    try{
      const basis=mode==='history'?{source_task:Number(source)}:mode==='copy'?{source_item:source}:{entries};
      const reply=await api('/api/action/batch_link',{tasks,...basis});
      choose({});setExtra([]);setSource('');await refresh();setMessage(t('使用位置已保存')+' · '+reply.positions);
    }catch(e){setMessage(e.message)}finally{setBusy(false)}
  }
  return <details><summary>{t('批量关联 / 从其他物料复制结构')}</summary><fieldset disabled={busy}>
    <label>{t('操作方式')}<select value={mode} onChange={e=>{setMode(e.target.value);setSource('');setMessage('');}}>
      <option value="select">{t('按均质名称或型号多选')}</option><option value="history">{t('从历史结案单据复制结构')}</option><option value="copy">{t('从其他物料复制结构')}</option></select></label>
    {mode==='history'?<label>{t('历史结案单据')}<select value={source} onChange={e=>setSource(e.target.value)}>
      <option value="">{t(historical.length?'请选择':'暂无已保存结构的结案单据')}</option>
      {historical.map(row=><option key={row.id} value={row.id}>#{row.id} · {row.item} · {row.mpn||'—'} · {localMinute(row.structure_approved_at)}</option>)}</select></label>:
      mode==='copy'?<label>{t('结构来源料号')}<select value={source} onChange={e=>setSource(e.target.value)}><option value="">{t('请选择')}</option>
      {sources.map(item=><option key={item}>{item}</option>)}</select></label>:<>
      <label>{t('搜索均质材料')}<input value={query} onChange={e=>search(e.target.value)} placeholder={t('编码、名称或型号')}/></label>
      <div style={{maxHeight:'16rem',overflowY:'auto'}}>{materials.filter(row=>match([row.id,row.name,row.model].join(' '),query)).map(row=>
        <label key={row.id}><input type="checkbox" checked={Boolean(chosen[row.id])} onChange={()=>toggle(row)}/>{row.name} · {row.model} · {row.id}</label>)}</div>
      {Object.entries(chosen).map(([id,row])=><div className="grid" key={id}><label>{id} · {t('子部件名称')}<input value={row.part} onChange={e=>update(id,'part',e.target.value)}/></label>
        <label>{t(terms.totalWeight)} (g)<input type="number" min="0" step="any" value={row.weight} onChange={e=>update(id,'weight',e.target.value)}/></label></div>)}
    </>}
    <p>{t('当前目标料号')} · {task.item}</p>
    {targets.length>0&&<details><summary>{t('按物料描述批量生成')} · {extra.length}</summary>
      <input aria-label={t('筛选其他物料')} placeholder={t('物料编码或描述')} value={itemQuery} onChange={e=>searchItems(e.target.value)}/>
      <div style={{maxHeight:'12rem',overflowY:'auto'}}>{targets.filter(r=>match([r.item,r.description,r.item_name].join(' '),itemQuery)).map(r=>
        <label key={r.id}><input type="checkbox" checked={extra.includes(r.id)} onChange={()=>setExtra(prev=>prev.includes(r.id)?prev.filter(id=>id!==r.id):[...prev,r.id])}/>{r.item} · {r.description||r.item_name} · #{r.id}</label>)}</div></details>}
    <Btn disabled={busy} onClick={submit}>{t('确认批量关联')}</Btn><p role="status">{message}</p>
  </fieldset></details>;
}
export default function TaskMaterials({task,canLink}) {
  const {data,open}=useApp(),t=useSupplierText();
  const supplier=data.user.role==='supplier';
  const current=data.tasks.find(row=>row.id===task.id);
  const parallelReview=supplier&&data.tasks.some(row=>row.kind!=='环保调查'&&row.item===task.item&&
    row.supplier===task.supplier&&row.state==='REVIEW');
  const editable=!supplier||(canLink!==false&&current?.state==='OPEN'&&Boolean(current.received)&&!parallelReview);
  if(!editable) return <Panel title={terms.materialPicker}><p className="hint">{t(parallelReview?
    '该物料有认证流程正在审核，审核结束后可新增或删除关联。':'请从本厂已签收的待办任务维护关联。')}</p></Panel>;
  const materials=data.materials.filter(row=>row.supplier===task.supplier&&!row.link_blocked_expired&&reportLibraryStatus(row,data.today)!=='已过期').map(row=>({...row,flow_status:statusName(row)}));
  return <Panel title={terms.materialPicker}>
    <p className="hint">{t('物料编码')} {task.item} · {t('选择均质材料，再填写子部件名称和该位置的材料使用总重量。')}</p>
    {current?.state==='OPEN'&&current.received&&<BulkAssociations key={task.id} task={task} materials={materials}/>}
    <SearchTable rows={materials} cols={['id','name','class','model','flow_status']}
      columnLabels={{id:terms.materialCode,name:terms.materialName,class:terms.materialCategory,model:terms.materialModel,flow_status:terms.flowStatus}}
      actions={r=><>
        <Btn onClick={()=>open('link',{material:r.id,item:task.item,task})}>关联</Btn>
        <Btn link onClick={()=>open('material',{material:r.id,readOnly:true,compactRelated:supplier})}>查看</Btn></>}
      empty="本厂均质库暂无材料，请从「创建均质材料」建档。"/>
  </Panel>;
}
