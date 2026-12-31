import {receiptNote} from './erpDisplay.js';
import {ErpReadiness} from './ErpReadiness';
import Pager from './Pager';
import {CatalogTable} from './Catalog';
import ErpPendingReview from './ErpPendingReview';
import React,{useEffect,useRef,useState} from 'react';
import {api,decode,terms} from './domain';
import {Btn,ErrorText,Field,Panel,SearchTable,Table,useApp} from './ui';
import ItemLinks,{columnLabels,sampleKey,useErpRead,withScope} from './ItemLinks';

const coreKinds={suppliers:'供应商',items:'物料',sources:'供货关系',bom:'BOM',orders:'订单事件'};
const kinds={...coreKinds,manufacturers:'制造商及型号',processes:'供货工艺关系'};
const views={batches:'批次回执',legacy:'接口收件箱',suppliers:'供应商',items:'物料与供货、BOM',orders:'订单事件'};
const statuses={APPLIED:'已写入',PROCESSED:'全部处理完成',PARTIAL:'部分失败',ERROR:'处理失败',
  OPEN:'已关联认证流程',REUSED:'复用已有认证',SKIPPED:'已跳过',PENDING:'已收件，待处理'};
const catalogKeys={manufacturers:['item','manufacturer_code','model_code'],
  processes:['item','supplier','manufacturer_code','model_code','organization']};
const receiptFields={suppliers:['code'],items:['item'],sources:['item','supplier','mpn','brand'],
  bom:['project','bom','version','item_count'],orders:['task'],...catalogKeys};
const legacyActions={syncsupplier:'供应商',syncpart:'物料',syncpartmpnrel:'制造商及型号',
  syncpartsupplierrel:'供货关系',syncbom:'BOM',syncflow:'认证流程',syncpartcategory:'物料分类',syncuser:'用户资料'};
const legacyStatus={0:'已收件，待处理',1:'已处理',2:'含处理失败'};
const legacyColumns=['message_id','api_name','legacy_kind','outcome','row_count','result_counts','received_at'];
const legacyLabels={...columnLabels,message_id:'消息编号',api_name:'接口',legacy_kind:'数据类型',reason:'回执说明',current_review:'当前复核结果',
  retry_status:'自动复核',auto_retry_reason:'复核说明',delivery_hint:'办理与通知条件'};
const retryLabels={waiting:'待补资料',ready:'资料已齐，待自动复核',manual:'仅人工核对',applied:'已自动补发',skipped:'已复用或跳过'};
const previewFields={syncsupplier:['supplier','name','source_status'],
  syncpart:['item','description','organization','category_code','revision','source_status'],
  syncpartmpnrel:['item','manufacturer_code','manufacturer_name','model_id','model_name','organization','source_status','references'],
  syncpartsupplierrel:['item','supplier','manufacturer','model_id','model_name','source_status','default_status','references'],
  syncflow:['item','supplier','manufacturer','model_id','model_name','flow_type','owner','ce','references','duplicate_of'],
  syncbom:['item','item_id','child_count','references'],syncpartcategory:['category_code','name','source_status']};
const previewLabels={...legacyLabels,source_status:'ERP 原状态值',default_status:'ERP 原默认标记',model_id:'型号 ID',
  manufacturer:'ERP 制造商字段',flow_type:'ERP 流程类型',owner:'ERP 原负责人',ce:'ERP 原 CE',references:'主数据核对',
  duplicate_of:'与此原始行重复',child_count:'子件行数',item_id:'ERP 物料 ID',category_code:'ERP 分类编码',
  replacement_list:'ERP 原替代引用',replacement_matches:'报文内对应料号',replacement_unresolved:'待核对的替代引用'};
const bomPreviewFields=['item','item_id','quantity','unit','is_pro','is_touch','replacement_list','replacement_matches','replacement_unresolved','references'];

function legacyUrl(selection) {
  const {kind,message_id,digest}=selection;
  return '/api/erp-console/legacy?'+new URLSearchParams({kind,message_id,digest});
}

function legacyRow(row) {
  return {...row,
    legacy_kind:legacyActions[String(row.kind||row.api_name).toLowerCase()]||row.kind,
    outcome:legacyStatus[row.total_status]||statuses[row.total_status]||'待核对',
    result_counts:`回执已处理 ${row.applied??0} · 原待处理 ${row.pending??0} · 失败 ${row.failed??0}`};
}

const inboxDefaults={method:'',status:'',q:'',from:'',to:''};
function LegacyInbox({version,select}) {
  const [filters,setFilters]=useState(inboxDefaults),[query,setQuery]=useState(inboxDefaults),[page,setPage]=useState(1);
  const [attempt,retry]=useState(0);
  const result=useErpRead('/api/erp-console/legacy?'+new URLSearchParams({...query,page}),version+':'+attempt);
  const field=(key,value)=>setFilters(current=>({...current,[key]:value}));
  const pages=Math.max(1,Math.ceil((result.data?.total||0)/(result.data?.limit||50)));
  return <>
    <form className="toolbar monitor-filters" onSubmit={event=>{event.preventDefault();select(null);setPage(1);setQuery({...filters});retry(attempt+1);}}>
      <Field label="接口" value={filters.method} onChange={value=>field('method',value)}
        options={[[ '', '全部接口'],...Object.entries(legacyActions)]}/>
      <Field label="处理状态" value={filters.status} onChange={value=>field('status',value)}
        options={[[ '', '全部状态'],['APPLIED','全部处理完成'],['PENDING','含待处理行'],['ERROR','含失败行']]}/>
      <Field label="消息编号或接口名" type="search" value={filters.q} onChange={value=>field('q',value)} maxLength={240}/>
      <Field label="接收日期从" type="date" value={filters.from} max={filters.to||undefined} onChange={value=>field('from',value)}/>
      <Field label="至" type="date" value={filters.to} min={filters.from||undefined} onChange={value=>field('to',value)}/>
      <button type="submit">查询</button>
    </form>
    {result.loading&&<p role="status">正在读取 ERP 收件记录…</p>}
    <ErrorText error={result.error}/>
    {result.data&&<>
      <details><summary>全部接口收件汇总</summary>
        <p className="hint">这里统计各批次保存的回执。后续已补齐的资料仍保留原回执，请以「待匹配复核」里的当前结果为准。</p>
        <Table rows={result.data.summary.map(row=>({...row,kind:legacyActions[row.kind]||row.kind}))}
          cols={['kind','batches','pending_batches','last_success_at']} columnLabels={{kind:'接口',batches:'已收批次',
            pending_batches:'回执含待处理行的批次',last_success_at:'最近一批全部处理成功的收件时间'}}/>
      </details>
      <Table rows={result.data.messages.map(legacyRow)} cols={legacyColumns} mobileColumns={legacyColumns}
        columnLabels={legacyLabels} actions={row=><Btn link onClick={()=>select(row)}>查看逐行回执</Btn>}
        empty="没有符合条件的 ERP 收件记录。"/>
      <Pager label="ERP 收件记录" page={page} pages={pages} count={'共 '+result.data.total+' 批'}
        onChange={n=>{select(null);setPage(n);}}/>
    </>}
  </>;
}

function LegacyPreview({detailUrl,kind,version}) {
  const [page,setPage]=useState(1),[parent,setParent]=useState(null);
  const fields=['row',...(parent?bomPreviewFields:previewFields[kind]||[])];
  const url=detailUrl+'&'+new URLSearchParams({preview:'1',page,...(parent?{parent}:{})});
  const loaded=useErpRead(url,version), result=loaded.data?.preview;
  function changeParent(next) {setParent(next);setPage(1);}
  return <>
    <h3>{parent?`BOM 子件 · ${result?.parent_item||`原报文第 ${parent} 行`}`:'报文业务字段'}</h3>
    <p className="hint">按原报文行展示。「主数据核对」显示当前查到的料号和供应商。查看报文不会下发认证、确认供货关系或发布项目 BOM。</p>
    {parent&&<><Btn quiet onClick={()=>changeParent(null)}>返回 BOM 父项</Btn>
      <p className="hint">用量保留 ERP 原值，未提供单位时留空。替代引用仅在同一报文内按物料 ID 核对料号；有冲突或无对应项时需要人工核对。</p></>}
    {loaded.loading?<p className="hint" role="status">正在读取业务字段…</p>:<ErrorText error={loaded.error}/>}
    {result&&<>
      <SearchTable key={url} paginate={false} rows={result.rows} cols={fields} mobileColumns={fields} columnLabels={previewLabels}
        empty="这条报文没有可预览的记录。"
        actions={!parent&&kind==='syncbom'?row=>row.child_count>0&&<Btn link onClick={()=>changeParent(row.row)}>查看子件</Btn>:undefined}/>
      <Pager label="报文业务字段" page={page} pages={Math.ceil(result.total/(result.page_size||50))}
        count={'共 '+result.total+' 行'} onChange={setPage}/>
    </>}
  </>;
}

function FlowRetryHint({eligible}){
  if(eligible===false)return <p className="hint">本批不参与定时复核。启用前收到的批次、已被新版替代的批次或服务未启用时，系统不会自动补发。请先核对最新回执和已有流程。</p>;
  if(eligible!==true)return <p className="hint">本批暂无自动复核信息。请先核对逐行回执和已有流程，再决定是否补发。</p>;
  return <p className="hint">系统每 5 分钟复核本批待处理的自动申请（TYPE=1）。主档有效、资料齐全且供货来源唯一时才处理，已有在办流程或有效认证时优先复用。人工申请（TYPE=0）不自动补发。</p>;
}

function LegacyDetails({loaded,detailUrl,version}) {
  const {navigate}=useApp();
  if(loaded.loading) return <p className="hint" role="status">正在读取接口回执…</p>;
  if(loaded.error) return <ErrorText error={loaded.error}/>;
  const message=loaded.data?.message;
  if(!message) return null;
  const summary=legacyRow(message);
  const flow=message.kind==='syncflow';
  const rows=(message.rows||[]).map(row=>({...row,
    reason:receiptNote(row.reason),current_review:receiptNote(row.current_review),auto_retry_reason:receiptNote(row.auto_retry_reason),
    outcome:row.account_hold?terms.accountHold:statuses[row.status]||legacyStatus[row.status]||'待核对',
    retry_status:row.account_hold&&row.auto_retry==='applied'?'已自动建单，暂存':
      row.auto_retry?(retryLabels[row.auto_retry]||'待核对'):''}));
  const columns=['row','outcome','reason'];
  if(rows.some(row=>row.current_review))columns.push('current_review');
  if(flow&&rows.some(r=>r.auto_retry))columns.push('retry_status','auto_retry_reason');
  const hasDelivery=flow&&rows.some(r=>r.delivery_hint);
  if(hasDelivery)columns.push('delivery_hint');
  return <>
    <p className="document-summary">{summary.legacy_kind} · {summary.outcome} · {summary.result_counts}</p>
    {flow&&<FlowRetryHint eligible={message.auto_retry_eligible}/>}
    {flow&&<p className="hint">SyncFlow 中的供应商是分销商。料号、分销商代码和制造商型号与档案唯一匹配后，系统会建立缺少的供货关系。已停用或免认证的关系沿用原设置。</p>}
    {message.kind==='syncpartsupplierrel'&&<p className="hint">原回执保留接收时的结果。当前复核为「后续已补齐」的行无需补传。系统每 5 分钟复核最新批次，资料齐全且来源唯一时自动补齐。</p>}
    {flow&&rows.some(row=>row.account_hold)&&<p className="hint">暂存的 ERP 自动申请已保留流程编号。请核实供应商账号开通和激活情况。取得办理权限后才开始计时，无需重复补发。</p>}
    {hasDelivery&&<p className="hint">「办理与通知条件」显示供应商当前账号和邮件设置。流程已创建不代表邮件已送达或供应商已读。</p>}
    <div className="actions"><a href={detailUrl+'&download=1'} download>下载原始报文（JSON）</a></div>
    <SearchTable rows={rows} cols={columns} mobileColumns={columns} columnLabels={legacyLabels}
      actions={flow&&rows.some(r=>r.task_id)?row=>row.task_id&&
        <Btn link onClick={()=>navigate(terms.history,{task:row.task_id})}>{terms.viewFlow}</Btn>:undefined}
      empty="这条消息暂无逐行结果。"/>
    {previewFields[message.kind]&&<LegacyPreview key={detailUrl} kind={message.kind} detailUrl={detailUrl} version={version}/>}
  </>;
}

function batchRow(batch) {
  const {counts={}}=batch;
  return withScope({...batch,batch_kind:kinds[batch.kind]||batch.kind,
    outcome:statuses[batch.status]||batch.status,
    result_counts:Object.entries(counts).filter(([,count])=>count>0).map(([status,count])=>`${statuses[status]||status} ${count}`).join(' · ')},
  Boolean(batch.demo));
}

function overviewRows(data,view) {
  switch(view) {
    case 'suppliers':return (data.suppliers||[]).map(row=>withScope({...row,supplier_code:row.code},sampleKey(row.code)));
    case 'orders':return (data.order_events||[]).map(event=>{
      const payload=decode(event.payload,{}),result=decode(event.result,{});
      return withScope({...payload,event_id:event.id,occurred_at:event.occurred_at,
        outcome:statuses[result.status]||result.status,reason:result.reason,task:result.task},
      sampleKey(event.id,payload.order_no,payload.item,payload.supplier));
    });
    default:return [];
  }
}

const overviewColumns={suppliers:['supplier_code','name','active','address','source','synced_at'],
  orders:['order_no','line','item','supplier','mpn','brand','outcome','task','reason','event_id','occurred_at']};
const mobileOverview={...overviewColumns,suppliers:['supplier_code','name','active','address'],
  orders:['order_no','line','item','supplier','outcome','task','reason']};

function ReceiptDetails({loaded,selection,onReference,flowAction}) {
  if(loaded.loading) return <p className="hint" role="status">正在读取逐行回执…</p>;
  if(loaded.error) return <ErrorText error={loaded.error}/>;
  const batch=loaded.data?.batch;
  if(!batch) return null;
  const summary=batchRow(batch);
  const rows=(batch.rows||[]).map(row=>({...row,outcome:statuses[row.status]||row.status}));
  const fields=receiptFields[selection.kind]||[];
  const columns=['row','outcome',...fields,'reason'];
  const labels=selection.kind==='suppliers'?{...columnLabels,code:'供应商编码'}:columnLabels;
  return <><p className="document-summary">{summary.data_scope} · {summary.outcome} · {batch.row_count} 行</p>
    <SearchTable rows={rows} cols={columns} mobileColumns={columns} columnLabels={labels}
      actions={selection.kind==='orders'?flowAction:catalogKeys[selection.kind]&&
        (row=>row.item&&<Btn link onClick={()=>onReference(selection.kind,row)}>查看同步资料</Btn>)}
      empty="此批次没有逐行结果。" filters={{outcome:[...new Set(rows.map(row=>row.outcome).filter(Boolean))]}}/>
  </>;
}

function CatalogRecord({loaded}) {
  if(loaded.loading) return <p className="hint" role="status">正在读取 ERP 同步资料…</p>;
  if(loaded.error) return <ErrorText error={loaded.error}/>;
  if(!loaded.data) return null;
  const {kind,record,manufacturer_match:match}=loaded.data;
  const matchNames={MATCHED:'已匹配型号',NEEDS_MODEL:'待补厂家或型号',CATALOG_MISSING:'待同步型号',CATALOG_DISABLED:'型号已停用'};
  const columns=[...catalogKeys[kind],...(kind==='manufacturers'?['manufacturer_name','model_name','brand','organization']:['model_match']),
    'active','updated_at'];
  const row={...record,model_match:matchNames[match?.state]};
  return <SearchTable rows={[row]} cols={columns} mobileColumns={columns} columnLabels={columnLabels}/>;
}

export default function ErpConsole() {
  const {data,refresh,navigate}=useApp();
  const [view,setView]=useState('batches'),[scope,setScope]=useState('demo'),[selection,select]=useState(null);
  const [receiptKind,setReceiptKind]=useState('suppliers'),[receiptId,setReceiptId]=useState('');
  const [referenceUrl,setReferenceUrl]=useState(null);
  const [version,setVersion]=useState(0),[refreshing,setRefreshing]=useState(false),[refreshError,setRefreshError]=useState(null);
  const detailRef=useRef(null);
  const batches=useErpRead(view==='batches'?'/api/erp-console':null,version);
  const detailUrl=selection&& (view==='batches'
    ? '/api/erp-console?'+new URLSearchParams({kind:selection.kind,batch_id:selection.batch_id})
    : legacyUrl(selection));
  const detail=useErpRead(detailUrl,version);
  const reference=useErpRead(referenceUrl,version);

  useEffect(()=>{detailRef.current?.focus();setReferenceUrl(null);},[selection]);

  async function reload() {
    if(refreshing) return;
    setRefreshing(true);setRefreshError(null);
    try {await refresh();setVersion(value=>value+1);}
    catch(error){setRefreshError(error);}
    finally {setRefreshing(false);}
  }

  function changeView(next) {select(null);setView(next);}
  function changeScope(next) {select(null);setScope(next);}
  function findReceipt(event) {
    event.preventDefault();
    if(receiptId.trim()) select({kind:receiptKind,batch_id:receiptId.trim()});
  }
  function openReference(kind,row) {
    const query=new URLSearchParams(catalogKeys[kind].map(key=>[key,row[key]??'']));
    setReferenceUrl(`/api/erp-console/reference/${kind}?${query}`);
  }
  const inScope=row=>scope==='all'||row.demo===(scope==='demo');
  const rows=(view==='batches'?(batches.data?.batches||[]).map(batchRow):overviewRows(data,view)).filter(inScope);
  const listFilters=view==='batches'?
    {batch_kind:[...new Set(rows.map(row=>row.batch_kind))],outcome:[...new Set(rows.map(row=>row.outcome))]}:
    view==='orders'?{outcome:[...new Set(rows.map(row=>row.outcome).filter(Boolean))]}:{};
  const taskIds=new Map((data.tasks||[]).map(task=>[String(task.id),task.id]));
  function flowAction(row) {
    const task=taskIds.get(String(row.task))??(data.task_paging&&Number.isSafeInteger(Number(row.task))&&Number(row.task)>0?Number(row.task):undefined);
    return task!=null&&<Btn link onClick={()=>navigate(terms.history,{task})}>{terms.viewFlow}</Btn>;
  }
  let rowAction;
  if(view==='batches'||view==='legacy') rowAction=row=><Btn link onClick={()=>select(row)}>查看逐行回执</Btn>;
  if(view==='orders') rowAction=flowAction;
  const batchColumns=['batch_id','batch_kind','outcome','row_count','result_counts','received_at'];
  const columns=view==='legacy'?legacyColumns:[...(view==='batches'?batchColumns:overviewColumns[view]||[]),'data_scope'];
  const mobileColumns=view==='legacy'?legacyColumns:[...(view==='batches'?batchColumns:mobileOverview[view]||[]),'data_scope'];
  const selectionLabel=selection&&(view==='batches'?`批次 ${selection.batch_id}`:
    `消息 ${selection.message_id}`);
  const masterCatalog=view==='suppliers'?'suppliers':null;
  const listState=view==='batches'?batches:{};

  return <>
    {view!=='legacy'&&<p className="gap-note"><strong>联调演示</strong> · QA- 开头的主数据和订单仅用于验证接口及测试认证流程。</p>}
    <div className="toolbar monitor-filters">
      {view!=='legacy'&&<Field label="数据范围" aria-label="数据范围" value={scope} options={[
        ['demo','联调演示'],['formal','业务数据'],['all','全部记录'],
      ]} onChange={changeScope}/>}
      <Btn quiet disabled={refreshing} onClick={reload}>{refreshing?'正在刷新…':'刷新 ERP 数据'}</Btn>
    </div>
    <ErrorText error={refreshError}/>
    {data.user?.role==='reviewer'&&<ErpPendingReview/>}
    {data.user?.role==='reviewer'&&<ErpReadiness/>}
    <div className="workbench-tabs" role="group" aria-label="ERP 联调数据类别">
      {Object.entries(views).map(([key,label])=><button key={key} type="button" aria-pressed={view===key}
        onClick={()=>changeView(key)}>{label}</button>)}
    </div>
    {view==='batches'&&<form className="toolbar monitor-filters" aria-label="按编号查回执" onSubmit={findReceipt}>
      <Field label="接口类型" aria-label="接口类型" value={receiptKind} onChange={setReceiptKind} options={Object.entries(kinds)}/>
      <Field label="批次编号" value={receiptId} onChange={setReceiptId} maxLength={120} required/>
      <button className="quiet" disabled={!receiptId.trim()}>查询回执</button>
    </form>}
    {selection&&<section ref={detailRef} tabIndex={-1} className="workspace-detail" aria-label={selectionLabel}>
      <Panel title={selectionLabel}>
        <div className="actions"><Btn quiet onClick={()=>select(null)}>关闭详情</Btn></div>
        {view==='batches'?<ReceiptDetails loaded={detail} selection={selection} onReference={openReference} flowAction={flowAction}/>:
          <LegacyDetails loaded={detail} detailUrl={detailUrl} version={version}/>}
        {referenceUrl&&<><h3>ERP 同步资料</h3><CatalogRecord loaded={reference}/></>}
        {detail.error&&<Btn quiet onClick={()=>setVersion(value=>value+1)}>重试读取</Btn>}
      </Panel>
    </section>}
    <Panel title={views[view]}>
      {view==='batches'&&<p className="hint">显示最近 100 个接收批次。逐行回执可核对失败原因与触发的任务。</p>}
      {view==='legacy'&&<p className="hint">查看接口的来件、逐行处理情况及原始报文。接收成功只表示报文已保存，待处理的行尚未进入业务流程。</p>}
      {view==='orders'&&<p className="hint">订单事件记录接收时的处理结果。点击「查看流程」可核对当前流程状态。</p>}
      {view==='items'?<ItemLinks key={scope+':'+version} scope={scope}/>:view==='legacy'?<LegacyInbox version={version} select={select}/>:listState.loading?<p className="hint" role="status">正在读取 ERP 记录…</p>:
        listState.error?<><ErrorText error={listState.error}/><Btn quiet onClick={()=>setVersion(value=>value+1)}>重试读取</Btn></>:
          masterCatalog?<CatalogTable key={view+':'+scope} kind={masterCatalog}
            filters={{scope,...(masterCatalog==='suppliers'&&scope==='formal'?{directory:'management'}:{})}}
            prepare={records=>overviewRows({[masterCatalog]:records},view)} cols={columns} mobileColumns={mobileColumns}
            columnLabels={columnLabels} actions={rowAction}/>:<SearchTable key={view+':'+scope} rows={rows} cols={columns} mobileColumns={mobileColumns}
            columnLabels={view==='legacy'?legacyLabels:columnLabels} filters={listFilters} actions={rowAction}
            empty={view==='legacy'?'暂未收到 ERP 通过接口推送的报文。':
              scope==='demo'?`暂无联调演示${views[view]}。相关推送完成后会在这里显示。`:`当前范围暂无${views[view]}。`}/>}
    </Panel>
  </>;
}
