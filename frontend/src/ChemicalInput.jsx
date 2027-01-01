import React,{useEffect,useId,useRef,useState} from 'react';
import {api} from './domain';
import {useSupplierText} from './SupplierLanguage';
import {autoLookup,chemicalLookup} from './chemicalLookup';

const lookup=chemicalLookup(api);

export default function ChemicalInput({value,index,onChange,remember,knownNumber}) {
  const t=useSupplierText(),id=useId(),input=useRef(null);
  const [options,setOptions]=useState([]),[active,setActive]=useState(-1),[message,setMessage]=useState('');
  const job=useRef(null),timer=useRef(null),composing=useRef(false),compositionEnter=useRef(false),latest=useRef(null);
  latest.current={onChange,remember};
  function dismiss() {
    clearTimeout(timer.current);
    job.current?.controller.abort();
    job.current=null;
    setOptions([]);setActive(-1);setMessage('');
  }
  function select(record) {
    dismiss();
    latest.current.remember([record]);
    latest.current.onChange(record.cas);
  }
  function present(request) {
    const {chemicals,exact_cas}=request.result;
    if(request.commit&&exact_cas.length===1) {
      const record=chemicals.find(c=>c.cas===exact_cas[0]);
      if(record){select(record);return;}
    }
    if(document.activeElement!==input.current)return;
    setOptions(chemicals);setActive(-1);
    setMessage(!chemicals.length?'未找到匹配物质，请核对名称或输入 CAS 号。':
      request.commit?'请选择与原件相符的物质。':'');
  }
  async function search(raw,commit=false) {
    const query=raw.normalize('NFKC').trim();
    if(!query||query==='/')return;
    if(!commit&&!autoLookup(query,document.activeElement===input.current))return;
    const current=job.current;
    if(current?.query===query) {
      if(commit)current.commit=true;
      if(current.result)present(current);
      else if(commit)setMessage('正在查找物质…');
      return;
    }
    current?.controller.abort();
    const request={query,commit,controller:new AbortController()};
    job.current=request;
    if(commit)setMessage('正在查找物质…');
    try {
      request.result=await lookup(query,request.controller.signal);
      if(job.current!==request||input.current?.value.normalize('NFKC').trim()!==query)return;
      if(request.result.missing_cas){
        // Dictionary updates are live. Retry the same number on Enter or refocus.
        job.current=null;
        setOptions([]);setActive(-1);
        setMessage('物质库暂未收录该 CAS 号，请提供 MSDS 成分页给环保联系人核对。补录后按回车重新查询。');
        return;
      }
      if(request.result.exact_cas.includes(query)) {
        latest.current.remember(request.result.chemicals);
        if(raw===query){setMessage('');return;}
      }
      present(request);
    } catch {
      if(job.current===request) {
        job.current=null;setMessage('物质库查询失败，请按回车重试。');
      }
    }
  }
  useEffect(()=>()=>{
    clearTimeout(timer.current);job.current?.controller.abort();job.current=null;
  },[]);
  useEffect(()=>{
    clearTimeout(timer.current);
    if(job.current?.query&&job.current.query!==value.normalize('NFKC').trim())dismiss();
    if(value.trim()&&!knownNumber&&!composing.current)timer.current=setTimeout(()=>search(value),250);
    return ()=>clearTimeout(timer.current);
  },[value,knownNumber]);
  function edit(event) {
    const raw=event.target.value;
    if(job.current?.query!==raw.normalize('NFKC').trim())dismiss();
    latest.current.onChange(raw);
  }
  function keyDown(event) {
    if(event.nativeEvent.isComposing||event.nativeEvent.keyCode===229) {
      if(event.key==='Enter')compositionEnter.current=true;
      return;
    }
    if(event.key==='Escape'){dismiss();return;}
    if(options.length&&(event.key==='ArrowDown'||event.key==='ArrowUp')){
      event.preventDefault();
      const next=event.key==='ArrowDown'?Math.min(active+1,options.length-1):Math.max(active-1,0);
      setActive(next);document.getElementById(id+'-'+next)?.scrollIntoView({block:'nearest'});return;
    }
    if(event.key!=='Enter')return;
    event.preventDefault();clearTimeout(timer.current);
    if(active>=0&&options[active])select(options[active]);
    else if(knownNumber)dismiss();
    else search(event.currentTarget.value,true);
  }
  return <>
    <input ref={input} data-entry={'cas-'+index} aria-label={t('CAS 号或物质名称')}
      role="combobox" aria-autocomplete="list" aria-controls={id} aria-expanded={options.length>0}
      aria-activedescendant={active>=0?id+'-'+active:undefined}
      autoComplete="off" value={value} placeholder={t('输入 CAS 号或名称')} onChange={edit} onKeyDown={keyDown}
      onCompositionStart={()=>{composing.current=true;compositionEnter.current=false;dismiss();}}
      onCompositionEnd={event=>{
        const raw=event.currentTarget.value,commit=compositionEnter.current;
        composing.current=false;compositionEnter.current=false;clearTimeout(timer.current);
        search(raw,commit);
      }}
      onFocus={event=>{if(!knownNumber&&event.currentTarget.value.trim())search(event.currentTarget.value);}}
      onBlur={()=>{setOptions([]);setActive(-1);if(job.current)setMessage('');}}/>
    <small role="status">{message&&t(message)}</small>
    <ul id={id} role="listbox" aria-label={t('匹配的物质')} hidden={!options.length} className="chemical-options">
      {options.map((record,i)=><li key={record.cas} id={id+'-'+i} role="option" aria-selected={i===active}
        onMouseDown={e=>e.preventDefault()} onClick={()=>select(record)}>
        <strong>{record.cas}</strong> {[record.name_zh,record.name_en].filter(Boolean).join(' / ')||record.name}
      </li>)}
    </ul>
  </>;
}
