import React,{useContext,useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {api} from './domain';
import {SupplierLanguage} from './SupplierLanguage';
import {openDialog,closeDialog} from './dialogCompat';
import './help-window.css';

function highlight(text,term) {
  if(!term)return text;
  const parts=text.split(new RegExp('('+term.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+')','gi'));
  return parts.map((part,i)=>i%2?<mark key={i}>{part}</mark>:part);
}

// Only render the small set of markup used by the handbooks. All content
// remains React text, including text that looks like HTML or a link.
function inline(text,term) {
  return text.split(/(\*\*[^*]+\*\*|「[^」]+」|`[^`]+`)/g).map((part,i)=>{
    if(!(i%2))return <React.Fragment key={i}>{highlight(part,term)}</React.Fragment>;
    if(part.startsWith('`'))return <code key={i}>{highlight(part.slice(1,-1),term)}</code>;
    const quoted=part.startsWith('「');
    return <strong key={i} className={quoted?'manual-action':undefined}>
      {highlight(quoted?part.slice(1,-1):part.slice(2,-2),term)}
    </strong>;
  });
}

function blocks(text) {
  const result=[];
  for(const raw of text.split('\n')){
    const line=raw.trim();
    if(!line)continue;
    const step=line.match(/^(\d{1,3})[.、)]\s+(.+)$/);
    const bullet=line.match(/^[-*]\s+(.+)$/);
    if(step||bullet){
      const type=step?'steps':'bullets', number=step?Number(step[1]):null;
      const prev=result[result.length-1];
      if(prev?.type===type&&(!step||prev.start+prev.lines.length===number)){
        prev.lines.push(step?step[2]:bullet[1]);
      }else result.push({type,start:number,lines:[step?step[2]:bullet[1]]});
      continue;
    }
    const entry=line.match(/^(?:入口|路径|操作入口|Entry|Path|Where to start)\s*[:：]\s*(.+)$/i);
    if(/^###\s+/.test(line))result.push({type:'heading',value:line.slice(4).trim()});
    else if(entry||/^「[^」]+」$/.test(line))result.push({type:'entry',value:entry?entry[1]:line});
    else if(/^(?:>|(?:注意|提示|Note|Tip)\s*[:：])/i.test(line))result.push({type:'note',value:line.replace(/^>\s*/,'')});
    else result.push({type:'paragraph',value:line});
  }
  return result;
}

export function matchesChapter(section,term) {
  const keywords=Array.isArray(section.keywords)?section.keywords.join(' '):section.keywords||'';
  const body=section.text.replace(/\*\*|[`「」]/g,'');
  return [section.title,body,keywords].some(s=>s.toLowerCase().includes(term.toLowerCase()));
}

export function ManualContent({text,term=''}) {
  const english=useContext(SupplierLanguage)==='en';
  return <div className="manual-copy">{blocks(text).map(({type,value,start,lines},i)=>{
    if(type==='heading')return <h4 key={i}>{inline(value,term)}</h4>;
    if(type==='entry')return <div className="manual-route" key={i}>
      <span>{english?'Entry':'入口'}</span><div>{inline(value,term)}</div>
    </div>;
    if(type==='note')return <p className="manual-note" key={i}>{inline(value,term)}</p>;
    if(type==='steps')return <ol className="manual-steps" key={i} start={start}>
      {lines.map((line,n)=><li key={n}><span aria-hidden="true">{start+n}</span><div>{inline(line,term)}</div></li>)}
    </ol>;
    if(type==='bullets')return <ul key={i}>{lines.map((line,n)=><li key={n}>{inline(line,term)}</li>)}</ul>;
    return <p key={i}>{inline(value,term)}</p>;
  })}</div>;
}

export default function ManualReader({onClose}) {
  const dialog=useRef(null), title=useId(), article=useRef(null), menu=useRef(null);
  const english=useContext(SupplierLanguage)==='en';
  const t=(zh,en)=>english?en:zh;
  const [manual,setManual]=useState(null), [failed,setFailed]=useState(false), [attempt,retry]=useState(0);
  const [query,setQuery]=useState(''),[anchor,setAnchor]=useState('');
  useLayoutEffect(()=>{
    const element=dialog.current;
    openDialog(element);
    return ()=>closeDialog(element);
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
    .filter(s=>matchesChapter(s,term));
  const index=Math.max(0,sections.findIndex(s=>s.anchor===anchor)), current=sections[index];
  const count=sections.length;
  useLayoutEffect(()=>{
    if(article.current){
      article.current.scrollTop=0;
      article.current.querySelector('mark')?.scrollIntoView({block:'nearest'});
    }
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
        <article key={current.anchor} ref={article} tabIndex="0" aria-label={current.title} data-anchor={current.anchor}>
          <div className="manual-kicker">{t('第 '+current.num+' 章','Chapter '+current.num)}</div>
          <h3>{highlight(current.title,term)}</h3>
          <ManualContent text={current.text} term={term}/>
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
