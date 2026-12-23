import Pager from './Pager';
import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {api,localMinute} from './domain';
import {Panel,SupplierIdentity,useApp} from './ui';
import EmployeeDownloads from './EmployeeDownloads';
import SupplierFilePicker from './SupplierFilePicker';
import {Feedback} from './MineralAdmin';
import {base,dateText,dueDays,flagged,post,states,useOperation,useQuery,useWords,verdicts} from './mineralUi';

const reasons=[
  ['已不代理该厂家','No longer represents this manufacturer'],['联系不上','Unable to contact the manufacturer'],
  ['厂家拒绝提供','Manufacturer declined'],['文件版本无法上传','File version cannot be uploaded'],['其他','Other'],
];
const filesUrl=id=>base+'/files/'+encodeURIComponent(id);
const statusNames={...states,PENDING:['待复核','Pending review'],ACCEPTED:['已认可','Accepted'],REJECTED:['已驳回','Rejected'],
  sent:['已发送','Sent'],failed:['发送失败','Failed'],queued:['待发送','Queued'],pending:['待发送','Pending']};
const fileLimit=20*1024*1024;

function EmployeeResources({id}){
  const [files,setFiles]=useState(null);
  const {run,busy,feedback}=useOperation();
  function download(){
    run(()=>api(base+'/tasks/'+encodeURIComponent(id)+'/resources-index'),({items})=>{
      if(!Array.isArray(items)||!items.length)return '本次调查暂无可下载的资料。';
      setFiles(items.map(doc=>({name:doc.download_name||doc.filename,
        url:filesUrl(doc.id)+(doc.download_name?'?named=1':'')})));
    });
  }
  return <>
    <button type="button" className="link" disabled={busy} onClick={download}>
      {busy?'正在读取资料清单…':'下载模板、填写指南与合规清单'}
    </button>
    <Feedback value={feedback}/>
    {files&&<EmployeeDownloads permanent files={files} title="下载矿产调查资料" onClose={()=>setFiles(null)}/>}
  </>;
}

function Upload({onFiles,replace=false,append=false,disabled=false,kind,factory,filename,fileId}){
  const w=useWords();
  const title=replace?w('替换此报告','Replace this report'):append?w('追加 '+kind+' 报告','Add more '+kind+' reports'):w('上传 '+kind+' 报告','Upload '+kind+' reports');
  return <label className="min-file">
    <SupplierFilePicker buttonLabel={title} id={replace?'min-replace-'+fileId:undefined} accept=".xlsx" aria-label={[factory,title,filename].filter(Boolean).join(' · ')} disabled={disabled} multiple={!replace} onChange={e=>{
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
      {kind==='CMRT'&&<><th>{w('RMAP 状态','RMAP status')}</th><th>{w('判定','Assessment')}</th><th>{w('清单版本','List version')}</th></>}
    </tr></thead><tbody>{rows.slice(current*per,(current+1)*per).map((s,index)=><tr key={index} className={flagged(s.verdict)?'min-overdue':''}>
      <td>{s.metal||'—'}</td><td>{s.cid||(s.verdict==='unlisted'?w('缺少 CID','Missing CID'):'—')}</td><td>{s.name||'—'}</td><td>{s.country||'—'}</td>
      {kind==='CMRT'&&<><td>{s.status||'—'}</td><td>{w(...(verdicts[s.verdict]||verdicts.pending))}</td><td>{s.list_version||'—'}</td></>}
    </tr>)}</tbody></FlexibleTable></div>{rows.length>per&&<Pager page={current+1} pages={Math.ceil(rows.length/per)}
      label={w('冶炼厂明细','Smelter details')} onChange={n=>setPage(n-1)}/>}
  </details>;
}

// The supplier receives only the identifiers necessary to act on unlisted CMRT entries.
function flaggedReports(task){
  return (task?.factories||[]).flatMap(factory=>(factory.reports||[]).flatMap(report=>{
    const cids=report.unlisted_cids||[];
    return report.kind==='CMRT'&&cids.length?[{report,factory:factory.name,cids,needsPlan:report.needs_plan}]:[];
  }));
}

function ReportPlan({issue,taskId,scope,replace,saved}){
  const w=useWords(),{report:r,cids,factory}=issue;
  const {busy,feedback,run}=useOperation(scope);
  const [writing,setWriting]=useState(false),[text,setText]=useState(r.removal_plan||'');
  const [due,setDue]=useState(r.plan_due||'');
  const plan=text.trim();
  const valid=plan.length>=10&&due&&due>=scope.today&&(plan!==r.removal_plan||due!==r.plan_due);
  function save(e){
    e.preventDefault();
    if(!valid||busy)return;
    run(()=>post('/tasks/'+encodeURIComponent(taskId)+'/removal-plan',{file_id:r.id,plan,plan_due:due,unlisted_scope:r.unlisted_scope}),()=>saved(r.id));
  }
  return <section className="min-plan-report">
    <h3>{factory} · {r.kind} · {r.filename}</h3>
    <p className="min-warning">{w('未收录 '+cids.length+' 条','Not listed: '+cids.length)}</p>
    <ol className="min-plan-list" tabIndex={0} aria-label={w('待核对 CID','CIDs to check')}>
      {cids.map((cid,i)=><li key={i}><span>#{i+1}</span><strong>{cid||w('缺少 CID','Missing CID')}</strong></li>)}
    </ol>
    <div className="actions">
      <button type="button" disabled={busy} onClick={()=>replace(r.id)}>{w('重新上传','Upload a replacement')}</button>
      <button type="button" className="quiet" disabled={busy} aria-expanded={writing} onClick={()=>setWriting(!writing)}>
        {r.removal_plan?w('修改移除计划','Edit removal plan'):w('提供不合规冶炼厂移除计划','Provide a smelter removal plan')}</button>
    </div>
    {writing&&<form onSubmit={save}>
      <label>{w('移除计划（10～4000 字）','Removal plan (10–4,000 characters)')}
        <textarea required autoFocus maxLength={4000} value={text} disabled={busy} onChange={e=>setText(e.target.value)}/></label>
      <small>{w('请说明涉及的冶炼厂、移除措施和完成时间。例如，采购部将在 30 天内停用上述未收录冶炼厂，切换到合规来源并补交新版报告。',
        'Include the smelters, actions and target date. Example: Within 30 days, Purchasing will stop sourcing from the unlisted smelters above, switch to conformant sources and submit an updated report.')}</small>
      <label>{w('整改完成时间','Planned completion date')}
        <input type="date" required min={scope.today} value={due} disabled={busy} onChange={e=>setDue(e.target.value)}/></label>
      {due&&due<scope.today&&<p className="min-warning">{w('整改完成时间不能早于今天。','Choose today or a later date.')}</p>}
      <Feedback value={feedback}/>
      <button type="submit" disabled={busy||!valid}>{w('保存移除计划','Save removal plan')}</button>
    </form>}
  </section>;
}

function PlanDialog({reports,taskId,close,scope,saved}){
  const w=useWords(),dialog=useRef(null);
  useLayoutEffect(()=>{
    const el=dialog.current;
    el.showModal();
    return ()=>el.close();
  },[]);
  function replace(id){
    const picker=document.getElementById('min-replace-'+id);
    if(!picker||picker.disabled)return;
    dialog.current.close();
    close();
    picker.scrollIntoView({block:'center'});
    picker.focus({preventScroll:true});
    picker.click();
  }
  return <dialog ref={dialog} className="min-plan-dialog" aria-labelledby="min-plan-title"
    onCancel={e=>{e.preventDefault();if(!scope.locked)close();}}>
    <div className="dialog-head"><h2 id="min-plan-title">{w('请处理未收录冶炼厂','Review unlisted smelters')}</h2>
      <button className="quiet" type="button" disabled={scope.locked} onClick={close}>{w('关闭','Close')}</button></div>
    <p>{w('以下记录未在当前合规清单中找到。请逐份更正报告并重新上传，或提供移除计划。可先关闭窗口补传其他报告，处理完成后才能送审。',
      'These reports include smelters missing from the current list. Replace each report or provide a removal plan. You can close this window to add other reports before submitting.')}</p>
    {reports.map(issue=><ReportPlan key={issue.report.id} issue={issue} taskId={taskId} scope={scope} replace={replace} saved={saved}/>)}
  </dialog>;
}

function Factory({factory,task,supplier,onChange,scope,showPlan}){
  const w=useWords(),[slot,setSlot]=useState(''),{run,busy,working,feedback}=useOperation(scope);
  const [appendKind,setAppendKind]=useState('');
  const [batch,setBatch]=useState(null);
  const editable=supplier&&!task.resume_required&&['OPEN','REMEDIATION'].includes(task.state);
  const route='/tasks/'+encodeURIComponent(task.id);
  function resume(report){
    if(busy||!window.confirm(w('确认继续整改并更新报告？提交前会保留上一次已交报告。','Update reports for this plan? The last submission stays on record until you resubmit.')))return;
    setBatch(null);setSlot(report.kind);
    run(()=>post(route+'/resume-plan',{file_id:report.id}),()=>onChange(true));
  }
  function remove(report){
    const prompt=report.can_restore?w('撤销替换并恢复上一份报告？','Undo replacement and restore the previous report?'):
      w('删除这份尚未提交的报告？','Delete this unsubmitted report?');
    if(busy||!window.confirm(prompt+'\n'+report.filename))return;
    setBatch(null);setSlot(report.kind);
    run(()=>post(route+'/remove-report',{file_id:report.id}),()=>{
      onChange();
      return report.can_restore?w('已恢复上一份报告。','Previous report restored.'):w('已删除未提交的报告。','Unsubmitted report deleted.');
    });
  }
  async function upload(files,kind,replaceId){
    setBatch(null);setSlot(kind);
    await run(async()=>{
      const invalid=files.find(f=>!f.size||f.size>fileLimit||!f.name.toLowerCase().endsWith('.xlsx'));
      if(invalid){
        setBatch({invalid:invalid.name});
        throw Error(w('请上传非空的 .xlsx 报告，每份不超过 20 MB。','Select non-empty .xlsx reports of 20 MB or less each.'));
      }
      let added=0,duplicates=0;
      try{
        for(const file of files){
          if(files.length>1)setBatch({name:file.name,added,duplicates,total:files.length});
          const fd=new FormData();fd.set('factory',factory.name);fd.set('kind',kind);fd.set('file',file);
          if(replaceId)fd.set('replace_id',replaceId);else fd.set('mode','append');
          const result=await post(route+'/upload',fd);
          if(result.duplicate)duplicates++;else added++;
        }
      }finally{if(added||duplicates){setAppendKind('');onChange();}}
      return duplicates;
    },duplicates=>duplicates?w('已跳过 '+duplicates+' 份相同的报告，原文件保留。','Skipped '+duplicates+' duplicate report(s). The originals were kept.'):
      w('已上传并解析报告。','Reports uploaded and parsed.'));
  }
  return <section className="min-factory" aria-label={factory.name}>
    <h3>{w('原厂','Manufacturer')} · {factory.name}</h3>
    {editable&&<p className="hint">{w('请分别上传该原厂的 CMRT 和 EMRT 报告。上传后先保存为草稿，点击「提交审核」后审核人才能看到。','Upload this manufacturer’s CMRT and EMRT reports separately. Reviewers can only see your reports after you submit them for review.')}</p>}
    {factory.reason&&(supplier||['SUBMITTED','COMPLETE'].includes(task.state))&&<p>{w('原填报说明','Previous explanation')} · {w(...(reasons.find(([r])=>r===factory.reason)||[factory.reason,factory.reason]))}
      {factory.note&&' · '+factory.note} {factory.proof_id&&<a href={filesUrl(factory.proof_id)} download>{w('下载佐证','Download evidence')}</a>}</p>}
    {['CMRT','EMRT'].map(kind=>{
      const reports=(factory.reports||[]).filter(r=>r.kind===kind&&(supplier||(!r.draft&&task.state!=='OPEN')));
      return <div className="min-slot" key={kind}><div className="min-slot-title"><h4>{kind}</h4>
        <span>{!reports.length?supplier?w('未上传','Not uploaded'):'尚未提交':w('共 '+reports.length+' 份',reports.length+' report(s)')}</span>
        {editable&&reports.length>0&&<button type="button" className="link" disabled={busy} aria-expanded={appendKind===kind}
          onClick={()=>setAppendKind(appendKind===kind?'':kind)}>
          {appendKind===kind?w('取消追加','Cancel adding reports'):w('增加同类报告','Add another report')}</button>}
      </div>
      {slot===kind&&(working?<p role="status">{batch?.name?
        w('正在处理第 '+(batch.added+batch.duplicates+1)+' / '+batch.total+' 份','Processing '+(batch.added+batch.duplicates+1)+' of '+batch.total)+' · '+batch.name:
        w('正在处理，请稍候…','Processing, please wait…')}</p>:<>
        {batch&&feedback?.error&&<p className="min-warning">{batch.invalid?
          w('本批未上传，请检查 ','No files uploaded. Check ')+batch.invalid:
          w('已保存 '+batch.added+' 份，跳过重复 '+batch.duplicates+' 份。请先核对「'+batch.name+'」，后续 '+(batch.total-batch.added-batch.duplicates-1)+' 份尚未上传。',
            'Saved '+batch.added+', skipped '+batch.duplicates+' duplicates. Check “'+batch.name+'”. '+(batch.total-batch.added-batch.duplicates-1)+' subsequent file(s) were not uploaded.')}</p>}
        <Feedback value={feedback}/></>)}
      {reports.map(r=><article key={r.id}><div className="min-file-row">
        <a href={filesUrl(r.id)} download>{w('下载','Download')} · {r.filename}</a>
        {supplier&&r.can_resume_plan&&<button type="button" disabled={busy} onClick={()=>resume(r)}>
          {w('按移除计划更新报告','Update report for removal plan')}</button>}
        {editable&&<div className="min-report-actions">
          <span className={r.draft?'min-draft':'hint'}>{r.draft?w('草稿 · 未提交','Draft · Not submitted'):w('已提交','Submitted')}</span>
          {appendKind!==kind&&<Upload kind={kind} factory={factory.name} disabled={busy} replace fileId={r.id} filename={r.filename} onFiles={files=>upload(files,kind,r.id)}/>}
          {r.can_remove&&<button type="button" disabled={busy} className="link min-warning" onClick={()=>remove(r)}>
            {r.can_restore?w('撤销替换','Undo replacement'):w('删除草稿','Delete draft')}</button>}
        </div>}</div>
        {(!!r.unlisted_cids?.length||!!r.rows?.some(s=>s.verdict==='unlisted'))&&<p className="min-warning">
          {w('含未收录冶炼厂','Unlisted smelters found')}
          {editable&&<> · <button type="button" className="link" disabled={busy} onClick={()=>{setAppendKind('');showPlan([r.id]);}}>
            {!r.removal_plan?w('处理未收录项','Resolve unlisted entries'):w('重新上传或修改移除计划','Re-upload or edit removal plan')}</button></>}</p>}
        {r.removal_plan&&<div className="min-saved-plan"><strong>{w('冶炼厂移除计划','Smelter removal plan')}</strong>{r.plan_due&&<span className={r.plan_due<scope.today?'min-warning':''}>
          {' · '}{w('整改完成时间','Planned completion date')} {r.plan_due}
          {r.plan_due<scope.today&&w(' · 已逾期',' · Overdue')}</span>}<p className="min-note">{r.removal_plan}</p></div>}
        {!!r.rows?.some(s=>s.verdict==='noncompliant')&&<p className="min-warning">{w('含不合规冶炼厂，请查看明细。','Non-compliant smelters found. Review the details.')}</p>}
        {!supplier&&<Smelters rows={r.rows||[]} kind={kind}/>}</article>)}
        {editable&&(!reports.length||appendKind===kind)&&<Upload kind={kind} factory={factory.name} append={reports.length>0} disabled={busy} onFiles={files=>upload(files,kind)}/>}</div>;
    })}
  </section>;
}

function TaskActions({task,supplier,manage,onChange,scope,pending,showPlan}){
  const w=useWords(),{run,busy,feedback}=useOperation(scope),[note,setNote]=useState('');
  const route='/tasks/'+encodeURIComponent(task.id);
  const editable=supplier&&!task.resume_required&&['OPEN','REMEDIATION'].includes(task.state);
  const blocked=task.needs_plan||pending.length>0;
  const d=task.dispute;

  const latestCorrection=task.history?.find(h=>h.action==='整改资料复验后送审');
  const awaitingRule=task.pending_review;
  const decision=action=>run(()=>post(route+'/decision',supplier?{action}:{action,note}),()=>{
    onChange();setNote('');
    return w('已保存。','Saved.');
  });
  return <section className="min-decision">
    {task.state==='SUBMITTED'&&latestCorrection?.note&&<p className="min-note">{w('最近整改说明','Latest correction note')} · {latestCorrection.note}</p>}
    {d&&<p>{w('判定异议','Assessment dispute')} · {w(...(statusNames[d.state]||[d.state,d.state]))} · {d.note}
      {d.proof_id&&<> · <a href={filesUrl(d.proof_id)} download>{w('查看异议证据','View dispute evidence')}</a></>}</p>}
    {editable&&<>
      {blocked&&<div className="min-plan-alert min-warning" role="alert">
        <span>{w('有未收录冶炼厂。请重新上传报告或提供移除计划后再送审。','Unlisted smelters found. Replace each affected report or provide a removal plan before submitting.')}</span>
        {pending.length>0&&<button type="button" disabled={busy} onClick={()=>showPlan(pending)}>{w('查看并处理','Review and resolve')} ({pending.length})</button>}
      </div>}
      <div className="actions"><button type="button" disabled={busy||blocked||!task.can_submit} onClick={()=>decision('submit')}>{w('提交审核','Submit for review')}</button>
      {!task.can_submit&&!task.can_submit_with_note&&(!blocked||task.remaining>0)&&<span>{task.remaining>0?w('还有 '+task.remaining+' 个原厂未传齐 CMRT 和 EMRT 报告。',task.remaining+' manufacturer(s) still need both CMRT and EMRT reports.'):
        d?.state==='PENDING'?w('异议已送审，请等待复核。','Your dispute is under review.'):
        awaitingRule?w('请联系合规工程师确认生效清单和状态规则。','Contact your compliance engineer to confirm the current list and status rules.'):
        w('请更新 CMRT 报告、提交异议或联系环保专员核对。','Review the findings, update the reports, or raise a dispute.')}</span>}</div>
      {task.bad_count>0&&d?.state!=='PENDING'&&<details><summary>{w('提交判定异议','Raise an assessment dispute')}</summary>
        <form className="min-form" onSubmit={e=>{e.preventDefault();const body=new FormData(e.currentTarget);
          run(()=>post(route+'/dispute',body),()=>{onChange();return w('异议已提交审核。','Dispute submitted for review.');});}}>
          <label>{w('异议说明','Reason for dispute')}<textarea name="note" required maxLength={2000}/></label>
          <label>{w('异议证据','Supporting evidence')}<EvidencePicker required/></label>
          <button disabled={busy}>{w('提交异议','Submit dispute')}</button></form></details>}</>}
    {!supplier&&task.state==='SUBMITTED'&&task.remaining>0&&<p className="min-warning">有 {task.remaining} 个原厂未提交完整的 CMRT 和 EMRT 报告。请退回供应商补交。</p>}
    {manage&&(task.state==='SUBMITTED'||d?.state==='PENDING')&&<><label>审核意见<textarea value={note} onChange={e=>setNote(e.target.value)} maxLength={2000}/></label>
      <div className="actions">{d?.state==='PENDING'&&<><button type="button" disabled={busy} onClick={()=>decision('accept_dispute')}>认可异议</button>
        <button type="button" disabled={busy||!note.trim()} className="quiet" onClick={()=>decision('reject_dispute')}>驳回异议</button></>}
        {task.state==='SUBMITTED'&&<><button type="button" disabled={busy||d?.state==='PENDING'||task.remaining>0||task.needs_plan} onClick={()=>decision('approve')}>审核通过</button>
          <button type="button" className="quiet" disabled={busy||!note.trim()} onClick={()=>decision('return')}>退回整改</button></>}</div>
      {!note.trim()&&<small>退回整改或驳回异议时，请填写原因。</small>}</>}
    <Feedback value={feedback}/>
  </section>;
}

export default function MineralTask({id,supplier,manage,today}){
  const w=useWords(), [rev,setRev]=useState(0),[saving,setSaving]=useState(false);
  const {refresh:refreshOverview}=useApp();
  const {data:task,error,refresh:loaded}=useQuery('/tasks/'+encodeURIComponent(id),rev);
  const [review,showPlan]=useState([]),previous=useRef(new Set());
  const editable=supplier&&!task?.resume_required&&['OPEN','REMEDIATION'].includes(task?.state);
  const reports=React.useMemo(()=>editable?flaggedReports(task):[],[editable,task]);
  const pending=React.useMemo(()=>reports.filter(r=>r.needsPlan).map(r=>r.report.id),[reports]);
  const selected=reports.filter(r=>review.includes(r.report.id));
  useEffect(()=>{
    if(pending.some(key=>!previous.current.has(key)))showPlan(pending);
    previous.current=new Set(pending);
  },[pending]);
  // A replacement and its subsequent refresh must finish before submitting the task.
  const scope={locked:saving||loaded!==rev,setSaving,today:task?.server_today||today};
  if(error)return <p role="alert">{error}</p>;
  if(!task)return <p role="status">{w('正在加载调查…','Loading survey…')}</p>;
  const latestReturn=task.history?.find(h=>['退回供应商','异议驳回','生成整改要求','按移除计划更新报告'].includes(h.action));
  const due=task.plan_overdue?task.plan_due:task.state==='REMEDIATION'?(task.correction_due||task.due):task.due, days=dueDays(due,scope.today);
  const refresh=(updateCount=true)=>{
    setRev(v=>v+1);
    if(updateCount)refreshOverview?.().catch(()=>{});
  };
  return <><Panel title={task.title}><div className="min-task-info"><SupplierIdentity code={task.supplier} name={task.supplier_name}/>
    <span>{task.year} · {w(...(states[task.state]||[task.state,task.state]))}</span>
    {task.factories?.length===1&&<strong>{w('原厂','Manufacturer')} · {task.factories[0].name}</strong>}</div>
    <p>{w('截止日期','Due date')} {dateText(due)} {['OPEN','REMEDIATION'].includes(task.state)&&days<0&&<strong className="min-warning">{w('逾期 '+(-days)+' 天',(-days)+' days overdue')}</strong>}</p>
    {task.state==='REMEDIATION'&&<aside role="alert" className="min-correction-card">
      <strong>{task.plan_overdue?w('待处理未收录冶炼厂','Unlisted smelters to address'):w('整改要求','Correction requested')}</strong>
      {supplier&&task.resume_required&&<p>{w('移除计划已逾期。请在对应报告旁点击「按移除计划更新报告」。','The removal plan is overdue. Select “Update report for removal plan” next to the affected report.')}</p>}
      {!task.resume_required&&latestReturn?.note&&<p>{w(latestReturn.note,englishNote(latestReturn))}</p>}
      {editable&&<p>{task.needs_correction_note?
        w('本次退回后资料尚未更新。请更新报告或移除计划后再送审。','Update the reports or removal plan before resubmitting.'):
        w('请核对本轮整改情况后送审。','Review your corrective action before resubmitting.')}</p>}
    </aside>}
    {task.requirements&&<p className="min-note">{task.requirements}</p>}
    {!supplier&&<EmployeeResources key={id} id={id}/>}
    {!supplier&&task.state!=='OPEN'&&task.factories?.some(f=>f.reports.some(r=>!r.draft))&&<> · <a href={base+'/export.xlsx?mode=detail&task='+encodeURIComponent(id)} download>导出本次比对明细</a></>}
    {!supplier&&task.state==='OPEN'&&<p className="hint">等待供应商提交。提交后可在下方下载报告、查看冶炼厂明细。</p>}
    {!supplier&&task.state==='REMEDIATION'&&<p className="hint">供应商正在整改，下方仅展示已提交的报告。</p>}
    <TaskActions task={task} supplier={supplier} manage={manage} onChange={refresh} scope={scope} pending={pending} showPlan={showPlan}/>
    {selected.length>0&&<PlanDialog taskId={id} reports={selected} close={()=>showPlan([])} scope={scope}
      saved={fileId=>{showPlan(ids=>ids.filter(key=>key!==fileId));refresh(false);}}/>}
    </Panel><Panel title={supplier?w('按原厂填报','Manufacturer responses'):'已提交报告与冶炼厂清单'}>{task.factories?.map(f=><Factory key={f.name} factory={f} task={task}
      supplier={supplier} onChange={resume=>refresh(resume||task.dispute?.state==='PENDING')} showPlan={showPlan} scope={scope}/>)}</Panel>
    {!supplier&&<NotificationLog items={task.notices||[]}/>}
    <Panel title={w('办理记录','Survey history')} collapsible>{(task.history||[]).map((h,i)=><p key={i}>{localMinute(h.at)} · {h.actor} · {w(h.action,historyEnglish[h.action]||'Survey update')} {h.note&&' · '+w(h.note,englishNote(h))}</p>)}</Panel></>;
}

function NotificationLog({items}){
  const sent=items.filter(n=>n.status==='已投递');
  const count=new Set(sent.filter(n=>n.reminder).map(n=>n.round)).size;
  return <Panel title="通知记录">
    <p>已发送催办 {count} 次 · 最近发送 {sent[0]?.sent_at?localMinute(sent[0].sent_at):'暂无'}</p>
    {!items.length?<p className="hint">暂无通知记录。</p>:<div className="min-scroll">
      <FlexibleTable tableId="mineral-mail-log"><thead><tr>
        <th>通知类型</th><th>发送时间</th><th>接收邮箱</th><th>发送结果</th><th>失败原因</th><th>触发方式</th>
      </tr></thead><tbody>{items.map(n=><tr key={n.id}>
        <td>{n.kind}</td><td>{n.sent_at?localMinute(n.sent_at):'—'}</td><td>{n.recipient||'—'}</td>
        <td className={n.error?'min-warning':''}>{n.status}</td><td>{n.error||'—'}</td><td>{n.trigger}</td>
      </tr>)}</tbody></FlexibleTable>
    </div>}
  </Panel>;
}

const historyEnglish={'按移除计划更新报告':'Report update started','CMRT 自动通过':'CMRT automatically approved','下发调查':'Survey issued','供应商送审':'Submitted for review','审核通过':'Approved','退回供应商':'Returned for correction',
  '删除报告草稿':'Draft report deleted','撤销报告替换':'Replacement undone','保存冶炼厂移除计划':'Smelter removal plan saved',
  '上传调查报告':'Report uploaded','提出异议':'Dispute submitted','异议通过':'Dispute accepted','异议驳回':'Dispute rejected','登记无法获取':'Unavailability recorded','更新无法获取资料':'Unavailability information updated',
  '整改资料复验后送审':'Corrected submission sent for review','重算冶炼厂判定':'Smelters reassessed','生成整改要求':'Corrective action requested',
  '资料或判定已更新，异议需重新核对':'Data updated; dispute requires reassessment','下载调查附件':'Attachment downloaded','下载整套调查资料':'Survey resources downloaded'};

function englishNote({action,note}){
  if(action==='重算冶炼厂判定')return note.replace(/^清单版本 /,'List version ');
  if(action==='生成整改要求'){
    if(note==='最新清单或状态规则检出不合规冶炼厂')return 'The current smelter list or status rules identified non-compliant smelters.';
    const match=/^合规清单 (.+?) 新增不合规冶炼厂，请核对整改明细并更新报告(?:。原退回意见：([\s\S]*))?$/.exec(note);
    if(match)return 'List '+match[1]+' identified new non-compliant smelters. Check the details and update the reports.'+(match[2]?' Original review comment: '+match[2]:'');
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
