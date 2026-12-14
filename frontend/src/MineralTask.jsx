import React,{useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {localMinute} from './domain';
import {Panel,SupplierIdentity} from './ui';
import SupplierFilePicker from './SupplierFilePicker';
import {Feedback} from './MineralAdmin';
import {base,dateText,dueDays,post,states,useOperation,useQuery,useWords,verdicts} from './mineralUi';

const reasons=[
  ['已不代理该厂家','No longer represents this manufacturer'],['联系不上','Unable to contact the manufacturer'],
  ['厂家拒绝提供','Manufacturer declined'],['文件版本无法上传','File version cannot be uploaded'],['其他','Other'],
];
const filesUrl=id=>base+'/files/'+encodeURIComponent(id);
const statusNames={...states,PENDING:['待复核','Pending review'],ACCEPTED:['已认可','Accepted'],REJECTED:['已驳回','Rejected'],
  sent:['已发送','Sent'],failed:['发送失败','Failed'],queued:['待发送','Queued'],pending:['待发送','Pending']};
const fileLimit=20*1024*1024;

function Upload({onFiles,replace=false,disabled=false,kind,factory}){
  const w=useWords();
  const title=replace?w('替换此报告','Replace this report'):w('上传 '+kind+' 报告','Upload '+kind+' reports');
  return <label className="min-file">{title}
    <SupplierFilePicker accept=".xlsx" aria-label={factory+' · '+title} disabled={disabled} multiple={!replace} onChange={e=>{
      const files=[...e.target.files];e.target.value='';if(files.length)onFiles(files);
    }}/></label>;
}

function EvidencePicker({required=false}){
  const [name,setName]=useState('');
  return <><SupplierFilePicker name="file" accept=".pdf,.xlsx" required={required}
    onChange={e=>setName(e.target.files[0]?.name||'')}/>{name&&<small>{name}</small>}</>;
}

function Smelters({rows,kind}){
  const w=useWords(),[page,setPage]=useState(0),per=25;
  const current=Math.min(page,Math.max(0,Math.ceil(rows.length/per)-1));
  return <details><summary>{w('冶炼厂明细','Smelter details')}（{rows.length}）</summary>
    <div className="min-scroll"><FlexibleTable tableId={'mineral-smelters-'+kind}><thead><tr>
      <th>{w('金属','Metal')}</th><th>CID</th><th>{w('冶炼厂','Smelter')}</th><th>{w('国家 / 地区','Country / region')}</th>
      {kind==='CMRT'&&<th>{w('RMAP 状态','RMAP status')}</th>}
      {kind==='CMRT'&&<th>{w('判定','Assessment')}</th>}
      {kind==='CMRT'&&<th>{w('清单版本','List version')}</th>}
    </tr></thead><tbody>{rows.slice(current*per,(current+1)*per).map((s,index)=><tr key={index} className={s.verdict==='noncompliant'?'min-overdue':''}>
      <td>{s.metal||'—'}</td><td>{s.cid||'—'}</td><td>{s.name||'—'}</td><td>{s.country||'—'}</td>
      {kind==='CMRT'&&<><td>{s.status||'—'}</td><td>{w(...(verdicts[s.verdict]||verdicts.pending))}</td><td>{s.list_version||'—'}</td></>}
    </tr>)}</tbody></FlexibleTable></div>{rows.length>per&&<div className="min-pager">
      <button className="quiet" disabled={!current} onClick={()=>setPage(current-1)}>{w('上一页','Previous')}</button>
      <span>{current+1} / {Math.ceil(rows.length/per)}</span><button className="quiet" disabled={(current+1)*per>=rows.length} onClick={()=>setPage(current+1)}>{w('下一页','Next')}</button></div>}
  </details>;
}

function Factory({factory,task,editable,onChange,scope}){
  const w=useWords(),[reason,setReason]=useState(factory.reason||''),{run,busy,working,feedback}=useOperation(scope);
  const route='/tasks/'+encodeURIComponent(task.id);
  const returnedAt=task.state==='REMEDIATION'&&task.history?.find(h=>h.action==='退回供应商')?.at;
  async function upload(files,kind,replaceId){
    await run(async()=>{
      if(files.some(f=>f.size>fileLimit||!f.name.toLowerCase().endsWith('.xlsx')))
        throw Error(w('每份报告必须为 .xlsx，且不超过 20 MB。','Each report must be an .xlsx file of 20 MB or less.'));
      let added=0;
      try{
        for(const file of files){
          const fd=new FormData();fd.set('factory',factory.name);fd.set('kind',kind);fd.set('file',file);
          if(replaceId)fd.set('replace_id',replaceId);else fd.set('mode','append');
          await post(route+'/upload',fd);added++;
        }
      }finally{if(added)onChange();}
    },()=>w('已上传并解析报告。','Reports uploaded and parsed.'));
  }
  return <section className="min-factory" aria-label={factory.name}>
    <h3>{w('原厂','Manufacturer')} · {factory.name}</h3>
    {editable&&<p className="hint">{w('此处上传的 CMRT 和 EMRT 仅归属该原厂。请分别选择对应的 Excel 文件。','These CMRT and EMRT reports apply only to this manufacturer. Select the corresponding Excel files separately.')}</p>}
    {working&&<p role="status">{w('正在处理，请稍候…','Processing, please wait…')}</p>}
    {factory.reason&&<p>{w('无法获取','Unavailable')} · {w(...(reasons.find(([r])=>r===factory.reason)||[factory.reason,factory.reason]))}
      {factory.note&&' · '+factory.note} {factory.proof_id&&<a href={filesUrl(factory.proof_id)} download>{w('下载佐证','Download evidence')}</a>}</p>}
    {['CMRT','EMRT'].map(kind=>{
      const reports=(factory.reports||[]).filter(r=>r.kind===kind);
      return <div className="min-slot" key={kind}><div className="min-slot-title"><h4>{kind}</h4>
        <span>{!reports.length?w('未上传','Not uploaded'):returnedAt&&reports.every(r=>r.created<=returnedAt)?w('本轮退回后尚未更新','Not updated since return'):w('已上传 '+reports.length+' 份',reports.length+' uploaded')}</span>
      </div>{reports.map(r=><article key={r.id}><div className="min-file-row"><a href={filesUrl(r.id)} download>{r.filename}</a>
        {editable&&<Upload kind={kind} factory={factory.name} disabled={busy} replace onFiles={files=>upload(files,kind,r.id)}/>}</div>
        {!!r.rows?.some(s=>s.verdict==='noncompliant')&&<p className="min-warning">{w('含不合规冶炼厂，请查看明细。','Non-compliant smelters found. Review the details.')}</p>}
        <Smelters rows={r.rows||[]} kind={kind}/></article>)}
        {editable&&<Upload kind={kind} factory={factory.name} disabled={busy} onFiles={files=>upload(files,kind)}/>}</div>;
    })}
    {editable&&<details><summary>{w('无法获取原厂报告','Cannot obtain the manufacturer’s reports')}</summary>
      <form className="min-form" onSubmit={e=>{e.preventDefault();const f=new FormData(e.currentTarget);f.set('factory',factory.name);
        if(!f.get('file')?.size)f.delete('file');run(()=>post(route+'/unavailable',f),()=>{onChange();return w('已记录原因。','Reason recorded.');});}}>
        <label>{w('原因','Reason')}<select name="reason" required value={reason} onChange={e=>setReason(e.target.value)}><option value="">{w('请选择','Select a reason')}</option>
          {reasons.map(pair=><option key={pair[0]} value={pair[0]}>{w(...pair)}</option>)}</select></label>
        <label>{w('说明','Explanation')}<textarea name="note" defaultValue={factory.note||''} required={reason==='其他'} maxLength={2000}/></label>
        <label>{w('佐证（选填）','Supporting evidence (optional)')}<EvidencePicker/></label>
        <button type="submit" disabled={busy}>{w('保存无法获取原因','Save reason')}</button></form></details>}
    {!!factory.archive?.length&&<details><summary>{w('历史报告版本','Previous report versions')}</summary>{factory.archive.map(r=><p key={r.id}>{r.kind} · <a href={filesUrl(r.id)} download>{r.filename}</a></p>)}</details>}
    <Feedback value={feedback}/>
  </section>;
}

function TaskActions({task,supplier,manage,onChange,scope}){
  const w=useWords(),{run,busy,feedback}=useOperation(scope),[note,setNote]=useState('');
  const route='/tasks/'+encodeURIComponent(task.id);
  const editable=supplier&&['OPEN','REMEDIATION'].includes(task.state);
  const d=task.dispute;
  const latestReturn=task.history?.find(h=>h.action==='退回供应商'||h.action==='异议驳回');
  const latestCorrection=task.history?.find(h=>h.action==='整改资料复验后送审');
  const awaitingRule=task.factories?.some(f=>f.reports.some(r=>r.rows.some(s=>s.verdict==='pending')));
  const decision=action=>run(()=>post(route+'/decision',{action,note}),()=>{
    onChange();setNote('');return w('已保存。','Saved.');
  });
  return <section className="min-decision">
    {task.state==='REMEDIATION'&&<p className="min-warning">{task.needs_correction_note?
      w('本次退回后资料尚未更新。请补传报告、更新无法获取的说明或佐证，或填写整改说明后送审。',
        'Your response is unchanged since it was returned. Upload a revised report, update the reason or evidence for an unavailable report, or enter a correction note.'):
      w('请核对本轮整改情况后送审。','Review your corrective action before resubmitting.')}</p>}
    {task.state==='REMEDIATION'&&latestReturn?.note&&<p className="min-warning">{w('退回意见','Review comment')} · {latestReturn.note}</p>}
    {task.state==='SUBMITTED'&&latestCorrection?.note&&<p className="min-note">{w('最近整改说明','Latest correction note')} · {latestCorrection.note}</p>}
    {d&&<p>{w('判定异议','Assessment dispute')} · {w(...(statusNames[d.state]||[d.state,d.state]))} · {d.note}
      {d.proof_id&&<> · <a href={filesUrl(d.proof_id)} download>{w('查看异议证据','View dispute evidence')}</a></>}</p>}
    {editable&&<>{task.state==='REMEDIATION'&&<label>{w('整改说明','Correction note')}
      <textarea maxLength={2000} required={task.needs_correction_note} value={note} onChange={e=>setNote(e.target.value)}/></label>}
      <div className="actions"><button type="button" disabled={busy||!(task.can_submit||(task.can_submit_with_note&&note.trim()))} onClick={()=>decision('submit')}>{w('提交审核','Submit for review')}</button>
      {!task.can_submit&&!task.can_submit_with_note&&<span>{task.remaining>0?w('还差 '+task.remaining+' 个原厂。',task.remaining+' manufacturers still need a response.'):
        awaitingRule?w('请联系合规工程师确认生效清单和状态规则。','Contact your compliance engineer to confirm the current list and status rules.'):
        w('请核对不合规明细，更新报告或提交异议。','Review the findings, update the reports, or raise a dispute.')}</span>}</div>
      {task.bad_count>0&&d?.state!=='PENDING'&&<details><summary>{w('提交判定异议','Raise an assessment dispute')}</summary>
        <form className="min-form" onSubmit={e=>{e.preventDefault();const body=new FormData(e.currentTarget);
          run(()=>post(route+'/dispute',body),()=>{onChange();return w('异议已提交审核。','Dispute submitted for review.');});}}>
          <label>{w('异议说明','Reason for dispute')}<textarea name="note" required maxLength={2000}/></label>
          <label>{w('异议证据','Supporting evidence')}<EvidencePicker required/></label>
          <button disabled={busy}>{w('提交异议','Submit dispute')}</button></form></details>}</>}
    {manage&&(task.state==='SUBMITTED'||d?.state==='PENDING')&&<><label>审核意见<textarea value={note} onChange={e=>setNote(e.target.value)} maxLength={2000}/></label>
      <div className="actions">{d?.state==='PENDING'&&<><button type="button" disabled={busy} onClick={()=>decision('accept_dispute')}>认可异议</button>
        <button type="button" disabled={busy||!note.trim()} className="quiet" onClick={()=>decision('reject_dispute')}>驳回异议</button></>}
        {task.state==='SUBMITTED'&&<><button type="button" disabled={busy||d?.state==='PENDING'} onClick={()=>decision('approve')}>审核通过</button>
          <button type="button" className="quiet" disabled={busy||!note.trim()} onClick={()=>decision('return')}>退回整改</button></>}</div>
      {!note.trim()&&<small>退回整改或驳回异议时，请填写原因。</small>}</>}
    <Feedback value={feedback}/>
  </section>;
}

export default function MineralTask({id,supplier,manage,today}){
  const w=useWords(), [rev,setRev]=useState(0),[saving,setSaving]=useState(false);
  const {data:task,error,refresh:loaded}=useQuery('/tasks/'+encodeURIComponent(id),rev);
  // A replacement and its subsequent refresh must finish before submitting the task.
  const scope={locked:saving||loaded!==rev,setSaving};
  if(error)return <p role="alert">{error}</p>;
  if(!task)return <p role="status">{w('正在加载调查…','Loading survey…')}</p>;
  const due=task.state==='REMEDIATION'?(task.correction_due||task.due):task.due, days=dueDays(due,today);
  const refresh=()=>setRev(v=>v+1);
  return <><Panel title={task.title}><div className="min-task-info"><SupplierIdentity code={task.supplier} name={task.supplier_name}/>
    <span>{task.year} · {w(...(states[task.state]||[task.state,task.state]))}</span>
    {task.factories?.length===1&&<strong>{w('原厂','Manufacturer')} · {task.factories[0].name}</strong>}</div>
    <p>{w('截止日期','Due date')} {dateText(due)} {['OPEN','REMEDIATION'].includes(task.state)&&days<0&&<strong className="min-warning">{w('逾期 '+(-days)+' 天',(-days)+' days overdue')}</strong>}</p>
    {task.requirements&&<p className="min-note">{task.requirements}</p>}
    <a href={base+'/tasks/'+encodeURIComponent(id)+'/resources.zip'} download>{w('下载模板、填写指南与合规清单','Download templates, guide and smelter list')}</a>
    {!supplier&&<> · <a href={base+'/export.xlsx?mode=detail&task='+encodeURIComponent(id)} download>导出本次比对明细</a></>}
    <TaskActions task={task} supplier={supplier} manage={manage} onChange={refresh} scope={scope}/>
    </Panel><Panel title={w('按原厂填报','Manufacturer responses')}>{task.factories?.map(f=><Factory key={f.name} factory={f} task={task}
      editable={supplier&&['OPEN','REMEDIATION'].includes(task.state)} onChange={refresh} scope={scope}/>)}</Panel>
    <Panel title={w('办理记录','Survey history')} collapsible>{(task.history||[]).map((h,i)=><p key={i}>{localMinute(h.at)} · {h.actor} · {w(h.action,historyEnglish[h.action]||'Survey update')} {h.note&&' · '+w(h.note,englishNote(h))}</p>)}
      {!supplier&&!!task.notices?.length&&<><h3>邮件与催办</h3>{task.notices.map((n,i)=><p key={i}>{n.at&&localMinute(n.at)} · {n.kind} · {statusNames[n.status]?.[0]||n.status}</p>)}</>}
    </Panel></>;
}

const historyEnglish={'下发调查':'Survey issued','供应商送审':'Submitted for review','审核通过':'Approved','退回供应商':'Returned for correction',
  '上传调查报告':'Report uploaded','提出异议':'Dispute submitted','异议通过':'Dispute accepted','异议驳回':'Dispute rejected','登记无法获取':'Unavailability recorded','更新无法获取资料':'Unavailability information updated',
  '整改资料复验后送审':'Corrected submission sent for review','重算冶炼厂判定':'Smelters reassessed','生成整改要求':'Corrective action requested',
  '资料或判定已更新，异议需重新核对':'Data updated; dispute requires reassessment','下载调查附件':'Attachment downloaded','下载整套调查资料':'Survey resources downloaded'};

function englishNote({action,note}){
  if(action==='重算冶炼厂判定')return note.replace(/^清单版本 /,'List version ');
  if(action==='生成整改要求'){
    if(note==='最新清单或状态规则检出不合规冶炼厂')return 'The current smelter list or status rules identified non-compliant smelters.';
    return note.replace(/(CMRT|EMRT) 含不合规冶炼厂$/,'$1 contains non-compliant smelters.');
  }
  if(action==='登记无法获取'||action==='更新无法获取资料'){
    for(const [zh,en] of reasons){
      const label=' · '+zh+' ';
      if(note.includes(label))return note.replace(label,' · '+en+' ');
    }
  }
  return note;
}
