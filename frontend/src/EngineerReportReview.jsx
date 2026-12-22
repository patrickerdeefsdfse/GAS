import React,{useState} from 'react';
import {api} from './domain';
import {ErrorText} from './ui';
import {EvidenceAuthenticity} from './EvidenceAuthenticity';
import IssuerCheckResult from './IssuerCheckResult';
import {SvhcReviewNotes} from './SupplementalResults';

const kinds={TEST:'RoHS',HALOGEN:'卤素',REACH:'REACH'};
const initialStates={pass:'按原件初筛符合',pending:'有项目待核实',conditional:'附条件符合',fail:'初筛不符合'};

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
  const checked=findings.filter(row=>!row.unconfirmed);
  const pending=findings.filter(row=>row.unconfirmed);
  return <section className="cert-disclosure" aria-label={kinds[report.kind]+' 报告解读'}>
    <h4>{kinds[report.kind]} 报告 · {report.number||'编号待核'}</h4>
    <dl>
      <dt>报告解读备注</dt><dd>{report.interpretation_note||
        (report.has_reading?'本份报告没有额外解读备注。':'这份报告未留存自动解读，请对照原件核查。')}</dd>
      {report.supplier_note&&report.supplier_note!==report.interpretation_note&&<><dt>供应商说明</dt><dd>{report.supplier_note}</dd></>}
      {report.kind==='TEST'&&<><dt>二维码核验</dt><dd><IssuerCheckResult result={issuerCheck}/></dd></>}
      <dt>第三方验真结果</dt><dd><strong>{verification.label}</strong>　{verification.note}
        {onVerify&&report.id&&<>　<button type="button" className="quiet" onClick={()=>onVerify(report.id)}>核验此报告</button></>}</dd>
      <dt>审核建议</dt><dd>{report.suggestion}{report.blockers.length>0?' · '+report.blockers.join('，'):''}</dd>
    </dl>
    <SvhcReviewNotes report={report}/>
    <details><summary>查看审核依据</summary>
      <p><a href={'/api/evidence/'+report.id+'?inline=1'} target="_blank" rel="noreferrer">打开供应商原件</a>
        {report.sample&&'　样品 '+report.sample}{report.conclusion&&'　报告自身结论 '+report.conclusion}</p>
      {report.has_reading&&report.preliminary?.status&&<p>上传时的初判　{initialStates[report.preliminary.status]||'待复核'}</p>}
      <p>已填 {report.coverage_total-report.missing_items.length} / {report.coverage_total} 个检测项目。</p>
      {report.missing_items.length>0&&<details><summary>查看未填项目</summary><p>{report.missing_items.join('、')}</p></details>}
      {[[checked,'原件与填报差异'],[pending,'原件读数待核']].map(([rows,title])=>rows.length>0&&
        <React.Fragment key={title}><h5>{title}</h5><ul>{rows.map((row,i)=>
          <li key={i}>{row.field}　{row.unconfirmed?'填报 '+row.entered:'原件 '+row.reported+'，填报 '+row.entered}
            {row.page?' · 第 '+row.page+' 页':''}{row.sample?' · 样品 '+row.sample:''}{row.reason?' · '+row.reason:''}</li>)}</ul></React.Fragment>)}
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
