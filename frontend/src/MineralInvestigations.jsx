import React,{useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {Panel,SupplierIdentity,useApp} from './ui';
import {base,states,useQuery,useWords,dateText,dueDays,post,useOperation} from './mineralUi';
import MineralAdmin,{Feedback} from './MineralAdmin';
import MineralTask from './MineralTask';
import './mineral-investigations.css';

function SurveyRows({list,supplier,today,open,submitted}){
  const w=useWords(),[chosen,setChosen]=useState([]),[note,setNote]=useState(''),{busy,feedback,run}=useOperation();
  const ready=(list.items||[]).filter(row=>(row.can_submit||row.can_submit_with_note)&&['OPEN','REMEDIATION'].includes(row.state));
  const selected=ready.filter(row=>chosen.includes(row.id));
  const selectedReturns=selected.filter(row=>row.state==='REMEDIATION');
  const noteRequired=selected.some(row=>row.can_submit_with_note);
  const all=selected.length>0&&ready.length===selected.length;
  function select(ids){setChosen(ids);setNote('');}
  function send(rows,correction=''){
    if(busy||!rows.length||(!correction.trim()&&rows.some(row=>row.can_submit_with_note)))return;
    const summary=rows.slice(0,4).map(r=>r.title+' · '+r.factories.join(' / ')).join('\n');
    if(!window.confirm(w('确认将以下 '+rows.length+' 条调查提交审核？','Submit these '+rows.length+' surveys for review?')+'\n'+summary+(rows.length>4?'\n…':'')))return;
    const ids=rows.map(r=>r.id);
    const notes=correction.trim()?{note:correction.trim()}:{};
    run(()=>ids.length===1?post('/tasks/'+encodeURIComponent(ids[0])+'/decision',{action:'submit',...notes}):
      post('/tasks/batch-submit',{ids,...notes}),()=>{select([]);submitted(w('已提交 '+ids.length+' 条调查。',ids.length+' survey(s) submitted.'));});
  }
  return <>
    {supplier&&list.items?.length>0&&<div className="min-batch">
      <label className="min-checkbox"><input type="checkbox" disabled={busy||!ready.length} checked={all}
        ref={el=>{if(el)el.indeterminate=!!selected.length&&!all;}}
        onChange={e=>select(e.target.checked?ready.map(r=>r.id):[])}/>
        {w('全选本页可提交项','Select all ready on this page')} ({ready.length})</label>
      <small>{w('请先按原厂上传资料，再勾选提交。','Upload the reports for each manufacturer before submitting.')}</small>
      {selectedReturns.length>0&&<label className="min-batch-note">{w('所选调查的整改说明','Correction note for selected surveys')}
        <textarea maxLength={2000} value={note} onChange={e=>setNote(e.target.value)} required={noteRequired}/>
        <small>{w('这段说明将记入所选的 '+selectedReturns.length+' 条整改调查。','This note will be recorded for the '+selectedReturns.length+' selected surveys under correction.')}
          {noteRequired&&' '+w('资料未更新的调查须填写说明。','A note is required for unchanged submissions.')}</small></label>}
      <button type="button" disabled={busy||!selected.length||(noteRequired&&!note.trim())} onClick={()=>send(selected,note)}>
        {w('提交已选','Submit selected')} ({selected.length})</button></div>}
    <Feedback value={feedback}/>
    <div className="min-scroll"><FlexibleTable tableId={supplier?'supplier-mineral-surveys':'employee-mineral-surveys'} className="min-surveys"><thead><tr>
      {supplier&&<th data-keep="true">{w('选择','Select')}</th>}<th>{w('调查主题','Survey title')}</th>{!supplier&&<th>供应商</th>}
      <th>{w('原厂','Manufacturer')}</th><th>{w('年度','Year')}</th><th>{w('状态','Status')}</th>
      <th>{w('截止日期','Due date')}</th><th>{w('办理期限','Time remaining')}</th>{!supplier&&<th>最近整改说明</th>}<th data-keep="true">{w('操作','Action')}</th></tr></thead>
      <tbody>{(list.items||[]).map(row=>{
        const due=row.state==='REMEDIATION'?(row.correction_due||row.due):row.due, days=dueDays(due,today);
        const pending=['OPEN','REMEDIATION'].includes(row.state);
        const names=row.factories||[],label=names.join(' / ')||'—',canSubmit=pending&&row.can_submit,selectable=canSubmit||row.can_submit_with_note;
        return <tr key={row.id} className={pending&&days!==null&&days<0?'min-overdue':''}>
          {supplier&&<td data-keep="true"><input type="checkbox" aria-label={w('选择','Select')+' '+row.title+' · '+label}
            checked={!!selectable&&chosen.includes(row.id)} disabled={busy||!selectable}
            onChange={e=>select(e.target.checked?[...chosen,row.id]:chosen.filter(id=>id!==row.id))}/></td>}
          <td>{row.title}</td>{!supplier&&<td><SupplierIdentity code={row.supplier} name={row.supplier_name}/></td>}
          <td><strong>{label}</strong>{names.length>1&&<small>{w('历史合并调查，需一并提交','Legacy survey. Submit all manufacturers together.')}</small>}</td>
          <td>{row.year}</td><td>{supplier&&row.can_submit_with_note?w('待补资料或整改说明','Update response or add a note'):
            supplier&&canSubmit?w('可提交','Ready to submit'):w(...(states[row.state]||[row.state,row.state]))}</td><td>{dateText(due)}</td>
          <td>{!pending||days===null?'—':days<0?w('逾期 '+(-days)+' 天',(-days)+' days overdue'):w('剩余 '+days+' 天',days+' days left')}</td>
          {!supplier&&<td className="min-ledger-note">{row.correction_note||'—'}</td>}
          <td data-keep="true"><div className="min-row-actions"><button type="button" disabled={busy} className={supplier&&pending&&!canSubmit?'':'link'}
            onClick={()=>open(row.id)}>{supplier&&pending?w('办理','Respond'):w('查看','View')}</button>
            {supplier&&canSubmit&&<button type="button" disabled={busy} onClick={()=>send([row])}>{w('提交','Submit')}</button>}</div></td>
        </tr>;
      })}</tbody></FlexibleTable></div>
    </>;
}

export default function MineralInvestigations(){
  const {data}=useApp();
  const supplier=data.user.role==='supplier', manage=data.user.role==='reviewer';
  const w=useWords();
  const [tab,setTab]=useState('list'),[id,setId]=useState(()=>{
    const selected=new URLSearchParams(window.location.search).get('mineral')||'';
    return /^[a-f0-9]{32}$/.test(selected)?selected:'';
  }),[rev,refresh]=useState(0),[filters,setFilters]=useState({q:'',state:'',due:'',page:1});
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
  if(id)return <div className="minerals"><button type="button" className="quiet" onClick={back}>{w('返回调查台账','Back to surveys')}</button>
    <MineralTask key={id} id={id} supplier={supplier} manage={manage} today={data.today}/></div>;
  return <div className="minerals">
    {!supplier&&<nav className="min-tabs" aria-label="调查工作区">{[['list','调查台账'],...(manage?[['new','发起调查'],['resources','模板与合规清单']]:[])].map(([k,v])=><button type="button" aria-current={tab===k?'page':undefined} key={k} onClick={()=>setTab(k)}>{v}</button>)}</nav>}
    {tab!=='list'?<MineralAdmin tab={tab} today={data.today} onIssued={()=>{setTab('list');refresh(n=>n+1);}}/>:
    <Panel title={supplier?w('我的矿产调查','My mineral surveys'):'供应商调查台账'}>
      <div className="min-filters">
        <label>{w('搜索','Search')}<input type="search" value={filters.q} onChange={e=>apply('q',e.target.value)} placeholder={supplier?w('调查主题或原厂','Survey title or manufacturer'):'主题、原厂、供应商名称或编码'}/></label>
        <label>{w('调查状态','Survey status')}<select value={filters.state} onChange={e=>apply('state',e.target.value)}><option value="">{w('全部状态','All statuses')}</option>
          {Object.entries(states).map(([k,v])=><option key={k} value={k}>{w(...v)}</option>)}</select></label>
        <label>{w('截止日期不晚于','Due on or before')}<input type="date" value={filters.due} onChange={e=>apply('due',e.target.value)}/></label>
        {!supplier&&<><a href={base+'/export.xlsx?'+query} download>导出台账</a><a href={base+'/export.xlsx?mode=detail&'+query} download>导出冶炼厂明细</a></>}
      </div>
      {notice&&<p role="status" className="supplier-success">{notice}</p>}
      {error?<p role="alert">{error}</p>:!list?<p role="status">{w('正在加载调查…','Loading surveys…')}</p>:
        <><SurveyRows key={query+'|'+rev} list={list} supplier={supplier} today={data.today} open={key=>{setNotice('');setId(key);}}
          submitted={text=>{setNotice(text);refresh(n=>n+1);}}/>
        {!list.items?.length&&<p>{w('没有符合条件的调查。','No matching surveys.')}</p>}
        <div className="min-pager"><span>{w('共 '+list.total+' 条 · 第 '+page+' 页',list.total+' surveys · Page '+page)}</span>
          <button type="button" className="quiet" disabled={page<=1} onClick={()=>setFilters(f=>({...f,page:page-1}))}>{w('上一页','Previous')}</button>
          <button type="button" className="quiet" disabled={!(list.has_more??(page*(list.page_size||50)<list.total))} onClick={()=>setFilters(f=>({...f,page:page+1}))}>{w('下一页','Next')}</button></div></>}
    </Panel>}
  </div>;
}
