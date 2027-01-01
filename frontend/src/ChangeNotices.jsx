import {erpLabel} from './erpDisplay.js';
import React,{useEffect,useId,useRef,useState} from 'react';
import {useCatalog} from './Catalog';
import {api,taskFlowNumber} from './domain';
import {useSupplierText} from './SupplierLanguage';
import {Btn,ErrorText,Field,Panel,SearchTable,Table,useApp} from './ui';

const initial={kind:'原材料变更',item:'',material:'',effective:'',reason:'',customer_plan:''};
const addedCustomers=assessment=>(assessment?.added_customers??(assessment?.confirmed_customers||[])
  .filter(c=>!assessment?.customers?.includes(c))).join('、');
function sourceLabel(row){
  if(row.source_mes_code)return (row.mes_auto?'MES 自动转入 · ':'MES 手动转入 · ')+row.source_mes_code;
  return ({SUPPLIER_PCN:'供应商申请',EMPLOYEE_PCN:'员工申请'})[row.source_kind]||'来源待核实';
}
export default function ChangeNotices({requested,mesVersion=0,onUpdated}){
  const t=useSupplierText();
  const {data,refresh}=useApp();
  const supplier=data.user.role==='supplier',canEdit=data.user.role==='reviewer';
  const [list,setList]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const [form,setForm]=useState(initial),[id,select]=useState(''),[impact,setImpact]=useState(null);
  const [review,setReview]=useState({kind:'',effective:'',customer_plan:''});
  const [scopeVersion,reloadScope]=useState(0);
  const [impactError,setImpactError]=useState('');
  const flowState=value=>t(value==='已关闭'?'已办结':value);
  const [note,setNote]=useState(''),[extra,setExtra]=useState(''),[customer,setCustomer]=useState(''),[receipt,setReceipt]=useState('');
  const current=list?.records.find(r=>r.id===id);
  const taskNumbers=current?.tasks?.length&&new Map((data.tasks||[]).map(task=>[String(task.id),taskFlowNumber(task,'#')]));
  const itemList=useId(),materialList=useId(),detail=useRef(null);
  const catalog=useCatalog('items',{q:form.item},canEdit&&!!form.item.trim());
  const supplierItems=supplier?[...new Map((data.tasks||[]).filter(r=>r.item).map(r=>[r.item,r.item_name||''])).entries()]:[];
  const supplierMaterials=supplier?(data.materials||[]).filter(m=>m.supplier===data.user.supplier):[];
  const evaluating=!!current&&['待评估','待重认证'].includes(current.state);
  const scope=evaluating?impact:current?.assessment;
  const needsIssue=current?.state==='待重认证';
  const scopeChanged=needsIssue&&impact&&['items','projects','customers','sources','mes_fingerprint'].some(
    key=>JSON.stringify(impact[key])!==JSON.stringify(current.assessment?.[key]));
  const unsaved=needsIssue&&(note!==(current.assessment?.assessment_note||'')||
    extra!==addedCustomers(current.assessment)||current.mes_auto&&Object.keys(review).some(k=>review[k]!==current[k]));
  const blocked=busy||!impact?.sources?.length||!!impact.mes_warning;
  const opened=useRef(null);
  useEffect(()=>{const ctl=new AbortController();api('/api/pcn',undefined,ctl.signal).then(data=>{
    if(ctl.signal.aborted)return;
    setList(data);
    if(requested&&opened.current!==requested){opened.current=requested;select(requested.id);}
  }).catch(e=>{if(!ctl.signal.aborted)setError(e.message)});return ()=>ctl.abort();},[requested,mesVersion]);
  useEffect(()=>{if(current)detail.current?.focus();},[requested,current?.id]);
  useEffect(()=>{
    const assessed=current?.assessment;
    setReview({kind:current?.mes_auto&&current.state==='待评估'?'':current?.kind||'',
      effective:current?.effective||'',customer_plan:current?.customer_plan||''});
    setNote(assessed?.assessment_note||'');setExtra(addedCustomers(assessed));setReceipt('');setCustomer('');
  },[id,current?.updated]);
  useEffect(()=>{
    setImpact(null);setImpactError('');
    if(!id||supplier||!evaluating)return;
    const ctl=new AbortController();
    api('/api/pcn/'+encodeURIComponent(id)+'/impact',undefined,ctl.signal)
      .then(value=>{if(!ctl.signal.aborted)setImpact(value)})
      .catch(e=>{if(!ctl.signal.aborted)setImpactError(e.message)});
    return ()=>ctl.abort();
  },[id,current?.updated,supplier,evaluating,scopeVersion,mesVersion]);
  async function save(op,payload){
    if(busy)return;
    setBusy(true);setError('');
    try{const result=await api('/api/pcn/'+op,payload);setList(await api('/api/pcn'));select(result.id);
      if(current?.source_mes_code&&op!=='create')onUpdated?.();
      if(op==='create')setForm(initial);
      if(op==='issue')await refresh();
    }catch(e){setError(e.message);if(op==='issue'||op==='assess')reloadScope(v=>v+1)}finally{setBusy(false)}
  }
  const field=(k,value)=>setForm({...form,[k]:value});
  return <Panel title="PCN 变更通知">
    {!list?.records.length&&<p className="hint">{t('申请时填写变更类型、材料或料号和计划生效日。麦米审核员核对受影响的物料、项目和客户，保存影响评估后下发重认证任务，完成任务并登记客户通知后结案。')}</p>}
    {(supplier||canEdit)&&<details><summary>{t('申请 PCN 变更')}</summary><form className="admin-form" onSubmit={e=>{e.preventDefault();save('create',form)}}>
      <div className="grid"><Field label="变更类型" value={form.kind} options={list?.types||[initial.kind]} onChange={v=>field('kind',v)}/>
        <Field label="计划生效日" type="date" value={form.effective} required onChange={v=>field('effective',v)}/>
        <Field label="受影响料号（或填写均质材料编码）" list={canEdit||supplier?itemList:undefined} value={form.item} onChange={v=>field('item',v)}/>
        {canEdit&&<datalist id={itemList}>{catalog.rows.map(r=><option key={r.code} value={r.code}>{r.description}</option>)}</datalist>}
        {supplier&&<datalist id={itemList}>{supplierItems.map(([code,desc])=><option key={code} value={code}>{desc}</option>)}</datalist>}
        <Field label="均质材料编码" list={supplier?materialList:undefined} value={form.material} onChange={v=>field('material',v)}/>
        {supplier&&<datalist id={materialList}>{supplierMaterials.map(m=><option key={m.id} value={m.id}>{m.name} · {m.model}</option>)}</datalist>}
        <Field required label="变更内容及原因" value={form.reason} onChange={v=>field('reason',v)}/>
        <Field required label="客户通知要求或计划" value={form.customer_plan} onChange={v=>field('customer_plan',v)}/></div>
      <button disabled={busy}>{t('提交变更申请')}</button></form></details>}
    <ErrorText error={error}/>
    <SearchTable rows={supplier?list?.records||[]:(list?.records||[]).map(r=>({...r,origin:sourceLabel(r)}))}
      cols={['id',...(!supplier?['origin','supplier']:[]),'kind','item','material','effective','state']}
      columnLabels={{id:'PCN 编号',origin:'流程来源',effective:'计划生效日',state:'办理阶段'}} renderCell={(key,r)=>key==='state'?flowState(r.state):undefined} actions={r=><Btn link disabled={busy} onClick={()=>select(r.id)}>{t('查看变更单')}</Btn>}/>
    {current&&<section className="workspace-detail"><h3 ref={detail} tabIndex={-1}>{id} · {flowState(current.state)}</h3><p>{current.reason}</p>
      {supplier&&<dl className="supplier-facts">
        <div><dt>{t('变更类型')}</dt><dd>{t(current.kind)}</dd></div>
        <div><dt>{t('计划生效日')}</dt><dd>{current.effective||'—'}</dd></div>
        {current.item&&<div><dt>{t('物料编码')}</dt><dd>{current.item}</dd></div>}
        {current.material&&<div><dt>{t('均质材料编码')}</dt><dd>{current.material}</dd></div>}
        {current.customer_plan&&<div><dt>{t('客户通知要求或计划')}</dt><dd>{current.customer_plan}</dd></div>}
      </dl>}
      {!supplier&&<><p>流程来源　{sourceLabel(current)}</p>
        {current.customer_plan&&<p>通知要求　{current.customer_plan}</p>}
        {scope?.mes_summary&&<p style={{whiteSpace:'pre-wrap'}}>{scope.mes_summary}</p>}
        <h4>关联物料与客户</h4>
        {evaluating&&<Btn quiet disabled={busy} onClick={()=>reloadScope(v=>v+1)}>刷新影响范围</Btn>}
        {scopeChanged&&<p className="gap-note" role="status">变更资料或影响范围与上次评估不同。请核对最新资料并重新保存影响评估。</p>}
        {impact?.mes_warning&&<p className="gap-note" role="alert">{impact.mes_warning}</p>}
        {impact&&!impact.mes_warning&&!impact.sources?.length&&<p className="gap-note">暂无有效供货来源，请核实供货关系后刷新影响范围。</p>}
        {scope?<><p>{scope.items?.join('、')||'暂无关联料号'}</p>
        <p>项目 / BOM　{(scope.projects||[]).map(p=>erpLabel(p.project)+' / '+p.bom).join('、')||'暂无关联项目'}</p>
        <p>已有业务记录的客户　{scope.customers?.join('、')||'暂无记录，请在评估时核实'}</p>
        <Table rows={scope.sources||[]} cols={['item','supplier','brand','mpn']}/></>:impactError?<ErrorText error={impactError}/>:<p role="status">{evaluating?'正在读取影响范围…':'尚无影响评估记录。'}</p>}
        {current.assessment?.assessment_note&&<p>评估意见　{current.assessment.assessment_note}</p>}
        {canEdit&&evaluating&&<form className="admin-form" onSubmit={e=>{e.preventDefault();if(blocked)return;
          save('assess',{id,note,expected_scope:impact,...(current.mes_auto?review:{}),customers:extra.split(/[,，、\n]/).map(c=>c.trim()).filter(Boolean)})}}>
          {current.mes_auto&&<div className="grid">
            <Field label="核实变更类型" required value={review.kind} options={[[ '', '请选择' ],...list.types]} onChange={kind=>setReview({...review,kind})}/>
            <Field label="核实计划生效日" type="date" required value={review.effective} onChange={effective=>setReview({...review,effective})}/>
            <Field label="核实客户通知要求或计划" required maxLength={1000} value={review.customer_plan} onChange={customer_plan=>setReview({...review,customer_plan})}/>
          </div>}
          <Field label="补充受影响客户（多个用顿号分隔）" value={extra} onChange={setExtra}/>
          <Field label="影响评估意见" required value={note} onChange={setNote}/>
          <button disabled={blocked}>保存影响评估</button></form>}
        {canEdit&&unsaved&&<p className="gap-note">请先保存评估修改，再下发重认证任务。</p>}
        {canEdit&&needsIssue&&<Btn disabled={blocked||!!scopeChanged||!!unsaved} onClick={()=>{
          if(current.source_mes_code&&!window.confirm('确认下发 MES PCN '+current.source_mes_code+' 的变更重认证任务？\n'+
            impact.sources.map(s=>[s.item,s.supplier,erpLabel(s.brand)||'—',erpLabel(s.mpn)||'—'].join(' / ')).join('\n')+
            '\n下发后供应商会收到待办，并可能收到邮件。'))return;
          save('issue',{id});
        }}>下发重认证任务</Btn>}
        {!!current.tasks?.length&&<p>关联重认证任务　{current.tasks.map(i=>current.task_numbers?.[i]||taskNumbers.get(String(i))||'#'+i).join('、')}</p>}
        {!!current.assessment?.confirmed_customers?.length&&<Table rows={current.assessment.confirmed_customers.map(name=>({customer:name,
          reference:current.notifications?.[name]?.reference||'待通知'}))} cols={['customer','reference']} columnLabels={{reference:'客户通知凭据'}}/>}
        {canEdit&&current.state==='重认证中'&&<>{!!current.assessment?.confirmed_customers?.length&&<form className="admin-form" onSubmit={e=>{e.preventDefault();save('notify',{id,customer,reference:receipt})}}>
          <Field label="已通知客户" required options={['',...current.assessment.confirmed_customers]} value={customer} onChange={setCustomer}/>
          <Field label="通知时间及邮件编号、签收单号等凭据" required value={receipt} onChange={setReceipt}/>
          <button disabled={busy}>登记客户通知</button></form>}
          <Btn disabled={busy} onClick={()=>save('close',{id})}>核对任务并关闭 PCN</Btn></>}
      </>}
    </section>}
  </Panel>;
}
