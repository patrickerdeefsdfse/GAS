import Pager from './Pager';
import {CatalogControls,CatalogTable,useCatalog} from './Catalog';
import ErpPendingReview from './ErpPendingReview';
import React,{useEffect,useRef,useState} from 'react';
import {api,decode,terms} from './domain';
import {Btn,ErrorText,Field,Panel,SearchTable,Table,useApp} from './ui';

const coreKinds={suppliers:'供应商',items:'物料',sources:'供货关系',bom:'BOM',orders:'订单事件'};
const kinds={...coreKinds,manufacturers:'制造商及型号',processes:'供货工艺关系'};
const views={batches:'批次回执',legacy:'旧接口收件箱',suppliers:'供应商',items:'物料与供货、BOM',orders:'订单事件'};
const statuses={APPLIED:'已写入',PROCESSED:'全部处理完成',PARTIAL:'部分失败',ERROR:'处理失败',
  OPEN:'已关联认证流程',REUSED:'复用已有认证',SKIPPED:'已跳过',PENDING:'已收件，待处理'};
const catalogKeys={manufacturers:['item','manufacturer_code','model_code'],
  processes:['item','supplier','manufacturer_code','model_code','organization']};
const receiptFields={suppliers:['code'],items:['item'],sources:['item','supplier','mpn','brand'],
  bom:['project','bom','version','item_count'],orders:['task'],...catalogKeys};
const columnLabels={batch_id:'批次编号',batch_kind:'数据类型',received_at:'接收时间',data_scope:'数据范围',
  outcome:'处理结果',task:terms.flowNumber,row_count:'总行数',result_counts:'逐行统计',row:'原报文行号',item_count:'成员数',
  available_suppliers:'可选供应商',manufacturer_code:'制造商编码',manufacturer_name:'制造商名称',model_code:'型号编码',
  model_name:'型号名称',organization:'组织',model_match:'型号匹配',line_id:'子件行号',quantity:'用量',unit:'单位',
  is_pro:'工艺标记',is_touch:'接触标记',replacement_list:'替代料号'};
const legacyActions={syncsupplier:'供应商',syncpart:'物料',syncpartmpnrel:'制造商及型号',
  syncpartsupplierrel:'供货关系',syncbom:'BOM',syncflow:'旧认证流程',syncpartcategory:'物料分类',syncuser:'用户资料'};
const legacyStatus={0:'已收件，待处理',1:'已处理',2:'含处理失败'};
const legacyColumns=['message_id','api_name','legacy_kind','outcome','row_count','result_counts','received_at'];
const legacyLabels={...columnLabels,message_id:'消息编号',api_name:'旧接口',legacy_kind:'数据类型',reason:'处理说明'};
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

function sampleKey(...values) {
  return values.some(value=>typeof value==='string'&&value.startsWith('QA-'));
}

function useErpRead(url,version) {
  const [state,setState]=useState(null);
  useEffect(()=>{
    if(!url) return;
    const request=new AbortController();
    api(url,undefined,request.signal).then(data=>{
      if(!request.signal.aborted) setState({url,version,data});
    }).catch(error=>{
      if(!request.signal.aborted) setState({url,version,error});
    });
    return ()=>request.abort();
  },[url,version]);
  return state&&state.url===url&&state.version===version?state:{loading:Boolean(url)};
}

function legacyUrl(selection) {
  const {kind,message_id,digest}=selection;
  return '/api/erp-console/legacy?'+new URLSearchParams({kind,message_id,digest});
}

function legacyRow(row) {
  return {...row,
    legacy_kind:legacyActions[String(row.kind||row.api_name).toLowerCase()]||row.kind,
    outcome:legacyStatus[row.total_status]||statuses[row.total_status]||'待核对',
    result_counts:`已处理 ${row.applied??0} · 待处理 ${row.pending??0} · 失败 ${row.failed??0}`};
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
        <Table rows={result.data.summary.map(row=>({...row,kind:legacyActions[row.kind]||row.kind}))}
          cols={['kind','batches','pending_batches','last_success_at']} columnLabels={{kind:'接口',batches:'已收批次',
            pending_batches:'含待处理行的批次',last_success_at:'最近一批全部处理成功的收件时间'}}/>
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
    <p className="hint">按原报文行展示。主数据核对反映当前查到的料号和供应商；不会据此下发认证、确认供应关系或发布项目 BOM。</p>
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

function LegacyDetails({loaded,detailUrl,version}) {
  if(loaded.loading) return <p className="hint" role="status">正在读取旧接口回执…</p>;
  if(loaded.error) return <ErrorText error={loaded.error}/>;
  const message=loaded.data?.message;
  if(!message) return null;
  const summary=legacyRow(message);
  const rows=(message.rows||[]).map(row=>({...row,outcome:statuses[row.status]||legacyStatus[row.status]||'待核对'}));
  const columns=['row','outcome','reason'];
  return <>
    <p className="document-summary">{summary.legacy_kind} · {summary.outcome} · {summary.result_counts}</p>
    <div className="actions"><a href={detailUrl+'&download=1'} download>下载原始报文（JSON）</a></div>
    <SearchTable rows={rows} cols={columns} mobileColumns={columns} columnLabels={legacyLabels}
      empty="这条消息暂无逐行结果。"/>
    {previewFields[message.kind]&&<LegacyPreview key={detailUrl} kind={message.kind} detailUrl={detailUrl} version={version}/>}
  </>;
}

function withScope(row,demo) {
  return {...row,demo,data_scope:demo?'联调演示':'业务数据'};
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

function BomDetails({loaded}) {
  if(loaded.loading) return <p className="hint" role="status">正在读取 BOM 成员…</p>;
  if(loaded.error) return <ErrorText error={loaded.error}/>;
  const rows=(loaded.data?.items||[]).map(row=>({...row,available_suppliers:(row.options||[]).map(option=>option.supplier)}));
  const columns=['item','description','supplier','available_suppliers'];
  const engineering=loaded.data?.erp,components=engineering?.components||[];
  const componentColumns=['line_id','item','quantity','unit','is_pro','is_touch','replacement_list'];
  return <><SearchTable rows={rows} cols={columns} mobileColumns={columns} columnLabels={columnLabels}
    empty="这个 BOM 暂无成员。"/>
    {components.length>0&&<><h3>ERP 子件明细 · {engineering.version}</h3>
      <SearchTable rows={components} cols={componentColumns} mobileColumns={componentColumns} columnLabels={columnLabels}/></>}
  </>;
}

function ItemDetails({code,scope}) {
  const sources=useCatalog('relations',{scope,item:code});
  const boms=useCatalog('boms',{scope,linked_item:code});
  const [picked,pick]=useState(null),[retry,setRetry]=useState(0);
  const selected=boms.rows.find(r=>r.project===picked?.project&&r.bom===picked?.bom);
  const detail=useErpRead(selected?'/api/bom/sources?'+new URLSearchParams({project:selected.project,bom:selected.bom}):null,retry);
  return <div className="erp-item-detail">
    <h3>供货关系 · {code}</h3>
    {(!sources.loading&&!sources.error||sources.hasColumns)&&<Table label="供货关系" rows={sources.rows} cols={['supplier','brand','mpn','active','exempt']}
      {...sources.tableFilters} empty={sources.loading?'正在读取…':sources.error?'读取失败，请重试或清除筛选。':'当前范围内没有该物料的供货关系。'}/>}
    <CatalogControls catalog={sources}/>
    <h3>关联 BOM</h3>
    {(!boms.loading&&!boms.error||boms.hasColumns)&&<Table label="关联 BOM" rows={boms.rows} cols={['project','bom','is_parent']}
      {...boms.tableFilters} columnLabels={{is_parent:'物料位置'}} empty={boms.loading?'正在读取…':boms.error?'读取失败，请重试或清除筛选。':'当前范围内没有关联 BOM。'}
      renderCell={(key,row)=>key==='is_parent'?(row.is_parent?'母件':'子件'):key==='bom'?
        <Btn link aria-expanded={row===selected} onClick={()=>pick(row===selected?null:row)}>{row.bom}</Btn>:null}/>}
    <CatalogControls catalog={boms}/>
    {selected&&<section aria-label="BOM 成员">
      <div className="toolbar"><h3>{selected.project} · {selected.bom} 成员</h3>
        <Btn quiet onClick={()=>pick(null)}>收起成员</Btn></div>
      <BomDetails loaded={detail}/>
      {detail.error&&<Btn quiet onClick={()=>setRetry(n=>n+1)}>重试读取</Btn>}
    </section>}
  </div>;
}

const lookups=[['item','物料编码或名称'],['relation','供应商、品牌或厂家型号'],['bom','项目或 BOM 编号']];
function ItemLinks({scope}){
  const [lookup,setLookup]=useState('item'),[q,setQ]=useState(''),[expanded,expand]=useState(null);
  const catalog=useCatalog('items',{scope,links:1,q,...(lookup==='item'?{}:{lookup})});
  const rows=catalog.rows.map(r=>withScope(r,sampleKey(r.code)));
  const headers={code:'物料编码',description:'物料描述',relation_count:'供货关系',bom_count:'关联 BOM',data_scope:'数据范围'};
  return <>
    <div className="toolbar monitor-filters erp-item-query">
      <Field label="查找方式" value={lookup} options={lookups} onChange={v=>{setLookup(v);setQ('');expand(null);}}/>
      <Field type="search" label="搜索" placeholder={lookups.find(([id])=>id===lookup)[1]}
        maxLength={100} value={q} onChange={v=>{setQ(v);expand(null);}}/>
      <span className="hint">点料号展开供货关系和 BOM，再点 BOM 编号查看成员。</span>
    </div>
    {(!catalog.loading&&!catalog.error||catalog.hasColumns)&&<Table label="物料与供货、BOM" cols={Object.keys(headers)}
      columnLabels={headers} rows={rows} {...catalog.tableFilters}
      empty={catalog.loading?'正在读取…':'当前范围内没有匹配的物料。'}
      renderCell={(key,row)=>key==='code'?<button type="button" className="link erp-item-toggle"
        aria-expanded={expanded===row.code} onClick={()=>expand(expanded===row.code?null:row.code)}>{row.code}</button>:null}
      rowDetail={row=>expanded===row.code&&<ItemDetails key={row.code} code={row.code} scope={scope}/>}/>}
    <CatalogControls catalog={catalog}/>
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
    const task=taskIds.get(String(row.task));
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
      {view==='legacy'&&<p className="hint">查看旧接口的来件、逐行处理情况及原始报文。接收成功只表示报文已保存，待处理的行尚未进入业务流程。</p>}
      {view==='orders'&&<p className="hint">订单事件记录接收时的处理结果。点击「查看流程」可核对当前流程状态。</p>}
      {view==='items'?<ItemLinks key={scope+':'+version} scope={scope}/>:view==='legacy'?<LegacyInbox version={version} select={select}/>:listState.loading?<p className="hint" role="status">正在读取 ERP 记录…</p>:
        listState.error?<><ErrorText error={listState.error}/><Btn quiet onClick={()=>setVersion(value=>value+1)}>重试读取</Btn></>:
          masterCatalog?<CatalogTable key={view+':'+scope} kind={masterCatalog} filters={{scope}}
            prepare={records=>overviewRows({[masterCatalog]:records},view)} cols={columns} mobileColumns={mobileColumns}
            columnLabels={columnLabels} actions={rowAction}/>:<SearchTable key={view+':'+scope} rows={rows} cols={columns} mobileColumns={mobileColumns}
            columnLabels={view==='legacy'?legacyLabels:columnLabels} filters={listFilters} actions={rowAction}
            empty={view==='legacy'?'暂未收到 ERP 通过旧接口推送的报文。':
              scope==='demo'?`暂无联调演示${views[view]}。相关推送完成后会在这里显示。`:`当前范围暂无${views[view]}。`}/>}
    </Panel>
  </>;
}
