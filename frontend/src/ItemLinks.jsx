import {sourceModel,erpLabel,modelCode} from './erpDisplay.js';
import React,{useEffect,useRef,useState} from 'react';
import {CatalogControls,useCatalog} from './Catalog';
import {api,localMinute,terms} from './domain';
import {Btn,ErrorText,Field,SearchTable,Table,useApp} from './ui';
import {statusName} from './TaskCenter';
import EmployeeDownloads from './EmployeeDownloads';

export const columnLabels={batch_id:'批次编号',batch_kind:'数据类型',received_at:'接收时间',data_scope:'数据范围',
  outcome:'处理结果',task:terms.flowNumber,row_count:'总行数',result_counts:'逐行统计',row:'原报文行号',item_count:'成员数',
  available_suppliers:'可选供应商',manufacturer_code:'制造商编码',manufacturer_name:'制造商名称',model_code:'型号编码',
  model_name:'型号名称',organization:'组织',model_match:'型号匹配',line_id:'子件行号',quantity:'用量',unit:'单位',
  is_pro:'工艺标记',is_touch:'接触标记',replacement_list:'替代料号'};

export function sampleKey(...values) {
  return values.some(value=>typeof value==='string'&&value.startsWith('QA-'));
}

export function withScope(row,demo) {
  return {...row,demo,data_scope:demo?'联调演示':'业务数据'};
}

export function useErpRead(url,version) {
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

function ItemDossierDownload({item,scope,supplier,project,bom}) {
  const [busy,setBusy]=useState(false),[error,setError]=useState(null),[result,setResult]=useState(null);
  const request=useRef(null),resume=useRef(null);
  const [progress,setProgress]=useState('');
  const byBom=Boolean(project&&bom);
  useEffect(()=>()=>request.current?.abort(),[]);

  async function download() {
    if(request.current)return;
    const controller=new AbortController();
    request.current=controller;
    setBusy(true);setError(null);setProgress('');
    try {
      const params=new URLSearchParams({scope,export:'dossier',download:'files',...(byBom?{project,bom}:{item})});
      if(!byBom&&supplier)params.set('supplier',supplier);
      const signal=controller.signal;
      let payload=resume.current||await api('/api/item?'+params,undefined,signal,{backgroundExport:!supplier});
      let delay=400;
      while(payload?.job&&!signal.aborted){
        if(!/^[a-f0-9]{32}$/.test(payload.job))throw Error('导出任务无效，请重新导出。');
        resume.current=payload;
        setProgress((payload.stage||'准备资料')+(payload.count>0?' · 已处理 '+payload.count.toLocaleString()+' 条':''));
        await new Promise(resolve=>setTimeout(resolve,delay));
        if(signal.aborted)return;
        payload=await api('/api/item-exports/'+payload.job,undefined,signal);
        delay=Math.min(delay+400,2500);
      }
      resume.current=null;
      if(!controller.signal.aborted)setResult(payload);
    } catch (e) {
      if(controller.signal.aborted)return;
      // Keep the job ID after a network interruption. A finished or invalid
      // job can only be retried by starting a fresh export.
      if(e.status&&e.status<500)resume.current=null;
      setError(e);
    } finally {
      if(!controller.signal.aborted){request.current=null;setBusy(false);}
    }
  }
  return <>
    <Btn link disabled={busy} onClick={download}>{busy?'正在准备…':error?(resume.current?'继续查看进度':'重试导出'):byBom?'导出该 BOM 明细及报告':supplier?'导出该供应商资料':'导出明细及报告'}</Btn>
    {busy&&progress&&<small className="hint" role="status"> {progress}</small>}
    {result&&<EmployeeDownloads files={result.files} lease={result.lease} warnings={result.warnings} onClose={()=>setResult(null)}
      title={[byBom?bom:item,supplier,'环保资料'].filter(Boolean).join(' · ')}/>}
    <ErrorText error={error}/>
  </>;
}

function BomDetails({loaded,supplemental}) {
  if(loaded.loading) return <p className="hint" role="status">正在读取 BOM 成员…</p>;
  if(loaded.error) return <ErrorText error={loaded.error}/>;
  const rows=(loaded.data?.items||[]).map(row=>({...row,available_suppliers:(row.options||[]).map(option=>option.supplier)}));
  const columns=['item','description','supplier','available_suppliers'];
  const engineering=loaded.data?.erp,components=engineering?.components||[];
  const componentColumns=['line_id','item','quantity','unit','is_pro','is_touch','replacement_list'];
  if(supplemental){
    const members=new Map(rows.map(r=>[r.item,r]));
    const covered=new Set(components.map(r=>r.item));
    const children=[...components,...rows.filter(r=>!covered.has(r.item))].map(r=>{
      const member=members.get(r.item);
      return {...member,...r,description:r.description||member?.description,
        replacement_list:r.replacement_list||r.substitutes||member?.replacement_list||member?.substitutes};
    });
    const cols=['line_id','item','description','quantity','unit','replacement_list','supplier','available_suppliers'].filter(key=>
      ['item','description','quantity','unit'].includes(key)||children.some(row=>row[key]!=null&&String(row[key]).length));
    return <SearchTable rows={children} cols={cols} mobileColumns={cols} columnLabels={columnLabels}
      searchLabel="搜索 BOM 子件" empty="这个 BOM 暂无成员。"/>;
  }
  return <><SearchTable rows={rows} cols={columns} mobileColumns={columns} columnLabels={columnLabels}
    empty="这个 BOM 暂无成员。"/>
    {components.length>0&&<><h3>子件明细{engineering.version&&' · '+erpLabel(engineering.version)}</h3>
      <SearchTable rows={components} cols={componentColumns} mobileColumns={componentColumns} columnLabels={columnLabels}/></>}
  </>;
}

function BomMembers({selected,close}){
  const [retry,setRetry]=useState(0);
  const detail=useErpRead('/api/bom/sources?'+new URLSearchParams({project:selected.project,bom:selected.bom}),retry);
  return <section aria-label="BOM 成员">
    <div className="toolbar"><h3>{erpLabel(selected.project)} · {selected.bom} 成员</h3>
      <Btn quiet onClick={close}>收起成员</Btn></div>
    <BomDetails loaded={detail} supplemental={selected.supplemental}/>
    {detail.error&&<Btn quiet onClick={()=>setRetry(n=>n+1)}>重试读取</Btn>}
  </section>;
}

function PendingBom({record,jump}) {
  const [shown,setShown]=useState(false);
  const {source,project,bom,version,parent_id,message_id,received_at,reason,sheet_url,components=[]}=record;
  const rows=shown?components.map(row=>({...row,master_status:row.has_master==null?'':row.has_master?'已收到':'待补'})):[];
  const columns=['line_id','item','item_id','description','quantity','unit','master_status'].filter(key=>
    ['item','description','quantity','unit'].includes(key)||rows.some(row=>row[key]!=null&&row[key]!==''));
  return <section className="erp-pending-bom" aria-label={source+' 待核对 BOM'}>
    <div className="toolbar">
      <strong>{source} 待核对 BOM · {bom}</strong>
      <Btn quiet aria-expanded={shown} onClick={()=>setShown(!shown)}>{shown?'收起子件':'查看子件'}（{components.length} 行）</Btn>
      {sheet_url?.startsWith('/api/catalog/item-clues.xlsx?')&&<a href={sheet_url} download>下载参考清单</a>}
    </div>
    <div className="erp-item-meta">
      {project&&<span>项目　{erpLabel(project)}</span>}
      {parent_id&&<span>母件 ID　{parent_id}</span>}
      {version&&<span>版本或作业号　{erpLabel(version)}</span>}
      {message_id&&<span>报文号　{message_id}</span>}
      {received_at&&<span>接收时间　{localMinute(received_at)}</span>}
    </div>
    {reason&&<p>{reason}</p>}
    {shown&&<SearchTable rows={rows} cols={columns} mobileColumns={columns} searchLabel="搜索待核对子件"
      searchColumns={[...columns,'substitutes']}
      searchPlaceholder="子件料号、名称或主档状态" columnLabels={{...columnLabels,item:'子件料号',item_id:'子件 ID',master_status:'物料主档'}}
      renderCell={(key,row)=>{
        if(key==='item'&&row.item&&row.has_master)return <Btn link onClick={()=>jump(row.item)}>{row.item}</Btn>;
        if(key==='description'&&row.substitutes)return <>{row.description&&<>{row.description}<br/></>}<small>替代料号　{row.substitutes}</small></>;
        return null;
      }}/>}
  </section>;
}

function pendingReceipts(data){
  return data?.has_parent_bom?[]:(data?.pending_boms||[]).filter(record=>record.source==='ERP');
}

function ItemClues({code,loaded:{data,loading,error},retry,jump,empty}) {
  if(loading)return <p className="hint" role="status">正在核对 {code} 的主档、BOM 和环保资料…</p>;
  if(error)return <div className="toolbar"><ErrorText error={error}/><Btn quiet onClick={retry}>重新核对料号</Btn></div>;
  const {has_master,has_parent_bom,has_environment,model,candidates=[],notices=[]}=data;
  const pending_boms=pendingReceipts(data),missingMaster=!has_master&&has_parent_bom;
  if(empty&&!has_master&&!has_parent_bom&&!pending_boms.length&&!notices.length)return <div className="empty" role="status">当前范围内没有匹配的物料或待核对 BOM，请核对完整料号。</div>;
  const missingBom=has_master&&has_parent_bom===false,missingMaterials=has_master&&has_environment===false;
  if(!empty&&!missingMaster&&!missingBom&&!missingMaterials&&!pending_boms.length&&!candidates.length&&!notices.length)return null;
  return <section className="erp-item-clues" aria-label={code+' 资料核对'}>
    {empty&&(has_master||has_parent_bom)&&<Btn link onClick={()=>jump(code)}>按料号查询 {code}</Btn>}
    {missingMaster&&!notices.length&&<p>可按产品 BOM 查看子件并导出明细。未提供的字段留空。</p>}
    {notices.map((notice,index)=><p key={index}>{notice}</p>)}
    {!has_master&&pending_boms.length>0&&<p><strong>{code} · 待补物料主档</strong>　请核对 ERP 母件料号并补推物料主档。</p>}
    {missingBom&&<p><strong>{code} · 缺母件 BOM</strong>　按料号导出仅包含本料号。如需子件明细，请核对 ERP 母件编号、版本和 BOM 推送记录。</p>}
    {missingMaterials&&(has_parent_bom?<p>可查看并导出产品明细，子件资料请按 BOM 分别核对。</p>:
      <p><strong>{code} · 待补环保资料</strong>　本料号尚未关联已发布的均质材料。可导出待补明细，空白检测值不代表合规。</p>)}
    {pending_boms.length>0&&<p className="hint">以下子件仅供核对，未计入正式 BOM、合规判定或产品导出。</p>}
    {pending_boms.map(record=><PendingBom key={JSON.stringify([record.source,record.bom,record.version,record.message_id])} record={record} jump={jump}/>)}
    {candidates.length>0&&<section aria-label="同型号候选物料" className="erp-item-candidates">
      <strong>同型号候选物料 · {model}</strong>
      <p className="hint">按物料名称中的型号匹配。点击料号单独查询。候选物料不建立母子关系，也不计入 {code} 的 BOM 或导出。</p>
      <Table label="同型号候选物料" rows={candidates} cols={['code','description','bom_count','relation_count']}
        columnLabels={{code:'候选料号',description:'物料名称',bom_count:'直接子件数',relation_count:'供货关系'}}
        renderCell={(key,row)=>key==='code'?<Btn link onClick={()=>jump(row.code)}>{row.code}</Btn>:null}/>
    </section>}
  </section>;
}

function ItemDetails({item,scope,selectBom,disabled,children}) {
  const {navigate,open}=useApp();
  const {code,makers=[],maker_count=0}=item;
  const sources=useCatalog('relations',{scope,item:code,profile:1},!item.supplemental);
  const boms=useCatalog('boms',{scope,linked_item:code,profile:1});
  const [picked,pick]=useState(null);
  const selected=boms.rows.find(r=>r.project===picked?.project&&r.bom===picked?.bom);
  const sourceHeaders={item:'物料编码',supplier:'供应商编码',supplier_name:'供应商名称',flow_status:'最新认证状态',
    flow_no:'相关流程',brand:'品牌 / 制造商',mpn:'厂家型号',active:'供货状态',is_default:'默认供货',manufacturer_code:'制造商编码',exempt:'免触发说明'};
  const sourceRows=sources.rows.map(r=>({...r,brand:erpLabel(r.source_brand??r.brand),mpn:sourceModel(r),
    flow_status:r.task_id?statusName({state:r.task_status,returned:r.returned,account_hold:r.account_hold}):'未关联'}));
  const noSupplier=makers.length?'已收到制造商资料，尚无对应的供应商供货关系。':'当前范围内没有该物料的供货关系。';
  return <div className="erp-item-detail">
    <div className="erp-item-meta">
      <strong>{code}</strong>
      {(item.category_code||item.category_name)&&<span>物料分类　{[item.category_code,item.category_name].filter(Boolean).join(' · ')}</span>}
      {item.organization&&<span>组织　{item.organization}</span>}
      {item.revision&&<span>修订版　{item.revision}</span>}
      {!item.supplemental&&<Btn link onClick={()=>open('item',{item:code})}>查看环保资料</Btn>}
    </div>
    {children}
    {!item.supplemental&&<><h3>供货关系 · {code}</h3>
    {(!sources.loading&&!sources.error||sources.hasColumns)&&<Table label="供货关系" rows={sourceRows} cols={Object.keys(sourceHeaders)}
      columnLabels={sourceHeaders} {...sources.tableFilters}
      actions={r=><ItemDossierDownload key={JSON.stringify([scope,code,r.supplier])} item={code} supplier={r.supplier} scope={scope}/>}
      empty={sources.loading?'正在读取…':sources.error?'读取失败，请重试或清除筛选。':noSupplier+' 请核对 ERP 物料与供应商关系推送。'}
      renderCell={(key,row)=>{
        if(key==='supplier')return row.supplier;
        if(key==='brand')return [row.brand,erpLabel(row.manufacturer_name)].filter((v,i,a)=>v&&a.indexOf(v)===i).join(' · ')||'—';
        if(key==='active')return row.active?'启用':row.supply_hold||'停用';
        if(key==='flow_no'&&row.task_id)return <Btn link onClick={()=>navigate(terms.history,{task:row.task_id})}>
          {row.flow_no||'#'+row.task_id} · 详情</Btn>;
        return null;
      }}/>}
    <CatalogControls catalog={sources}/></>}
    {makers.length>0&&<details className="erp-makers" open={!item.relation_count}>
      <summary>ERP 制造商与型号 · {maker_count} 条</summary>
      <p className="hint">制造商资料仅供核对。供货关系按料号和供应商编码匹配，包含 MES 确认的分销商。</p>
      <Table label="ERP 制造商与型号" rows={makers.map(m=>({...m,model_code:modelCode(m)}))} cols={['manufacturer_code','manufacturer_name','brand','model_name','model_code','active','origin']}
        columnLabels={{...columnLabels,model_name:'厂家型号',active:'型号状态',origin:'资料来源'}}
        renderCell={(k,r)=>k==='active'?(r.active==null?'—':r.active?'启用':'停用'):k==='origin'?(r.origin==='sources'?'供货关系':'制造商主档'):null}/>
    </details>}
    <h3>关联 BOM</h3>
    {(!boms.loading&&!boms.error||boms.hasColumns)&&<Table label="关联 BOM" rows={boms.rows} cols={['project','bom','is_parent']}
      actions={(selectBom||boms.rows.some(b=>b.supplemental))&&(b=><>{selectBom&&!b.supplemental&&<Btn link disabled={disabled} onClick={()=>selectBom(bomKey(b))}>选择并查看</Btn>}
        <ItemDossierDownload key={scope+bomKey(b)} project={b.project} bom={b.bom} scope={scope}/></>)}
      {...boms.tableFilters} columnLabels={{is_parent:'物料位置'}} empty={boms.loading?'正在读取…':boms.error?'读取失败，请重试或清除筛选。':
        '当前范围内未找到该料号作为母件或子件的 BOM。请核对 ERP 母件编号、子件清单和 BOM 同步回执。'}
      renderCell={(key,row)=>key==='is_parent'?(row.is_parent?'母件':'子件'):key==='bom'?
        <Btn link aria-expanded={row===selected} onClick={()=>pick(row===selected?null:row)}>{row.bom}</Btn>:null}/>}
    <CatalogControls catalog={boms}/>
    {selected&&<BomMembers key={bomKey(selected)} selected={selected} close={()=>pick(null)}/>}
  </div>;
}

const lookups=[['item','物料编码或名称'],['relation','供应商、品牌或厂家型号'],['bom','项目或 BOM 编号']];
export const bomKey=({project,bom})=>JSON.stringify([project,bom]);

// Page by part number. Expand manufacturer groups only after the page arrives
// so adding a model cannot split one item across pages or alter the totals.
function manufacturerRows(item){
  const groups=new Map();
  for(const maker of item.makers||[]){
    const key=maker.manufacturer_code?['code',maker.manufacturer_code]:
      maker.manufacturer_name?['name',maker.manufacturer_name]:['brand',maker.brand||''];
    const id=JSON.stringify([item.code,...key]);
    if(!groups.has(id))groups.set(id,[]);
    groups.get(id).push(maker);
  }
  if(!groups.size)return [{...item,rowKey:JSON.stringify([item.code]),model_name:erpLabel(item.model_name)}];
  const unique=values=>[...new Set(values.filter(Boolean))];
  return Array.from(groups,([rowKey,models])=>{
    const names=unique(models.map(m=>erpLabel(m.manufacturer_name)));
    const brands=unique(models.map(m=>erpLabel(m.brand)));
    const label=names.join('、')||models[0].manufacturer_code;
    const brand=unique([label,...brands]).join(' · ');
    const model_name=unique(models.map(m=>{
      const model=erpLabel(m.model_name)||modelCode(m);
      return brands.length>1&&m.brand&&model?erpLabel(m.brand)+' · '+model:model;
    })).join('\n');
    return {...item,rowKey,brand,model_name};
  });
}

export default function ItemLinks({scope,selectedBom,selectBom,disabled}){
  const [lookup,setLookup]=useState('item'),[q,setQ]=useState(''),[expanded,expand]=useState(null);
  const [backTo,setBackTo]=useState(''),[retry,setRetry]=useState(0),queryBar=useRef(null);
  const search=q.trim();
  const enabled=!selectBom||Boolean(search);
  const includeBoms=Boolean(selectBom&&search&&lookup!=='relation');
  const bomCatalog=useCatalog('boms',{scope,q:search},includeBoms);
  const catalog=useCatalog('items',{scope,links:1,profile:1,q:search,...(lookup==='item'?{}:{lookup})},enabled);
  const rows=catalog.rows.flatMap(r=>manufacturerRows(withScope(r,sampleKey(r.code))));
  const opened=expanded&&rows.find(row=>expanded.rowKey?expanded.rowKey===row.rowKey:expanded.code===row.code);
  // Only check one item after the debounced search, never each row of a page.
  const direct=search&&lookup!=='relation'&&!catalog.loading&&!catalog.error&&!catalog.hasColumns;
  const exact=direct&&catalog.rows.find(row=>row.code.toLowerCase()===search.toLowerCase());
  const unmatched=direct&&!catalog.total&&!bomCatalog.total&&!bomCatalog.loading;
  // Other material descriptions can contain an entire R number whose own master is still pending.
  const probe=(unmatched&&/^\S{1,120}$/u.test(search))||(direct&&catalog.page===1&&/^R\d{8}$/i.test(search));
  const clueCode=opened?.code||exact?.code||(probe?search:'');
  const loaded=useErpRead(clueCode?'/api/catalog/item-clues?'+new URLSearchParams({item:clueCode,scope}):null,retry);
  const showItems=catalog.hasColumns||(!catalog.loading&&!catalog.error&&(!direct||rows.length>0||unmatched&&!clueCode));
  const pendingFirst=!opened&&!exact&&rows.length>0&&pendingReceipts(loaded.data).length>0;
  const [viewing,setViewing]=useState(null);
  const viewed=bomCatalog.rows.find(b=>b.supplemental&&bomKey(b)===viewing);
  function changeSearch(value){
    setQ(value);expand(null);setBackTo('');setViewing(null);
  }
  function jump(code,from){
    setLookup('item');setQ(code);expand({code});setBackTo(from);setViewing(null);
    catalog.tableFilters.onColumnFiltersChange({});
    bomCatalog.tableFilters.onColumnFiltersChange({});
    queryBar.current.focus();
  }
  const clues=clueCode&&<ItemClues key={clueCode} code={clueCode} loaded={loaded} empty={unmatched}
    retry={()=>setRetry(n=>n+1)} jump={code=>jump(code,code===clueCode?'':clueCode)}/>;
  const headers={code:'物料编码',description:'物料名称',english_name:'英文名称',brand:'品牌 / 制造商',model_name:'厂家型号',
    environment:'环保要求',erp_status:'ERP 状态码',relation_count:'供货关系',bom_count:'关联 BOM',data_scope:'数据范围'};
  return <>
    <div className="toolbar monitor-filters erp-item-query" ref={queryBar} tabIndex={-1} role="group" aria-label="查询物料与 BOM">
      <Field label="查找方式" value={lookup} options={lookups} onChange={v=>{setLookup(v);changeSearch('');}}/>
      <Field type="search" label={selectBom?'料号、品名、BOM 编号或项目':'搜索'} placeholder={lookups.find(([id])=>id===lookup)[1]}
        maxLength={120} value={q} onChange={changeSearch}/>
      {backTo&&<Btn quiet onClick={()=>jump(backTo,'')}>返回查询 {backTo}</Btn>}
      <span className="hint">点击料号查看环保资料、供货关系和 BOM。按料号导出全部制造商资料，产品包含各级 BOM 子件。缺少资料时请查看表内「资料提示」。</span>
    </div>
    {pendingFirst&&<>{clues}<h4>其他匹配的物料</h4></>}
    {rows.length>catalog.rows.length&&<p className="hint">每家制造商单独一行，同一料号的供货关系和 BOM 数量按料号统计。共 {catalog.total} 个料号，按料号分页。</p>}
    {enabled&&showItems&&<Table label="物料与供货、BOM" cols={Object.keys(headers)}
      columnLabels={headers} rows={rows} {...catalog.tableFilters} compactColumns={Object.keys(headers)}
      actions={row=><ItemDossierDownload key={scope+row.rowKey} item={row.code} scope={scope}/>}
      empty={catalog.loading?'正在读取…':'当前范围内没有匹配的物料。'}
      renderCell={(key,row)=>key==='code'?<button type="button" className="link erp-item-toggle"
        aria-expanded={opened?.rowKey===row.rowKey} onClick={()=>expand(opened?.rowKey===row.rowKey?null:{rowKey:row.rowKey})}>{row.code}</button>:
        key==='model_name'&&row.model_name?<span style={{whiteSpace:'pre-line'}}>{row.model_name}</span>:null}
      rowDetail={row=>opened?.rowKey===row.rowKey&&<ItemDetails key={row.rowKey} item={row} scope={scope} selectBom={selectBom} disabled={disabled}>{clues}</ItemDetails>}/>}
    {enabled&&<CatalogControls catalog={catalog}/>}
    {!opened&&!pendingFirst&&clues}
    {includeBoms&&<div className="admin-product-results" aria-live="polite">
      {(!!bomCatalog.rows.length||bomCatalog.hasColumns)&&<><h4>项目与 BOM（{bomCatalog.total}）</h4>
        <Table label="项目与 BOM" {...bomCatalog.tableFilters} rows={bomCatalog.rows} cols={['project','bom']}
          actions={b=><>{b.supplemental?<Btn link aria-expanded={b===viewed} onClick={()=>setViewing(b===viewed?null:bomKey(b))}>{b===viewed?'收起子件':'查看子件'}</Btn>:
            <Btn link disabled={disabled} onClick={()=>selectBom(bomKey(b))}>{bomKey(b)===selectedBom?'查看当前 BOM':'选择并查看'}</Btn>}
            <ItemDossierDownload key={scope+bomKey(b)} project={b.project} bom={b.bom} scope={scope}/></>}/></>}
      <CatalogControls catalog={bomCatalog}/>
      {viewed&&<BomMembers key={bomKey(viewed)} selected={viewed} close={()=>setViewing(null)}/>}
    </div>}
  </>;
}
