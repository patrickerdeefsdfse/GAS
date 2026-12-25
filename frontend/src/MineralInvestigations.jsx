import Pager from './Pager';
import React,{useState} from 'react';
import {api} from './domain';
import {FlexibleTable} from './FlexibleTable';
import {Panel,SupplierIdentity,useApp} from './ui';
import {base,states,useQuery,useWords,dateText,dueDays,post,useOperation,canSubmitSurvey,surveyDue,planNotice} from './mineralUi';
import MineralAdmin,{Feedback} from './MineralAdmin';
import MineralTask from './MineralTask';
import MineralStatistics,{ProductExport} from './MineralStatistics';
import './mineral-investigations.css';
import './mineral-supplier.css';

// The server creates a single-volume ZIP with no comment. Check both ends
// before saving so an expired session, gateway notice or truncated response
// cannot turn into an unreadable .zip on the supplier's computer.
async function completeZip(blob){
  if(!(blob instanceof Blob)||blob.size<98)return false;
  const read=async offset=>new DataView(await blob.slice(offset,offset+4).arrayBuffer()).getUint32(0,true);
  const end=new DataView(await blob.slice(-22).arrayBuffer());
  const directory=end.getUint32(16,true);
  return end.getUint32(0,true)===0x06054b50&&end.getUint16(10,true)>0&&
    directory+end.getUint32(12,true)===blob.size-22&&
    await read(0)===0x04034b50&&await read(directory)===0x02014b50;
}

function SurveyResources(){
  const w=useWords(),[busy,setBusy]=useState(false),[files,setFiles]=useState(null);
  const path=base+'/resources';
  async function download(event){
    event.preventDefault();
    if(busy)return;
    setBusy(true);
    setFiles(null);
    try{
      const blob=await api(path+'.zip');
      if(!await completeZip(blob))throw Error('Invalid ZIP');
      const anchor=document.createElement('a');
      anchor.href=URL.createObjectURL(blob);
      anchor.download=w('矿产调查填报资料.zip','Mineral survey resources.zip');
      anchor.click();
      setTimeout(()=>URL.revokeObjectURL(anchor.href),30000);
    }catch(error){
      if(error.status===401)return;
      const index=await api(path+'-index').catch(()=>null);
      setFiles(index?.items||[]);
    }finally{setBusy(false);}
  }
  return <div className="min-package">
    <a className="min-template-button" href={path+'.zip'} download onClick={download} aria-disabled={busy}>
      <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/></svg>
      {busy?w('正在下载…','Downloading…'):w('下载模板、填写指南与合规清单','Download templates, guides and conformant list')}</a>
    {files&&<div role="alert" className="min-warning">
      {files.length?w('未收到完整的 ZIP，请逐份下载。','The ZIP could not be verified. Download each file separately.'):
        w('暂时无法下载调查资料，请刷新重试或联系环保负责人。','Survey files are unavailable. Refresh and try again or contact your environmental representative.')}
      {files.map(file=><div key={file.id}><a href={base+'/files/'+encodeURIComponent(file.id)} download>{[file.kind,file.version,file.filename].filter(Boolean).join(' · ')}</a></div>)}
    </div>}
  </div>;
}

function SupplierFilters({list,filters,apply}){
  const w=useWords();
  const groups=[['',w('全部','All')],['PENDING',w('我的待办','My pending surveys')],...Object.entries(states).map(([k,v])=>[k,w(...v)])];
  return <div className="min-supplier-filters">
    <div role="group" aria-label={w('调查状态','Survey status')}>
      {groups.map(([key,name])=><button type="button" key={key} aria-pressed={filters.state===key} onClick={()=>apply('state',key)}>
        {name}{list?.state_counts&&<span>{list.state_counts[key||'all']||0}</span>}</button>)}
    </div>
    <label><input type="search" aria-label={w('搜索原厂','Search by manufacturer')} value={filters.q}
      onChange={e=>apply('q',e.target.value)} placeholder={w('搜索原厂名称','Search by manufacturer')}/></label>
    <label>{w('截止不晚于','Due by')}<input type="date" value={filters.due} onChange={e=>apply('due',e.target.value)}/></label>
  </div>;
}

function SurveyRows({list,supplier,today,open,submitted}){
  const w=useWords(),[chosen,setChosen]=useState([]),{busy,feedback,run}=useOperation();
  const ready=(list.items||[]).filter(canSubmitSurvey);
  const selected=ready.filter(row=>chosen.includes(row.id));
  const all=selected.length>0&&ready.length===selected.length;
  function send(rows){
    if(busy||!rows.length)return;
    const summary=rows.slice(0,4).map(r=>r.title+' · '+r.factories.join(' / ')).join('\n');
    if(!window.confirm(w('确认将以下 '+rows.length+' 条调查提交审核？','Submit these '+rows.length+' surveys for review?')+'\n'+summary+(rows.length>4?'\n…':'')))return;
    const ids=rows.map(r=>r.id);
    run(()=>ids.length===1?post('/tasks/'+encodeURIComponent(ids[0])+'/decision',{action:'submit'}):
      post('/tasks/batch-submit',{ids}),()=>{setChosen([]);submitted(w('已提交 '+ids.length+' 条调查。',ids.length+' survey(s) submitted.'));});
  }
  return <>
    {supplier&&list.items?.length>0&&<div className="min-batch">
      <label className="min-checkbox"><input type="checkbox" disabled={busy||!ready.length} checked={all}
        ref={el=>{if(el)el.indeterminate=!!selected.length&&!all;}}
        onChange={e=>setChosen(e.target.checked?ready.map(r=>r.id):[])}/>
        {w('全选本页可提交项','Select all ready on this page')} ({ready.length})</label>
      <small>{w('请先按原厂上传资料，再勾选提交。','Upload the reports for each manufacturer before submitting.')}</small>
      <button type="button" disabled={busy||!selected.length} onClick={()=>send(selected)}>
        {w('提交已选','Submit selected')} ({selected.length})</button></div>}
    <Feedback value={feedback}/>
    <div className="min-scroll"><FlexibleTable tableId={supplier?'supplier-mineral-surveys':'employee-mineral-surveys'} className="min-surveys"><thead><tr>
      {supplier&&<th data-keep="true">{w('选择','Select')}</th>}{!supplier&&<th>调查主题</th>}{!supplier&&<th>供应商</th>}
      <th>{w('原厂','Manufacturer')}</th><th>{w('年度','Year')}</th><th>{w('状态','Status')}</th>
      {supplier&&<th>{w('报告','Reports')}</th>}<th>{w('截止日期','Due date')}</th><th>{w('整改完成时间','Planned completion date')}</th><th>{w('办理期限','Time remaining')}</th>{!supplier&&<th>最近整改说明</th>}<th data-keep="true">{w('操作','Action')}</th></tr></thead>
      <tbody>{(list.items||[]).map(row=>{
        const days=dueDays(surveyDue(row),list.server_today||today);
        const reminder=planNotice(row,list.server_today||today,w);
        const pending=['OPEN','REMEDIATION'].includes(row.state)&&!row.plan_confirmed;
        const names=row.factories||[],label=names.join(' / ')||'—',canSubmit=ready.includes(row),selectable=canSubmit;
        return <tr key={row.id} className={pending&&days<0?'min-overdue':''}>
          {supplier&&<td data-keep="true"><input type="checkbox" aria-label={w('选择','Select')+' '+row.title+' · '+label}
            checked={!!selectable&&chosen.includes(row.id)} disabled={busy||!selectable}
            onChange={e=>setChosen(e.target.checked?[...chosen,row.id]:chosen.filter(id=>id!==row.id))}/></td>}
          {!supplier&&<td>{row.title}</td>}{!supplier&&<td><SupplierIdentity code={row.supplier} name={row.supplier_name}/></td>}
          <td><strong>{label}</strong>{names.length>1&&<small>{w('历史合并调查，需一并提交','Legacy survey. Submit all manufacturers together.')}</small>}</td>
          <td>{row.year}</td><td><span className={supplier?'min-state min-state-'+row.state:undefined}>
            {supplier&&row.state==='OPEN'&&canSubmit?w('可提交','Ready to submit'):w(...(states[row.state]||[row.state,row.state]))}</span>
            {reminder&&<span className="min-plan-notice">{reminder}</span>}
            {!supplier&&row.issuance_warning&&<small className="min-warning">{row.issuance_warning}</small>}
            {pending&&!reminder&&(row.plan_overdue||supplier&&row.needs_plan)&&<span className="min-warning min-unlisted">
              {row.unlisted_count?w('待处理未收录冶炼厂 '+row.unlisted_count+' 家','Unlisted smelters to address: '+row.unlisted_count):
                w('待处理未收录冶炼厂','Unlisted smelters to address')}</span>}</td>
          {supplier&&<td>{['CMRT','EMRT'].map(kind=><span key={kind} className={'min-report-count'+(kind==='CMRT'&&row.needs_plan?' min-incomplete':'')}>
            {kind} {row.report_counts?.[kind]||0}</span>)}</td>}
          <td>{dateText(row.due)}</td><td>{row.plan_due?dateText(row.plan_due):'—'}</td>
          <td>{!pending||days===null?'—':days<0?w('逾期 '+(-days)+' 天',(-days)+' days overdue'):
            days===0?w('今天到期','Due today'):w('剩余 '+days+' 天',days+' days left')}</td>
          {!supplier&&<td className="min-ledger-note">{row.correction_note||'—'}</td>}
          <td data-keep="true"><div className="min-row-actions"><button type="button" disabled={busy} className={supplier&&pending&&!canSubmit?'':'link'}
            onClick={()=>open(row.id)}>{supplier&&pending?w('办理','Respond'):w('查看','View')}</button>
            {supplier&&canSubmit&&<button type="button" disabled={busy} onClick={()=>send([row])}>{w('提交','Submit')}</button>}</div></td>
        </tr>;
      })}</tbody></FlexibleTable></div>
    </>;
}

export default function MineralInvestigations(){
  const {data,refresh:refreshOverview}=useApp();
  const supplier=data.user.role==='supplier', manage=data.user.role==='reviewer';
  const w=useWords();
  const [tab,setTab]=useState('list'),[id,setId]=useState(()=>{
    const selected=new URLSearchParams(window.location.search).get('mineral')||'';
    return /^[a-f0-9]{32}$/.test(selected)?selected:'';
  }),[rev,refresh]=useState(0),[filters,setFilters]=useState(()=>({q:'',due:'',page:1,
    state:supplier&&data.mineral_pending_count>0?'PENDING':!supplier&&window.history.state?.mineralReview?'REVIEW':''}));
  const query=new URLSearchParams(Object.entries(filters).filter(([,v])=>v!=='')).toString();
  const {data:list,error}=useQuery(tab==='list'&&!id?'/tasks?'+query:'',rev);
  const [notice,setNotice]=useState('');
  const apply=(key,value)=>{setNotice('');setFilters(old=>({...old,[key]:value,page:1}));};
  const page=filters.page;
  function back(){
    const url=new URL(window.location.href);
    if(url.searchParams.has('mineral')){
      url.searchParams.delete('mineral');
      window.history.replaceState(window.history.state,'',url);
    }
    setId('');refresh(n=>n+1);
  }
  if(id)return <div className={supplier?'minerals min-supplier':'minerals'}><div className="actions min-task-nav"><button type="button" className="quiet" onClick={back}>{w('返回调查台账','Back to surveys')}</button></div>
    <MineralTask key={id} id={id} supplier={supplier} manage={manage} today={data.today}/></div>;
  const flagged=supplier&&list?.items?.find(r=>!r.plan_confirmed&&(r.needs_plan||r.plan_reminder)&&['OPEN','REMEDIATION'].includes(r.state));
  return <div className={supplier?'minerals min-supplier':'minerals'}>
    {supplier&&<header className="min-supplier-head"><div><h2>{w('我的矿产调查','My mineral surveys')}</h2>
      <span>{data.user.supplier&&data.user.supplier+' · '}{w('按原厂提交 CMRT / EMRT 报告','Submit CMRT and EMRT reports by manufacturer')}</span>
    </div><SurveyResources/></header>}
    {flagged&&<aside className="min-supplier-alert"><div><strong>{flagged.factories.join(' / ')}</strong>
      <span>{planNotice(flagged,list.server_today||data.today,w)||w('请核对 CMRT 中未收录的冶炼厂，更新报告或填写移除计划。','Check unlisted smelters in the CMRT and update the report or provide a removal plan.')}</span></div>
      <button type="button" onClick={()=>setId(flagged.id)}>{w('去处理','Resolve')}</button></aside>}
    {!supplier&&<nav className="min-tabs" aria-label="调查工作区">{[['list','调查台账'],...(manage?[['new','发起调查'],['resources','模板与合规清单']]:[]),['statistics','冶炼厂统计'],['product','项目 / BOM 冶炼厂清单']].map(([k,v])=><button type="button" aria-current={tab===k?'page':undefined} key={k} onClick={()=>setTab(k)}>{v}</button>)}</nav>}
    {tab==='product'?<ProductExport/>:tab==='statistics'?<MineralStatistics/>:tab!=='list'?<MineralAdmin tab={tab} today={data.today} onIssued={()=>{setTab('list');refresh(n=>n+1);}}/>:
    <Panel title={supplier?w('调查列表','Surveys'):'供应商调查台账'}>
      {!supplier&&data.mineral_review_count>0&&<div className="actions min-review-alert">
        <strong>待审核 {data.mineral_review_count} 项</strong>
        <button type="button" onClick={()=>setFilters({state:'REVIEW',q:'',due:'',page:1})}>查看待审核调查</button>
      </div>}
      {supplier?<SupplierFilters list={list} filters={filters} apply={apply}/>:<div className="min-filters">
        <label>{w('搜索','Search')}<input type="search" value={filters.q} onChange={e=>apply('q',e.target.value)} placeholder={supplier?w('调查主题或原厂','Survey title or manufacturer'):'主题、原厂、供应商名称或编码'}/></label>
        <label>{w('调查状态','Survey status')}<select value={filters.state} onChange={e=>apply('state',e.target.value)}><option value="">{w('全部状态','All statuses')}</option>
          {supplier&&<option value="PENDING">{w('我的待办','My pending surveys')}</option>}
          {Object.entries(states).map(([k,v])=><option key={k} value={!supplier&&k==='SUBMITTED'?'REVIEW':k}>{w(...v)}</option>)}</select></label>
        <label>{w('截止日期不晚于','Due on or before')}<input type="date" value={filters.due} onChange={e=>apply('due',e.target.value)}/></label>
        {!supplier&&<><a href={base+'/export.xlsx?'+query} download>导出台账</a><a href={base+'/export.xlsx?mode=detail&'+query} download>导出冶炼厂明细</a></>}
      </div>}
      {notice&&<p role="status" className="supplier-success">{notice}</p>}
      {error?<p role="alert">{error}</p>:!list?<p role="status">{w('正在加载调查…','Loading surveys…')}</p>:
        <><SurveyRows key={query+'|'+rev} list={list} supplier={supplier} today={data.today} open={key=>{setNotice('');setId(key);}}
          submitted={text=>{setNotice(text);refresh(n=>n+1);refreshOverview?.().catch(()=>{});}}/>
        {!list.items?.length&&<p>{w('没有符合条件的调查。','No matching surveys.')}</p>}
        {(supplier?filters.state==='PENDING':filters.state==='REVIEW')&&<button type="button" className="link" onClick={()=>apply('state','')}>{w('查看全部状态','View all statuses')}</button>}
        <Pager page={page} pages={Math.ceil(list.total/(list.page_size||50))} count={w('共 '+list.total+' 条',list.total+' surveys')}
          onChange={n=>setFilters(f=>({...f,page:n}))}/></>}
    </Panel>}
  </div>;
}
