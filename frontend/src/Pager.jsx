import React,{useContext,useLayoutEffect,useRef,useState} from 'react';
import {SupplierLanguage} from './SupplierLanguage';

function Arrow({forward,edge}){
  return <svg viewBox="0 0 20 20" fill="none" width="17" height="17" aria-hidden="true">
    <g stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"
      transform={forward?'translate(20 0) scale(-1 1)':undefined}>
      <path d="M12.5 5l-5 5 5 5"/>{edge&&<path d="M4 5v10"/>}
    </g>
  </svg>;
}

function Jump({pages,en,disabled,go}){
  const [value,setValue]=useState('');
  const valid=/^[0-9]+$/.test(value)&&Number(value)>=1&&Number(value)<=pages;
  function jump(){if(valid){go(Number(value));setValue('');}}
  const label=en?'Go to page':'跳转到页码';
  return <div className="gpm-jump">
    {en?'Go to':'跳至'}
    <input type="text" inputMode="numeric" autoComplete="off" value={value} maxLength={10} disabled={disabled}
      aria-label={label} aria-invalid={value!==''&&!valid} placeholder={'1–'+pages} title={label+' (1–'+pages+')'}
      onChange={e=>setValue(e.target.value.trim())} onKeyDown={e=>{
        if(e.key==='Enter'){e.preventDefault();e.stopPropagation();jump();}
      }}/>
    <button type="button" disabled={disabled||!valid} onClick={jump}>{en?'Go':'跳转'}</button>
  </div>;
}

// All callers pass one-based pages. Keep the number of buttons bounded, even for large catalogs.
export default function Pager({page,pages,onChange,disabled=false,label,previousLabel,nextLabel,count}){
  const en=useContext(SupplierLanguage)==='en';
  const container=useRef(null);
  const [width,setWidth]=useState(0);
  useLayoutEffect(()=>{
    const node=container.current;
    setWidth(node.clientWidth);
    const observer=new ResizeObserver(entries=>setWidth(entries[0].contentRect.width));
    observer.observe(node);
    return ()=>observer.disconnect();
  },[]);
  const last=Math.max(1,Number(pages)||1);
  const current=Math.min(Math.max(1,page),last);
  const size=width>=720?10:width>=520?7:width>=390?5:width>=290?3:1;
  const start=Math.max(1,Math.min(current-Math.floor((size-1)/2),last-size+1));
  const end=Math.min(last,start+size-1);
  const name=n=>en?'Page '+n:'第 '+n+' 页';
  const go=n=>{if(!disabled&&n!==page&&n>=1&&n<=last)onChange(n);};
  const step=(n,title,icon)=><button type="button" aria-label={title} title={title}
    disabled={disabled||n===page||n<1||n>last} onClick={()=>go(n)}>{icon}</button>;
  return <nav ref={container} className="gpm-pages" aria-label={label||(en?'Pagination':'分页')}>
    {(last>1||page>1)&&<div className="gpm-page-buttons">
      {step(1,en?'First page':'首页',<Arrow edge/>)}
      {step(Math.min(page-1,last),previousLabel||(en?'Previous':'上一页'),<Arrow/>)}
      {size>1&&start>1&&step(start-1,(en?'Earlier pages · ':'向前翻至')+name(start-1),'…')}
      {Array.from({length:end-start+1},(_,i)=>i+start).map(n=>
        <button key={n} type="button" aria-label={name(n)} aria-current={n===page?'page':undefined}
          disabled={disabled} onClick={()=>go(n)}>{n}</button>)}
      {size>1&&end<last&&step(end+1,(en?'Later pages · ':'向后翻至')+name(end+1),'…')}
      {step(page+1,nextLabel||(en?'Next':'下一页'),<Arrow forward/>)}
      {step(last,en?'Last page':'末页',<Arrow edge forward/>)}
    </div>}
    <span role="status" aria-atomic="true">{count}{count&&last>1?' · ':''}
      {last>1&&(en?'Page '+current+' of '+last:'第 '+current+' / '+last+' 页')}</span>
    {last>size&&<Jump key={page+'-'+last} pages={last} en={en} disabled={disabled} go={go}/>}
  </nav>;
}
