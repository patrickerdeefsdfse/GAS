import React,{useEffect,useRef,useState} from 'react';
import {api} from './domain';
import {ErrorText,Field,Table,useApp} from './ui';
import ReportPdfComparison from './ReportPdfComparison';

const states={PENDING:'待核验',MATCH:'与出具方记录一致',MISMATCH:'与出具方记录不一致',UNCONFIRMED:'暂无法核实'};
const sources={agency_portal:'机构官方查询',issuer_reply:'出具方书面回复'};

export function useEvidenceCheck() {
  const [id,setId]=useState(null);
  const trigger=useRef(null);
  return {id,openCheck(report){trigger.current=document.activeElement;setId(report.id);},
    closeCheck(){setId(null);trigger.current?.focus();}};
}

function officialUrl(value){
  try {
    const url=new URL(value);
    return url.protocol==='https:'&&!url.username&&!url.password?url.href:null;
  } catch {return null;}
}

export function EvidenceAuthenticity({id,close}) {
  const {data}=useApp();
  return data.user.role==='reviewer'?<Verification key={id} id={id} close={close}/>:null;
}

function Verification({id,close}) {
  const path='/api/evidence/'+id+'/authenticity';
  const heading=useRef(null),saveRequest=useRef(null);
  const [data,setData]=useState(null),[error,setError]=useState(''),[saved,setSaved]=useState('');
  const [reload,setReload]=useState(0),[busy,setBusy]=useState(false);
  const [loadedVersion,setLoadedVersion]=useState(-1);
  const [comparing,setComparing]=useState(false);
  const [status,setStatus]=useState(''),[source,setSource]=useState('agency_portal');
  const [reference,setReference]=useState(''),[note,setNote]=useState(''),[checked,setChecked]=useState(false);
  const decisive=status==='MATCH'||status==='MISMATCH';
  const explain=status==='MISMATCH'||status==='UNCONFIRMED';
  const canSave=!!status&&(!decisive||checked&&!!reference.trim())&&(!explain||!!note.trim());
  const editing=busy||comparing;
  const fresh=loadedVersion===reload;
  function reloadHistory() {
    setChecked(false);
    setSaved('');
    setReload(value=>value+1);
  }
  function updateComparison(result) {
    setChecked(false);setSaved('');setError('');setData(result);
  }
  useEffect(()=>{
    heading.current?.focus();
    return ()=>saveRequest.current?.abort();
  },[]);
  useEffect(()=>{
    const request=new AbortController();
    setError('');
    api(path,undefined,request.signal).then(value=>{
      if(!request.signal.aborted){
        setData(value);
        setLoadedVersion(reload);
      }
    })
      .catch(e=>{if(!request.signal.aborted)setError(e.message);});
    return ()=>request.abort();
  },[path,reload]);
  async function record(e) {
    e.preventDefault();
    if(!fresh||comparing||saveRequest.current||!data?.report?.sha||!canSave)return;
    const request=new AbortController();saveRequest.current=request;
    setBusy(true);setSaved('');setError('');
    try {
      const result=await api(path,{sha:data.report.sha,version:data.version,status,source,reference:reference.trim(),note:note.trim()},request.signal);
      if(request.signal.aborted)return;
      setData(result);setSaved('核验记录已保存。');setStatus('');setReference('');setNote('');setChecked(false);
    } catch(e){if(!request.signal.aborted)setError(e.message);}
    finally{saveRequest.current=null;if(!request.signal.aborted)setBusy(false);}
  }
  const history=(data?.history||[]).map(entry=>({...entry,status:states[entry.status],source:sources[entry.source]}));
  const portals=(data?.portals||[]).map(p=>({...p,url:officialUrl(p.url)})).filter(p=>p.url);
  return <section className="review-advice" aria-label="报告真伪核验">
    <div className="toolbar"><h3 tabIndex={-1} ref={heading}>报告真伪核验</h3><button type="button" data-close-verification className="quiet" disabled={editing} onClick={close}>关闭核验</button></div>
    {saved&&<p className="good" role="status">{saved}</p>}
    <ErrorText error={error}/>
    {error&&<button type="button" className="quiet" disabled={editing} onClick={reloadHistory}>重新读取核验历史</button>}
    {!fresh&&!error&&<p role="status">正在读取核验记录…</p>}
    {data&&<>
      <p><strong>{data.report.number}</strong> · {data.report.lab||'出具方待确认'}</p>
      <p role="status"><strong>第三方验真结果　{data.verification_result?.label}</strong>　{data.verification_result?.note}</p>
      {data.history?.length>0&&<p>最近一次人工登记　{states[data.history[0].status]}</p>}
      {!!data.verification_result?.pending?.length&&<ul>{data.verification_result.pending.map(file=>
        <li key={file.official_sha}>待比对机构件 · {file.reference} · 指纹 {file.official_sha.slice(0,12)}</li>)}</ul>}
      <p><a href={'/api/evidence/'+id+'?inline=1'} target="_blank" rel="noopener noreferrer">打开供应商原件</a></p>
      {['TEST','ROHS','HALOGEN','REACH'].includes(data.report.kind)&&<ReportPdfComparison key={data.report.sha} path={path} data={data} onResult={updateComparison}
        onReload={reloadHistory} disabled={busy||!fresh} onBusy={setComparing}/>}
      <h4>人工核验</h4>
      <p className="hint">可在出具方官方渠道查询报告编号，核对样品、签发日期和报告内容。</p>
      {portals.length>0?<ul>{portals.map(p=><li key={p.url}><a href={p.url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{p.label}</a>{p.hint&&' · '+p.hint}</li>)}</ul>:
        <p className="gap-note">本份报告暂无已配置的机构入口。可通过出具方官方渠道取得书面回复后登记。</p>}
      <form onSubmit={record} className="admin-form">
        <fieldset disabled={editing||!fresh}><legend>登记本次人工核验</legend>
          <Field label="核验渠道" options={Object.entries(sources)} value={source} onChange={setSource}/>
          <Field label="本次核验结果" options={[['','请选择结果'],...Object.entries(states).filter(([v])=>v!=='PENDING')]} required value={status} onChange={v=>{setStatus(v);setChecked(false);}}/>
          <Field label="查询回执或书面回复编号" maxLength={200} required={decisive} value={reference} onChange={setReference}/>
          <label>核验说明<textarea rows={3} maxLength={600} required={explain} value={note} onChange={e=>setNote(e.target.value)} placeholder="记录对应的样品、差异或暂时无法核实的原因"/></label>
          {decisive&&<label className="check"><input type="checkbox" checked={checked} onChange={e=>setChecked(e.target.checked)} required/>已对照出具方记录核对报告编号、样品和签发日期</label>}
        </fieldset>
        <button disabled={editing||!fresh||!canSave}>{busy?'正在保存…':'保存核验记录'}</button>
      </form>
      <h4>核验历史</h4>
      <Table label="报告核验历史" rows={history} cols={['created_at','actor','source','status','reference','note']}
        columnLabels={{created_at:'记录时间',source:'核验渠道',status:'核验结果',reference:'回执或回复编号',note:'核验说明'}} empty="本份原件暂无人工核验记录。"/>
    </>}
  </section>;
}
