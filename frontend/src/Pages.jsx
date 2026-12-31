import {erpLabel} from './erpDisplay.js';
import {ManualBatch} from './ErpReadiness';
import {useCatalog,CatalogControls,CatalogTable} from './Catalog';
import SupplierContactDirectory from './SupplierContactDirectory';
import EmployeeDownloads from './EmployeeDownloads';
import Pager from './Pager';
import React, {useCallback, useEffect, useId, useRef, useState} from 'react';
import {api, can, decode, localMinute as dateTime,navigationPages,reportLibraryStatus,reportLibraryStatuses,terms} from './domain';
import {Actions, Btn, ErrorText, Field, Group, Panel, SearchTable, Table, useApp} from './ui';
import Monitoring from './Monitoring';
const Operations = React.lazy(()=>import('./Operations'));
const LegacyReports = React.lazy(()=>import('./LegacyReports'));
const RdConfig = React.lazy(()=>import('./RdConfig'));
const MineralInvestigations = React.lazy(()=>import('./MineralInvestigations'));
import AuditRegister from './AuditRegister';
import ChangeNotices from './ChangeNotices';
import MesPcnRecords from './MesPcnRecords';
import TaskCenter, {expiryText,statusName} from './TaskCenter';
import ErpConsole from './ErpConsole';
import McpPlatform from './McpPlatform';
import AdminPortal, {AdminTaskDetail, bomKey, ManualIssue, ProductLookup, StandardsPage} from './AdminPortal';

function eventRows(events) {
  return (events || []).map(event => ({
    ...decode(event.payload, {}), id:event.id, occurred_at:dateTime(event.occurred_at),
    result:decode(event.result, {}), eventKind:event.kind,
  }));
}

function TaskPage({history=false}) {
  return <TaskCenter history={history} renderTask={(task,back,readOnly)=><section className="workspace-detail">
    <div className="actions"><Btn quiet onClick={back}>返回流程列表</Btn></div><AdminTaskDetail key={task.id} task={task} history={history} readOnly={readOnly} onDecided={back}/>
  </section>}/>;
}

function MaterialPage() {
  const {data, open} = useApp();
  const columns=['id','name','report_status','flow_status','report_due','supplier','class','model','color','revision','rohs_expires','msds_expires'];
  return <Panel title="均质材料清单"><SearchTable rows={data.materials.map(m=>({...m,report_status:reportLibraryStatus(m,data.today),flow_status:statusName(m),
      rohs_expires:expiryText(m,'rohs'),msds_expires:expiryText(m,'msds'),
      report_due:m.report_updates_due?.length?m.report_updates_due:'暂无到期提醒'}))}
      cols={columns} searchColumns={[...columns,'report_numbers']} searchLabel="搜索编码、名称、报告编号或状态" searchPlaceholder="搜索编码、名称、报告编号或状态"
      columnLabels={{color:"均质材料颜色",id:terms.materialCode,name:terms.materialName,supplier:terms.reportingSupplier,
        report_status:terms.reportStatus,flow_status:terms.flowStatus,rohs_expires:'RoHS 失效日期',msds_expires:'MSDS 失效日期',report_due:'到期提醒'}}
      defaultColumns={columns.slice(0,5)} mobileColumns={columns.slice(0,5)}
      empty="暂无均质材料。供应商建档后，可按供应商、报告状态和流程状态查看。"
      filters={{report_status:reportLibraryStatuses,flow_status:['草稿','待审核','驳回','通过']}}
      actions={r => <Btn link onClick={() => open('material',{material:r.id,showLinkHistory:false})}>查看</Btn>}/></Panel>;
}

function CasCatalogTable({rows,empty}) {
  const {data}=useApp();
  const [editing,edit]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[updates,setUpdates]=useState({});
  const nameInput=useRef(null),editTrigger=useRef(null);
  const editingCas=editing?.cas;
  useEffect(()=>{if(editingCas)nameInput.current?.focus();},[editingCas]);
  const columns=['cas','name_zh','name_en','label_source'];
  const displayed=rows.map(r=>({...r,...updates[r.cas]})).map(r=>({...r,label_source:r.label_source||r.name_source||r.source}));
  function beginEdit(row,trigger) {
    editTrigger.current=trigger;
    edit({cas:row.cas,name_zh:row.name_zh??'',name_en:row.name_en??''});
    setError('');
  }
  function closeEdit() {
    edit(null);
    requestAnimationFrame(()=>editTrigger.current?.focus());
  }
  async function save(e){
    e.preventDefault();
    if(busy)return;
    setBusy(true);setError('');
    try {
      await api('/api/chemical-labels',editing);
      const found=(await api('/api/chemicals?q='+encodeURIComponent(editing.cas))).chemicals.find(row=>row.cas===editing.cas);
      if(found)setUpdates(prev=>({...prev,[editing.cas]:found}));
      closeEdit();
    } catch(err){setError(err.message)}finally{setBusy(false)}
  }
  return <><Table rows={displayed} cols={columns} mobileColumns={columns} empty={empty}
    columnLabels={{name_zh:'中文物质名称',name_en:'英文物质名称',label_source:'名称来源'}}
    actions={r=>r.cas!=='/'&&<div className="actions">
      <a href={'https://pubchem.ncbi.nlm.nih.gov/#query='+encodeURIComponent(r.cas)} target="_blank"
        rel="noopener noreferrer" referrerPolicy="no-referrer">PubChem 核对</a>
      {data.can_add_chemical&&<button type="button" className="link" disabled={busy}
        onClick={event=>beginEdit(r,event.currentTarget)}>核对名称</button>}
    </div>}/>
    {editing&&<form onSubmit={save} className="admin-form"><h3>核对 {editing.cas} 的名称</h3>
      <Field label="中文物质名称" ref={nameInput} value={editing.name_zh} maxLength={500} disabled={busy} onChange={name_zh=>edit({...editing,name_zh})}/>
      <Field label="英文物质名称" value={editing.name_en} maxLength={500} disabled={busy} onChange={name_en=>edit({...editing,name_en})}/>
      <ErrorText error={error}/><button disabled={busy||!editing.name_zh.trim()&&!editing.name_en.trim()}>保存名称</button>
      <Btn quiet disabled={busy} onClick={closeEdit}>取消</Btn></form>}</>
}

function CasCatalogBrowse() {
  const [catalog,setCatalog]=useState({rows:[],page:0,total:null,next:null,loading:true,error:null});
  const [pageSize,setPageSize]=useState(()=>window.matchMedia('(max-width: 640px)').matches?'10':'100');
  const request=useRef(null);
  const pageStatus=useRef(null),returnToTop=useRef(false);
  const count=new Intl.NumberFormat('zh-CN');
  const load=useCallback(async (number,fromBottom=false,cursor=null)=>{
    request.current?.abort();
    returnToTop.current=fromBottom;
    const controller=new AbortController();
    request.current=controller;
    setCatalog(current=>({...current,loading:true,error:null}));
    const params=new URLSearchParams({browse:'1',limit:pageSize});
    if(cursor) params.set('after',cursor);else params.set('page',number);
    try {
      const page=await api('/api/chemicals?'+params,undefined,controller.signal);
      if(!controller.signal.aborted) setCatalog(current=>({rows:page.chemicals,page:number,total:page.total??current.total,
        next:page.next_cursor,loading:false,error:null}));
    } catch(error) {
      if(!controller.signal.aborted) setCatalog(current=>({...current,loading:false,error,retry:number}));
    }
  },[pageSize]);
  useEffect(()=>{
    load(1);
    return ()=>request.current?.abort();
  },[load]);
  useEffect(()=>{
    if(returnToTop.current&&!catalog.loading){
      returnToTop.current=false;
      pageStatus.current?.focus({preventScroll:true});
      pageStatus.current?.scrollIntoView({block:'center'});
    }
  },[catalog]);
  function pageButtons(fromBottom){
    const pages=Math.ceil(catalog.total/Number(pageSize));
    return pages>1&&<Pager label={fromBottom?'CAS 字典表尾翻页':'CAS 字典翻页'} page={catalog.page}
      pages={pages} disabled={catalog.loading} onChange={n=>load(n,fromBottom,n===catalog.page+1?catalog.next:null)}/>;
  }
  return <>
    <div className="toolbar"><Field label="字典每页条数" value={pageSize} options={['10','20','50','100']}
      onChange={value=>{if(value!==pageSize){setCatalog(current=>({...current,rows:[],page:0,next:null,loading:true,error:null}));setPageSize(value);}}}/></div>
    <p ref={pageStatus} tabIndex={-1} className="hint" role="status">{catalog.total!=null&&`CAS 字典共 ${count.format(catalog.total)} 条。`}
      {catalog.loading?'正在读取字典…':catalog.page>0&&`第 ${catalog.page} 页，本页 ${catalog.rows.length} 条。`}</p>
    {catalog.error&&<div className="actions"><ErrorText error={catalog.error}/><Btn quiet onClick={()=>load(catalog.retry)}>重试读取字典</Btn></div>}
    {catalog.page>0&&<>
      {pageButtons(false)}
      <CasCatalogTable key={catalog.page} rows={catalog.rows} empty="CAS 字典暂无记录。"/>
      {pageButtons(true)}
    </>}
  </>;
}

function CasPage() {
  const {data, open, refresh} = useApp();
  const [query,setQuery] = useState('');
  const [result,setResult] = useState(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState(null);
  const [csv,setCsv]=useState('');
  const [importing,setImporting]=useState(false);
  const [csvFile,setCsvFile]=useState(null);
  const [importStatus,setImportStatus]=useState('');
  const [importError,setImportError]=useState(null);
  const [catalogVersion,setCatalogVersion]=useState(0);
  const request = useRef(null);
  const csvInput=useRef(null);
  const options = useId();
  useEffect(() => () => {
    request.current?.abort();
  }, []);
  function changeQuery(value) {
    request.current?.abort();
    setQuery(value); setResult(null); setError(null); setBusy(false);
  }
  function refreshCatalog() {
    changeQuery(query);
    setCatalogVersion(version=>version+1);
  }
  async function search(e, term=query) {
    e?.preventDefault();
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const encoded = encodeURIComponent(term.trim());
    const url = '/api/cas?q='+encoded;
    setError(null); setBusy(true); setResult(null);
    try {
      const [preview,master] = await Promise.all([api(url+'&preview=1',undefined,controller.signal),
        api('/api/chemicals?q='+encoded,undefined,controller.signal)]);
      if (!controller.signal.aborted) setResult({url, more:preview.more, exportLimit:preview.export_limit,
        records:(preview.records ?? preview).map(r => ({
        ...r, source_revision:r.revision, history:Boolean(r.history),
      })), chemicals:master.chemicals});
    } catch (err) {
      if (!controller.signal.aborted) setError(err);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  async function exportImpact() {
    if (!result || busy) return;
    const controller=new AbortController();
    request.current=controller;
    setError(null);setBusy(true);
    try {
      const response=await fetch(result.url+'&export=1',{signal:controller.signal});
      if(!response.ok || !response.headers.get('Content-Type')?.includes('spreadsheetml.sheet')) {
        const info=await response.json().catch(()=>({}));
        throw new Error(info.error || '导出未完成，请稍后重试。');
      }
      const file=await response.blob();
      if(controller.signal.aborted)return;
      const url=URL.createObjectURL(file);
      const link=document.createElement('a');
      link.href=url;link.download='cas-impact.xlsx';
      document.body.appendChild(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    } catch (err) {
      if(!controller.signal.aborted)setError(err);
    } finally {
      if(!controller.signal.aborted)setBusy(false);
    }
  }
  function chooseChemicalFile(file) {
    setImportStatus('');
    setImportError(null);
    const error=!file?null:!file.name.toLowerCase().endsWith('.csv')?'请选择 CSV 文件。':
      !file.size?'CSV 文件为空。':file.size>2_000_000?'CSV 文件最大 2 MB。':null;
    if(error)setImportError(Error(error));
    if((!file||error)&&csvInput.current)csvInput.current.value='';
    setCsvFile(error?null:file||null);
  }
  async function importChemicals(e) {
    e.preventDefault();if(importing||(!csvFile&&!csv.trim()))return;
    setImporting(true);setImportError(null);setImportStatus('');
    try {
      const body=csvFile?new FormData():{csv};
      if(csvFile)body.append('file',csvFile);
      const report=await api('/api/admin/chemical_import',body);
      setCsvFile(null);
      setCsv('');
      if(csvInput.current)csvInput.current.value='';
      setImportStatus(`新增 ${report.inserted} 条，已有 ${report.existing} 条。`);
      refreshCatalog();
      await refresh();
    }catch(e){setImportError(e);}finally{setImporting(false);}
  }
  return <>
    {can(data,'chemical')&&<Actions names={['chemical']} initial={{onSaved:refreshCatalog}}/>}
    <Panel title="化学物质影响范围"><form className="toolbar" onSubmit={search}>
      <Field label="CAS 号或物质名称" value={query} onChange={changeQuery} placeholder="例如 7439、铅或 Lead" list={options} required maxLength={200}/>
      <datalist id={options}>{data.chemicals.map(r => <option key={r.cas} value={r.cas}>{r.name}</option>)}</datalist>
      <button disabled={busy || !query.trim()} type="submit">{busy && !result ? '查询中…' : '查询'}</button>
    </form><p className="hint">输入至少两位 CAS 数字或物质名称，支持单个汉字，如铅。<Btn link onClick={()=>{setQuery('/');return search(null,'/')}}>查看其它（/）</Btn></p><ErrorText error={error}/>
    {result && <>
      {result.more && <p role="status">当前仅预览 {result.records.length} 行。可缩小查询范围或下载完整清单，单次最多导出 {result.exportLimit} 行。</p>}
      <Btn link disabled={busy} onClick={exportImpact}>{busy?'导出中…':'下载影响清单（Excel）'}</Btn>
      <Table rows={result.records} cols={['cas','substance','material','name','supplier','ppm','source_revision','current_revision','state','history','item','bom','project']}
        actions={r => <Btn link onClick={() => open('material',{material:r.material})}>材料档案</Btn>}/>
    </>}</Panel>
    <Panel title="CAS 主数据">
      <div hidden={Boolean(result)}><CasCatalogBrowse key={catalogVersion}/></div>
      {result&&<>
        <div className="toolbar"><p className="hint" role="status">本次显示 {result.chemicals.length} 条字典匹配，最多显示 50 条。可输入完整 CAS 号缩小范围。</p>
          <Btn quiet onClick={()=>changeQuery('')}>返回 CAS 字典</Btn></div>
        <CasCatalogTable rows={result.chemicals} empty="CAS 字典没有匹配的物质。"/>
      </>}
      {data.user.role==='reviewer'&&<details><summary>批量导入物质资料</summary><form className="admin-form" onSubmit={importChemicals}>
        <label>选择 CSV 文件<input ref={csvInput} name="file" type="file" accept=".csv,text/csv" disabled={importing} onChange={e=>chooseChemicalFile(e.target.files?.[0])}/></label>
        {csvFile?<div className="actions">
          <span role="status">本次将导入所选文件。</span>
          <Btn quiet disabled={importing} onClick={()=>chooseChemicalFile(null)}>移除文件，改用手填</Btn>
        </div>:<label>或粘贴 CSV 内容<textarea required rows={5} placeholder="cas,name,source,source_ref" value={csv}
          disabled={importing} onChange={e=>{setCsv(e.target.value);setImportError(null);setImportStatus('');}}/></label>}
        <p className="hint">使用 UTF-8 CSV，每次最多 2 MB、5,000 条。必填列为 cas、name。PubChem 来源须填对应 CID。</p>
        <button disabled={importing||(!csvFile&&!csv.trim())}>{importing?'正在导入…':'导入物质库'}</button>
        <ErrorText error={importError}/>{importStatus&&<p className="admin-success" role="status">{importStatus}</p>}
      </form></details>}
    </Panel>
  </>;
}

function ChangesPage() {
  const {data, open} = useApp();
  const [internal,selectInternal]=useState(null);
  const [internalVersion,refreshMes]=useState(0),[mesVersion,refreshInternal]=useState(0);
  const records = eventRows(data.change_events || data.events).filter(r => r.result.diff)
    .map(r => ({...r, type:r.type || (r.eventKind === 'revision' ? 'material' : 'item')}));
  return <>
    {['reader','reviewer'].includes(data.user.role)&&<MesPcnRecords internalVersion={internalVersion}
      onSynced={()=>refreshInternal(v=>v+1)} onOpenInternal={id=>selectInternal({id})}/>}
    <ChangeNotices requested={internal} mesVersion={mesVersion} onUpdated={()=>refreshMes(v=>v+1)}/>
    <Panel title="最近物料、材料与 BOM 变更"><SearchTable rows={records}
      cols={['occurred_at','id','type','item','material','bom','reason']}
      actions={r => <Btn link onClick={() => open('result',{title:'变更明细',result:r.result})}>查看前后差异</Btn>}/></Panel>
  </>;
}

function TemplateLibrary() {
  const {data, open} = useApp();
  const [layouts,setLayouts]=useState({});
  const [error,setError]=useState('');
  useEffect(()=>{
    const controller=new AbortController();
    api('/api/templates/presets',undefined,controller.signal)
      .then(result=>setLayouts(result.layouts||{}))
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)});
    return ()=>controller.abort();
  },[]);
  return <Panel title="客户模板库"><p>基础模板可按客户复制、映射字段和试生成。已发布的客户版本可用于交付。</p>
    <div className="actions">{[['综合环保资料','RoHS + REACH + 无卤'],['PFAS问卷','PFAS 问卷'],['客户专用','客户专用']].map(([key,title])=>
      can(data,'template')?<Btn quiet key={key} onClick={()=>open('action',{action:'template',preset:key})}>{title}</Btn>:<span key={key}>{title}</span>)}</div>
    <Group title="客户样表"><p>按客户提供的样表填写可追溯数据。宏校验、客户编码及签署要求见各表的「交付核对」页。</p>
      <div className="actions">{Object.entries(layouts).map(([key,layout])=>can(data,'template')?
        <Btn quiet key={key} onClick={()=>open('action',{action:'template',customer:key,preset:key})}>{key}</Btn>:<span key={key}>{key}</span>)}</div>
      <ErrorText error={error}/></Group>
    <SearchTable rows={data.templates} cols={['customer','version','active']}
    actions={record => <Btn link onClick={() => open('template',{record})}>查看列映射</Btn>}/></Panel>;
}

function BomSources({selected,onChange,disabled,onBusy}) {
  const {data} = useApp();
  const [result,setResult] = useState(null);
  const [choices,setChoices] = useState({});
  const [error,setError] = useState(null);
  const [saving,setSaving] = useState('');
  const pending = useRef(false);
  const request = useRef(null);
  const url = '/api/bom/sources?'+new URLSearchParams(selected);
  async function load(signal,savedItem) {
    const next = await api(url,undefined,signal);
    if (signal?.aborted) return;
    setResult(next);
    const previous=new Map((result?.items||[]).map(row=>[row.item,row.supplier||'']));
    setChoices(draft=>Object.fromEntries(next.items.map(row=>{
      const edited=savedItem&&row.item!==savedItem&&Object.prototype.hasOwnProperty.call(draft,row.item)&&draft[row.item]!==previous.get(row.item);
      return [row.item,edited?draft[row.item]:row.supplier||''];
    })));
  }
  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    load(controller.signal).catch(err=>{if(!controller.signal.aborted)setError(err)});
    return () => controller.abort();
  },[url]);
  async function save(item) {
    if (pending.current || !choices[item]) return;
    pending.current=true;setSaving(item);setError(null);onBusy(true);
    try {
      await api('/api/action/bom_source',{...selected,item,supplier:choices[item]},request.current?.signal);
      onChange();
      await load(request.current?.signal,item);
    } catch (err) {
      if (!request.current?.signal.aborted) setError(err);
    } finally {pending.current=false;setSaving('');onBusy(false)}
  }
  return <Group title="BOM 供货来源">
    <p className="hint">每个料号可指定本项目采用的供应商，选择后点击「保存来源」生效。交付仅取已保存来源的材料、重量和报告。未指定时多来源会阻断交付；同一家存在多个有效型号或品牌时仍需确认，当前选择只确定供应商。</p>
    <ErrorText error={error}/>
    {!result && !error && <p role="status">正在读取供货来源…</p>}
    {result && <SearchTable rows={result.items} cols={['item','description','supplier']} actions={item=>{
      const options = [['','尚未指定'],...item.options.map(option=>[option.supplier,
        (option.name===option.supplier?option.supplier:option.name+'（'+option.supplier+'）')+
        (option.relation_count>1?' · 多型号/品牌待确认':'')])];
      const chosenSource=item.options.find(option=>option.supplier===choices[item.item])||
        (item.options.length===1?item.options[0]:null);
      if(item.supplier && !item.valid) options.push([item.supplier,item.supplier+' · 已失效，请重选']);
      return <>
        {!item.valid && <p className="error-msg">已选来源失效，交付将阻断。</p>}
        {can(data,'bom_source') ? <>
          <Field label={'选用 '+item.item+' 的供应商'} value={choices[item.item]} options={options}
            disabled={disabled||!!saving||!item.options.length}
            onChange={value=>setChoices({...choices,[item.item]:value})}/>
          <Btn quiet disabled={disabled||!!saving||!choices[item.item]||choices[item.item]===item.supplier}
            onClick={()=>save(item.item)}>{saving===item.item?'正在保存…':'保存来源'}</Btn>
        </>:<span className="hint">当前账号仅可查看供货来源。</span>}
        {chosenSource?.source_issue&&<p className="gap-note">{chosenSource.source_issue}</p>}
        {!item.options.length && <p className="hint">没有有效交易来源，请先维护物料与供应商的交易关系。</p>}
      </>;
    }}/>}
  </Group>;
}

function DeliveryAdvice({selected,customers}) {
  const [list,setList]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const request=useRef(null);
  useEffect(()=>()=>request.current?.abort(),[]);
  async function generate(){
    if(request.current) return;
    const controller=new AbortController();
    request.current=controller;setBusy(true);setError('');
    try {
      const output=await api('/api/delivery/advice',{...selected,customers},controller.signal);
      if(!controller.signal.aborted)setList(output);
    } catch(err) {
      if(!controller.signal.aborted)setError(err.message);
    } finally {
      if(!controller.signal.aborted)setBusy(false);
      request.current=null;
    }
  }
  return <section className="delivery-advice" aria-label="交付补件清单">
    {!list&&<Btn quiet disabled={busy} onClick={generate}>{busy?'正在整理补件清单…':'按负责人整理补件清单'}</Btn>}
    <ErrorText error={error}/>
    {list?.ready&&<p role="status">重新预检后资料已齐，可再次检查完整性并下载正式资料。</p>}
    {list&&!list.ready&&<>
      <h4>交付补件清单</h4>
      <p className="hint">{list.mode==='model'?'DeepSeek 提供通用办理建议，工作台按本次预检归集。':'本次使用系统内置办理建议。'}</p>
      {list.groups.map(group=><details key={group.owner}>
        <summary>{group.owner}（{group.count} 项）</summary>
        <p>{group.focus && <><strong>首先核对</strong> {group.focus}。 </>}{group.action}</p>
        <ul>{group.examples.map((x,i)=><li key={i}>{[x.customer,x.item,x.material,x.issue].filter(Boolean).join(' · ')}</li>)}</ul>
        {group.count>group.examples.length&&<p className="hint">其余问题见预检明细。</p>}
      </details>)}
    </>}
  </section>;
}

export function DeliveryForm({selected,sourceVersion,onBusy,disabled}) {
  const {data, open} = useApp();
  const [customers,setCustomers] = useState([]);
  const [result,setResult] = useState(null);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState(null);
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {setResult(null);setError(null)},[sourceVersion]);
  const available = data.templates.filter(t => t.active);
  const canExport=data.user.role==='reviewer';
  const blocked=busy?'正在处理…':disabled?'供货来源正在更新，请稍候。':!selected?'要导出项目资料，请先选择项目 / BOM。':
    !available.length?'请先在客户模板库发布模板。':!customers.length?'要导出项目资料，请勾选客户。':'';
  function choose(customer) {
    setCustomers(previous => previous.includes(customer) ? previous.filter(c => c !== customer) : [...previous,customer]);
    setResult(null); setError(null);
  }
  async function run(action) {
    if (!selected || !customers.length || busy || disabled) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true); onBusy(true); setError(null); setResult(null);
    try {
      const working=action==='working', preview=action==='preview';
      const output = await api('/api/delivery',{project:selected.project,bom:selected.bom,customers,
        preview,mode:working?'working':'formal',download:preview?undefined:'files'},controller.signal);
      if (controller.signal.aborted) return;
      if (!preview && Array.isArray(output?.files) && output.files.length) {
        setResult({files:output.files,lease:output.lease,warnings:output.warnings,working});
      } else if (output?.ready===false || (preview && output?.ready===true)) {
        // Formal delivery with missing documentation returns the same summary as preview (HTTP 409).
        setResult({ready:output.ready,item_count:output.item_count,gaps:output.gaps});
      } else throw Error('未获取到可下载的客户资料，请重试。');
    } catch (err) {
      if (!controller.signal.aborted) setError(err);
    } finally {
      if (!controller.signal.aborted) {setBusy(false);onBusy(false)}
    }
  }
  return <Panel title="客户模板与资料导出">
    <Group title="客户及模板版本">
      <div className="delivery-templates">{available.map((t,index) => {
        const url='/api/templates/blank?'+new URLSearchParams({customer:t.customer,version:t.version});
        return <div className="delivery-template" key={JSON.stringify([t.customer,t.version])}>
          <label className="check">{canExport&&<input id={index===0?'delivery-first-customer':undefined} type="checkbox" disabled={busy}
            checked={customers.includes(t.customer)} onChange={() => choose(t.customer)}/>}<strong>{t.customer}</strong></label>
          <small>{t.version} · {({'uploaded-original':'已上传的空白原件','original-layout':'原版式空白表','reviewed-layout':'按表头重建','published-columns':'仅保存列名'})[t.blank_source]||'按表头生成'}</small>
          <div><a href={url} download aria-label={t.customer+' 下载空白模板'}>下载空白模板</a>
            {t.layout==='老板'&&<a href={url+'&format=docx'} download>下载空白声明</a>}</div>
        </div>;
      })}</div>
      {!available.length && <p className="hint">尚无已发布的客户版本。先在「客户模板库」选择基础模板，为交付客户试生成并发布。
        <a href="#customer-template-library">前往客户模板库</a></p>}
    </Group>
    {canExport&&<><p className="hint">工作稿包含已有资料和待补清单。正式资料需通过完整性检查。文件可逐个下载或全部下载。</p>
    {blocked&&<p className="hint" id="delivery-blocked" role="status">{busy||disabled?blocked:
      <a href={!selected?'#delivery-project':!available.length?'#customer-template-library':'#delivery-first-customer'}>{blocked}</a>}</p>}
    <div className="actions">
      <Btn disabled={Boolean(blocked)} title={blocked||undefined} aria-describedby={blocked?'delivery-blocked':undefined} onClick={() => run('working')}>下载资料工作稿</Btn>
      <Btn quiet disabled={Boolean(blocked)} title={blocked||undefined} aria-describedby={blocked?'delivery-blocked':undefined} onClick={() => run('preview')}>检查完整性</Btn>
      <Btn quiet disabled={Boolean(blocked)} title={blocked||undefined} aria-describedby={blocked?'delivery-blocked':undefined} onClick={() => run('formal')}>下载正式资料</Btn>
    </div></>}
    <ErrorText error={error}/>
    {result?.files && <EmployeeDownloads files={result.files} lease={result.lease} warnings={result.warnings}
      title={result.working?'下载资料工作稿':'下载正式资料'} warningText="部分资料待补齐，请查看《资料缺口（工作稿）》清单。" onClose={()=>setResult(null)}/>}
    {result && !result.files && <div aria-live="polite">
      <h3>{result.ready ? '资料齐全，可以正式交付' : '正式资料待补齐，可先下载工作稿'}</h3>
      <p className="hint">本次核对 {result.item_count} 个料号。</p>
      {result.gaps?.length>0&&<DeliveryAdvice selected={selected} customers={customers}/>}
      {result.gaps?.length > 0 && <Table rows={result.gaps} cols={['customer','item','material','issue']}
        actions={r => r.detail && <Btn link onClick={() => open('result',{title:'单料判定',result:r.detail})}>查看依据</Btn>}/>}
    </div>}
  </Panel>;
}

function DeliveryPage() {
  const {data, open} = useApp();
  const [bomSelection,setBom] = useState(null);
  const [sourceVersion,setSourceVersion] = useState(0);
  const [busy,setBusy] = useState(false);
  const [bomQuery,setBomQuery]=useState('');
  const catalog=useCatalog('boms',{q:bomQuery});
  useEffect(()=>{
    if(bomSelection===null&&!bomQuery&&catalog.page===1&&catalog.rows.length)setBom(bomKey(catalog.rows[0]));
  },[bomSelection,bomQuery,catalog.page,catalog.rows]);
  const selectionKey=bomSelection||'';
  const keys=selectionKey?JSON.parse(selectionKey):null;
  const selected=keys?{project:keys[0],bom:keys[1]}:null;
  const choices=catalog.rows.map(b=>[bomKey(b),erpLabel(b.project)+' / '+b.bom]);
  if(selected&&!choices.some(([key])=>key===selectionKey))choices.unshift([selectionKey,erpLabel(selected.project)+' / '+selected.bom]);
  const sourcesRef=useRef(null);
  async function evidence(id) {
    const result = await api('/api/assessment/'+id);
    open('result',{title:'判定明细',result});
  }
  return <>
    <ProductLookup selectedBom={selectionKey} disabled={busy} selectBom={key=>{setBom(key);sourcesRef.current?.focus();}}/>
    <ManualIssue/>
    <ManualBatch/>
    <Actions names={['evaluate','template']}/>
    <div ref={sourcesRef} tabIndex={-1} className="workspace-detail" aria-label="项目与供货来源"><Panel title="项目与供货来源">
      <div className="toolbar">
        <Field label="搜索项目或 BOM" type="search" value={bomQuery} onChange={setBomQuery}/>
        <Field id="delivery-project" label="项目 / BOM" value={selectionKey} disabled={busy||!choices.length}
          options={[['','请选择项目 / BOM'],...choices]} onChange={setBom}/>
      </div>
      <CatalogControls catalog={catalog}/>
      {selected ? <BomSources key={selectionKey} selected={selected} disabled={busy} onBusy={setBusy}
        onChange={()=>setSourceVersion(version=>version+1)}/>:<p className="hint">请先接入项目 BOM，再选择供货来源与交付资料。</p>}
    </Panel></div>
    {['reviewer','reader'].includes(data.user.role) && <DeliveryForm key={selectionKey}
      selected={selected} sourceVersion={sourceVersion} onBusy={setBusy} disabled={busy}/>}
    <div id="customer-template-library"><TemplateLibrary/></div>
    <Panel title="物料判定记录"><SearchTable rows={data.assessments} cols={['id','item','customer','created','verdict']}
      actions={r => <Btn link onClick={() => evidence(r.id)}>判定依据</Btn>}/></Panel>
  </>;
}

function SuppliersPage() {
  const suppliers = rows=>rows.map(s => ({...s, supplier_code:s.code, synced_at:dateTime(s.synced_at)}));
  return <>
    <Actions names={['supplier_sync','contact']}/>
    <Panel title="供应商主数据"><CatalogTable kind="suppliers" filters={{directory:'management'}} prepare={suppliers} cols={['supplier_code','name','address','source','synced_at']}/></Panel>
    <Panel title="环保联系人"><SupplierContactDirectory management/></Panel>
  </>;
}

function DeliveryNotices() {
  const {data,open} = useApp();
  const [checking,setChecking]=useState(false),[mail,setMail]=useState('');
  const [records,setRecords]=useState(null),[error,setError]=useState(null);
  const [loading,setLoading]=useState(true),[attempt,retry]=useState(0);
  useEffect(()=>{
    const request=new AbortController();
    setLoading(true);setError(null);
    api('/api/admin/notice-deliveries',undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setRecords(result.notices);})
      .catch(err=>{if(!request.signal.aborted)setError(err);})
      .finally(()=>{if(!request.signal.aborted)setLoading(false);});
    return ()=>request.abort();
  },[data,attempt]);
  async function checkMail(){
    setChecking(true);
    try{await api('/api/admin/mail-check',{});setMail('邮件服务器连接与认证自检通过。')}
    catch(err){setMail(err.message)}finally{setChecking(false)}
  }
  const notices=(records||[]).map(n=>({...n,
    problem:n.status==='缺联系人'?'缺联系人':(/收件地址|邮件地址格式/.test(n.last_error||''))?'地址拒收':
      ['待重试','投递失败','待核实'].includes(n.status)?'邮件通道异常':'—'}));
  return <Panel title="通知投递记录">
    <div className="actions">
      <Btn quiet disabled={loading} onClick={()=>retry(n=>n+1)}>{loading?'正在读取投递记录…':error?'重试读取投递记录':'刷新投递记录'}</Btn>
      {data.user.role==='reviewer'&&<Btn quiet disabled={checking} onClick={checkMail}>{checking?'正在自检…':'邮件通道连接自检'}</Btn>}
    </div>
    {mail&&<p role="status">{mail}</p>}
    <ErrorText error={error}/>
    {error&&records&&<p className="hint">刷新失败，下方保留上次读取的投递记录。</p>}
    {records&&<SearchTable rows={notices} cols={['kind','ref','supplier','recipient','status','problem']} columnLabels={{problem:'异常分类'}} filters={{problem:['缺联系人','地址拒收','邮件通道异常']}}
      actions={r=>r.supplier&&r.status==='缺联系人'&&can(data,'contact')?<Btn link onClick={()=>open('action',{action:'contact',supplier:r.supplier})}>补录联系人</Btn>:r.attempts?<Btn link onClick={()=>open('result',{title:'通知投递记录',result:{
        '投递次数':r.attempts,'下次重试':dateTime(r.retry_at),'成功时间':dateTime(r.sent_at),'异常信息':r.last_error
      }})}>查看详情</Btn>:null}/>}
  </Panel>;
}

function SettingsPage() {
  const {data} = useApp();
  return <>
    <Actions names={['sla','template','survey_type']}/>
    <Panel title="任务下发后的办理期限">
      <p className="hint">首次认证和变更重认证默认均为 30 天。管理员可通过「配置下发后期限」分别调整，当前天数见下表。已下发任务请以流程中的办理截止日期为准。</p>
      <Table rows={data.sla} cols={['kind','days']}/>
    </Panel>
    <Panel title="受控判据版本"><Table rows={data.rules} cols={['customer','version','anchor','active']}/></Panel>
    <TemplateLibrary/>
    <Panel title="采购与交期卡控"><Actions names={['gate_check','freeze','exception','remind']}/></Panel>
    <DeliveryNotices key={data.user.name}/>
    <Panel title="物料供应与交易关系"><CatalogTable kind="relations" cols={['item','supplier','mpn','brand','active','exempt']}/></Panel>
    <AuditRegister/>
  </>;
}

import LearningCenter from './LearningCenter';
import {SuggestionInbox} from './SupplierSuggestions';
const sections = {'培训与知识库':LearningCenter,'认证任务':TaskPage,'待办任务':TaskPage,'材料与报告':MaterialPage,'均质库':MaterialPage,
  'CAS 影响范围':CasPage,'物质库':CasPage,'变更重认证':ChangesPage,'变更':ChangesPage,
  '判定与交付':DeliveryPage,'产品管理':DeliveryPage,'供应商资料':SuppliersPage,'业务配置':SettingsPage,
  '麦米环保标准':StandardsPage,'监控日志':Monitoring,'ERP 联调':ErpConsole,'MCP 插件平台':McpPlatform};
const managedPages=['工作台','系统管理','系统设置','供应商管理','环保调查'];

export default function Pages({page}) {
  const {data} = useApp();
  if(data.user.role==='integration'&&!Array.isArray(data.materials))return <p>当前账号用于系统接口对接。查看员工工作台请使用员工账号登录。</p>;
  if (!navigationPages(data.user.role,data.user.mcp_platform).includes(page)) return <TaskPage/>;
  if (page==='运营看板') return <Operations/>;
  if (page==='研发配置表') return <RdConfig/>;
  if (page==='供应商建议') return <SuggestionInbox/>;
  if (page==='历史报告') return <LegacyReports/>;
  if (page==='冲突矿产调查') return <MineralInvestigations/>;
  if (page==='流程查询') return <TaskPage history/>;
  if (managedPages.includes(page)) return <AdminPortal page={page}>{page==='系统设置'&&<SettingsPage/>}</AdminPortal>;
  const Page = sections[page] || TaskPage;
  return <Page/>;
}
