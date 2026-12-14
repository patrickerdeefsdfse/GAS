import React,{useContext,useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {api} from './domain';
import {SupplierLanguage} from './SupplierLanguage';
import './help-window.css';

function highlight(text,term) {
  if(!term)return text;
  const parts=text.split(new RegExp('('+term.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+')','gi'));
  return parts.map((part,i)=>i%2?<mark key={i}>{part}</mark>:part);
}

export default function ManualReader({onClose}) {
  const dialog=useRef(null), title=useId(), article=useRef(null), menu=useRef(null);
  const english=useContext(SupplierLanguage)==='en';
  const t=(zh,en)=>english?en:zh;
  const [manual,setManual]=useState(null), [failed,setFailed]=useState(false), [attempt,retry]=useState(0);
  const [query,setQuery]=useState(''),[anchor,setAnchor]=useState('');
  useLayoutEffect(()=>{
    const element=dialog.current;
    element.showModal();
    return ()=>element.close();
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    setFailed(false);
    api('/api/help'+(english?'?lang=en':''),undefined,controller.signal)
      .then(result=>{if(!controller.signal.aborted)setManual(result);})
      .catch(()=>{if(!controller.signal.aborted)setFailed(true);});
    return ()=>controller.abort();
  },[english,attempt]);

  const term=query.trim();
  const sections=(manual?.sections||[]).map((s,i)=>({...s,num:String(i+1).padStart(2,'0')}))
    .filter(s=>(s.title+' '+s.text).toLowerCase().includes(term.toLowerCase()));
  const index=Math.max(0,sections.findIndex(s=>s.anchor===anchor)), current=sections[index];
  const count=sections.length;
  useLayoutEffect(()=>{
    if(article.current)article.current.scrollTop=0;
    menu.current?.querySelector('[aria-current]')?.scrollIntoView({block:'nearest'});
  },[current?.anchor,term]);
  const search=t('搜索章节或关键词','Search chapters or keywords');
  const download=t('下载 PDF','Download PDF');
  const contents=t('目录','Contents');
  const empty=t('没有匹配的章节，请换个关键词。','No chapters found. Try another keyword.');
  return <dialog className="gpm-manual" ref={dialog} onCancel={e=>{e.preventDefault();onClose();}} aria-labelledby={title}>
    <div className="manual-head">
      <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 6C8 4 5 4 2 5v14c3-1 6-1 10 1 4-2 7-2 10-1V5c-3-1-6-1-10 1v14"/></svg>
      <h2 id={title}>{manual?.title||t('操作手册','User manual')}</h2>
      {manual&&<a className="manual-pdf" href={manual.manual_url} download aria-label={download}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2v13m-5-5 5 5 5-5M4 15v6h16v-6"/></svg>
        <span>{download}</span></a>}
      <button className="manual-x" type="button" onClick={onClose} aria-label={t('关闭手册','Close manual')}>×</button>
    </div>
    {failed?<p role="alert">{t('手册未加载，请重试。','The manual could not be loaded. ')}
      <button type="button" onClick={()=>retry(attempt+1)}>{t('重新加载','Retry')}</button></p>
    :!manual?<p role="status">{t('正在加载手册…','Loading manual…')}</p>:
    <div className="manual-layout">
      <div className="manual-index">
        <input type="search" maxLength={80} placeholder={search} aria-label={search} value={query}
          onChange={event=>{setQuery(event.target.value);setAnchor('');}}/>
        <div className="manual-counter" aria-live="polite">{term?t('搜索结果','Matches'):contents}<span>{count}</span></div>
        <nav ref={menu} aria-label={contents}>
          {sections.map(s=><button key={s.anchor} type="button" aria-current={current===s?'location':undefined}
            onClick={()=>setAnchor(s.anchor)}><span>{s.num}</span><span>{highlight(s.title,term)}</span></button>)}
        </nav>
        {current&&<select aria-label={contents} value={current.anchor} onChange={event=>setAnchor(event.target.value)}>
          {sections.map(s=><option key={s.anchor} value={s.anchor}>{s.num}  {s.title}</option>)}
        </select>}
      </div>
      {current?<div className="manual-page">
        <article key={current.anchor} ref={article} tabIndex="0" aria-label={current.title}>
          <div className="manual-kicker">{t('第 '+current.num+' 章','Chapter '+current.num)}</div>
          <h3>{highlight(current.title,term)}</h3>
          {current.text.split(/\n\s*\n/).map((paragraph,i)=><p key={i}>{highlight(paragraph,term)}</p>)}
        </article>
        <div className="manual-pages">
          <button type="button" disabled={!index} onClick={()=>setAnchor(sections[index-1].anchor)}>‹ {term?t('上一条','Previous'):t('上一章','Previous')}</button>
          <span aria-live="polite">{index+1} / {count}</span>
          <button type="button" disabled={index+1>=count} onClick={()=>setAnchor(sections[index+1].anchor)}>{term?t('下一条','Next'):t('下一章','Next')} ›</button>
        </div>
      </div>:<div className="manual-empty" role="status">{empty}</div>}
    </div>}
  </dialog>;
}
