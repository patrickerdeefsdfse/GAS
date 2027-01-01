import React,{useId,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {api} from './domain';
import {openDialog,closeDialog} from './dialogCompat';
import './employee-downloads.css';

function sizeText(size){
  if(!Number.isFinite(size)||size<0)return '';
  if(size<1024)return size+' B';
  return size<1048576?Math.ceil(size/1024)+' KB':(size/1048576).toFixed(1)+' MB';
}

function validFile(file){
  if(!file?.name||typeof file.url!=='string')return false;
  try{
    const url=new URL(file.url,location.href);
    return url.origin===location.origin&&/^\/api\/(employee-downloads|minerals\/files)\//.test(url.pathname);
  }catch{return false;}
}

// Each file must travel through the normal employee gateway as its own attachment.
// A browser may block a batch even after calling click(), so keep each link available.
export default function EmployeeDownloads({files,lease,warnings,warningText='资料有缺项，请查阅明细表中的「资料提示」。',
  title='下载资料',permanent=false,onClose}){
  const heading=useId(),dialog=useRef(null),timer=useRef(null),started=useRef(false);
  const expiry=useRef(null),deadline=useRef(Infinity),renewAt=useRef(Infinity),request=useRef(null);
  const [sent,setSent]=useState(0),[running,setRunning]=useState(false),[expired,setExpired]=useState(false);
  const [error,setError]=useState('');
  const links=useMemo(()=>{
    if(!Array.isArray(files)||!files.length||!files.every(validFile))return null;
    return files.map(({url,name,size},i)=><li key={i}>
      <a href={url} download={name}>{name}</a><span>{sizeText(size)}</span>
    </li>);
  },[files]);
  const count=links?.length||0;
  function stop(){
    clearTimeout(timer.current);
    request.current?.abort();
    setRunning(false);
  }
  function expire(){
    stop();
    setExpired(true);
  }
  function schedule(nextLease){
    clearTimeout(expiry.current);
    const ms=(nextLease?.seconds??1800)*1000;
    deadline.current=Date.now()+ms;
    renewAt.current=/^[a-f0-9]{32}$/.test(nextLease?.batch)?Date.now()+ms/2:Infinity;
    expiry.current=setTimeout(expire,ms);
  }
  function start(){
    const anchors=dialog.current.querySelectorAll('a[download]');
    let index=sent===anchors.length?0:sent;
    async function next(){
      if(Date.now()>=deadline.current)return expire();
      // Renew only in the active loop. Closing or pausing cancels in-flight
      // renewals, and a failed renewal never advances the resume position.
      if(Date.now()>=renewAt.current){
        const controller=new AbortController();
        request.current=controller;
        try{
          const result=await api('/api/employee-downloads/'+lease.batch+'/renew',{},controller.signal);
          if(controller.signal.aborted)return;
          if(!Number.isFinite(result?.lease?.seconds)||result.lease.seconds<=0)return expire();
          schedule(result.lease);
        }catch(e){
          if(controller.signal.aborted)return;
          if([401,403,404].includes(e.status))return expire();
          stop();
          setError('下载链接续期失败，已暂停。请检查网络后点击「继续下载」。');
          return;
        }finally{
          if(request.current===controller)request.current=null;
        }
      }
      anchors[index++].click();
      setSent(index);
      if(index<anchors.length)timer.current=setTimeout(next,750);
      else setRunning(false);
    }
    setError('');
    setRunning(true);
    next();
  }
  useLayoutEffect(()=>{
    const node=dialog.current;
    openDialog(node);
    if(count===1&&!started.current){
      started.current=true;
      node.querySelector('a[download]').click();
      setSent(1);
    }
    if(!permanent)schedule(lease);
    return ()=>{clearTimeout(timer.current);clearTimeout(expiry.current);request.current?.abort();closeDialog(node);};
  },[count,permanent,lease?.batch,lease?.seconds]);

  return createPortal(<dialog className="employee-downloads" ref={dialog} aria-labelledby={heading}
    onCancel={e=>{e.preventDefault();onClose();}}>
    <div className="dialog-head"><h2 id={heading}>{title}</h2>
      <button type="button" className="quiet" onClick={onClose}>关闭</button>
    </div>
    {expired||!count?<p role="alert">{expired?'下载链接已过期，请重新导出。':'未获取有效的文件清单，请重试。'}</p>:<>
      <div className="employee-download-actions">
        {count>1&&<button type="button" className={running?'quiet':''} onClick={running?stop:start}>
          {running?'停止后续下载':sent===count?'重新全部下载':sent?'继续下载':'全部下载'}</button>}
        <span role="status">{sent?'已发起 '+sent+' / '+count+' 个下载':'共 '+count+' 个文件'}</span>
      </div>
      {error&&<p className="employee-download-warning" role="alert">{error}</p>}
      <p className="hint">{count>1?'请允许浏览器下载多个文件，并在下载记录中确认结果。如有遗漏，可点击文件名单独下载。':'若未开始下载，请点击文件名。'}
        {!permanent&&(lease?.batch?'链接初始有效期为 30 分钟，批量下载时按需自动续期，暂停后不再续期。':'链接 30 分钟内有效。')}</p>
      {warnings>0&&<p className="employee-download-warning">{warningText}</p>}
      <ol>{links}</ol>
    </>}
  </dialog>,document.body);
}
