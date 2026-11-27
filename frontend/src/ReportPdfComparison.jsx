import React,{useEffect,useId,useRef,useState} from 'react';
import {api,localMinute as dateTime} from './domain';
import {encodeReport} from './SupplierReportDraft';
import {ErrorText,Field,Table} from './ui';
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

function ComparisonResult({comparison,history}) {
  const status=comparison?.status;
  const differences=(comparison?.differences||[]).map(item=>({...item,
    page:item.page?('第 '+item.page+' 页'):'整份报告',
    kind:differenceLabels[item.kind]||item.kind
  }));
  const pageCount=comparison?.page_count;
  return <>
    <p className={'pdf-comparison-result '+(status==='IDENTICAL'?'good':status==='DIFFERENT'?'gap-note':'hint')} role="status">
      <strong>{statuses[status]||'尚无已完成的比对'}</strong>
      {' '}{comparison?.summary||(!comparison?'可上传从检测机构取得的 PDF 原件进行比对。':'')}
    </p>
    {comparison&&<dl className="pdf-comparison-facts">
      {comparison.reference&&<><dt>机构原件依据</dt><dd>{comparison.reference}</dd></>}
      {pageCount&&<><dt>页数</dt><dd>机构 {pageCount.official} 页 · 供应商 {pageCount.submitted} 页</dd></>}
      {comparison.official_sha&&<><dt>机构原件文件指纹</dt><dd><code>{comparison.official_sha}</code></dd></>}
      {comparison.created_at&&<><dt>核对时间</dt><dd>{dateTime(comparison.created_at)} · {comparison.actor}</dd></>}
    </dl>}
    {differences.length>0&&<div className="pdf-comparison-differences">
      <Table rows={differences} cols={Object.keys(differenceColumns)} mobileColumns={Object.keys(differenceColumns)}
        label="逐页差异明细" columnLabels={differenceColumns}/>
    </div>}
    {comparison?.detail_complete===false&&<p className="gap-note">逐页明细尚未全部核对，请从原件确认部分页面。</p>}
    {history?.length>1&&<details>
      <summary>自动比对历史</summary>
      <Table label="自动比对历史记录" cols={['created_at','actor','status','reference']}
        mobileColumns={['created_at','actor','status','reference']}
        columnLabels={{created_at:'记录时间',actor:'核验员工',status:'结果',reference:'机构原件依据'}}
        rows={history.map(entry=>({...entry,created_at:dateTime(entry.created_at),status:statuses[entry.status]}))}/>
    </details>}
  </>;
}

export default function ReportPdfComparison({path,data,onResult,onReload,disabled,onBusy}) {
  const label=useId(),active=useRef(null),fileInput=useRef(null);
  const [operation,setOperation]=useState(''),[error,setError]=useState(null),[qr,setQr]=useState(null);
  const [file,setFile]=useState(null),[reference,setReference]=useState(''),[confirmed,setConfirmed]=useState(false);
  const [reason,setReason]=useState('');
  const busy=disabled||!!operation;
  const canCompare=!!file&&!!reference.trim()&&confirmed;

  useEffect(()=>()=>active.current?.abort(),[]);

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
    if(disabled||active.current||!data.report.sha)return;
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
      if(kind==='compare'){
        body.reference=reference.trim();
        body.official_pdf=await encodeReport(file);
      }else{
        body.reason=reason.trim();
      }
      if(request.signal.aborted)return;
      const result=await api(path+'/compare',body,request.signal);
      if(request.signal.aborted)return;
      onResult(result);
      if(kind==='compare'){
        setFile(null);
        setReference('');
        setConfirmed(false);
        if(fileInput.current)fileInput.current.value='';
      }else{
        setReason('');
        if(value)value.open=false;
      }
    }catch(cause){
      if(!request.signal.aborted){
        setError(cause);
        if(kind==='compare'&&(cause.status===400||cause.status===503))onReload();
      }
    }finally{
      active.current=null;
      if(!request.signal.aborted){setOperation('');onBusy(false);}
    }
  }
  return <section className="pdf-comparison" aria-labelledby={label}>
    <h4 id={label}>机构原件自动比对</h4>
    <ComparisonResult comparison={data.comparison} history={data.comparison_history}/>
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
    <ErrorText error={error}/>
    {error?.status===409&&<button type="button" className="quiet" disabled={busy} onClick={()=>{
      setConfirmed(false);
      setError(null);
      onReload();
    }}>重新读取比对状态</button>}
  </section>;
}
