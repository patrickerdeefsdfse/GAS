import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {api,taskFlowNumber} from './domain';
import {Btn,ErrorText,useApp} from './ui';
import {ReviewOwner,useReviewClaim} from './FlowReview';
import {reviewerLabel} from './ReviewActor';
import AutomaticReviewHint from './AutomaticReviewHint';
import IssuerCheckResult from './IssuerCheckResult';

function heldByOther(stage,user) {
  return stage?.reviewer&&stage.reviewer!==user.name&&!stage.can_reassign;
}

export function LinkedMaterialActions({row,current,task,detail,history,readOnly,choose}) {
  const {data,open}=useApp();
  const snapshot=detail.evidence_source==='certification_snapshot';
  const pending=!history&&task.state==='REVIEW'&&row.state==='REVIEW'&&!snapshot;
  let blocked='';
  if(pending){
    if(readOnly||data.user.role!=='reviewer'||heldByOther(detail.review_stage,data.user))blocked='当前仅可查看';
    else if(!current||current.revision!==row.revision||current.state!=='REVIEW'||current.supplier!==task.supplier)
      blocked='材料已变化，请刷新';
    else if(current.current_reviewer&&current.current_reviewer!==data.user.name&&!current.can_reassign)
      blocked='由 '+reviewerLabel(current.current_reviewer,current.reviewer_name)+' 办理';
  }
  return <span className="linked-material-actions">
    {pending&&!blocked&&<>
      <button type="button" onClick={()=>choose({row,current,action:'approve'})}>通过</button>
      <button type="button" className="review-reject" onClick={()=>choose({row,current,action:'reject'})}>驳回</button>
    </>}
    {blocked&&<small>{blocked}</small>}
    <Btn link onClick={()=>open('material',{material:row.material,
      historyRevision:snapshot?row.revision:undefined,historyName:row.name,flowQuery:history,readOnly:true})}>查看</Btn>
  </span>;
}

// Load evidence only for the chosen row. Cancel or closing the dialog must not claim a review.
export function LinkedMaterialDecision({intent,task,close,done}) {
  const {row,current,action}=intent;
  const {material,revision}=row;
  const reject=action==='reject';
  const dialog=useRef(null),saving=useRef(false);
  const [loaded,setLoaded]=useState(null),[reason,setReason]=useState('');
  const [error,fail]=useState(null),[busy,working]=useState(false);
  const {available,stage,ensureReview}=useReviewClaim({material,revision},loaded?.review_stage);
  useLayoutEffect(()=>{
    const node=dialog.current;node.showModal();
    return ()=>node.close();
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    api('/api/material?material='+encodeURIComponent(material),undefined,controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      const m=result.material;
      if(m.id!==material||m.revision!==revision||m.state!=='REVIEW'||m.supplier!==task.supplier||
          !result.items?.some(item=>item.item===task.item)||!result.review_token||
          (result.review_stage?.round_token??null)!==(current.review_round??null))
        throw Error('材料版本、送审批次或关联已变化，请刷新后重新核对。');
      setLoaded(result);
    }).catch(err=>{if(!controller.signal.aborted)fail(err.message)});
    return ()=>controller.abort();
  },[material,revision,current.review_round,task.item,task.supplier]);
  async function submit(e){
    e.preventDefault();
    if(saving.current||!loaded||!available||reject&&!reason.trim())return;
    saving.current=true;working(true);fail(null);
    try{
      const claimed=await ensureReview();
      await api('/api/action/'+action,{material,revision,review_token:loaded.review_token,
        expected_round:claimed.round_token,...(reject?{reason:reason.trim(),material_return_note_only:true}:{})});
    }catch(err){
      fail(err.message);saving.current=false;working(false);return;
    }
    done('均质材料「'+(row.name||material)+'」第 '+revision+' 版已'+(reject?'驳回':'通过')+'。请在下方查看物料审核状态。');
  }
  return <dialog ref={dialog} className="linked-material-dialog" aria-labelledby="linked-decision-title"
      onCancel={e=>{e.preventDefault();if(!saving.current)close()}}>
    <form onSubmit={submit}>
      <h2 id="linked-decision-title">{reject?'驳回':'通过'}均质材料 · 第 {revision} 版</h2>
      <strong>{row.name} · {material}</strong>
      <p>本次只审核该版均质材料，其他引用此版本的物料也会显示该结果。关联均质材料全部通过后，物料单 {taskFlowNumber(task,'#')} 才能通过审核。</p>
      {!loaded&&!error&&<p role="status">正在核对材料版本和审核人…</p>}
      <ReviewOwner stage={stage}/>
      <AutomaticReviewHint hint={loaded?.automatic_review_hint} revision={revision} stage={stage}/>
      {loaded&&available&&<div className="actions">
        {['TEST','MSDS'].map(kind=>{
          const report=loaded.reports?.find(r=>r.revision===revision&&r.kind===kind);
          return report&&<React.Fragment key={kind}>
            <a href={'/api/evidence/'+report.id+'?inline=1'} target="_blank" rel="noreferrer">
              打开 {kind==='TEST'?'RoHS':'MSDS'} 原件</a>
            {(kind==='TEST'||report.issuer_check)&&<span>二维码核验　<IssuerCheckResult result={report.issuer_check}/></span>}
          </React.Fragment>;
        })}
      </div>}
      {reject&&<label>驳回意见<textarea required rows={4} maxLength={1000} value={reason} disabled={busy}
        placeholder="请写明需要供应商修改或补充的内容" onChange={e=>setReason(e.target.value)}/></label>}
      <ErrorText error={error}/>
      <div className="actions">
        <button type="button" className="quiet" disabled={busy} onClick={close}>取消</button>
        {loaded&&available?<button type="submit" className={reject?'review-reject':''} disabled={busy||reject&&!reason.trim()}>
          {busy?'正在保存…':reject?'确认驳回':'确认通过'}</button>:
          error||loaded?<Btn onClick={()=>done('已请求刷新，请重新核对材料。')}>刷新资料</Btn>:null}
      </div>
    </form>
  </dialog>;
}
