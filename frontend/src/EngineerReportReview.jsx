import React,{useRef,useState} from 'react';
import {api} from './domain';
import {ErrorText,useApp} from './ui';
import {EvidenceAuthenticity} from './EvidenceAuthenticity';
import IssuerCheckResult from './IssuerCheckResult';
import {SvhcReviewNotes} from './SupplementalResults';

const kinds={TEST:'RoHS',HALOGEN:'卤素',REACH:'REACH'};
const initialStates={pass:'按原件初筛符合',pending:'有项目待核实',conditional:'附条件符合',fail:'初筛不符合'};

const hasPage=row=>Number.isSafeInteger(row.page)&&row.page>0;

function ReviewFindings({id,rows,pending=false}){
  if(!rows.length)return null;
  const title=pending?'原件读数待核':'原件读取结果与填报差异';
  function list(items){
    return <ul className="cert-gaps">{items.map((row,i)=><li key={i}>
      <strong>{row.field}</strong>{row.sample&&' · 样品 '+row.sample} · 填报 {row.entered}
      {!row.unconfirmed&&<> · 读取 {row.reported}</>}
      {row.reason&&<> · {row.reason}</>} · {id?<a target="_blank" rel="noopener noreferrer"
        href={'/api/evidence/'+id+'?inline=1'+(hasPage(row)?'#page='+row.page:'')}>
        {hasPage(row)?'查看第 '+row.page+' 页':'打开原件'}</a>:'页码待核'}
    </li>)}</ul>;
  }
  return <>
    <p><strong>{title}（{rows.length} 项）</strong>{pending&&'　请对照原件确认数值和单位。'}</p>
    {list(rows.slice(0,3))}
    {rows.length>3&&<details><summary>查看其余 {rows.length-3} 项{pending?'待核读数':'填报差异'}</summary>{list(rows.slice(3))}</details>}
  </>;
}

function ReturnDraft({report,rows}){
  const input=useRef(null);
  const [draft,setDraft]=useState(()=>[
    '请对照 '+kinds[report.kind]+' 报告'+(report.number?' '+report.number:'')+' 的原件，核对以下填报信息。',
    ...rows.map(row=>[row.field, row.sample&&'样品 '+row.sample, hasPage(row)&&'第 '+row.page+' 页',
      '填报 '+row.entered, '读取结果 '+row.reported].filter(Boolean).join(' · ')),
    '如填报有误，请更正后重新提交。如填报与原件一致，请说明对应的页码和依据。'
  ].join('\n'));
  const [confirmed,setConfirmed]=useState(false),[message,setMessage]=useState('');
  async function copy(){
    try{
      await navigator.clipboard.writeText(draft.trim());
      setMessage('草稿已复制，未发送或驳回。');
    }catch{
      input.current?.select();
      setMessage('浏览器无法自动复制，请手动复制选中的草稿。');
    }
  }
  return <details className="review-draft">
    <summary>预览退回意见草稿</summary>
    <p className="hint">仅整理本报告的填报差异，已排除待核读数。草稿只在本页编辑，复制不会提交审核决定或发送给供应商。</p>
    <label>退回意见草稿<textarea ref={input} rows={6} value={draft}
      onChange={e=>{setDraft(e.target.value);setConfirmed(false);setMessage('');}}/></label>
    <div className="actions">
      <label className="check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> 我已核对原件和草稿内容</label>
      <button type="button" className="quiet" onClick={copy} disabled={!confirmed||!draft.trim()}>复制草稿</button>
      {message&&<span role="status">{message}</span>}
    </div>
  </details>;
}

function ReportReview({report,issuerCheck,task,material,basis,customer,editable,refresh,onVerify}){
  const [checking,setChecking]=useState(false),[working,setWorking]=useState(false);
  const [advice,setAdvice]=useState(null),[error,setError]=useState('');
  async function guide(){
    setWorking(true);setError('');
    try{
      setAdvice(await api('/api/tasks/'+task+'/report-advice',{material,basis,customer,evidence:report.id}));
    }catch(e){setError(e.message);}finally{setWorking(false);}
  }
  async function closeVerification(){
    setChecking(false);
    try{await refresh();}catch(e){setError(e.message);}
  }
  const verification=report.third_party;
  const findings=report.differences||[];
  const checked=findings.filter(row=>!row.unconfirmed&&!row.reason);
  const pending=findings.filter(row=>row.unconfirmed||row.reason);
  const mayDraft=useApp()?.data?.user?.role==='reviewer'&&!!onVerify;
  return <section className="cert-disclosure" aria-label={kinds[report.kind]+' 报告解读'}>
    <h4>{kinds[report.kind]} 报告 · {report.number||'编号待核'}</h4>
    <dl>
      <dt>报告解读备注</dt><dd>{report.interpretation_note||
        (report.has_reading?'本份报告没有额外解读备注。':'这份报告未留存自动解读，请对照原件核查。')}</dd>
      {report.supplier_note&&report.supplier_note!==report.interpretation_note&&<><dt>供应商说明</dt><dd>{report.supplier_note}</dd></>}
      {(report.kind==='TEST'||issuerCheck)&&<><dt>二维码核验</dt><dd><IssuerCheckResult result={issuerCheck}/></dd></>}
      <dt>第三方验真结果</dt><dd><strong>{verification.label}</strong>　{verification.note}
        {onVerify&&report.id&&<>　<button type="button" className="quiet" onClick={()=>onVerify(report.id)}>核验此报告</button></>}</dd>
      <dt>审核建议</dt><dd>{report.suggestion}{report.blockers.length>0?' · '+report.blockers.join('，'):''}</dd>
    </dl>
    <ReviewFindings id={report.id} rows={checked}/>
    <ReviewFindings id={report.id} rows={pending} pending/>
    {mayDraft&&checked.length>0&&<ReturnDraft report={report} rows={checked}/>}
    <SvhcReviewNotes report={report}/>
    <details><summary>查看审核依据</summary>
      <p><a href={'/api/evidence/'+report.id+'?inline=1'} target="_blank" rel="noreferrer">打开供应商原件</a>
        {report.sample&&'　样品 '+report.sample}{report.conclusion&&'　报告自身结论 '+report.conclusion}</p>
      {report.has_reading&&report.preliminary?.status&&<p>上传时的初判　{initialStates[report.preliminary.status]||'待复核'}</p>}
      <p>已填 {report.coverage_total-report.missing_items.length} / {report.coverage_total} 个检测项目。</p>
      {report.missing_items.length>0&&<details><summary>查看未填项目</summary><p>{report.missing_items.join('、')}</p></details>}
      {!!report.standard_alerts.length&&<p>有 {report.standard_alerts.length} 项规范提示。请结合材料实际用途与对应条款核查。</p>}
      {verification.reference&&<p>核验依据　{verification.reference}</p>}
      {editable&&<div className="actions"><button type="button" className="quiet" onClick={()=>setChecking(true)}>办理第三方验真</button>
        <button type="button" className="quiet" disabled={working} onClick={guide}>{working?'正在生成…':'获取 AI 复核提示'}</button></div>}
      {advice&&<ol aria-label="AI 复核提示">{advice.checks.map(text=><li key={text}>{text}</li>)}</ol>}
      <ErrorText error={error}/>
      {checking&&<EvidenceAuthenticity id={report.id} close={closeVerification}/>}
    </details>
  </section>;
}

export default function EngineerReportReview({card,task,customer,editable,refresh,onVerify}){
  return card.engineer_reports?.map(report=><ReportReview key={report.id+'|'+card.basis} report={report}
    issuerCheck={report.issuer_check||(report.id===card.evidence?card.issuer_check:null)}
    task={task} material={card.material} basis={card.basis} customer={customer} editable={editable} refresh={refresh} onVerify={onVerify}/>)||null;
}
