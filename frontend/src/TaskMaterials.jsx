import {erpLabel} from './erpDisplay.js';
import React,{useContext,useMemo,useRef,useState} from 'react';
import {api,localMinute,reportLibraryStatus,taskFlowNumber,terms} from './domain';
import {Btn,Panel,SearchTable,useApp} from './ui';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import {statusName} from './TaskCenter';
import './bulk-targets.css';
import MaterialWeightField,{WeightPreview} from './MaterialWeightField';

const TARGET_PAGE = 50;

function BulkAssociations({task,materials,taskLinks}) {
  const {data,refresh}=useApp(),t=useSupplierText();
  const english=useContext(SupplierLanguage)==='en';
  const w=(zh,en)=>english?en:zh;
  const sending=useRef(false);
  const [panelOpen,setPanelOpen]=useState(false),[pickerOpen,setPickerOpen]=useState(false);
  const [targetCap,setTargetCap]=useState(TARGET_PAGE);
  const [mode,setMode]=useState('select'),[query,search]=useState(''),[itemQuery,searchItems]=useState('');
  const [source,setSource]=useState(''),[chosen,choose]=useState({}),[extra,setExtra]=useState([]);
  const [busy,setBusy]=useState(false),[message,setMessage]=useState('');
  const targets=useMemo(()=>!panelOpen?[]:data.tasks.filter(r=>r.id!==task.id&&r.item!==task.item&&r.supplier===task.supplier&&r.state==='OPEN'&&r.received&&r.kind!=='环保调查'),
    [panelOpen,data.tasks,task.id,task.item,task.supplier]);
  const sources=useMemo(()=>!panelOpen?[]:[...new Set(materials.flatMap(m=>(m.linked_items||[]).map(i=>i.code)))].filter(item=>item!==task.item),
    [panelOpen,materials,task.item]);
  const historical=useMemo(()=>!panelOpen?[]:data.tasks.filter(r=>r.supplier===task.supplier&&r.structure_approved_at&&r.id!==task.id),
    [panelOpen,data.tasks,task.supplier,task.id]);
  const match=(text,search)=>String(text).toLowerCase().includes(search.trim().toLowerCase());
  const visible=useMemo(()=>!panelOpen||!pickerOpen?[]:targets.filter(r=>match([r.item,r.description,r.item_name,r.id,taskFlowNumber(r)].join(' '),itemQuery)),
    [panelOpen,pickerOpen,targets,itemQuery]);
  const byId=useMemo(()=>new Map(targets.map(row=>[row.id,row])),[targets]);
  const extraSet=useMemo(()=>new Set(extra),[extra]);
  const recipients=useMemo(()=>[task,...extra.map(id=>byId.get(id)||{id})],[task,extra,byId]);
  const hidden=pickerOpen?extra.length-visible.reduce((n,row)=>n+(extraSet.has(row.id)?1:0),0):0;
  const stale=panelOpen&&extra.some(id=>!byId.has(id));
  const label=r=>[r.item||w('已不可选','No longer available'),erpLabel(r.mpn),taskFlowNumber(r,'#')].filter(Boolean).join(' · ');
  const remove=id=>setExtra(previous=>previous.filter(value=>value!==id));
  function update(id,field,value){choose(prev=>({...prev,[id]:{...prev[id],[field]:value}}));}
  function toggle(row){
    choose(prev=>{const next={...prev};if(next[row.id])delete next[row.id];
      else next[row.id]={weight:'',part:''};return next;});
  }
  const entries=Object.entries(chosen).map(([material,{part,weight}])=>({
    material,path:[{name:part.trim(),qty:1}],weight:Number(weight),unit:'g'}));
  async function submit(){
    if(busy||sending.current||stale)return;
    const tasks=recipients.map(r=>r.id);
    if(mode!=='select'?!source:!entries.length||entries.some(e=>!(e.weight>0)||!e.path[0].name)){
      setMessage(t('请选择来源，或为所选材料填写子部件名称和正数重量。'));return;
    }
    const sourceText=mode==='select'?w('已选均质材料 '+entries.length+' 种',entries.length+' selected material(s)'):
      mode==='history'?w('复制历史流程 ','Copy from workflow ')+taskFlowNumber(historical.find(r=>String(r.id)===source)||{id:source},'#'):
        w('复制来源料号 ','Copy from item ')+source;
    const question=w('确认关联到以下 '+tasks.length+' 个任务？','Link to these '+tasks.length+' tasks?');
    const summary=recipients.slice(0,8).map(label).join('\n')+(tasks.length>8?w('\n其余任务请核对页面清单。','\nSee the full list on the page.'):'');
    if(!window.confirm([question,sourceText,hidden?w('另选的任务中有 '+hidden+' 个未在当前搜索结果显示。',hidden+' additional selection(s) are outside the current search results.'):'',summary].filter(Boolean).join('\n')))return;
    sending.current=true;setBusy(true);setMessage('');
    try{
      const basis=mode==='history'?{source_task:Number(source)}:mode==='copy'?{source_item:source}:{entries};
      const reply=await api('/api/action/batch_link',{tasks,...basis});
      choose({});setExtra([]);setSource('');await refresh();setMessage(t('使用位置已保存')+' · '+reply.positions);
    }catch(e){setMessage(t(e.message))}finally{sending.current=false;setBusy(false)}
  }
  return <details onToggle={e=>setPanelOpen(e.currentTarget.open)}><summary>{t('批量关联 / 从其他物料复制结构')}</summary>{panelOpen&&<fieldset disabled={busy}>
    <label>{t('操作方式')}<select value={mode} onChange={e=>{setMode(e.target.value);setSource('');setMessage('');}}>
      <option value="select">{t('按均质名称或型号多选')}</option><option value="history">{t('从历史结案单据复制结构')}</option><option value="copy">{t('从其他物料复制结构')}</option></select></label>
    {mode==='history'?<label>{t('历史结案单据')}<select value={source} onChange={e=>setSource(e.target.value)}>
      <option value="">{t(historical.length?'请选择':'暂无已保存结构的结案单据')}</option>
      {historical.map(row=><option key={row.id} value={row.id}>{taskFlowNumber(row,'#')} · {row.item} · {erpLabel(row.mpn)||'—'} · {localMinute(row.structure_approved_at)}</option>)}</select></label>:
      mode==='copy'?<label>{t('结构来源料号')}<select value={source} onChange={e=>setSource(e.target.value)}><option value="">{t('请选择')}</option>
      {sources.map(item=><option key={item}>{item}</option>)}</select></label>:<>
      <label>{t('搜索均质材料')}<input value={query} onChange={e=>search(e.target.value)} placeholder={t('编码、名称或型号')}/></label>
      <div style={{maxHeight:'16rem',overflowY:'auto'}}>{materials.filter(row=>match([row.id,row.name,row.model].join(' '),query)).slice(0,200).map(row=>
        <label key={row.id}><input type="checkbox" checked={Boolean(chosen[row.id])} onChange={()=>toggle(row)}/>{row.name} · {row.model} · {row.id}</label>)}</div>
      {Object.entries(chosen).map(([id,row])=><div className="grid" key={id}><label>{id} · {t('子部件名称')}<input value={row.part} onChange={e=>update(id,'part',e.target.value)}/></label>
        <MaterialWeightField grams value={row.weight} onChange={v=>update(id,'weight',v)}/></div>)}
      <WeightPreview taskLinks={taskLinks} entries={entries}/>
    </>}
    {targets.length>0&&<details onToggle={e=>{setPickerOpen(e.currentTarget.open);if(!e.currentTarget.open)setTargetCap(TARGET_PAGE);}}>
      <summary>{t('按物料描述批量生成')} · {extra.length}</summary>
      {pickerOpen&&<>
        <input aria-label={t('筛选其他物料')} placeholder={t('物料编码或描述')} value={itemQuery} onChange={e=>{searchItems(e.target.value);setTargetCap(TARGET_PAGE);}}/>
        <small className="hint">{w(`匹配 ${visible.length} 个任务（已显示前 ${Math.min(targetCap,visible.length)} 个）`,`${visible.length} matching task(s) (showing ${Math.min(targetCap,visible.length)})`)}</small>
        <div style={{maxHeight:'12rem',overflowY:'auto'}}>{visible.slice(0,targetCap).map(r=>
          <label key={r.id}><input type="checkbox" checked={extraSet.has(r.id)} disabled={recipients.length>=100&&!extraSet.has(r.id)}
            onChange={()=>setExtra(prev=>extraSet.has(r.id)?prev.filter(id=>id!==r.id):[...prev,r.id])}/>{label(r)} · {r.description||r.item_name}</label>)}</div>
        {visible.length>targetCap&&<Btn quiet onClick={()=>setTargetCap(n=>n+TARGET_PAGE)}>{w('显示更多任务','Show more tasks')}</Btn>}
        {recipients.length>=100&&<p className="hint">{w('每次最多关联 100 个任务。','You can link up to 100 tasks at a time.')}</p>}
      </>}
    </details>}
    <div className="bulk-targets">
      <div className="bulk-targets-heading"><strong>{w('本次关联任务','Target tasks')} ({recipients.length})</strong>
        {extra.length>0&&<Btn link onClick={()=>setExtra([])}>{w('仅保留当前任务','Keep current task only')}</Btn>}</div>
      {hidden>0&&<p className="bulk-targets-warning" role="status">{w('有 '+hidden+' 个已选任务不在当前搜索结果中，仍会一起关联。',hidden+' selected task(s) outside the current search will also be linked.')}</p>}
      {stale&&<p role="alert">{w('任务状态已变化，请移除不可选的任务后再提交。','Remove unavailable tasks before submitting.')}</p>}
      <ul>{recipients.map((r,i)=><li key={r.id}><span>{label(r)}</span>
        {i===0?<small>{w('当前任务','Current task')}</small>:
          <Btn link aria-label={w('移除 ','Remove ')+label(r)} onClick={()=>remove(r.id)}>{w('移除','Remove')}</Btn>}</li>)}</ul>
    </div>
    <Btn disabled={busy||stale} onClick={submit}>{t('确认批量关联')}</Btn><p role="status">{message}</p>
  </fieldset>}</details>;
}
export default function TaskMaterials({task,canLink,taskLinks}) {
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
    {current?.state==='OPEN'&&current.received&&<BulkAssociations key={task.id} task={task} materials={materials} taskLinks={taskLinks}/>}
    <SearchTable rows={materials} cols={['id','name','class','model','flow_status']}
      columnLabels={{id:terms.materialCode,name:terms.materialName,class:terms.materialCategory,model:terms.materialModel,flow_status:terms.flowStatus}}
      actions={r=><>
        <Btn onClick={()=>open('link',{material:r.id,item:task.item,task,taskLinks})}>关联</Btn>
        <Btn link onClick={()=>open('material',{material:r.id,readOnly:true,compactRelated:supplier})}>查看</Btn></>}
      empty="本厂均质库暂无材料，请从「创建均质材料」建档。"/>
  </Panel>;
}
