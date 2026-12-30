import React,{useRef,useState} from 'react';
import {api} from './domain';
import {Btn,ErrorText,Table,useApp} from './ui';
import {useSupplierText} from './SupplierLanguage';
import {reviewerLabel} from './ReviewActor';

export function versionsFor(data,customer) {
  return Object.fromEntries((data.rules||[]).filter(x=>x.active&&[customer,'公司'].includes(x.customer)).map(x=>[x.customer,x.version]));
}
export function Basis({customer,change}) {
  const t=useSupplierText();
  const {data}=useApp(),versions=versionsFor(data,customer);
  const activeVersions=new Map((data.rules||[]).filter(rule=>rule.active).map(rule=>[rule.customer,rule.version]));
  const names=[...new Set([...(data.rules||[]),...(data.templates||[])].map(x=>x.customer))].filter(x=>x!=='公司');
  return <div className="review-basis">
    <div><strong>{t('本次判定依据')}</strong><span>{t('公司标准')} {versions['公司']||t('尚未发布')}</span></div>
    <label>{t('适用客户标准')}<select value={customer} onChange={e=>change(e.target.value)}><option value="公司">{t('仅适用公司标准')}</option>
      {names.map(x=><option key={x} value={x}>{x} · {activeVersions.get(x)||t('尚未发布')}</option>)}</select></label>
    {(!versions['公司']||!versions[customer])&&<small>{t('请先发布适用的受控判据，再审核通过。')}</small>}
  </div>;
}

export function useReviewClaim(record,original) {
  const {data}=useApp();
  const [claim,setClaim]=useState(null);
  const inFlight=useRef(null);
  const stage=claim&&claim.base===original?.round_token?claim.stage:original;
  const mine=stage?.reviewer===data.user.name;
  async function ensureReview(){
    if(mine&&(stage.started_at||claim?.stage===stage))return stage;
    if(!inFlight.current){
      inFlight.current=api('/api/reviews/start',{...record,expected_round:stage?.round_token??null})
        .then(next=>{setClaim({base:original?.round_token,stage:next});return next;})
        .finally(()=>{inFlight.current=null;});
    }
    return inFlight.current;
  }
  return {stage,ensureReview,available:!stage?.reviewer||mine||Boolean(stage.can_reassign)};
}

export function ReviewOwner({stage}){
  const t=useSupplierText();
  const {data}=useApp();
  return stage?.reviewer&&stage.reviewer!==data.user.name&&!stage.can_reassign?
    <p role="status">{t('此轮由')} {reviewerLabel(stage.reviewer,stage.reviewer_name)} {t('办理，请联系当前审核人。')}</p>:null;
}

export function Rectification({detail,record,employee=false,displayedNote}) {
  const t=useSupplierText();
  const supplier=useApp().data.user.role==='supplier';
  const [advice,setAdvice]=useState(''),[busy,working]=useState(false),[error,setError]=useState('');
  if(!detail)return null;
  const repeated=displayedNote&&!detail.target&&!detail.category&&detail.checklist.length===1&&detail.checklist[0]===displayedNote;
  if(repeated&&!detail.correction_note)return null;
  async function ask(){
    working(true);setError('');
    try {setAdvice((await api('/api/reviews/correction-advice',record)).summary);}
    catch(err){setError(err.message);}finally{working(false);}
  }
  return <section className="admin-content-detail"><h4>{t('退回与整改')}</h4>
    {(detail.target||detail.category)&&<p className={supplier?'supplier-rejection-reason':undefined}>{[detail.target,detail.category].filter(Boolean).map(t).join(' · ')}</p>}
    {!repeated&&<ul className={supplier?'supplier-rejection-reason':undefined}>{detail.checklist.map((x,i)=><li key={i}>{x}</li>)}</ul>}
    {detail.correction_note&&<><p>{t('整改说明')}　{detail.correction_note}</p>
      <Table rows={detail.differences} cols={['field','before','after']} columnLabels={{field:'差异字段',before:'退回时',after:'重提后'}}
        renderCell={(column,row)=>column==='field'&&row.field
          ?row.field.split(' / ').map(part=>t(part)).join(' / '):undefined}
        empty="与退回时相比，未发现资料字段变更。请核对整改说明。"/>
      {employee&&<><Btn quiet disabled={busy} onClick={ask}>{busy?'正在比对…':'AI 辅助核对整改'}</Btn>
        {advice&&<p role="status">{advice}</p>}<ErrorText error={error}/></>}
    </>}
  </section>;
}
