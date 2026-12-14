import React,{useEffect,useRef,useState} from 'react';
import {api,localMinute} from './domain';
import {Btn,ErrorText,Field,Table} from './ui';

const endpoint='/api/erp-console/pending-review';
const dateInShanghai=offset=>new Date(Date.now()+8*3600000+offset*86400000).toISOString().slice(0,10);

export default function ErpPendingReview(){
  const [range,setRange]=useState(()=>({from:dateInShanghai(-6),to:dateInShanghai(0)}));
  const [result,setResult]=useState(null),[busy,setBusy]=useState(''),[error,setError]=useState(null);
  const active=useRef(null);
  useEffect(()=>()=>active.current?.abort(),[]);
  function change(key,value){
    active.current?.abort();
    setBusy('');setError(null);setResult(null);
    setRange(current=>({...current,[key]:value}));
  }
  async function check(event){
    event.preventDefault();
    const controller=new AbortController();active.current=controller;
    setBusy('review');setError(null);setResult(null);
    try{
      const data=await api(endpoint+'?'+new URLSearchParams(range),undefined,controller.signal);
      if(!controller.signal.aborted)setResult(data);
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(!controller.signal.aborted)setBusy('');}
  }
  async function download(){
    const controller=new AbortController();active.current=controller;setBusy('csv');setError(null);
    try{
      const params=new URLSearchParams({from:result.from,to:result.to,snapshot:result.snapshot});
      const response=await fetch(endpoint+'.csv?'+params,{signal:controller.signal});
      if(!response.ok||!response.headers.get('Content-Type')?.includes('text/csv')){
        const info=await response.json().catch(()=>({}));
        throw new Error(info.error||'下载未完成，请重新复核后下载。');
      }
      const blob=await response.blob(),url=URL.createObjectURL(blob);
      const link=document.createElement('a');link.href=url;link.download='ERP待匹配复核_'+result.from+'_'+result.to+'.csv';
      document.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(!controller.signal.aborted)setBusy('');}
  }
  const categories=result?.categories||[];
  const lines=(result?.current||[]).flatMap(group=>categories.filter(c=>group.counts[c.key])
    .map(c=>({kind:group.kind,status:c.label,count:group.counts[c.key],help:c.help})));
  return <details className="panel">
    <summary>待匹配复核</summary>
    <p>按 ERP 收件日期查找待匹配记录，对照当前物料、供货关系和 BOM 档案，确认还缺什么。</p>
    <form className="toolbar monitor-filters" onSubmit={check}>
      <Field label="接收日期从" type="date" value={range.from} max={range.to} onChange={v=>change('from',v)} required/>
      <Field label="至" type="date" value={range.to} min={range.from} max={dateInShanghai(0)} onChange={v=>change('to',v)} required/>
      <button disabled={Boolean(busy)}>{busy==='review'?'正在核对…':'核对当前主档'}</button>
    </form>
    <ErrorText error={error}/>
    {result&&<>
      <p role="status">复核时间 {localMinute(result.as_of)}。区间内有 {result.batch_count} 个批次的回执仍有待匹配记录，共 {result.pending_count} 行。</p>
      {result.pending_count>0&&<>
        <Table rows={lines} cols={['kind','status','count','help']} headerFilters={false}
          columnLabels={{kind:'接口',status:'当前判断',count:'报文行数',help:'下一步'}}/>
        {result.repeated_source_groups>0&&<p>有 {result.repeated_source_rows} 行指向 {result.repeated_source_groups} 个重复的供货来源。请核对这些行的启停顺序。</p>}
        {result.repeated_source_keys>0&&<p>原报文共有 {result.repeated_source_keys} 组料号、供应商、厂家和型号标识重复出现，可在清单中核对各组行数。</p>}
        <details><summary>查看归档回执记录的原因</summary>
          <ul>{categories.filter(c=>result.recorded[c.key]).map(c=><li key={c.key}>{c.label} · {result.recorded[c.key]} 行</li>)}</ul>
          <p>如原批次曾重新处理，此处显示该批次最近保存的回执。</p>
        </details>
        <Btn quiet disabled={Boolean(busy)} onClick={download}>{busy==='csv'?'正在下载…':'下载逐行核对清单（CSV）'}</Btn>
      </>}
    </>}
  </details>;
}
