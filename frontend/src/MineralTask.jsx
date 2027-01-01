import Pager from './Pager';
import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {localMinute} from './domain';
import {useApp} from './ui';
import SupplierFilePicker from './SupplierFilePicker';
import {openDialog,closeDialog} from './dialogCompat';
import {Feedback} from './MineralAdmin';
import {base,dueDays,flagged,message,post,states,useOperation,useQuery,useWords,verdicts,
  canEditSurvey,canSubmitSurvey,planNotice,surveyDue} from './mineralUi';

const reasons=[
  ['已不代理该厂家','No longer represents this manufacturer'],['联系不上','Unable to contact the manufacturer'],
  ['厂家拒绝提供','Manufacturer declined'],['文件版本无法上传','File version cannot be uploaded'],['其他','Other'],
];
const filesUrl=id=>base+'/files/'+encodeURIComponent(id);
const statusNames={...states,PENDING:['待复核','Pending review'],ACCEPTED:['已认可','Accepted'],REJECTED:['已驳回','Rejected'],
  sent:['已发送','Sent'],failed:['发送失败','Failed'],queued:['待发送','Queued'],pending:['待发送','Pending']};
const fileLimit=20*1024*1024;

function validReport(file){
  return Boolean(file.size&&file.size<=fileLimit&&/\.xlsx?$/i.test(file.name));
}

function EvidencePicker({required=false}){
  const [name,setName]=useState('');
  return <><SupplierFilePicker name="file" accept=".pdf,.xlsx" required={required}
    onChange={e=>setName(e.target.files[0]?.name||'')}/>{name&&<small>{name}</small>}</>;
}

function Smelters({rows,kind}){
  const w=useWords(),[page,setPage]=useState(0),per=25;
  const current=Math.min(page,Math.max(0,Math.ceil(rows.length/per)-1));
  return <section className="min-smelter-details"><strong>{w('冶炼厂明细','Smelter details')}（{rows.length}）</strong>
    <div className="min-scroll"><FlexibleTable tableId={'mineral-smelters-'+kind}><thead><tr>
      <th>{w('金属','Metal')}</th><th>CID</th><th>{w('冶炼厂','Smelter')}</th><th>{w('国家 / 地区','Country / region')}</th>
      {kind==='CMRT'&&<><th>{w('RMAP 状态','RMAP status')}</th><th>{w('判定','Assessment')}</th><th>{w('清单版本','List version')}</th></>}
    </tr></thead><tbody>{rows.slice(current*per,(current+1)*per).map((s,index)=><tr key={index} className={flagged(s.verdict)?'min-overdue':''}>
      <td>{s.metal||'—'}</td><td>{s.cid||(s.verdict==='unlisted'?w('缺少 CID','Missing CID'):'—')}</td><td>{s.name||'—'}</td><td>{s.country||'—'}</td>
      {kind==='CMRT'&&<><td>{s.status||'—'}</td><td>{w(...(verdicts[s.verdict]||verdicts.pending))}</td><td>{s.list_version||'—'}</td></>}
    </tr>)}</tbody></FlexibleTable></div>{rows.length>per&&<Pager page={current+1} pages={Math.ceil(rows.length/per)}
      label={w('冶炼厂明细','Smelter details')} onChange={n=>setPage(n-1)}/>}
  </section>;
}

// The supplier receives only the identifiers necessary to act on unlisted CMRT entries.
function flaggedReports(task){
  return (task?.factories||[]).flatMap(factory=>(factory.reports||[]).flatMap(report=>{
    const cids=report.unlisted_cids||[];
    return report.kind==='CMRT'&&cids.length?[{report,factory:factory.name,cids,needsPlan:report.needs_plan}]:[];
  }));
}

function ReportPlan({issue,taskId,scope,saved,replaced}){
  const w=useWords(),{report:r,cids,factory}=issue;
  const {busy,feedback,run}=useOperation(scope),picker=useRef(null);
  const [uploading,setUploading]=useState(false);
  const [writing,setWriting]=useState(false),[text,setText]=useState(r.removal_plan||'');
  const [due,setDue]=useState(r.plan_due||'');
  const plan=text.trim();
  const valid=plan.length>=10&&due&&due>=scope.today&&(plan!==r.removal_plan||due!==r.plan_due);
  function save(e){
    e.preventDefault();
    if(!valid||busy)return;
    run(()=>post('/tasks/'+encodeURIComponent(taskId)+'/removal-plan',{file_id:r.id,plan,plan_due:due,unlisted_scope:r.unlisted_scope}),()=>saved(r.id));
  }
  function replace(e){
    const file=e.target.files?.[0];
    e.target.value='';
    if(!file||busy)return;
    setUploading(true);
    run(async()=>{
      if(!validReport(file))throw Error(w('请上传非空的 .xls 或 .xlsx 报告，每份不超过 20 MB。','Choose a non-empty .xls or .xlsx report of 20 MB or less.'));
      const fd=new FormData();
      fd.set('factory',factory);fd.set('kind',r.kind);fd.set('file',file);fd.set('replace_id',r.id);
      return post('/tasks/'+encodeURIComponent(taskId)+'/upload',fd);
    },result=>{
      if(result.duplicate)return w('与当前报告相同，请选择已更新的文件。','The same report is already here. Choose an updated file.');
      replaced(result.id);
    }).finally(()=>setUploading(false));
  }
  return <section className="min-plan-report">
    <h3>{factory} · {r.kind} · {r.filename}</h3>
    <p className="min-warning">{w('未收录 '+cids.length+' 条','Not listed: '+cids.length)}</p>
    <ol className="min-plan-list" tabIndex={0} aria-label={w('待核对 CID','CIDs to check')}>
      {cids.map((cid,i)=><li key={i}><span>#{i+1}</span><strong>{cid||w('缺少 CID','Missing CID')}</strong></li>)}
    </ol>
    <div className="actions">
      <button type="button" className="quiet" disabled={busy} aria-expanded={writing} onClick={()=>setWriting(!writing)}>
        {r.removal_plan?w('修改移除计划','Edit removal plan'):w('提供不合规冶炼厂移除计划','Provide a smelter removal plan')}</button>
      <input hidden ref={picker} type="file" accept=".xls,.xlsx" disabled={busy} onChange={replace}
        aria-label={w('替换报告','Replace report')+' · '+r.filename}/>
      <button type="button" disabled={busy} onClick={()=>picker.current.click()}>
        {uploading?w('正在解析报告…','Checking report…'):w('重新上传报告','Replace report')}</button>
    </div>
    {writing&&<form onSubmit={save}>
      <label>{w('移除计划（10～4000 字）','Removal plan (10–4,000 characters)')}
        <textarea required autoFocus maxLength={4000} value={text} disabled={busy} onChange={e=>setText(e.target.value)}/></label>
      <small>{w('请说明涉及的冶炼厂、移除措施和完成时间。例如，采购部将在 30 天内停用上述未收录冶炼厂，切换到合规来源并补交新版报告。',
        'Include the smelters, actions and target date. Example: Within 30 days, Purchasing will stop sourcing from the unlisted smelters above, switch to conformant sources and submit an updated report.')}</small>
      <label>{w('整改完成时间','Planned completion date')}
        <input type="date" required min={scope.today} value={due} disabled={busy} onChange={e=>setDue(e.target.value)}/></label>
      {due&&due<scope.today&&<p className="min-warning">{w('整改完成时间不能早于今天。','Choose today or a later date.')}</p>}
      <button type="submit" disabled={busy||!valid}>{w('保存移除计划','Save removal plan')}</button>
    </form>}
    <Feedback value={feedback}/>
  </section>;
}

function PlanDialog({reports,taskId,close,scope,saved,replaced,notice}){
  const w=useWords(),dialog=useRef(null);
  useLayoutEffect(()=>{
    const el=dialog.current;
    openDialog(el);
    return ()=>closeDialog(el);
  },[]);
  return <dialog ref={dialog} className="min-plan-dialog" aria-labelledby="min-plan-title"
    onCancel={e=>{e.preventDefault();if(!scope.locked)close();}}>
    <div className="dialog-head"><h2 id="min-plan-title">{w('请处理未收录冶炼厂','Review unlisted smelters')}</h2>
      <button className="quiet" type="button" disabled={scope.locked} onClick={close}>{w('关闭','Close')}</button></div>
    <div className="min-plan-body" tabIndex={0}>
      <p>{w('请为每份报告填写移除计划，或重新上传更正后的 .xls 或 .xlsx 报告。新报告解析成功后会替换原报告。',
        'Provide a removal plan or upload a corrected .xls or .xlsx file for each report. The new file replaces the original only after parsing succeeds.')}</p>
      {notice&&<p role="status" className="supplier-success">{notice}</p>}
      {reports.map(issue=><ReportPlan key={issue.report.id+'|'+issue.report.unlisted_scope} issue={issue} taskId={taskId}
        scope={scope} saved={saved} replaced={replaced}/>)}
    </div>
  </dialog>;
}

function fileSize(bytes){
  if(!bytes)return '';
  return bytes>=1048576?(bytes/1048576).toFixed(1)+' MB':Math.max(1,Math.round(bytes/1024))+' KB';
}

function unlistedCount(report){
  return report.unlisted_cids?.length??report.rows?.filter(row=>row.verdict==='unlisted').length;
}

function trackingPlan(task){
  return task.plan_tracking||task.resume_required||task.plan_confirmed;
}

function ReportPlanLink({report,task,today}){
  const [open,setOpen]=useState(false);
  const days=dueDays(report.plan_due,today);
  const closed=task.plan_confirmed||task.state==='COMPLETE';
  const label=closed?'已确认清零':days===null?'有移除计划':days<0?'移除计划逾期 '+(-days)+' 天':
    days===0?'移除计划今日到期':'移除计划 '+report.plan_due+' 到期';
  const submitted=task.history?.find(h=>['供应商送审','整改资料复验后送审'].includes(h.action))?.at;
  return <>
    <span className={'min-file-plan'+(!closed&&days!==null&&days<=0?' min-warning':'')}>
      {label}
      <button type="button" className="link" aria-expanded={open} onClick={()=>setOpen(v=>!v)}>
        {open?'收起计划':'查看计划'}<span aria-hidden="true">{open?' ↑':' →'}</span></button>
    </span>
    {open&&<span className="min-file-plan-content">
      {report.plan_due&&<span>整改完成时间 {report.plan_due}</span>}
      {submitted&&<span>提交时间 {localMinute(submitted)}</span>}
      <span className="min-note">{report.removal_plan}</span>
    </span>}
  </>;
}

function Factory({factory,task,supplier,onChange,scope,showPlan,checked,toggle}){
  const w=useWords(),[slot,setSlot]=useState(''),{run,busy,working,feedback}=useOperation(scope);
  const [progress,setProgress]=useState(''),[failures,setFailures]=useState([]);
  const [expanded,expand]=useState({});
  const editable=supplier&&canEditSurvey(task);
  const visible=(factory.reports||[]).filter(r=>supplier||(!r.draft&&task.state!=='OPEN'));
  const route='/tasks/'+encodeURIComponent(task.id);
  function resume(report){
    if(busy||!window.confirm(w('确认继续整改并更新报告？提交前会保留上一次已交报告。','Update reports for this plan? The last submission stays on record until you resubmit.')))return;
    setSlot(report.kind);
    run(()=>post(route+'/resume-plan',{file_id:report.id}),()=>onChange(true));
  }
  function remove(report){
    const prompt=report.can_detach?w('从本轮整改中删除此报告？上次提交的记录会保留。','Remove this file from the correction draft? The prior submission will be retained.'):
      w('删除这份尚未提交的报告？','Delete this unsubmitted report?');
    if(busy||!window.confirm(prompt+'\n'+report.filename))return;
    setSlot(report.kind);
    run(()=>post(route+'/remove-report',{file_id:report.id,mode:report.can_detach?'detach':'delete'}),()=>{
      onChange();
      return w('已从本轮填报中删除。','Removed from this draft.');
    });
  }
  function upload(files,kind){
    if(busy)return;
    setSlot(kind);
    run(async()=>{
      let added=0,duplicates=0,failed=0;
      try{
        for(const [index,file] of files.entries()){
          setProgress((index+1)+' / '+files.length+' · '+file.name);
          setFailures(old=>old.filter(f=>f.kind!==kind||f.name!==file.name));
          if(!validReport(file)){
            failed++;
            setFailures(old=>[...old,{kind,name:file.name,reason:w('请上传非空的 .xls 或 .xlsx 报告，每份不超过 20 MB。','Select non-empty .xls or .xlsx reports of 20 MB or less each.')}]);
            continue;
          }
          try{
            const fd=new FormData();
            fd.set('factory',factory.name);fd.set('kind',kind);fd.set('file',file);fd.set('mode','append');
            const result=await post(route+'/upload',fd);
            if(result.duplicate)duplicates++;else added++;
          }catch(error){
            if(![400,413,422].includes(error.status))throw error;
            failed++;
            const reason=message(error,w('zh','en'));
            setFailures(old=>[...old,{kind,name:file.name,reason}]);
          }
        }
      }finally{setProgress('');if(added||duplicates)onChange();}
      return {added,duplicates,failed};
    },({added,duplicates,failed})=>failed||duplicates?
      w('已保存 '+added+' 份，跳过重复 '+duplicates+' 份，失败 '+failed+' 份。','Saved '+added+', skipped '+duplicates+' duplicates, failed '+failed+'.'):
      w('已上传并解析报告。','Reports uploaded and parsed.'));
  }
  return <section className="min-factory" aria-label={factory.name}>
    {(supplier||task.factories.length>1)&&<div className="min-factory-head"><h3>{w('原厂','Manufacturer')} · {factory.name}</h3>
      <small>{w('共 '+visible.length+' 份报告',visible.length+' report(s)')}</small></div>}
    {factory.reason&&(supplier||['SUBMITTED','COMPLETE'].includes(task.state))&&<p>{w('原填报说明','Previous explanation')} · {w(...(reasons.find(([r])=>r===factory.reason)||[factory.reason,factory.reason]))}
      {factory.note&&' · '+factory.note} {factory.proof_id&&<a href={filesUrl(factory.proof_id)} download>{w('下载佐证','Download evidence')}</a>}</p>}
    {['CMRT','EMRT'].map(kind=>{
      const reports=visible.filter(r=>r.kind===kind);
      const title=w('上传 '+kind+' 报告','Upload '+kind+' reports');
      return <div className="min-slot" key={kind}><div className="min-slot-title"><h4>{kind}</h4>
        <span>{!reports.length?supplier?w('未上传','Not uploaded'):'尚未提交':w('共 '+reports.length+' 份',reports.length+' report(s)')}</span>
        {reports.some(r=>r.return_reason)&&<span className="min-return-tag">{w('已退回','Returned')}</span>}
      </div>
      {editable&&<label className="min-file"><SupplierFilePicker buttonLabel={w('＋ 上传报告','＋ Upload reports')} accept=".xls,.xlsx" multiple
        aria-label={factory.name+' · '+title} disabled={busy} onChange={e=>{
          const files=[...e.target.files];e.target.value='';if(files.length)upload(files,kind);
        }}/></label>}
      {slot===kind&&(working?<p role="status">{w('正在处理','Processing')} {progress}</p>:<Feedback value={feedback}/>)}
      {reports.map(r=>{
        const unlisted=unlistedCount(r),open=Boolean(expanded[r.id]);
        return <article key={r.id} className={r.return_reason?'min-return-file':undefined}><div className="min-file-row">
        {!supplier&&<input type="checkbox" aria-label={'选择报告 '+factory.name+' · '+kind+' · '+r.filename}
          checked={checked.includes(r.id)} onChange={()=>toggle(r.id)}/>}
        <div className="min-document"><a href={filesUrl(r.id)} download>{r.filename}</a>
          <small>{[!supplier&&r.version&&'上传版本 '+r.version,r.created&&localMinute(r.created),fileSize(r.byte_size)].filter(Boolean).join(' · ')}
            {!supplier&&r.removal_plan&&<ReportPlanLink report={r} task={task} today={scope.today}/>}
          </small></div>
        {r.not_applicable&&<span className="min-status-tag">{w('冶炼厂无（不涉及） · 0 条','No smelters (not applicable) · 0 entries')}</span>}
        {unlisted>0&&<span className="min-report-unlisted">{w('未收录','Not listed')} <strong>{unlisted}</strong> {w('条','entries')}</span>}
        <div className="min-report-actions">
          {supplier&&r.draft&&!r.return_reason&&<span className="min-status-tag min-draft">{w('草稿','Draft')}</span>}
          {editable&&unlisted>0&&(!trackingPlan(task)||!r.removal_plan)&&<button type="button" className="link" disabled={busy} onClick={()=>showPlan([r.id])}>
            {!r.removal_plan?w('处理未收录项','Resolve unlisted entries'):w('修改移除计划','Edit removal plan')}</button>}
          {supplier&&!task.plan_confirmed&&r.can_resume_plan&&<button type="button" disabled={busy} onClick={()=>resume(r)}>
            {w('按移除计划更新报告','Update report for removal plan')}</button>}
          {editable&&(r.can_remove||r.can_detach)&&<button type="button" disabled={busy} className="link min-remove" onClick={()=>remove(r)}>{w('删除','Delete')}</button>}
          {!supplier&&!r.not_applicable&&<button className="quiet" type="button" aria-expanded={open}
            onClick={()=>expand(old=>({...old,[r.id]:!open}))}>{open?'收起明细':'查看明细'}</button>}
        </div></div>
        {r.return_reason&&<div className="min-return-reason" role="alert"><strong>{w('退回原因：','Reason for return: ')}</strong>{r.return_reason}
          {editable&&(task.needs_correction_note||task.submit_block_reason)&&<div>{unlisted>0?
            w('请填写或修改移除计划，或在未收录明细中重新上传报告。','Provide or revise a removal plan or replace the report in the unlisted smelters dialog.'):
            w('请删除本报告后重新上传更正后的 '+r.kind+' 文件。','Delete this report and upload a corrected '+r.kind+' file.')}</div>}</div>}
        {supplier&&r.removal_plan&&!(task.state==='REMEDIATION'&&trackingPlan(task))&&<div className="min-saved-plan"><strong>{w('冶炼厂移除计划','Smelter removal plan')}</strong>{r.plan_due&&<span className={r.plan_due<scope.today?'min-warning':''}>
          {' · '}{w('整改完成时间','Planned completion date')} {r.plan_due}
          {r.plan_due<scope.today&&w(' · 已逾期',' · Overdue')}</span>}<p className="min-note">{r.removal_plan}</p>
          </div>}
        {!!r.rows?.some(s=>s.verdict==='noncompliant')&&<p className="min-warning">{w('含不合规冶炼厂，请查看明细。','Non-compliant smelters found. Review the details.')}</p>}
        {!supplier&&open&&<Smelters rows={r.rows||[]} kind={kind}/>}</article>})}
      {editable&&failures.filter(f=>f.kind===kind).map(f=><article key={f.name} className="min-failed-upload">
        <div className="min-file-row"><strong>{f.name}</strong><div className="min-report-actions">
          <span className="min-status-tag min-warning">{w('解析失败','Parsing failed')}</span>
          <button type="button" disabled={busy} className="link min-remove" onClick={()=>setFailures(old=>old.filter(item=>item!==f))}>{w('删除','Delete')}</button>
        </div></div><p role="alert">{f.reason}</p></article>)}
      </div>;
    })}
    {editable&&<p className="hint min-upload-note">{task.state==='REMEDIATION'?
      w('可在未收录明细中重新上传并替换报告。历史提交记录会保留。每个原厂可上传多份报告。',
        'Replace an affected report in the unlisted smelters dialog. Earlier submissions stay on record. Multiple reports are allowed.'):
      w('请分别上传 CMRT 和 EMRT，可多选。文件自动保存为草稿，提交审核后审核人才能看到。','Upload CMRT and EMRT reports separately. You can select multiple files. Reviewers only see submitted reports.')}</p>}
  </section>;
}

function SurveyHeading({task,supplier=false,children}){
  const w=useWords(),due=surveyDue(task);
  const title=task.title?.match(/^([A-Za-z][\w-]*-\d{4,})\s+(.+)$/);
  const correcting=task.state==='REMEDIATION'&&(task.correction_due||task.plan_tracking||task.resume_required||task.plan_confirmed);
  return <header className="min-task-heading">
    <div className="min-report-toolbar">
      <h2>{title?.[2]||task.title}</h2>
      <span className={'min-state min-state-'+task.state}>{w(...(states[task.state]||[task.state,task.state]))}</span>
      {children}
    </div>
    {supplier&&<div className="min-response-meta">
      {title&&<span>{title[1]}</span>}
      {task.year&&<span>{w(task.year+' 年度',String(task.year))}</span>}
      <span>{correcting?w('调查截止日期','Survey due date'):w('截止日期','Due date')} {task.due||'—'}</span>
      {correcting&&<span>{w('整改截止日期','Correction due date')} {due||'—'}</span>}
      {task.plan_due&&(!correcting||task.plan_due!==due)&&
        <span>{w('整改完成时间','Planned completion date')} {task.plan_due}</span>}
    </div>}
  </header>;
}

function TaskActions({task,supplier,manage,onChange,scope,pending,showPlan,submitted,correction}){
  const w=useWords(),{run,busy,feedback}=useOperation(scope),[note,setNote]=useState('');
  const [returnFile,setReturnFile]=useState('');
  const route='/tasks/'+encodeURIComponent(task.id);
  const editable=supplier&&canEditSurvey(task);
  const blocked=task.needs_plan||pending.length>0;
  const d=task.dispute;

  const latestCorrection=task.history?.find(h=>h.action==='整改资料复验后送审');
  const reportKindLabel=task.return_report_kind||'CMRT / EMRT';
  const guidance=task.remaining>0?w('还有 '+task.remaining+' 个原厂未传齐 CMRT 和 EMRT 报告。',task.remaining+' manufacturer(s) still need both CMRT and EMRT reports.'):
    blocked?'':task.submit_block_reason?w(task.submit_block_reason,
      task.submit_block_reason==='请更新指定退回报告或对应的移除计划后再送审'
        ?'Replace the returned '+reportKindLabel+' report or update its removal plan before submitting.'
        :task.submit_block_reason):
    d?.state==='PENDING'?w('异议已送审，请等待复核。','Your dispute is under review.'):
    task.pending_review?w('请联系合规工程师确认生效清单和状态规则。','Contact your compliance engineer to confirm the current list and status rules.'):
    task.plan_tracking?'':w('请更新 '+reportKindLabel+' 报告、提交异议或联系环保专员核对。','Review the findings, update the '+reportKindLabel+' report(s), or raise a dispute.');
  const decision=action=>run(()=>post(route+'/decision',supplier?{action}:{action,note,
    ...(action==='return'&&returnFile?{file_id:returnFile}:{})}),()=>{
    onChange();setNote('');setReturnFile('');
    return w('已保存。','Saved.');
  });
  return <section className="min-decision">
    {supplier&&<SurveyHeading task={task} supplier>
      {editable&&<button type="button" disabled={busy||blocked||!canSubmitSurvey(task)} onClick={()=>decision('submit')}>
        {w('提交审核','Submit for review')}</button>}
    </SurveyHeading>}
    {correction}
    {task.state==='SUBMITTED'&&latestCorrection?.note&&<p className="min-note">{w('最近整改说明','Latest correction note')} · {latestCorrection.note}</p>}
    {d&&<p>{w('判定异议','Assessment dispute')} · {w(...(statusNames[d.state]||[d.state,d.state]))} · {d.note}
      {d.proof_id&&<> · <a href={filesUrl(d.proof_id)} download>{w('查看异议证据','View dispute evidence')}</a></>}</p>}
    {editable&&<>
      {blocked&&<div className="min-plan-alert min-warning" role="alert">
        <span>{w('有未收录冶炼厂。请重新上传报告或提供移除计划后再送审。','Unlisted smelters found. Replace each affected report or provide a removal plan before submitting.')}</span>
        {pending.length>0&&<button type="button" disabled={busy} onClick={()=>showPlan(pending)}>{w('查看并处理','Review and resolve')} ({pending.length})</button>}
      </div>}
      {!task.can_submit&&!task.can_submit_with_note&&guidance&&<small>{guidance}</small>}
      {task.bad_count>0&&d?.state!=='PENDING'&&<details><summary>{w('提交判定异议','Raise an assessment dispute')}</summary>
        <form className="min-form" onSubmit={e=>{e.preventDefault();const body=new FormData(e.currentTarget);
          run(()=>post(route+'/dispute',body),()=>{onChange();return w('异议已提交审核。','Dispute submitted for review.');});}}>
          <label>{w('异议说明','Reason for dispute')}<textarea name="note" required maxLength={2000}/></label>
          <label>{w('异议证据','Supporting evidence')}<EvidencePicker required/></label>
          <button disabled={busy}>{w('提交异议','Submit dispute')}</button></form></details>}</>}
    {!supplier&&task.state==='SUBMITTED'&&task.remaining>0&&<p className="min-warning">有 {task.remaining} 个原厂未提交完整的 CMRT 和 EMRT 报告。请退回供应商补交。</p>}
    {manage&&(task.state==='SUBMITTED'||d?.state==='PENDING')&&<>
      <label>审核意见<textarea rows={2} value={note} onChange={e=>setNote(e.target.value)} maxLength={2000}
        placeholder="退回整改或驳回异议时，请填写原因。"/></label>
      <div className="actions min-review-actions">{d?.state==='PENDING'&&<><button type="button" disabled={busy} onClick={()=>decision('accept_dispute')}>认可异议</button>
        <button type="button" disabled={busy||!note.trim()} className="quiet" onClick={()=>decision('reject_dispute')}>驳回异议</button></>}
        {task.state==='SUBMITTED'&&<>
          <button type="button" disabled={busy||!!returnFile||d?.state==='PENDING'||task.remaining>0||task.needs_plan} onClick={()=>decision('approve')}>审核通过</button>
          {!!submitted.length&&<label>退回范围<select aria-label="退回范围" disabled={busy} value={returnFile} onChange={e=>setReturnFile(e.target.value)}>
            <option value="">整单</option>
            {submitted.map(({factory,report})=><option key={report.id} value={report.id}>{factory} · {report.kind} · {report.filename}</option>)}
          </select></label>}
          <button type="button" className="quiet" disabled={busy||!note.trim()} onClick={()=>decision('return')}>退回整改</button>
          {submitted.some(({report:r})=>r.removal_plan)&&!returnFile&&<small>移除计划通过后仍为整改中，到期且确认未收录冶炼厂清零后完成。</small>}
        </>}</div></>}
    <Feedback value={feedback}/>
  </section>;
}

export default function MineralTask({id,supplier,manage,today}){
  const w=useWords(), [rev,setRev]=useState(0),[saving,setSaving]=useState(false);
  const {refresh:refreshOverview}=useApp();
  const {data:task,error,refresh:loaded}=useQuery('/tasks/'+encodeURIComponent(id),rev);
  const [planIds,showPlan]=useState([]),previous=useRef(new Set());
  const [downloadIds,setDownloadIds]=useState([]),[result,setResult]=useState(null);
  const editable=supplier&&canEditSurvey(task);
  const reports=React.useMemo(()=>editable?flaggedReports(task):[],[editable,task]);
  const pending=React.useMemo(()=>reports.filter(r=>r.needsPlan).map(r=>r.report.id),[reports]);
  const selected=reports.filter(r=>planIds.includes(r.report.id));
  useEffect(()=>{
    if(pending.some(key=>!previous.current.has(key)))showPlan(pending);
    previous.current=new Set(pending);
  },[pending]);
  // Finish the full upload and its refresh before allowing submission.
  const scope={locked:saving||loaded!==rev,setSaving,today:task?.server_today||today};
  if(error)return <p role="alert">{error}</p>;
  if(!task)return <p role="status">{w('正在加载调查…','Loading survey…')}</p>;
  const submitted=task.state==='OPEN'?[]:(task.factories||[]).flatMap(f=>(f.reports||[]).filter(r=>!r.draft).map(report=>({factory:f.name,report})));
  const checked=submitted.map(({report})=>report.id).filter(key=>downloadIds.includes(key));
  const toggle=key=>setDownloadIds(old=>old.includes(key)?old.filter(k=>k!==key):[...old,key]);
  const refresh=(updateCount=true,change=null)=>{
    setResult(change);
    setRev(v=>v+1);
    if(updateCount)refreshOverview?.().catch(()=>{});
  };
  const changed=result&&task.factories?.flatMap(f=>f.reports||[]).find(r=>r.id===result.id);
  const notice=!scope.locked&&changed?[
    result.plan?w('移除计划已保存。','Removal plan saved.'):
      w('已替换并重新解析 '+changed.filename+'。','Replaced and checked '+changed.filename+'.'),
    !result.plan&&(unlistedCount(changed)>0?w('请核对以下未收录 CID。','Check the unlisted CIDs below.'):
      w('该报告无未收录项。','No unlisted smelters in this report.')),
    canSubmitSurvey(task)&&!pending.length&&w('可提交审核。','Ready to submit for review.'),
  ].filter(Boolean).join(' '):'';
  const actions=<>
    <TaskActions task={task} supplier={supplier} manage={manage} onChange={refresh} scope={scope} pending={pending} showPlan={showPlan}
      submitted={submitted} correction={supplier&&task.state==='REMEDIATION'&&<Correction task={task} scope={scope} showPlan={showPlan}/>}/>
    {notice&&!selected.length&&<p role="status" className="supplier-success">{notice}</p>}
    {selected.length>0&&<PlanDialog taskId={id} reports={selected} close={()=>{showPlan([]);setResult(null);}} scope={scope} notice={notice}
      replaced={newId=>{
        showPlan(ids=>[...ids,newId]);
        refresh(false,{id:newId});
      }}
      saved={fileId=>{showPlan(ids=>ids.filter(key=>key!==fileId));refresh(false,{id:fileId,plan:true});}}/>}
  </>;
  return <>
    {supplier?actions:<section className="min-review-panel" aria-label="调查详情">
      <SurveyHeading task={task}>
        {task.state!=='OPEN'&&submitted.length>0&&<a href={base+'/export.xlsx?mode=detail&task='+encodeURIComponent(id)} download>导出本次比对明细</a>}
      </SurveyHeading>
      {task.state==='OPEN'&&(task.issuance_warning?
        <p className="min-warning">{task.issuance_warning}。请先在「供应商管理」核实账号和业务邮箱，再查看下方通知记录，避免重复下发。</p>:
        <p className="hint">等待供应商提交。提交后可在下方下载报告、查看冶炼厂明细。</p>)}
      {actions}</section>}
    <section className="panel min-task-panel" aria-label={supplier?w('按原厂填报','Manufacturer responses'):'已提交报告与冶炼厂清单'}>
      {!supplier&&<div className="min-report-toolbar">
        <h2 className="panel-title">已提交报告</h2><small>{submitted.length} 份</small>
        {submitted.length>0&&<a href={base+'/tasks/'+encodeURIComponent(id)+'/reports.zip'+
          (checked.length?'?ids='+checked.map(encodeURIComponent).join(','):'')} download>
          {checked.length?'下载已选 '+checked.length+' 份':'批量下载报告'}</a>}
      </div>}
      {task.factories?.map(f=><Factory key={f.name} factory={f} task={task} checked={checked} toggle={toggle}
      supplier={supplier} onChange={resume=>refresh(resume||task.dispute?.state==='PENDING')} showPlan={showPlan} scope={scope}/>)}
    </section>
    <section className="panel min-task-logs">
      {!supplier&&<NotificationLog items={task.notices||[]}/>}
      <details><summary><strong>{w('办理记录','Survey history')}</strong><small>{w((task.history?.length||0)+' 条',String(task.history?.length||0))}</small>
        {task.history?.[0]?.at&&<small>{w('最近','Latest')} {localMinute(task.history[0].at)}</small>}</summary>
        {(task.history||[]).map((h,i)=><p key={i}>{localMinute(h.at)} · {h.actor} · {w(h.action,historyEnglish[h.action]||'Survey update')} {h.note&&' · '+w(h.note,englishNote(h))}</p>)}
        {!task.history?.length&&<p>{w('暂无办理记录。','No survey history yet.')}</p>}
      </details>
    </section></>;
}

// History is newest first. Reassessment and disputes may add instructions
// alongside a return, but never carry them across a submission or approval.
function correctionReasons(task){
  let generated='',rejected='',returned='';
  for(const {action,note} of task.history||[]){
    if(['供应商送审','整改资料复验后送审','审核通过','移除计划审核通过','整改清零已确认，待到期','恢复移除计划跟踪','按移除计划更新报告'].includes(action))break;
    if(action==='退回供应商'){returned=note;break;}
    if(action==='生成整改要求'&&!generated)generated=note;
    if(action==='异议驳回'){
      if(!rejected)rejected=note;
      // An initial rejection also generates a correction with the same note.
      // A later dispute can supersede that rejection without a new submission.
      if(generated===note)generated='';
    }
  }
  if(task.dispute?.state!=='REJECTED')rejected='';
  // A recalculation may append the prior return for email. Display it only
  // once, at its original scope (whole survey or the targeted report).
  const suffix='。原退回意见：'+returned;
  if(returned&&generated.endsWith(suffix))generated=generated.slice(0,-suffix.length);
  return {generated,rejected,returned:task.return_reason??returned};
}

function PlanSummary({task,scope,showPlan,days}){
  const w=useWords(),[open,setOpen]=useState(false);
  const plans=(task.factories||[]).flatMap(factory=>(factory.reports||[])
    .filter(r=>r.removal_plan).map(report=>({factory:factory.name,report})));
  const entries=plans.reduce((sum,{report})=>sum+(unlistedCount(report)||0),0);
  const editable=canEditSurvey(task);
  const late=!task.plan_confirmed&&days<0;
  const due=task.plan_due;
  return <>
    <div className="min-plan-heading">
      <strong>{task.plan_overdue?w('待处理未收录冶炼厂','Unlisted smelters to address'):w('提醒','Reminder')}</strong>
      {late&&<strong>{w('逾期 '+(-days)+' 天',(-days)+' days overdue')}</strong>}
      {plans.length>0&&<button type="button" className="link" onClick={()=>setOpen(!open)} aria-expanded={open}>
        {open?w('收起计划明细','Hide plan details'):editable?w('查看或修改计划','View or edit plan'):w('查看计划明细','View plan details')}</button>}
    </div>
    {task.plan_confirmed?<p>{planNotice(task,scope.today,w)}</p>:<p>
      <strong>{w('冶炼厂移除计划'+(due?'于 '+due+' 到期，':'。'),'Smelter removal plan'+(due?' due '+due+'. ':'. '))}</strong>
      {w('确认'+(entries?' '+entries+' 条':'')+'未收录冶炼厂记录清零后，调查才会完成。',
        'The survey closes only after the due date and confirmed clearance of all unlisted entries'+(entries?' ('+entries+')':'')+'.')}</p>}
    {task.resume_required&&!task.plan_confirmed&&<p>{w('请在对应报告旁点击「按移除计划更新报告」。','Select “Update report for removal plan” next to the affected report.')}</p>}
    {editable&&!task.can_submit&&!task.remaining&&!task.needs_plan&&!task.pending_review&&task.dispute?.state!=='PENDING'&&
      <p>{w('请更新 '+(task.return_report_kind||'CMRT / EMRT')+' 报告或修改移除计划，再提交审核。','Update the '+(task.return_report_kind||'CMRT / EMRT')+' report or revise the removal plan before resubmitting.')}</p>}
    {open&&plans.map(({factory,report})=><div className="min-plan-description" key={report.id}>
      <strong>{factory} · {report.filename}</strong>{report.plan_due&&<span> · {report.plan_due}</span>}
      {editable&&report.unlisted_cids?.length>0&&<button type="button" className="link" disabled={scope.locked}
        onClick={()=>showPlan([report.id])}>{w('修改移除计划','Edit removal plan')}</button>}
      <p>{report.removal_plan}</p>
    </div>)}
  </>;
}

function Correction({task,scope,showPlan}){
  const w=useWords(),days=dueDays(surveyDue(task),scope.today);
  const fileReturned=task.factories?.some(f=>f.reports?.some(r=>r.return_reason));
  const tracking=trackingPlan(task);
  const {generated,rejected,returned}=correctionReasons(task);
  if(!tracking&&!generated&&!rejected&&fileReturned)return null;
  return <aside role="status" className={'min-correction-card'+(tracking&&!task.plan_overdue?' min-plan-tracking':'')}>
    {tracking?<PlanSummary task={task} days={days} scope={scope} showPlan={showPlan}/>:<>
      <strong>{task.plan_overdue?w('待处理未收录冶炼厂','Unlisted smelters to address'):w('整改要求','Correction requested')}</strong>
      {days<0&&<strong> · <span>{w('逾期 '+(-days)+' 天',(-days)+' days overdue')}</span></strong>}
    </>}
    {generated&&<p>{w('系统整改原因：','Reason for correction: ')}{w(generated,englishNote({action:'生成整改要求',note:generated}))}</p>}
    {rejected&&<p>{w('异议驳回原因：','Reason for dispute rejection: ')}{rejected}</p>}
    {!fileReturned&&!task.return_filename&&returned&&<p>{w('整单退回原因：','Survey return reason: ')}{returned}</p>}
    {!fileReturned&&task.report_return_reason&&<p>{task.return_filename} · {w('退回原因：','Reason for return: ')}{task.report_return_reason}</p>}
    {canEditSurvey(task)&&task.needs_correction_note&&!tracking&&<p>
      {w('本次退回后资料尚未更新。请更新报告或移除计划后再送审。','Update the reports or removal plan before resubmitting.')}</p>}
  </aside>;
}

function NotificationLog({items}){
  const sent=items.filter(n=>n.status==='已投递');
  const count=new Set(sent.filter(n=>n.reminder).map(n=>n.round)).size;
  const waiting=items.filter(n=>n.status==='待投递').length,issues=items.filter(n=>n.error&&n.status!=='待投递').length;
  return <details>
    <summary><strong>通知记录</strong><small>{items.length} 条</small>
      {!!(waiting||issues)&&<small className="min-warning">{[waiting&&waiting+' 条待投递',issues&&issues+' 条需核对'].filter(Boolean).join(' · ')}</small>}</summary>
    <p>已发送催办 {count} 次 · 最近发送 {sent[0]?.sent_at?localMinute(sent[0].sent_at):'暂无'}</p>
    {!items.length?<p className="hint">暂无通知记录。</p>:<div className="min-scroll">
      <FlexibleTable tableId="mineral-mail-log"><thead><tr>
        <th>通知类型</th><th>发送时间</th><th>接收邮箱</th><th>发送结果</th><th>失败原因</th><th>触发方式</th>
      </tr></thead><tbody>{items.map(n=><tr key={n.id}>
        <td>{n.kind}</td><td>{n.sent_at?localMinute(n.sent_at):'—'}</td><td>{n.recipient||'—'}</td>
        <td className={n.error?'min-warning':''}>{n.status}</td><td>{n.error||'—'}</td><td>{n.trigger}</td>
      </tr>)}</tbody></FlexibleTable>
    </div>}
  </details>;
}

const historyEnglish={'移除计划审核通过':'Removal plan approved','整改清零已确认，待到期':'Clearance confirmed, awaiting plan date',
  '恢复移除计划跟踪':'Removal plan tracking resumed','移除计划到期完成':'Removal plan completed on its due date','移除计划到期需复核':'Removal plan requires a new review',
  '按移除计划更新报告':'Report update started','CMRT 自动通过':'CMRT automatically approved','下发调查':'Survey issued','供应商送审':'Submitted for review','审核通过':'Approved','退回供应商':'Returned for correction',
  '删除报告草稿':'Draft report deleted','撤销报告替换':'Replacement undone','保存冶炼厂移除计划':'Smelter removal plan saved',
  '上传调查报告':'Report uploaded','提出异议':'Dispute submitted','异议通过':'Dispute accepted','异议驳回':'Dispute rejected','登记无法获取':'Unavailability recorded','更新无法获取资料':'Unavailability information updated',
  '整改资料复验后送审':'Corrected submission sent for review','重算冶炼厂判定':'Smelters reassessed','生成整改要求':'Corrective action requested',
  '资料或判定已更新，异议需重新核对':'Data updated; dispute requires reassessment','下载调查附件':'Attachment downloaded','下载整套调查资料':'Survey resources downloaded'};

function englishNote({action,note}){
  if(action==='恢复移除计划跟踪')return 'The previous approval is retained. Update the report and confirm clearance to complete the survey.';
  if(action==='移除计划到期完成')return 'The updated report was approved and no unlisted smelters remain.';
  if(action==='移除计划到期需复核')return 'The assessment has changed. Review the updated report again.';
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
