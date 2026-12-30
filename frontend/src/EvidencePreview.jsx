import React,{useEffect,useState} from 'react';
import {api} from './domain';
import './evidence-preview.css';

function requestedPage(){
  const n=new URLSearchParams(location.hash.slice(1)).get('page');
  return /^[1-9]\d{0,2}$/.test(n)?Number(n):1;
}

export default function EvidencePreview({id,language}){
  const en=language==='en';
  const text=(zh,english)=>en?english:zh;
  const [attempt,retry]=useState(0);
  const [page,go]=useState(requestedPage);
  const [info,describe]=useState(null);
  const [error,fail]=useState('');
  const [status,setStatus]=useState('loading');
  const [zoom,setZoom]=useState(false);
  const url='/api/evidence/'+id;
  const sha=info?'&sha='+encodeURIComponent(info.sha):'';
  const title=text('报告预览','Report preview');
  useEffect(()=>{
    document.title=info?.filename||title;
  },[title,info]);
  useEffect(()=>{
    function reload(event){if(event.persisted)location.reload();}
    window.addEventListener('pageshow',reload);
    return ()=>window.removeEventListener('pageshow',reload);
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    api(url+'?preview=info',undefined,controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      describe(result);
      if(page>result.pages)go(1);
    }).catch(e=>{
      if(!controller.signal.aborted)fail(en?'Unable to preview this report. Check access or download the original.':e.message);
    });
    return ()=>controller.abort();
  },[url,attempt,en]);
  function navigate(n){
    if(!Number.isInteger(n)||n<1||n>info.pages||page===n)return;
    setStatus('loading');
    go(n);
    history.replaceState(null,'','#page='+n);
    window.scrollTo(0,0);
  }
  function again(){
    fail('');setStatus('loading');
    if(!info)retry(attempt+1);
  }
  const loading=!error&&status==='loading';
  const label=text('第 '+page+' 页，共 '+info?.pages+' 页','Page '+page+' of '+info?.pages);
  return <main className="evidence-preview">
    <header>
      <h1>{info?.filename||title}</h1>
      <a href={url+(info?'?sha='+encodeURIComponent(info.sha):'')} download>{text('下载原件','Download original')}</a>
      <a href={url+'?inline=1&native=1'+sha+'#page='+page} target="_blank" rel="noopener noreferrer">{text('用浏览器打开 PDF','Open PDF in browser')}</a>
    </header>
    {info&&<form onSubmit={e=>{e.preventDefault();navigate(Number(e.currentTarget.elements.jump.value));}}>
      <button type="button" disabled={page===1||loading} onClick={()=>navigate(page-1)}>{text('上一页','Previous')}</button>
      <span aria-live="polite">{label}</span>
      <button type="button" disabled={page===info.pages||loading} onClick={()=>navigate(page+1)}>{text('下一页','Next')}</button>
      <input key={page} name="jump" aria-label={text('页码','Page')} required type="number" min="1" max={info.pages} defaultValue={page}/>
      <button disabled={loading}>{text('跳转','Go')}</button>
      <button type="button" disabled={loading} aria-pressed={zoom} onClick={()=>setZoom(!zoom)}>{zoom?text('适应宽度','Fit width'):text('放大','Zoom in')}</button>
    </form>}
    {loading&&<p role="status">{text('正在生成本页预览…','Preparing this page…')}</p>}
    {(error||status==='failed')&&<div role="alert">
      <p>{error||text('本页暂时无法预览。请重试，或下载原件用 PDF 阅读器打开。若文件有访问限制，请联系出具方。','Unable to preview this page. Retry or download the original and open it in a PDF reader. Contact the issuer if access is restricted.')}</p>
      <button type="button" onClick={again}>{text('重试','Retry')}</button>
    </div>}
    {info&&status!=='failed'&&<div className="evidence-sheet">
      <img key={page} className={zoom?'enlarged':''} alt={label}
        src={url+'?preview=page&page='+page+sha}
        onLoad={()=>setStatus('ready')} onError={()=>setStatus('failed')}/>
    </div>}
  </main>;
}
