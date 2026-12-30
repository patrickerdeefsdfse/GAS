import {erpLabel} from './erpDisplay.js';
import Pager from './Pager';
import React,{useEffect,useRef,useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {api} from './domain';
import {Panel} from './ui';
import {base,flagged,useQuery,verdicts} from './mineralUi';
import './mineral-statistics.css';

const reports=[['CMRT','CMRT'],['EMRT','EMRT'],['corrections','整改清单']];
const query=fields=>new URLSearchParams(Object.entries(fields).filter(([,value])=>value!=='')).toString();
const exportPath=base+'/product-exports';

function exportStatus(params,response){
  const {id,state,download_url,error}=response;
  const path=id&&exportPath+'/'+encodeURIComponent(id);
  if(path&&state==='pending')return {params,path,state};
  if(path&&state==='ready'&&download_url===path+'.xlsx')return {params,state,download_url};
  return {params,state:'failed',error:error||'未取得产品清单，请重新导出。'};
}

export function ProductExport(){
  const [term,setTerm]=useState(''),[search,setSearch]=useState(''),[revision,reload]=useState(0);
  const {data,error}=useQuery(search?'/boms?'+query({q:search}):'',revision);
  const [job,setJob]=useState(null),startRequest=useRef(null),download=useRef(null);
  const busy=job?.state==='starting'||job?.state==='pending';
  useEffect(()=>()=>startRequest.current?.abort(),[]);
  async function start(params){
    if(busy||startRequest.current)return;
    const controller=new AbortController();
    startRequest.current=controller;
    setJob({state:'starting',params});
    try{
      const response=await api(exportPath,params,controller.signal);
      if(!controller.signal.aborted)setJob(exportStatus(params,response));
    }catch(e){
      if(!controller.signal.aborted)setJob({params,state:'failed',error:e.message});
    }finally{startRequest.current=null;}
  }
  useEffect(()=>{
    if(job?.state==='ready'){download.current.click();return;}
    if(job?.state!=='pending')return;
    const controller=new AbortController();
    const timer=setTimeout(async()=>{
      try{
        const response=await api(job.path,undefined,controller.signal);
        if(!controller.signal.aborted)setJob(exportStatus(job.params,response));
      }catch(e){
        if(!controller.signal.aborted)setJob({...job,state:'paused',error:e.message});
      }
    },1500);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[job]);
  return <Panel title="按项目或 BOM 导出产品冶炼厂清单"><div className="min-product-export">
    <form className="min-filters" onSubmit={e=>{e.preventDefault();setSearch(term.trim());reload(v=>v+1);}}>
      <label>项目或 BOM<input type="search" value={term} maxLength={200} placeholder="项目、BOM 编号或完整母件、子件料号"
        onChange={e=>{setTerm(e.target.value);setSearch('');if(['ready','failed'].includes(job?.state))setJob(null);}}/></label>
      <button disabled={!term.trim()} type="submit">查找 BOM</button>
      <button disabled={busy||!term.trim()} type="button" onClick={()=>start({bom:term.trim()})}>按 BOM 编号直接导出</button>
    </form>
    <p className="hint">输入完整 BOM 编号可直接导出。同一编号对应多个项目时，请先查找并选择项目。系统按 BOM 行中的厂家型号匹配原厂报告，导出冶炼厂清单和 BOM 展开明细。超过 5,000 行时在后台生成。</p>
    {job&&<div className="actions min-export-status" role={job.error?'alert':'status'}>
      <strong>{[erpLabel(job.params.project),job.params.bom].filter(Boolean).join(' · ')}</strong>
      {job.state==='starting'&&'正在准备产品清单…'}
      {job.state==='pending'&&<>后台生成中，请保留此页面。
        <button type="button" className="link" onClick={()=>setJob({...job,state:'paused'})}>暂停查询</button></>}
      {job.error}
      {job.state==='paused'&&<>查询已暂停。
        <button type="button" className="link" onClick={()=>setJob({...job,state:'pending',error:''})}>继续查询</button></>}
      {job.state==='ready'&&<>已发起下载。<a ref={download} href={job.download_url} download>再次下载产品清单</a></>}
    </div>}
    {search&&(error?<p role="alert">{error}</p>:!data?<p role="status">正在查询 BOM…</p>:!data.items.length?
      <p role="status">{data.item_only?'已找到该物料，但当前没有关联 BOM。已核对母件、项目母件映射和子件。请核对 ERP 组织、BOM 版本及同步记录。':'未找到匹配的项目、BOM 或子件，请检查编号或 ERP 同步情况。'}</p>:<>
        {data.items.length>=50&&<p className="hint">只显示前 50 条结果，可补充编号以缩小范围。</p>}
        <div className="min-scroll"><FlexibleTable tableId="mineral-product-boms">
          <thead><tr><th>项目</th><th>BOM</th><th>展开物料行数</th><th data-keep="true">操作</th></tr></thead>
          <tbody>{data.items.map(({project,bom,item_count})=><tr key={JSON.stringify([project,bom])}>
            <td>{erpLabel(project)}</td><td>{bom}</td><td>{item_count}</td>
            <td data-keep="true"><button type="button" disabled={busy} className="link" onClick={()=>start({project,bom})}>导出产品清单</button></td>
          </tr>)}</tbody>
        </FlexibleTable></div>
      </>)}
  </div></Panel>;
}

function StatisticsTable({rows,corrections,kind}){
  const assess=kind!=="EMRT";
  return <div className="min-scroll min-stat-table"><FlexibleTable tableId={corrections?'mineral-corrections':'mineral-statistics'}>
    <thead><tr><th>供应商编码</th><th>供应商名称</th><th>原厂</th>
      {corrections&&<th>报告</th>}<th>冶炼厂 ID</th><th>金属</th><th>冶炼厂名称</th>
      <th>年度</th>{assess&&<><th>RMAP 状态</th><th>判定</th><th>清单版本</th></>}</tr></thead>
    <tbody>{rows.map((row,i)=><tr key={i} className={flagged(row.verdict)?'min-overdue':''}>
      <td>{row.supplier||'—'}</td><td>{row.supplier_name&&row.supplier_name!==row.supplier?row.supplier_name:'—'}</td>
      <td>{row.factory||'—'}</td>{corrections&&<td>{row.kind}</td>}
      <td>{row.cid||'—'}</td><td>{row.metal||'—'}</td><td>{row.name||'—'}</td>
      <td>{row.year||'—'}</td>{assess&&<><td>{row.status||'—'}</td><td>{row.verdict_text||verdicts[row.verdict]?.[0]||'—'}</td>
      <td>{row.list_version||'—'}</td></>}
    </tr>)}</tbody>
  </FlexibleTable></div>;
}

export default function MineralStatistics(){
  const [kind,setKind]=useState('CMRT'),[year,setYear]=useState(''),[page,setPage]=useState(1);
  const [term,setTerm]=useState(''),[q,setQuery]=useState(''),[revision,reload]=useState(0);
  const {data,error}=useQuery('/statistics?'+query({kind,year,q,page}),revision);
  const years=data?.years||[],filters=query({year,q});
  const pages=data?Math.max(1,Math.ceil(data.total/(data.page_size||50))):1;
  const corrections=kind==='corrections';
  function apply(text){setQuery(text.trim());setPage(1);}
  return <Panel title="冶炼厂统计">
    <div className="min-stat-tabs" role="group" aria-label="统计范围">{reports.map(([key,label])=>
      <button key={key} type="button" className={key===kind?'':'quiet'} aria-pressed={key===kind}
        onClick={()=>{setKind(key);apply(term);}}>{label} <span>{data?.counts?.[key]??'—'}</span></button>)}</div>
    <form className="min-filters min-stat-filters" onSubmit={e=>{e.preventDefault();apply(term);reload(v=>v+1);}}>
      <label>调查年度<select value={year} onChange={e=>{setYear(e.target.value);apply(term);}}>
        <option value="">全部年度</option>
        {year&&!years.some(y=>String(y)===year)&&<option value={year}>{year}</option>}
        {years.map(y=><option key={y} value={y}>{y}</option>)}
      </select></label>
      <label>关键词<input type="search" value={term} maxLength={200} placeholder="供应商、原厂、冶炼厂或 CID"
        onChange={e=>{setTerm(e.target.value);if(!e.target.value)apply('');}}/></label>
      <button type="submit">查询统计</button>
      <button type="button" className="quiet" onClick={()=>{setYear('');setTerm('');apply('');}}>重置</button>
      {data&&term.trim()===q&&<div className="min-stat-links">
        <a download href={base+'/statistics.xlsx'+(filters?'?'+filters:'')}>导出统计表（CMRT、EMRT）</a>
        <a download href={base+'/corrections.xlsx'+(filters?'?'+filters:'')}>导出整改清单</a>
      </div>}
    </form>
    <p className="hint">{term.trim()!==q?'关键词已修改，请点「查询统计」更新结果后再导出。':
      '每家供应商按原厂统计所选年度内最近一次正式提交的报告。'}{kind==='EMRT'?'EMRT 仅统计申报信息，不做合规判定。':data?.version&&'当前合规清单为 '+data.version+'。'}</p>
    {error?<p role="alert">{error}</p>:!data?<p role="status">正在汇总冶炼厂…</p>:<>
      {data.items.length?<StatisticsTable kind={kind} rows={data.items} corrections={corrections}/>:
        <p role="status">{corrections?'当前条件下没有待整改记录。':'当前条件下没有冶炼厂记录。'}</p>}
      <Pager page={page} pages={pages} count={'共 '+data.total+' 条'} onChange={setPage}/></>}
  </Panel>;
}
