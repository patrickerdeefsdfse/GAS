import React,{useEffect,useId,useRef,useState} from 'react';
import {api,localMinute as dateTime} from './domain';
import {ErrorText,Field,Table} from './ui';
import {noCode} from './IssuerCheckResult';
import './report-comparison.css';

const statuses={
  IDENTICAL:'完全一致',
  DIFFERENT:'有差异',
  NOT_OBTAINED:'未获取机构原件'
};
const differenceLabels={
  TEXT:'文字',VISUAL:'画面或版式',TEXT_AND_VISUAL:'文字与画面',
  MISSING_PAGE:'提交件缺页',EXTRA_PAGE:'提交件多页',UNREADABLE:'无法读取页面'
};
const differenceColumns={page:'位置',kind:'差异类型',official:'机构原件',submitted:'供应商提交件'};
const automaticLabels={OFFICIAL_PDF:'已取得机构原件',MANUAL:'需人工核验',UNAVAILABLE:'暂未取得机构原件',
  PREVIEW_MATCH:'机构在线预览一致',PREVIEW_DIFFERENT:'在线预览有差异，请人工核实',
  NO_CODE:noCode.label,UNSUPPORTED:'暂不支持该机构自动核验',MULTIPLE:'识别到多个核验入口'};
// A QR code may contain a private document key. Navigation always goes via
// the authenticated GPM endpoint and never via raw text decoded by the UI.
const safeMessage=text=>String(text||'').replace(/https?:\/\/[^\s]+/gi,'（机构链接已隐藏）');

function ComparisonResult({comparison,history,path}) {
  const status=comparison?.status;
  const confirmed=comparison?.stamp_confirmed===true;
  const automaticStamp=confirmed&&comparison.stamp_reviewer==='GPM自动审核';
  const differences=(comparison?.differences||[]).map(item=>({...item,
    page:item.page?('第 '+item.page+' 页'):'整份报告',
    kind:differenceLabels[item.kind]||item.kind
  }));
  const pageCount=comparison?.page_count;
  return <>
    <p className={'pdf-comparison-result '+(status==='IDENTICAL'||confirmed?'good':status==='DIFFERENT'?'gap-note':'hint')} role="status">
      <strong>{confirmed?'已核实仅加盖章':statuses[status]||'尚无已完成的比对'}</strong>
      {' '}{automaticStamp?'系统已自动确认本次差异仅为加盖红章。':
        confirmed?'本次比对的盖章差异已由审核员确认。':comparison?.summary||(!comparison?'可上传从检测机构取得的 PDF 原件进行比对。':'')}
    </p>
    {comparison?.has_original&&<p><a href={path+'/original?version='+encodeURIComponent(comparison.version)}
      target="_blank" rel="noreferrer noopener">打开本次比对的机构原件</a></p>}
    {comparison&&<dl className="pdf-comparison-facts">
      {comparison.reference&&<><dt>机构原件依据</dt><dd>{comparison.reference}</dd></>}
      {pageCount&&<><dt>页数</dt><dd>机构 {pageCount.official} 页 · 供应商 {pageCount.submitted} 页</dd></>}
      {comparison.official_sha&&<><dt>机构原件文件指纹</dt><dd><code>{comparison.official_sha}</code></dd></>}
      {comparison.created_at&&<><dt>核对时间</dt><dd>{dateTime(comparison.created_at)} · {comparison.actor}</dd></>}
      {confirmed&&comparison.stamp_confirmed_at&&<><dt>盖章确认人</dt><dd>{comparison.stamp_reviewer||'—'}</dd>
        <dt>盖章确认时间</dt><dd>{dateTime(comparison.stamp_confirmed_at)}</dd></>}
    </dl>}
    {differences.length>0&&<div className="pdf-comparison-differences">
      <Table rows={differences} cols={Object.keys(differenceColumns)} mobileColumns={Object.keys(differenceColumns)}
        label="逐页差异明细" columnLabels={differenceColumns}/>
    </div>}
    {comparison?.detail_complete===false&&<p className="gap-note">逐页明细尚未全部核对，请从原件确认部分页面。</p>}
    {history?.length>1&&<details>
      <summary>自动比对历史</summary>
      <Table label="自动比对历史记录" cols={['created_at','actor','status','stamp_reviewer','stamp_confirmed_at','reference']}
        mobileColumns={['created_at','actor','status','stamp_reviewer','stamp_confirmed_at','reference']}
        columnLabels={{created_at:'记录时间',actor:'核验员工',status:'结果',reference:'机构原件依据',
          stamp_reviewer:'盖章确认人',stamp_confirmed_at:'盖章确认时间'}}
        rows={history.map(entry=>({...entry,created_at:dateTime(entry.created_at),
          stamp_confirmed_at:entry.stamp_confirmed_at?dateTime(entry.stamp_confirmed_at):'—',status:
          entry.stamp_confirmed||entry.version===comparison?.version&&confirmed?'已核实仅加盖章':statuses[entry.status]}))}/>
    </details>}
  </>;
}

export default function ReportPdfComparison({path,data,onResult,onReload,disabled,onBusy}) {
  const label=useId(),active=useRef(null),fileInput=useRef(null);
  const [operation,setOperation]=useState(''),[error,setError]=useState(null),[qr,setQr]=useState(null);
  const [file,setFile]=useState(null),[reference,setReference]=useState(''),[confirmed,setConfirmed]=useState(false);
  const [reason,setReason]=useState('');
  const [stampChecked,setStampChecked]=useState(false);
  const [conflict,setConflict]=useState(false);
  const {automatic,comparison}=data;
  const noQr=automatic?.status==='NO_CODE';
  const compared=comparison?.status==='IDENTICAL'||comparison?.status==='DIFFERENT';
  const stampCandidate=comparison?.stamp_candidate===true&&!comparison.stamp_confirmed&&
    comparison.status==='DIFFERENT'&&comparison.detail_complete!==false;
  const canStamp=stampCandidate&&comparison.has_original&&!!comparison.official_sha&&
    comparison.version===data.comparison_version&&!!comparison.stamp_pages?.length;
  const busy=disabled||!!operation||conflict;
  const canCompare=!!file&&!!reference.trim()&&confirmed;

  useEffect(()=>()=>active.current?.abort(),[]);
  useEffect(()=>{setStampChecked(false)},[comparison?.version,comparison?.official_sha,disabled]);

  function selectFile(event) {
    if(active.current)return;
    const next=event.target.files?.[0];
    setFile(null);
    setConfirmed(false);
    setError(null);
    if(!next)return;
    if(!/\.pdf$/i.test(next.name)||!next.size||next.size>20*1024*1024){
      setError('请选择 20 MB 以内的 PDF 文件。');
      event.target.value='';
      return;
    }
    setFile(next);
  }

  async function run(kind,value) {
    if(busy||active.current||!data.report.sha)return;
    if(kind==='confirm-stamp'&&(!stampChecked||!canStamp))return;
    const request=new AbortController();
    active.current=request;
    setError(null);
    setOperation(kind);
    onBusy(true);
    try {
      if(kind==='qr'){
        setQr(null);
        const response=await api(path+'/qr',{sha:data.report.sha},request.signal);
        if(!request.signal.aborted)setQr(response);
        return;
      }
      const body={sha:data.report.sha,version:data.comparison_version};
      if(kind==='confirm-stamp'){
        body.official_sha=comparison.official_sha;
        body.confirmed=true;
      }else if(kind==='compare'){
        body.reference=reference.trim();
        body.official_pdf=file;
      }else if(kind==='unavailable'){
        body.reason=reason.trim();
      }
      if(request.signal.aborted)return;
      const action=kind==='unavailable'?'compare':kind;
      const result=await api(path+'/'+action,body,request.signal);
      if(request.signal.aborted)return;
      setStampChecked(false);
      setConfirmed(false);
      onResult(result);
      if(kind==='compare'){
        setFile(null);
        setReference('');
        setConfirmed(false);
        if(fileInput.current)fileInput.current.value='';
      }else if(kind==='unavailable'){
        setReason('');
        if(value)value.open=false;
      }
    }catch(cause){
      if(!request.signal.aborted){
        setStampChecked(false);
        setError(safeMessage(cause.message));
        if(cause.status===409)setConflict(true);
        if(kind==='compare'&&(cause.status===400||cause.status===503))onReload();
      }
    }finally{
      active.current=null;
      if(!request.signal.aborted){setOperation('');onBusy(false);}
    }
  }
  return <section className="pdf-comparison" aria-labelledby={label}>
    <div className="pdf-scan-panel">
      <div className="toolbar">
        <button type="button" disabled={busy} onClick={()=>run('automatic')}>
          {operation==='automatic'?'正在向机构查询…':'一键扫码验真'}</button>
        {automatic?.can_open&&!conflict&&<a href={path+'/official'} target="_blank" rel="noreferrer noopener">打开报告扫码页</a>}
      </div>
      <p className="hint">系统直接打开二维码对应的页面，在本地比对在线预览和供应商报告。需要人工核验时，华测请选「报告预览 / Preview」。仅显示「已完成」还不能确认报告内容一致。</p>
      {automatic&&<div role="status">
        <strong>最近一次扫码　{automatic.issuer&&automatic.issuer+' · '}{noQr&&compared?'未识别到可用二维码':automaticLabels[automatic.status]||'待核对'}</strong>
        {automatic.checked_at&&<span>　{dateTime(automatic.checked_at)}</span>}
        {noQr?<p>{compared?'请以下方已有的机构原件比对结果为准。':
          noCode.note+'请通过检测机构官网或书面回执核实报告编号和样品信息。'}</p>:
          <p>{safeMessage(automatic.message)}</p>}
      </div>}
      <ErrorText error={error}/>
      {conflict&&<button type="button" className="quiet" disabled={disabled||!!operation} onClick={()=>{
        setConfirmed(false);setConflict(false);setError(null);onReload();
      }}>重新读取比对状态</button>}
    </div>
    {(!automatic?.status?.startsWith('PREVIEW_')||comparison)&&<>
      <h4 id={label}>最近一次机构原件比对</h4>
      <ComparisonResult comparison={comparison} history={data.comparison_history} path={path}/>
    </>}
    {stampCandidate&&<div className="pdf-stamp-check">
      <strong>疑似仅加盖章，请复核{comparison.stamp_pages?.length?'第 '+comparison.stamp_pages.join('、')+' 页':''}</strong>
      {canStamp?<><p>印章可与部分文字重叠。请逐页对照两份报告，若原文无法辨认或内容有差异，请保留差异提示。</p>
        <label className="check"><input type="checkbox" checked={stampChecked} disabled={busy} onChange={e=>setStampChecked(e.target.checked)}/>
          我已核对两份报告，确认仅加盖供应商印章，原文可辨认，正文、样品、检测数据和结论均未改变。</label>
        <button type="button" disabled={busy||!stampChecked} onClick={()=>run('confirm-stamp')}>
          {operation==='confirm-stamp'?'正在保存确认…':'确认仅加盖章'}</button></>:
        <p>请取得可核对的机构原件并完成完整比对后再确认。</p>}
    </div>}
    <div className="pdf-comparison-qr">
      <button type="button" className="quiet" disabled={busy} onClick={()=>run('qr')}>
        {operation==='qr'?'正在读取二维码…':'读取供应商报告二维码'}
      </button>
      {qr&&<div role="status">
        {qr.codes?.length>0?<ul aria-label="识别到的二维码来源">{qr.codes.map((item,index)=><li key={index}>
          第 {item.page} 页 · {item.host||'非网站二维码'}{item.scheme==='http'?' · HTTP 地址':''}
        </li>)}</ul>:<p className="hint">未读到可用的二维码。可以使用机构官方入口查询。</p>}
        {qr.warning&&<p className="hint">{qr.warning}</p>}
      </div>}
    </div>
    <form className="admin-form" onSubmit={event=>{event.preventDefault();if(canCompare)run('compare');}}>
      <fieldset disabled={busy}><legend>提交机构原件比对</legend>
        <p className="hint">两份文件均由工作台本地逐字节核对。原件和结果仅供员工核验，系统保存来源、文件指纹及差异。</p>
        <label>机构原件 PDF<input type="file" accept="application/pdf,.pdf" ref={fileInput} onChange={selectFile} required/></label>
        <Field label="机构原件编号或回执" maxLength={200} required value={reference} onChange={setReference}/>
        <label className="check"><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)} required/>
          我已确认文件来自报告出具机构，并核对了对应的报告版本</label>
      </fieldset>
      <div><button type="submit" disabled={busy||!canCompare}>{operation==='compare'?'正在比对…':'比对并保存结果'}</button></div>
    </form>
    <details>
      <summary>登记未获取机构原件</summary>
      <form className="admin-form" onSubmit={event=>{
        event.preventDefault();
        if(reason.trim())run('unavailable',event.currentTarget.parentElement);
      }}>
        <label>未获取原因<textarea value={reason} maxLength={300} rows={2} required disabled={busy}
          onChange={event=>setReason(event.target.value)} placeholder="填写未找到二维码、需要机构授权等原因"/></label>
        <div><button type="submit" className="quiet" disabled={busy||!reason.trim()}>
          {operation==='unavailable'?'正在保存…':'保存未获取记录'}
        </button></div>
      </form>
    </details>
  </section>;
}
