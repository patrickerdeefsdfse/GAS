import React,{useId,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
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
export default function EmployeeDownloads({files,warnings,warningText='资料有缺项，请查阅明细表中的「资料提示」。',
  title='下载资料',permanent=false,onClose}){
  const heading=useId(),dialog=useRef(null),timer=useRef(null),started=useRef(false);
  const [sent,setSent]=useState(0),[running,setRunning]=useState(false),[expired,setExpired]=useState(false);
  const links=useMemo(()=>{
    if(!Array.isArray(files)||!files.length||!files.every(validFile))return null;
    return files.map(({url,name,size},i)=><li key={i}>
      <a href={url} download={name}>{name}</a><span>{sizeText(size)}</span>
    </li>);
  },[files]);
  const count=links?.length||0;
  function stop(){
    clearTimeout(timer.current);
    setRunning(false);
  }
  function start(){
    const anchors=dialog.current.querySelectorAll('a[download]');
    let index=0;
    function next(){
      anchors[index++].click();
      setSent(index);
      if(index<anchors.length)timer.current=setTimeout(next,750);
      else setRunning(false);
    }
    setRunning(true);
    next();
  }
  useLayoutEffect(()=>{
    const node=dialog.current;
    node.showModal();
    if(count===1&&!started.current){
      started.current=true;
      node.querySelector('a[download]').click();
      setSent(1);
    }
    const expiry=permanent?null:setTimeout(()=>{stop();setExpired(true);},30*60*1000);
    return ()=>{clearTimeout(timer.current);clearTimeout(expiry);node.close();};
  },[count,permanent]);

  return createPortal(<dialog className="employee-downloads" ref={dialog} aria-labelledby={heading}
    onCancel={e=>{e.preventDefault();onClose();}}>
    <div className="dialog-head"><h2 id={heading}>{title}</h2>
      <button type="button" className="quiet" onClick={onClose}>关闭</button>
    </div>
    {expired||!count?<p role="alert">{expired?'下载链接已过期，请重新导出。':'未获取有效的文件清单，请重试。'}</p>:<>
      <div className="employee-download-actions">
        {count>1&&<button type="button" className={running?'quiet':''} onClick={running?stop:start}>
          {running?'停止后续下载':'全部下载'}</button>}
        <span role="status">{sent?'已发起 '+sent+' / '+count+' 个下载':'共 '+count+' 个文件'}</span>
      </div>
      <p className="hint">{count>1?'如浏览器提示，请允许下载多个文件，也可逐个点击文件名。':'若未开始下载，请点击文件名。'}
        {!permanent&&'链接 30 分钟内有效。'}</p>
      {warnings>0&&<p className="employee-download-warning">{warningText}</p>}
      <ol>{links}</ol>
    </>}
  </dialog>,document.body);
}
