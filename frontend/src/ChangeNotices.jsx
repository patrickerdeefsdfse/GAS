import React,{useEffect,useState} from 'react';
import {api} from './domain';
import {useSupplierText} from './SupplierLanguage';
import {Btn,ErrorText,Field,Panel,SearchTable,Table,useApp} from './ui';

const initial={kind:'原材料变更',item:'',material:'',effective:'',reason:'',customer_plan:''};
export default function ChangeNotices(){
  const t=useSupplierText();
  const {data,refresh}=useApp();
  const supplier=data.user.role==='supplier',canEdit=data.user.role==='reviewer';
  const [list,setList]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const [form,setForm]=useState(initial),[id,select]=useState(''),[impact,setImpact]=useState(null);
  const [scopeVersion,reloadScope]=useState(0);
  const [note,setNote]=useState(''),[extra,setExtra]=useState(''),[customer,setCustomer]=useState(''),[receipt,setReceipt]=useState('');
  const current=list?.records.find(r=>r.id===id);
  const evaluating=!!current&&['待评估','待重认证'].includes(current.state);
  const scope=evaluating?impact:current?.assessment;
  const scopeChanged=current?.state==='待重认证'&&impact&&['items','projects','customers','sources'].some(
    key=>JSON.stringify(impact[key])!==JSON.stringify(current.assessment[key]));
  useEffect(()=>{const ctl=new AbortController();api('/api/pcn',undefined,ctl.signal).then(setList).catch(e=>{if(!ctl.signal.aborted)setError(e.message)});return ()=>ctl.abort();},[]);
  useEffect(()=>{
    const assessed=current?.assessment;
    const added=assessed?.added_customers??(assessed?.confirmed_customers||[]).filter(c=>!assessed?.customers?.includes(c));
    setNote(assessed?.assessment_note||'');setExtra(added.join('、'));setReceipt('');setCustomer('');
  },[id,current?.updated]);
  useEffect(()=>{
    setImpact(null);
    if(!id||supplier||!evaluating)return;
    const ctl=new AbortController();
    api('/api/pcn/'+encodeURIComponent(id)+'/impact',undefined,ctl.signal).then(setImpact).catch(e=>{if(!ctl.signal.aborted)setError(e.message)});
    return ()=>ctl.abort();
  },[id,current?.updated,supplier,evaluating,scopeVersion]);
  async function save(op,payload){
    if(busy)return;
    setBusy(true);setError('');
    try{const result=await api('/api/pcn/'+op,payload);setList(await api('/api/pcn'));select(result.id);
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
        <Field label="受影响料号（或填写均质材料编码）" value={form.item} onChange={v=>field('item',v)}/>
        <Field label="均质材料编码" value={form.material} onChange={v=>field('material',v)}/>
        <Field required label="变更内容及原因" value={form.reason} onChange={v=>field('reason',v)}/>
        <Field required label="客户通知要求或计划" value={form.customer_plan} onChange={v=>field('customer_plan',v)}/></div>
      <button disabled={busy}>{t('提交变更申请')}</button></form></details>}
    <ErrorText error={error}/>
    <SearchTable rows={list?.records||[]} cols={['id','kind','item','material','effective','state']}
      columnLabels={{id:'PCN 编号',effective:'计划生效日',state:'办理阶段'}} actions={r=><Btn link onClick={()=>select(r.id)}>{t('查看变更单')}</Btn>}/>
    {current&&<section className="workspace-detail"><h3>{id} · {t(current.state)}</h3><p>{current.reason}</p>
      {!supplier&&<><p>通知要求　{current.customer_plan}</p><h4>关联物料与客户</h4>
        {evaluating&&<Btn quiet disabled={busy} onClick={()=>reloadScope(v=>v+1)}>刷新影响范围</Btn>}
        {scopeChanged&&<p role="status">当前影响范围与上次评估不同。请核对下方最新资料并重新保存影响评估。</p>}
        {scope?<><p>{scope.items?.join('、')||'暂无关联料号'}</p>
        <p>项目 / BOM　{(scope.projects||[]).map(p=>p.project+' / '+p.bom).join('、')||'暂无关联项目'}</p>
        <p>已有业务记录的客户　{scope.customers?.join('、')||'暂无记录，请在评估时核实'}</p>
        <Table rows={scope.sources||[]} cols={['item','supplier','brand','mpn']}/></>:<p role="status">正在读取影响范围…</p>}
        {current.assessment?.assessment_note&&<p>评估意见　{current.assessment.assessment_note}</p>}
        {canEdit&&['待评估','待重认证'].includes(current.state)&&<form className="admin-form" onSubmit={e=>{e.preventDefault();
          save('assess',{id,note,expected_scope:impact,customers:extra.split(/[,，、\n]/).map(c=>c.trim()).filter(Boolean)})}}>
          <Field label="补充受影响客户（多个用顿号分隔）" value={extra} onChange={setExtra}/>
          <Field label="影响评估意见" required value={note} onChange={setNote}/>
          <button disabled={busy||!impact}>保存影响评估</button></form>}
        {canEdit&&current.state==='待重认证'&&<Btn disabled={busy||!impact||!!scopeChanged} onClick={()=>save('issue',{id})}>下发重认证任务</Btn>}
        {!!current.tasks?.length&&<p>关联重认证任务　{current.tasks.map(i=>'#'+i).join('、')}</p>}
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
