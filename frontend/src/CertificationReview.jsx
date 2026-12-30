import React,{useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react';
import ReviewActor from './ReviewActor';
import {api,fmt,localMinute,taskFlowNumber} from './domain';
import {Btn,ErrorText,Table,useApp} from './ui';
import {Rectification,ReviewOwner} from './FlowReview';
import EngineerReportReview from './EngineerReportReview';
import IssuerCheckResult from './IssuerCheckResult';
import {EvidenceAuthenticity} from './EvidenceAuthenticity';
import TaskA17Review from './TaskA17Review';

function useReviewRead(route,version) {
  const [attempt,retry]=useState(0),[response,setResponse]=useState(null);
  const [outdated,setOutdated]=useState(()=>new Set());
  const markOutdated=useCallback(basis=>setOutdated(previous=>
    previous.has(basis)?previous:new Set([...previous,basis])),[]);
  const {refresh,data:{materials}}=useApp();
  const key=JSON.stringify([route,version,attempt]);
  useEffect(()=>{
    if(!route)return;
    const request=new AbortController();
    api(route,undefined,request.signal)
      .then(data=>{if(!request.signal.aborted)setResponse({key,materials,data});})
      .catch(error=>{if(!request.signal.aborted)setResponse({key,materials,error});});
    return ()=>request.abort();
  },[route,key,materials]);
  function reload(){
    setOutdated(new Set());
    retry(n=>n+1);
  }
  function reloadChanged(){
    reload();
    refresh().catch(()=>{});
  }
  return {...(response?.key===key&&response.materials===materials?response:null),reload,outdated,markOutdated,reloadChanged};
}

function approvalHold(review) {
  if(!review)return '';
  if(!Array.isArray(review.material_blockers))return '未能确认关联均质材料的审核状态，请刷新后重试。';
  if(review.material_blockers.length)return '请先审核关联均质材料，全部通过后再审物料。';
  if(review.can_approve!==true)return '请先核对供应商本轮签收和送审记录。';
  return '';
}

function ModelSummary({review,outdated,markOutdated,reloadChanged,compact=false}) {
  const element=useRef(null);
  const [brief,setBrief]=useState(null);
  const basis=review.decision_token,task=review.task_id;
  const hold=approvalHold(review);
  useEffect(()=>{
    if(!basis||!task||outdated||hold)return;
    const request=new AbortController();
    let timer,inView=!window.IntersectionObserver,loading=false,finished=false,polls=0;
    async function read(){
      clearTimeout(timer);
      if(request.signal.aborted||document.hidden||!inView||loading||finished)return;
      loading=true;
      setBrief({basis,pending:true});
      try{
        const reply=await api('/api/reviews/ai-brief',{task,basis},request.signal);
        if(request.signal.aborted||document.hidden||!inView)return;
        if(reply.basis===basis&&reply.status==='ready'&&reply.text){
          setBrief({basis,text:reply.text});finished=true;
        }else if(reply.status==='pending'&&++polls<10){
          setBrief({basis,pending:true});
          timer=setTimeout(read,Math.min(polls*1500,8000));
        }else{
          setBrief({basis,unavailable:true});finished=true;
        }
      }catch(error){
        if(request.signal.aborted)return;
        if(error.status===409){finished=true;markOutdated(basis);}
        else if(!document.hidden&&inView){setBrief({basis,unavailable:true});finished=true;}
      }
      finally{loading=false;}
    }
    const observer=window.IntersectionObserver?new IntersectionObserver(entries=>{
      inView=entries[0].isIntersecting;
      if(inView)read();else clearTimeout(timer);
    }):null;
    if(observer)observer.observe(element.current);else read();
    document.addEventListener('visibilitychange',read);
    return ()=>{request.abort();clearTimeout(timer);observer?.disconnect();document.removeEventListener('visibilitychange',read);};
  },[task,basis,outdated,hold,markOutdated]);
  if(outdated)return <span className="cert-analysis" role="status">
    <strong>审核资料已更新</strong><span>重新读取后可办理本轮审核。</span>
    <Btn link onClick={reloadChanged}>重新读取分析</Btn>
  </span>;
  const reasons=review.screen?.reasons||[];
  const progress=review.material_progress;
  const counts=progress&&('关联 '+progress.linked+' 种均质材料，'+progress.unapproved+' 种尚未审核通过'+
    (progress.reviewing?'（其中 '+progress.reviewing+' 种待审核）':'')+
    (progress.unconfirmed?'，另有 '+progress.unconfirmed+' 种关联版本待核对':''));
  if(hold){
    const blockers=Array.isArray(review.material_blockers)?review.material_blockers:[];
    return <span className="cert-analysis">
      <strong className="cert-blocker">{hold}</strong>
      {counts&&<span>{counts}</span>}
      {(compact?blockers.slice(0,1):blockers).map((reason,i)=><span key={i}>{reason}</span>)}
      {compact&&blockers.length>1&&<small>共 {blockers.length} 项待处理，请查看资料。</small>}
      {!compact&&reasons.length>0&&<small>自动审核待核对项 · {reasons.join(' · ')}</small>}
      {!compact&&<Btn link onClick={reloadChanged}>重新核对审核状态</Btn>}
    </span>;
  }
  const current=brief?.basis===basis?brief:null;
  const finding=review.blocking_reasons?.[0];
  const attention=!finding&&review.review_points?.[0];
  return <span className="cert-analysis" ref={element}>
    {!compact&&counts&&<span>{counts}</span>}
    {review.screen&&<span className="cert-screen">
      <strong className={review.screen.status==='ELIGIBLE'?'good':'cert-blocker'}>
        {review.screen.status==='ELIGIBLE'?'符合自动审核条件':'需要人工复核'}
      </strong>
      {review.screen.unverified_count>0&&<small>未验真 {review.screen.unverified_count} 份</small>}
      {reasons.length>0&&<small>{(compact?reasons.slice(0,2):reasons).join(' · ')}</small>}
      {compact&&reasons.length>2&&<small>共 {reasons.length} 项，请查看资料了解全部原因。</small>}
    </span>}
    {current?.text?<><strong>AI 审核摘要</strong><span>{current.text}</span>
      {finding&&!current.text.includes(finding)&&<span className="cert-blocker">审核提示 · {finding}</span>}</>:
      <><strong>A18 审核摘要</strong><span>{review.summary}</span>
        {current?.pending&&<small>AI 正在解读</small>}
        {current?.unavailable&&<small>AI 暂不可用，已显示 A18 核对结果</small>}</>}
    {attention&&current?.text&&!current.text.includes(attention)&&<span className="cert-blocker">需关注 · {attention}</span>}
    {current?.text&&review.exemption_note&&!current.text.includes(review.exemption_note)&&<span>{review.exemption_note}</span>}
  </span>;
}

export function DecisionButtons({review,flowNumber,done,reload}) {
  const {refresh}=useApp();
  const locked=useRef(false);
  const hold=approvalHold(review);
  const [busy,setBusy]=useState(''),[error,setError]=useState('');
  async function submit(decision){
    if(locked.current||!review?.decision_token||(decision==='approve'&&hold))return;
    locked.current=true;setBusy(decision);setError('');
    try{
      await api('/api/action/certification_decision',{
        task:review.task_id,decision,expected_round:review.round_token??null,basis:review.decision_token,
      });
    }catch(ex){
      setError(ex.message);setBusy('');locked.current=false;
      reload();
      refresh().catch(()=>{});
      return;
    }
    let message='流程 '+(flowNumber||review.task_id)+(decision==='approve'?' 已通过。':' 已驳回，供应商可查看原因并补件重提。');
    try{await refresh();}catch{message+=' 当前列表刷新失败，请刷新页面查看最新状态。';}
    done(message);
  }
  return <span className="cert-decisions">
    <button type="button" disabled={!!busy||!review?.decision_token||!!hold} title={hold||undefined}
      onClick={()=>submit('approve')}>{busy==='approve'?'正在通过…':'通过'}</button>
    <button type="button" className="review-reject" disabled={!!busy||!review?.decision_token}
      onClick={()=>submit('reject')}>{busy==='reject'?'正在驳回…':'驳回'}</button>
    {error&&<span role="alert" className="error-msg">{error}</span>}
  </span>;
}

export function CertificationTable({rows,renderCell,actions,...tableProps}) {
  const ids=rows.map(row=>row.id);
  const version=JSON.stringify(rows.map(row=>[row.round_token,row.submitted_at,row.current_reviewer]));
  const route=ids.length?'/api/tasks/certification-reviews?ids='+ids.join(','):'';
  const {data,error,reload,outdated,markOutdated,reloadChanged}=useReviewRead(route,version);
  return <>
    {error&&<div className="actions"><ErrorText error={error}/><Btn quiet onClick={reload}>重新读取分析</Btn></div>}
    <Table {...tableProps} rows={rows} actions={row=>{
      const current=data?.reviews?.[row.id];
      return actions(row,outdated.has(current?.decision_token)?null:current,reload);
    }}
      renderCell={(column,row)=>{
        if(column!=='certification_analysis')return renderCell(column,row);
        const review=data?.reviews?.[row.id];
        if(review)return <ModelSummary compact key={row.id} review={review} outdated={outdated.has(review.decision_token)}
          markOutdated={markOutdated} reloadChanged={reloadChanged}/>;
        return <span className="hint">{error?'分析读取失败':data?'流程状态已更新，请刷新列表':'正在读取报告分析…'}</span>;
      }}/>
  </>;
}

function readingLabel(value) {
  return typeof value==='number'?fmt(value)+' ppm':fmt(value);
}

function ruleReading(column,row) {
  if(column==='path')return {test:'RoHS 检测',composition:'成分申报'}[row.path]||row.path;
  if(column==='verdict'&&row.verdict==='PASS'&&row.without_exemption==='FAIL'&&row.exemption?.code)
    return '按 '+row.exemption.code+' 豁免通过';
  if(column!=='measured')return;
  const readings=Object.entries(row.reported_readings||{});
  if(!readings.length)return readingLabel(row.measured);
  if(readings.length===1&&row.qualifiers?.[readings[0][0]]==='NA'&&row.verdict==='PASS')return 'NA（原件 --）';
  if(readings.length===1)return readingLabel(readings[0][1]);
  return readings.map(([key,value])=>key+' '+readingLabel(value)).join('、');
}

function MaterialAnalysis({card,historical,task,name,onVerify}) {
  const issues=card.issues||card.gaps||[],points=card.review_points||[];
  const test=card.engineer_reports?.find(row=>row.kind==='TEST'&&(!card.evidence||row.id===card.evidence));
  const claims=new Map();
  for(const row of card.details||[]){
    const claim=row.exemption;
    if(claim?.code&&row.without_exemption==='FAIL'&&row.verdict==='PASS')
      claims.set(JSON.stringify([claim.substance,claim.code,claim.basis_sha,claim.reviewer]),claim);
  }
  const [expanded,setExpanded]=useState(false);
  return <article className="cert-analysis-material">
    <h4>{card.name||name||card.material}</h4>
    {card.summary&&<p>{card.summary}</p>}
    {card.exemption_note&&card.exemption_note!==card.summary&&<p>{card.exemption_note}</p>}
    {card.number||card.evidence?<p>RoHS 报告　{card.evidence?<a href={'/api/evidence/'+card.evidence+'?inline=1'}
      target="_blank" rel="noreferrer">{card.number||'打开原件'}</a>:card.number}
      {card.expires&&'　有效至 '+localMinute(card.expires)}
      {onVerify&&card.evidence&&<>　<Btn quiet onClick={()=>onVerify(card.evidence)}>办理第三方验真</Btn></>}</p>:<p>未提供 RoHS 报告原件</p>}
    {(card.evidence||test)&&<p>RoHS 二维码核验　<IssuerCheckResult result={card.issuer_check||test?.issuer_check}/></p>}
    {historical&&card.manual&&<p>当时的材料核对结论　{card.manual.decision}　{card.manual.note}</p>}
    <details className="cert-disclosure" onToggle={e=>{if(e.target===e.currentTarget)setExpanded(e.currentTarget.open);}}>
      <summary>查看检测读数与依据</summary>{expanded&&<>
      {(issues.length>0||points.length>0)&&<ul className="cert-gaps">{[...new Set([...issues,...points])].map(text=><li key={text}>{text}</li>)}</ul>}
      {!!Object.keys(card.readings||{}).length&&<p>{Object.entries(card.readings).map(([item,value])=>item+' '+readingLabel(value)).join('　')}</p>}
      {card.details?.some(row=>row.reported_readings)&&<p className="hint">六价铬至少要有一种有效结果。金属按面积检测时，阴性、Negative、ND 或 N.D. 均合格。按重量检测时，未检出合格，数值按适用限值判断。其他项目在对应样品结果仅为 -- 且填报 NA 时单项符合，合计时不按零计算。</p>}
      {Array.from(claims,([key,claim])=><p className="cert-report-line" key={key}>
        <strong>{claim.substance} {claim.code}</strong>
        {claim.reviewer&&<span>均质审核人　{claim.reviewer}</span>}
        {claim.expires&&<span>有效至 {localMinute(claim.expires)}</span>}
        {claim.basis_sha&&<a href={'/api/material-attachment?'+new URLSearchParams({material:card.material,sha:claim.basis_sha})}>
          下载豁免依据</a>}
      </p>)}
      {!!card.details?.length&&<Table rows={card.details} cols={['source','version',...(claims.size?['path']:[]),'substances','measured','op','limit','verdict']}
        columnLabels={{path:'核对资料',measured:claims.size?'检测值或申报值':'检测结果'}} renderCell={ruleReading}/>}
      {!!card.engineer_reports?.length&&<EngineerReportReview task={task.id} card={card} editable={false} onVerify={onVerify}/>}
      {historical&&card.a17_review?.record&&<TaskA17Review task={task} card={card} editable={false}/>}
    </>}</details>
  </article>;
}

function MaterialFindings({cards,task,onVerify}) {
  const [showNormal,setShowNormal]=useState(false);
  const failures=cards.filter(card=>card.issues?.length);
  const attention=cards.filter(card=>!card.issues?.length&&card.review_points?.length);
  const normal=cards.filter(card=>!card.issues?.length&&!card.review_points?.length);
  const material=card=><MaterialAnalysis key={card.material} task={task} card={card} onVerify={onVerify}/>;
  return <section className="cert-analysis-materials"><h3>各材料的报告分析</h3>
    {failures.map(material)}{attention.map(material)}
    {normal.length===1&&cards.length===1?normal.map(material):normal.length>0&&
      <details className="cert-disclosure" onToggle={e=>{if(e.target===e.currentTarget)setShowNormal(e.currentTarget.open);}}>
        <summary>查看无异常的材料（{normal.length} 种）</summary>{showNormal&&normal.map(material)}
      </details>}
  </section>;
}

function RecordedDecision({review}) {
  const decision=review.employee_decision;
  const standard=Object.entries(review.versions||{}).map(([name,version])=>name+' '+version).join(' / ');
  if(!decision)return <p>{review.snapshot?'结案时':'当前'}判定　{fmt(review.verdict)}　{standard}</p>;
  const advice={FAIL:'建议暂缓通过',PENDING:'建议复核',PASS:'建议通过'}[review.automated_verdict];
  const findings=[...(decision.blocking_reasons||[]),...(decision.review_points||[])];
  return <>
    <p><strong>{decision.automatic&&decision.actor==='GPM自动审核'?<ReviewActor record={decision}/>:<>人工审核　<ReviewActor record={{...decision,automatic:false}}/></>}　{decision.decision}</strong>　{localMinute(decision.decided_at)}　{standard}</p>
    {advice&&<p>当时的系统意见　{advice}{findings.length>0&&'。'+findings[0]}</p>}
    {advice&&findings.length>1&&<details className="cert-disclosure"><summary>其他审核提示（{findings.length-1}）</summary>
      <ul className="cert-gaps">{findings.slice(1).map(text=><li key={text}>{text}</li>)}</ul></details>}
  </>;
}

function VerificationDialog({id,close}) {
  const dialog=useRef(null);
  useLayoutEffect(()=>{
    const node=dialog.current;
    node.showModal();
    return ()=>node.close();
  },[]);
  return <dialog ref={dialog} aria-label="办理第三方验真" className="report-verification-dialog"
    onCancel={event=>{event.preventDefault();dialog.current.querySelector('[data-close-verification]')?.click();}}>
    <EvidenceAuthenticity id={id} close={close}/>
  </dialog>;
}

export default function CertificationReview({task,detail,readOnly,done}) {
  const {data}=useApp();
  const pending=task.state==='REVIEW';
  const [showHistory,setShowHistory]=useState(false);
  const [verification,setVerification]=useState(null);
  const path='/api/tasks/'+encodeURIComponent(task.id);
  const route=pending?path+'/certification-review':showHistory?path+'/material-checks':'';
  const {data:review,error,reload,outdated,markOutdated,reloadChanged}=useReviewRead(route,detail.review_stage?.round_token);
  const stale=outdated.has(review?.decision_token);
  const owner=detail.review_stage;
  const mayAct=pending&&!readOnly&&data.user.role==='reviewer'
    &&(!owner?.reviewer||owner.reviewer===data.user.name||owner.can_reassign);
  const checking=mayAct&&verification?.task===task.id&&verification.round===owner?.round_token;
  const openCheck=mayAct&&!stale&&review&&!checking?
    id=>setVerification({task:task.id,round:owner?.round_token,id}):undefined;
  function closeCheck(){
    setVerification(null);
    reloadChanged();
  }
  const cards=review?.materials||[];
  const names=new Map((detail.links||[]).map(link=>[link.material,link.name]));
  return <section className="cert-review">
    {pending&&<section className="cert-next" aria-label="物料审核">
      <h3>物料审核 · A18</h3>
      {checking?<p role="status">核验结束后将重新读取审核依据。</p>:
        review?<ModelSummary review={review} outdated={stale} markOutdated={markOutdated} reloadChanged={reloadChanged}/>:!error&&<p role="status">正在读取报告分析…</p>}
      <ReviewOwner stage={owner}/>
      {mayAct&&<DecisionButtons review={stale||checking?null:review} flowNumber={taskFlowNumber(task)} done={done} reload={reload}/>}
    </section>}
    {!pending&&<details className="cert-disclosure" onToggle={e=>{if(e.target===e.currentTarget)setShowHistory(e.currentTarget.open);}}>
      <summary>查看材料核对结论与报告</summary>
      {showHistory&&!review&&!error&&<p role="status">正在读取材料分析…</p>}
      {review&&<><RecordedDecision review={review}/>
        {cards.map(card=><MaterialAnalysis key={card.material} task={task} card={card} name={names.get(card.material)} historical/>)}</>}
    </details>}
    {error&&<div className="actions"><ErrorText error={error}/><Btn quiet onClick={reload}>重新读取分析</Btn></div>}
    {pending&&!stale&&cards.length>0&&<MaterialFindings cards={cards} task={task} onVerify={openCheck}/>}
    {checking&&<VerificationDialog id={verification.id} close={closeCheck}/>}
    {(task.supplier_feedback||task.review_note||detail.rectification)&&<details className="cert-disclosure"><summary>供应商反馈与整改记录</summary>
      {task.supplier_feedback&&<p>{task.supplier_feedback}</p>}{task.review_note&&<p>{task.review_note}</p>}
      <Rectification detail={detail.rectification} record={{task_id:task.id}}/>
    </details>}
  </section>;
}
