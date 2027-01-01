import React,{useContext,useEffect,useRef,useState} from 'react';
import {api,localMinute} from './domain';
import {Btn,ErrorText,Panel,useApp} from './ui';
import {PasswordHelp} from './SupplierAccess';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import {openDialog,closeDialog,isDialogOpen} from './dialogCompat';
import {ManualContent,matchesChapter} from './HelpWindow';

const moment=v=>localMinute(v)||'—';
const steps=[['contact','补全并确认三组联系人','账户信息'],['task','签收首个待办任务','待办任务'],['material','填写第一份均质材料','创建均质']];

export default function LearningCenter(){
  const t=useSupplierText(),lang=useContext(SupplierLanguage);
  const queryString=lang==='en'?'?lang=en':'';
  const [data,setData]=useState(null),[answers,setAnswers]=useState({}),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [result,setResult]=useState('');
  const [query,setQuery]=useState('');
  const latestLocale=useRef(lang);
  latestLocale.current=lang;
  useEffect(()=>{const request=new AbortController();setData(null);api('/api/learning'+queryString,undefined,request.signal).then(r=>{if(!request.signal.aborted)setData(r)}).catch(e=>{if(!request.signal.aborted)setError(e.message)});return()=>request.abort()},[queryString]);
  async function action(path,payload){if(busy)return;setError('');setBusy(true);
    try {const r=await api(path,payload);const activeLang=latestLocale.current;const updated=await api('/api/learning'+(activeLang==='en'?'?lang=en':''));if(activeLang===latestLocale.current)setData(updated);setResult(r.score===undefined?'已签到，可阅读课程并参加测验。':r.passed?'测验通过，成绩已归档。':r.score)}
    catch(e){setError(e.message)}finally{setBusy(false)}
  }
  const c=data?.course,r=data?.record;
  const articles=(data?.knowledge||[]).filter(article=>matchesChapter(article,query.trim()));
  return <><ErrorText error={error}/>{c&&<><Panel title={c.title}><p>{t(c.plan)}</p>
    <p>{r?.signed_at?t('签到时间')+' '+moment(r.signed_at):t('尚未签到')}{r?.passed_at?' · '+t('已通过')+' '+moment(r.passed_at):''}</p>
    {!r&&<button disabled={busy} onClick={()=>action('/api/learning/attend',{})}>{t('课程签到')}</button>}
    {c.lessons.map(([title,body],i)=><details key={title}><summary>{i+1} · {t(title)}</summary><p>{t(body)}</p></details>)}</Panel>
    <Panel title="课程测验"><p>{t('每题单选，全部答对后通过。')}</p><form className="admin-form" onSubmit={e=>{
      e.preventDefault();action('/api/learning/quiz',{answers:c.quiz.map((_,i)=>answers[i])});
    }}>{c.quiz.map((q,i)=><fieldset key={q.question}><legend>{t(q.question)}</legend>{q.options.map((o,j)=><label className="check" key={o}>
      <input required name={'q'+i} type="radio" checked={answers[i]===j} onChange={()=>setAnswers({...answers,[i]:j})}/>{t(o)}</label>)}</fieldset>)}
      {!r&&<span>{t('请先在课程上方签到。')}</span>}<button disabled={!r||busy}>{t('提交测验')}</button></form>
      {result!==''&&<p role="status">{typeof result==='number'?(lang==='en'?`Score: ${result}. Review the lessons and try again.`:`本次 ${result} 分，可复习课程后重试。`):t(result)}</p>}</Panel>
    <Panel title="考核记录">{data.attempts.length?<ul>{data.attempts.map((a,i)=><li key={i}>{moment(a.at_time)} · {a.score}/100 · {t(a.passed?'通过':'待复习')}</li>)}</ul>:<p>{t('尚无测验记录。')}</p>}</Panel>
    <Panel title="操作知识库"><label>{t('查找操作说明')}<input type="search" maxLength={80} placeholder={t('输入功能名称或问题关键词')} value={query} onChange={e=>setQuery(e.target.value)}/></label>
      <a href={'/api/help/manual?format=pdf'+(lang==='en'?'&lang=en':'')} download>{t('下载本角色操作手册')}</a>
      <div className="learning-articles">{articles.map(article=><details key={article.id}><summary>{article.title}</summary><ManualContent text={article.text} term={query.trim()}/></details>)}
      {!articles.length&&<p>{t('没有匹配的操作说明，请尝试其他关键词。')}</p>}</div></Panel>
  </>}</>;
}

// Keep only the acknowledgement across page changes. The home checklist is live.
let guideSession;
function currentGuideSession(scope){
  if(!scope){guideSession=null;return null}
  if(guideSession?.scope!==scope)guideSession={scope,seen:false,request:null};
  return guideSession;
}

export function SupplierGuide({navigate,home=false,popup=true}) {
  const t=useSupplierText();
  const scope=useApp()?.data?.user?.help_history_scope;
  const [data,setData]=useState(null),[error,setError]=useState(''),[open,setOpen]=useState(false);
  const dialog=useRef(null);
  useEffect(()=>{
    const session=currentGuideSession(scope);
    setOpen(false);setData(null);setError('');
    if(!home&&(!popup||session?.seen))return;
    let active=true;
    const request=session?.request||api('/api/supplier/guide');
    if(session)session.request=request;
    request.then(r=>{
      if(session&&r.seen)session.seen=true;
      if(active){setData(r);setOpen(popup&&!r.seen&&!session?.seen)}
    }).catch(e=>{if(active)setError(e.message)}).finally(()=>{
      if(session?.request===request)session.request=null;
    });
    return()=>{active=false};
  },[scope,home,popup]);
  useEffect(()=>{
    if(!open)return;
    const show=()=>{if(dialog.current&&!isDialogOpen(dialog.current)&&!document.querySelector('dialog[open]'))openDialog(dialog.current)};
    const timer=setTimeout(show,0);
    document.addEventListener('close',show,true);
    return()=>{clearTimeout(timer);document.removeEventListener('close',show,true);closeDialog(dialog.current)};
  },[open]);
  async function dismiss(page){
    if(open){try{
      await api('/api/supplier/guide/seen',{});
      if(scope&&guideSession?.scope===scope)guideSession.seen=true;
    }catch(e){setError(e.message);return}}
    setOpen(false);if(page)navigate(page)
  }
  function controls(){return <><ol>{steps.map(([key,label,page])=><li key={key}><Btn link onClick={()=>dismiss(page)}>{label}</Btn> · {t(data?.[key]?'已完成':'待办理')}</li>)}</ol>
    <Btn quiet onClick={()=>dismiss('培训与知识库')}>学习供应商填报课程</Btn><PasswordHelp/></>}
  return <>{home&&<Panel title="新手指引"><ErrorText error={error}/>{data&&controls()}</Panel>}
    {data&&open&&<dialog className="supplier-guide-dialog" ref={dialog} aria-labelledby="guide-title" onCancel={e=>{e.preventDefault();dismiss()}}>
      <h2 id="guide-title">{t('首次使用麦格米特绿色产品GPM管理平台')}</h2>{controls()}<button type="button" onClick={()=>dismiss()}>{t('知道了')}</button><ErrorText error={error}/>
    </dialog>}</>;
}

export function SupplierLearningFile({supplier}){
  const [data,setData]=useState(null),[error,setError]=useState('');
  useEffect(()=>{let active=true;setData(null);setError('');if(supplier)api('/api/learning/supplier?supplier='+encodeURIComponent(supplier)).then(r=>active&&setData(r)).catch(e=>active&&setError(e.message));return()=>{active=false}},[supplier]);
  return <>{supplier&&<Panel title="供应商培训与新手进度"><p>{supplier}</p><ErrorText error={error}/>
    {data&&<><ul>{steps.map(([key,label])=><li key={key}>{label} · {data.guide[key]?'已完成':'待办理'}</li>)}</ul>
      {data.records.length?data.records.map(r=><p key={r.name}>{r.name} · 签到 {moment(r.signed_at)} · {r.passed_at?'通过 '+moment(r.passed_at):'待通过'}</p>):<p>供应商尚未签到培训。</p>}
      {data.attempts.length>0&&<details><summary>查看历次考核</summary><ul>{data.attempts.map((a,i)=><li key={i}>{moment(a.at_time)} · {a.name} · {a.score} 分 · {a.passed?'通过':'待复习'}</li>)}</ul></details>}
    </>}</Panel>}</>
}
