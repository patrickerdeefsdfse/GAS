import {receiptNote} from './erpDisplay.js';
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
    active.current?.abort();active.current=null;
    setBusy('');setError(null);setResult(null);
    setRange(current=>({...current,[key]:value}));
  }
  async function check(event){
    event.preventDefault();
    if(active.current)return;
    const controller=new AbortController();active.current=controller;
    setBusy('review');setError(null);setResult(null);
    try{
      const data=await api(endpoint+'?'+new URLSearchParams({...range,refresh:'1'}),undefined,controller.signal);
      if(!controller.signal.aborted)setResult(data);
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(active.current===controller){active.current=null;setBusy('');}}
  }
  async function download(view){
    if(active.current)return;
    const controller=new AbortController();active.current=controller;setBusy(view);setError(null);
    try{
      const params=new URLSearchParams({from:result.from,to:result.to,snapshot:result.snapshot,view});
      const response=await fetch(endpoint+'.csv?'+params,{signal:controller.signal});
      if(!response.ok||!response.headers.get('Content-Type')?.includes('text/csv')){
        const info=await response.json().catch(()=>({}));
        throw new Error(info.error||'下载未完成，请重新复核后下载。');
      }
      const blob=await response.blob();
      if(controller.signal.aborted)return;
      const url=URL.createObjectURL(blob);
      const link=document.createElement('a');link.href=url;
      link.download=(view==='gaps'?'ERP缺口汇总_':'ERP待匹配复核_')+result.from+'_'+result.to+'.csv';
      document.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(active.current===controller){active.current=null;setBusy('');}}
  }
  const categories=result?.categories||[];
  const gaps=result?.gaps;
  const lines=(result?.current||[]).flatMap(group=>categories.filter(c=>group.counts[c.key])
    .map(c=>({kind:group.kind,status:c.label,count:group.counts[c.key],help:receiptNote(c.help)})));
  return <details className="panel">
    <summary>待匹配复核</summary>
    <p>按接收日期查询接口待匹配报文，最多 31 天。点击「核对当前主档」只查询资料，不会下发认证。</p>
    <form className="toolbar monitor-filters" onSubmit={check}>
      <Field label="接收日期从" type="date" value={range.from} max={range.to} onChange={v=>change('from',v)} required/>
      <Field label="至" type="date" value={range.to} min={range.from} max={dateInShanghai(0)} onChange={v=>change('to',v)} required/>
      <button disabled={Boolean(busy)}>{busy==='review'?'正在核对…':'核对当前主档'}</button>
    </form>
    <ErrorText error={error}/>
    {result&&<>
      <p role="status">复核时间 {localMinute(result.as_of)}。当前仍需核对 <strong>{result.pending_count} 行</strong>，其中 {gaps?.rows||0} 行缺少资料或对应关系。</p>
      <p className="hint">原回执共 {result.archived_count} 行，后续已补齐 {result.resolved_count} 行，已被新报文替代 {result.replaced_count} 行。再次核对可刷新结果。</p>
      {result.archived_count>0&&<>
        {lines.some(row=>row.kind.toLowerCase()==='syncflow')&&<p className="hint">请到「接口收件箱 → 查看逐行回执」核对认证申请的自动复核进度。仅启用后收到的自动申请（TYPE=1）参与定时复核，历史积压和人工申请（TYPE=0）不自动补发。</p>}
        {gaps?.total>0&&<>
          <h3>需补齐或核实 {gaps.total} 项，涉及 {gaps.rows} 行</h3>
          <p>{categories.filter(c=>gaps.counts[c.key]).map(c=>c.label+' '+gaps.counts[c.key]+' 项').join(' · ')}</p>
          <p className="hint">每行只统计首个缺口，同一标识按原因合并。供货关系分别核对料号、供应商、厂家、型号及源 ID。补齐后仍需复核下一层依赖。</p>
        </>}
        <div className="actions">
          {gaps?.total>0&&<Btn disabled={Boolean(busy)} onClick={()=>download('gaps')}>
            {busy==='gaps'?'正在下载…':'下载去重缺口清单（CSV）'}</Btn>}
          <Btn quiet disabled={Boolean(busy)} onClick={()=>download('details')}>
            {busy==='details'?'正在下载…':'下载逐行核对清单（CSV）'}</Btn>
        </div>
        {gaps?.total>0&&<details>
          <summary>按影响行数查看缺口（前 {gaps.top.length} 项）</summary>
          <Table rows={gaps.top} cols={['status','identifier','count','raw_supplier','maker','model_id','model','part_id','maker_id']} headerFilters={false}
            columnLabels={{status:'当前缺口',identifier:'需核对的标识',raw_supplier:'供应商标识',maker:'厂家编码',model_id:'型号 ID',
              model:'厂家型号',part_id:'料号源 ID',maker_id:'厂家源 ID',count:'影响行数'}}/>
        </details>}
        <Table rows={lines} cols={['kind','status','count','help']} headerFilters={false}
          columnLabels={{kind:'接口',status:'当前判断',count:'报文行数',help:'下一步'}}/>
        {result.repeated_source_groups>0&&<p>有 {result.repeated_source_rows} 行指向 {result.repeated_source_groups} 个重复的供货来源。请核对这些行的启停顺序。</p>}
        {result.repeated_source_keys>0&&<p>原报文共有 {result.repeated_source_keys} 组料号、供应商、厂家和型号标识重复出现，可在清单中核对各组行数。</p>}
        <details><summary>查看归档回执记录的原因</summary>
          <ul>{categories.filter(c=>result.recorded[c.key]).map(c=><li key={c.key}>{c.label} · {result.recorded[c.key]} 行</li>)}</ul>
          <p>如原批次曾重新处理，此处显示该批次最近保存的回执。</p>
        </details>
      </>}
    </>}
  </details>;
}
