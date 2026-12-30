import {erpLabel} from './erpDisplay.js';
import React,{useState} from 'react';
import {api,associationUsage,decode,fmt,localMinute} from './domain';
import {Btn,ErrorText,Table} from './ui';
import {SvhcReviewNotes} from './SupplementalResults';
import ReviewActor,{actorRow} from './ReviewActor';

const actions={submit:'送审',withdraw:'撤回',reject:'驳回',approve:'通过'};
const verification={MATCH:'核验一致',MISMATCH:'核验不一致',UNCONFIRMED:'待核实',
  PREVIEW_MATCH:'机构在线预览一致',
  NO_CODE:'无二维码，需人工核验（无法自动下载机构原档）',
  STAMP_VERIFIED:'验真通过（仅加盖章）',AWAITING_COMPARISON:'已取得机构原件，待完成比对',
  IDENTICAL:'原件一致',DIFFERENT:'原件有差异',NOT_OBTAINED:'未取得机构原件'};

function frozenVerification(r){
  if(r.verification_status)return verification[r.verification_status];
  return [verification[r.verification],verification[r.comparison]].filter(Boolean).join(' · ');
}

function FrozenMaterial({material:m,links,expanded}){
  return <details className="admin-content-detail" open={expanded}>
    <summary>{m.name} · {m.id} · 第 {m.revision} 版</summary>
    <p>{[m.class,m.model,m.color,m.maker].filter(Boolean).join(' · ')}</p>
    {links.map(l=><p key={l.id}>{l.item} · {associationUsage(l).subpart} · 单重 {l.weight} {l.unit} · 数量 {l.quantity}</p>)}
    {Object.values(m.reports).map(r=><section key={r.id}>
      <p><strong>{r.kind==='TEST'?'RoHS':r.kind} · {r.number}</strong>　{r.issued} 至 {r.expires}　
        <a href={'/api/evidence/'+r.id} download>下载原件</a></p>
      <p>{[r.issuer,r.sample,r.conclusion,frozenVerification(r),r.supplier_note].filter(Boolean).join(' · ')}</p>
      <SvhcReviewNotes report={r}/>
      {r.verification_status==='STAMP_VERIFIED'&&<p>
        {r.stamp_reviewer} · {localMinute(r.stamp_confirmed_at)} 核实 · 第 {r.comparison_version} 次比对{' '}
        <a href={'/api/evidence/'+r.id+'/authenticity/original?version='+r.comparison_version}
          target="_blank" rel="noopener noreferrer">查看当时的机构原件</a>
      </p>}
      {r.exemptions.map(e=><p key={e.substance}>{e.substance} 豁免 {e.code} · {e.description} {e.rationale} {e.approved_by}</p>)}
      <details><summary>报告读数与原件校验码</summary>
        <p>{fmt(decode(r.values_json,{}))}</p>
        <p className="hint" style={{overflowWrap:'anywhere'}}>{r.filename} · SHA-256 {r.sha}</p>
        {r.official_sha&&<p className="hint" style={{overflowWrap:'anywhere'}}>机构原件 · SHA-256 {r.official_sha}</p>}
      </details>
    </section>)}
    {m.attachments.filter(a=>a.slot!=='primary').map(a=><p key={a.kind+'-'+a.slot}>
      <a href={'/api/material-attachment?'+new URLSearchParams({material:m.id,sha:a.sha})} download>{a.filename}</a></p>)}
    <details><summary>成分与含量</summary>
      <Table rows={m.composition} cols={['cas','name','ppm']} columnLabels={{name:'物质名称',ppm:'含量（ppm）'}}/>
      {m.other_remark&&<p>{m.other_remark}</p>}
      {m.other_components.map(c=><p key={c.line_no}>{c.name} · {c.ppm} ppm · {c.remark}</p>)}
    </details>
  </details>;
}

function FrozenEvent({event}){
  const s=event.snapshot,record=s.record,materials=Object.values(s.materials);
  const messages=[...new Set([s.note,...(s.rectification?.checklist||[])].filter(Boolean))];
  return <section aria-label="本次归档资料">
    <h3>{actions[event.action]} · {localMinute(event.captured_at)} · <ReviewActor record={event}/></h3>
    <p>{[record.item,record.description,record.supplier,record.supplier_name,erpLabel(record.mpn),erpLabel(record.brand)].filter(Boolean).join(' · ')}</p>
    {record.feedback&&<p>供应商反馈　{record.feedback}</p>}
    {record.weighing_photo&&<p>物料称重照片　<a href={'/api/tasks/'+record.id+'/weighing-photo?sha='+encodeURIComponent(record.weighing_photo.sha)}
      download>{record.weighing_photo.filename}</a></p>}
    {messages.map((msg,i)=><p key={i}>{event.action==='submit'?'整改说明':'审核意见'}　{msg}</p>)}
    {s.company_standard&&<p>公司标准 {s.company_standard.version}　{s.assessment&&'系统判定 '+fmt(s.assessment.automated_verdict||s.assessment.verdict)}</p>}
    {s.decision?.override&&<p className="gap-note">审核员人工通过。{s.decision.blocking_reasons?.join('。')}</p>}
    {materials.map(m=><FrozenMaterial key={m.id} material={m} expanded={materials.length===1}
      links={s.links.filter(l=>l.material===m.id)}/>)}
    <p className="hint" style={{overflowWrap:'anywhere'}}>归档校验通过 · SHA-256 {event.digest}</p>
  </section>;
}

export default function ReviewArchive({reference}){
  const [events,list]=useState(null),[selected,select]=useState(null);
  const [busy,wait]=useState(false),[error,fail]=useState(null);
  async function load(id){
    if(busy)return;
    wait(true);fail(null);select(null);
    try{
      const result=await api('/api/reviews/archive',{...reference,archive_id:id});
      if(id)select(result);
      else list(result.events.map(e=>({...actorRow(e),time:localMinute(e.captured_at),label:actions[e.action]})));
    }catch(e){fail(e);}finally{wait(false);}
  }
  return <details className="admin-content-detail" onToggle={e=>{if(e.target.open&&!events)load();}}>
    <summary>历次送审与审核归档</summary>
    {busy&&<p role="status">正在读取归档…</p>}
    <ErrorText error={error}/>
    {error&&!events&&<Btn quiet onClick={()=>load()}>重试</Btn>}
    {events&&<Table rows={events} cols={reference.material?['time','revision','label','actor']:['time','label','actor']}
      columnLabels={{time:'归档时间',label:'操作记录',actor:'办理人',revision:'版本'}}
      renderCell={(column,row)=>column==='actor'&&row.automatic?<ReviewActor record={row}/>:undefined}
      empty="暂无归档。启用归档前的历史流程请查看原有审核记录。"
      actions={e=><Btn link disabled={busy} onClick={()=>e.id===selected?.id?select(null):load(e.id)}>
        {e.id===selected?.id?'收起资料':'查看当时资料'}</Btn>}/>}
    {selected&&<FrozenEvent key={selected.id} event={selected}/>}
  </details>;
}
