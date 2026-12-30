import Pager from './Pager';
import React,{useEffect,useRef,useState} from 'react';
import {AnnouncementDialog} from './Communications';
import {api,EMPTY_DISPLAY,localMinute} from './domain';
import {Btn,ErrorText,Field,Panel,Table,useApp} from './ui';

const headings={code:'PCN 编码',item:'物料编码',flow_status:'MES 流程状态',approval_time:'进入审批时间',
  internal_status:'GPM 评估',trigger_note:'转入说明',vendor:'MES 厂商编码',supplier_name:'供应商名称',
  model:'厂家型号',impact:'潜在影响',application_time:'申请时间',erp_status:'ERP 料号',
  supply_status:'ERP 供货匹配',bom_status:'关联项目 / BOM'};
const columns=Object.keys(headings);
const fullDescriptions=['变更申请描述(详述变更前差别)','变更申请描述(详述变更后差别)'];
const openOnly='__open__',missingStatus='__missing__';

function statusOptions(counts=[],selected) {
  const values=new Map(counts.map(({status,count})=>[status||missingStatus,count]));
  // Preserve the selection when another filter removes every matching row.
  if(selected&&selected!==openOnly&&!values.has(selected))values.set(selected,0);
  return [['','全部状态'],[openOnly,'未终止（排除历史单）'],...[...values].map(([key,n])=>
    [key,(key===missingStatus?'未提供状态':key)+'（'+n+' 条）'])];
}

function mesRow(record) {
  const matches=record.supplier_matches||[];
  return {...record,flow_status:record.flow_status||'未提供状态',
    approval_time:localMinute(record.approval_at,{alreadyLocal:true})||'未提供',
    application_time:localMinute(record.applied_at,{alreadyLocal:true}),vendor:record.supplier_code||'未提供',
    erp_status:record.in_erp_item?'已同步':'待同步',bom_status:record.project_count+' / '+record.bom_count,
    supply_status:matches.map(s=>s.code+(s.supplies_item?'（有效供货）':'（仅档案匹配）')).join('、')||'暂无匹配',
    internal_status:record.internal_id?record.internal_id+' · '+record.internal_state:
      record.trigger_status==='EXCLUDED'?'不纳入评估':record.trigger_status==='READY'?'待转入':'未转入'};
}

function PcnDetail({record,onClose,onShowItems,onOpenInternal,canEdit}) {
  const details=record.details||{};
  const [editing,setEditing]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [kind,setKind]=useState(''),[effective,setEffective]=useState(''),[supplier,setSupplier]=useState(''),[plan,setPlan]=useState('');
  const [reason,setReason]=useState(fullDescriptions.map((key,i)=>details[key]&&((i?'变更后':'变更前')+'：'+details[key])).filter(Boolean).join('\n').slice(0,1000));
  const matches=(record.supplier_matches||[]).filter(s=>s.supplies_item&&(!record.supplier_code||s.code===record.supplier_code));
  async function convert(event){
    event.preventDefault();if(busy||!matches.some(s=>s.code===supplier))return;
    setBusy(true);setError('');
    try{
      const result=await api('/api/pcn/create',{source_mes_code:record.code,source_changed_at:record.changed_at,item:record.item,kind,effective,
        reason,customer_plan:plan,supplier});
      onOpenInternal(result.id);
    }catch(e){setError(e.message)}finally{setBusy(false)}
  }
  const facts=[['MES 流程状态',record.flow_status],['进入审批时间（北京时间）',record.approval_time],
    ['物料编码',record.item],['厂家型号',record.model],['MES 厂商编码',record.vendor],
    ['供应商名称',record.supplier_name],['分类代码',record.category],['申请时间',record.application_time],
    ['ERP 供货匹配',record.supply_status],['GPM 评估',record.internal_status]];
  return <AnnouncementDialog title={'MES 变更详情 · '+record.code} onClose={()=>{if(!busy)onClose()}}
    footer={<Btn quiet disabled={busy} onClick={()=>onShowItems(record.code)}>查看此 PCN 的全部物料</Btn>}>
    {record.trigger_note&&<p className={record.trigger_status==='WAITING'?'gap-note':'hint'}>{record.trigger_note}</p>}
    <dl className="contact-details">{facts.map(([label,value])=>
      <div key={label}><dt>{label}</dt><dd>{value||EMPTY_DISPLAY}</dd></div>)}</dl>
    <div className="announcement-content">
      {[['变更前',details[fullDescriptions[0]]],['变更后',details[fullDescriptions[1]]],['潜在影响',record.impact]].map(
        ([label,value])=><section key={label}><h3>{label}</h3><p>{value||EMPTY_DISPLAY}</p></section>)}
      {details['变更相关佐证资料']&&<p className="hint">MES 已登记变更佐证资料，可在原变更单中核对。</p>}
    </div>
    {record.is_closed?<p className="hint">该 MES 记录仅供查阅，不能转入内部评估。</p>
      :record.internal_id?<Btn onClick={()=>onOpenInternal(record.internal_id)}>查看 {record.internal_id} · {record.internal_state}</Btn>
      :record.out_of_scope?null
      :!record.in_erp_item?<p className="gap-note">该料号尚未由 ERP 同步入库，待 ERP 推入后即可转入评估。</p>
      :!matches.length?<p className="gap-note">请先核实该料号与厂商的有效供货关系，再转入评估。</p>
      :canEdit&&!editing?<Btn onClick={()=>setEditing(true)}>转入内部 PCN 评估</Btn>:null}
    {editing&&!record.is_closed&&!record.out_of_scope&&<form className="admin-form" onSubmit={convert}>
      <p className="hint">仅建立内部评估单。核对变更和供货来源后，须另行确认下发重认证。</p>
      <div className="grid">
        <Field required label="变更类型" value={kind} options={['','人员变更','设备变更','原材料变更','工艺变更','其他变更']} onChange={setKind}/>
        <Field required label="计划生效日" type="date" value={effective} onChange={setEffective}/>
        <Field required label="评估的供货范围" value={supplier} onChange={setSupplier} options={[
          ['','请选择'],...matches.map(s=>[s.code,s.code+' · '+record.supplier_name])]}/>
        <Field required label="客户通知要求或计划" maxLength={1000} value={plan} onChange={setPlan}/>
      </div>
      <label>变更内容及原因<textarea required maxLength={1000} value={reason} onChange={e=>setReason(e.target.value)}/></label>
      <ErrorText error={error}/><button disabled={busy}>确认建立待评估单</button>
    </form>}
  </AnnouncementDialog>;
}

export default function MesPcnRecords({onOpenInternal,internalVersion=0,onSynced}) {
  const {data:overview,refresh:refreshOverview}=useApp();
  const canEdit=overview.user.role==='reviewer',pending=new URLSearchParams(location.search).get('mes')==='pending';
  const [query,setQuery]=useState(''),[code,setCode]=useState(''),[page,setPage]=useState(1);
  const [environmental,setEnv]=useState(pending?'yes':''),[erp,setErp]=useState(''),[linked,setLinked]=useState(pending?'no':'');
  const [flow,setFlow]=useState(pending?openOnly:'');
  const [syncing,setSyncing]=useState(false),[syncMessage,setSyncMessage]=useState('');
  const [result,setResult]=useState(null),[version,refresh]=useState(0),[selected,select]=useState(null);
  const filtered=Boolean(query.trim()||code||environmental||erp||linked||flow);
  const url='/api/mes/pcn?'+new URLSearchParams({query:query.trim(),code,page,environmental,erp,linked,
    ...(flow===openOnly?{open_only:'yes'}:flow?{flow_status:flow}:{})});
  const previousSync=useRef(null);
  useEffect(()=>{
    const request=new AbortController();
    const timer=setTimeout(()=>{
      api(url,undefined,request.signal).then(data=>{
        if(!request.signal.aborted)setResult({url,version,data});
      }).catch(error=>{if(!request.signal.aborted)setResult(prev=>({url,version,error,data:prev?.url===url?prev.data:null}));});
    },180);
    return ()=>{clearTimeout(timer);request.abort();};
  },[url,version,internalVersion]);
  function showItems(pcnCode) {
    select(null);setCode(pcnCode);setQuery('');setPage(1);setEnv('');setErp('');setLinked('');setFlow('');
  }
  const ready=result?.url===url&&result.version===version;
  const data=result?.url===url?result.data:null,last=data?.last_run;
  useEffect(()=>{
    const finished=data?.last_success?.finished_at;
    if(!finished)return;
    if(previousSync.current&&previousSync.current!==finished)onSynced?.();
    previousSync.current=finished;
  },[data?.last_success?.finished_at,onSynced]);
  useEffect(()=>{
    if(last?.status!=='running')return;
    const id=setTimeout(()=>refresh(v=>v+1),3000);return ()=>clearTimeout(id);
  },[last?.status,version]);
  async function syncNow(){
    setSyncing(true);setSyncMessage('');
    try{const r=await api('/api/mes/pcn/sync',{});
      setSyncMessage(r.status==='running'?'已在后台同步。':r.status==='failed'?r.message:'五分钟内已发起过同步，可查看最近结果。');
      refresh(v=>v+1);
    }catch(e){setSyncMessage(e.message)}finally{setSyncing(false)}
  }
  function openInternal(id){select(null);refresh(v=>v+1);onOpenInternal(id);refreshOverview().catch(()=>{});}
  const filters=[['影响描述关键词',environmental,setEnv,'包含“环保”','不含“环保”'],['ERP 料号',erp,setErp,'已同步','待同步'],
    ['内部评估',linked,setLinked,'已转入','未转入']];
  return <Panel title="MES 供应商变更记录">
    <p className="hint">2026 年 12 月 1 日前进入审批的历史单仅供查阅，不纳入环保评估。缺少状态或进入审批时间时不自动转入。员工确认下发后供应商才会收到重认证任务。</p>
    <div className="toolbar">
      <Field label="查询 MES 变更" type="search" placeholder="PCN 编码、物料编码、供应商或厂家型号"
        value={query} maxLength={256} onChange={value=>{setQuery(value);setPage(1);}}/>
      {code&&<><span>当前 PCN　{code}</span><Btn quiet onClick={()=>showItems('')}>查看全部 PCN</Btn></>}
      <Field label="MES 流程状态" value={flow} options={statusOptions(result?.data?.flow_status_counts,flow)}
        onChange={value=>{setFlow(value);setPage(1);}}/>
      {filters.map(([label,value,set,yes,no])=><Field key={label} label={label} value={value} options={[['','全部'],['yes',yes],['no',no]]} onChange={v=>{set(v);setPage(1);}}/>)}
      {filtered&&!code&&<Btn quiet onClick={()=>showItems('')}>清除筛选</Btn>}
      <Btn quiet onClick={()=>refresh(v=>v+1)}>刷新列表</Btn>
      {canEdit&&<Btn quiet disabled={syncing||last?.status==='running'} onClick={syncNow}>立即同步 MES</Btn>}
    </div>
    {syncMessage&&<p role="status">{syncMessage}</p>}
    {ready&&<ErrorText error={result.error}/>}
    {!ready&&!data&&<p role="status">正在读取 MES 变更记录…</p>}
    {data&&<>
      <p className="hint" role="status">共 {data.pcn_count} 份 PCN，{data.total} 条物料明细
        {data.last_success&&' · 最近成功同步 '+localMinute(data.last_success.finished_at)}</p>
      {last?.status==='failed'&&<p className="gap-note" role="status">最近一次同步失败。{last.message}</p>}
      {last?.status==='running'&&<p className="hint" role="status">正在从 MES 同步。</p>}
      <Table rows={data.records.map(mesRow)} cols={columns} columnLabels={headings}
        compactColumns={['code','item','flow_status','approval_time','internal_status','trigger_note']}
        mobileColumns={['code','item','flow_status','approval_time','internal_status']}
        empty={filtered?'没有匹配的 MES 变更记录。':'暂无已同步的 MES 变更记录。'}
        actions={row=><><Btn link onClick={()=>select(row)}>查看变更详情</Btn>
          {row.internal_id&&!row.is_closed&&<Btn link onClick={()=>openInternal(row.internal_id)}>查看评估单</Btn>}</>}/>
      {data.total>data.page_size&&<Pager label="MES 变更记录" page={data.page}
        pages={Math.ceil(data.total/data.page_size)} onChange={n=>{select(null);setPage(n);}}/>}
    </>}
    {selected&&<PcnDetail record={selected} onClose={()=>select(null)} onShowItems={showItems} onOpenInternal={openInternal} canEdit={canEdit}/>}
  </Panel>;
}
