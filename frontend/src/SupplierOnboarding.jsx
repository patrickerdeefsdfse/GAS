import React,{useState,useEffect} from 'react';
import {api} from './domain';
import {ErrorText,Field,Table} from './ui';
import Pager from './Pager';

const filters=[['','全部'],['matched','已匹配'],['inactive','厂商已停用'],['missing','缺厂商主档'],
  ['mismatch','名称不符'],['excluded','不在正式范围'],['frozen','厂商已冻结'],
  ['email','邮箱需核对'],['attention','全部待核对项']];
const headings={source_row:'原表行号',code:'厂商代码',company:'名单中的厂商名称',state:'主档匹配',
  account_state:'现有账号',people:'联系人',emails:'邮箱',phones:'电话',review:'导入时提示'};

function Records(){
  const [term,setTerm]=useState(''),[state,setState]=useState(''),[page,setPage]=useState(1);
  const [response,setResponse]=useState(null),[retry,setRetry]=useState(0);
  const query=new URLSearchParams({q:term.trim(),state,page:String(page)}).toString();
  useEffect(()=>{
    const controller=new AbortController();
    const timer=setTimeout(async()=>{
      try{
        const result=await api('/api/admin/supplier-onboarding?'+query,undefined,controller.signal);
        if(!controller.signal.aborted)setResponse({query,result});
      }catch(error){if(!controller.signal.aborted)setResponse({query,error});}
    },200);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[query,retry]);
  const ready=response?.query===query;
  const result=ready&&response.result;
  return <>
    <p className="hint">仅供核对。此名单不会开通账号、发送邮件或更改找回密码的邮箱。多人信息按厂商汇总，姓名、电话与邮箱的排列顺序不代表对应关系。</p>
    <div className="toolbar">
      <Field label="搜索拟开通厂商" type="search" maxLength={100} placeholder="厂商代码或名称" value={term}
        onChange={v=>{setTerm(v);setPage(1);}}/>
      <Field label="名单筛选" value={state} options={filters} onChange={v=>{setState(v);setPage(1);}}/>
      <button type="button" className="quiet" onClick={()=>{setResponse(null);setRetry(n=>n+1);}}>重新核对主档</button>
    </div>
    {!ready&&<p role="status">正在核对厂商代码和名称…</p>}
    {ready&&<ErrorText error={response.error}/>}
    {result&&<>
      <p role="status">名单共 {result.size} 家，已匹配 {result.counts.matched||0} 家，主档需核对 {result.size-(result.counts.matched||0)} 家，邮箱需核对 {result.counts.email||0} 家。两类问题可能重叠。</p>
      <Table rows={result.rows} cols={Object.keys(headings)} columnLabels={headings} headerFilters={false}
        label="拟开通厂商核对结果" empty={result.size?'没有符合条件的厂商。':'暂无拟开通名单。'}
        renderCell={(key,r)=>['emails','phones','people'].includes(key)?
          <span className="onboarding-values">{r[key]?.split(/[；;、\r\n]+/).filter(Boolean).join('\n')||'—'}</span>:undefined}/>
      <Pager label="拟开通名单翻页" page={result.page} pages={result.pages} count={'筛选结果 '+result.total+' 家'} onChange={setPage}/>
    </>}
  </>;
}

export default function SupplierOnboarding(){
  const [visible,setVisible]=useState(false);
  return <details className="supplier-gaps onboarding-list" onToggle={e=>setVisible(e.currentTarget.open)}>
    <summary>拟开通供应商名单（仅核对）</summary>
    {visible&&<Records/>}
  </details>;
}
