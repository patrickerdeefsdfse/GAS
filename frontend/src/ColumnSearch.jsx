import {tableValue} from './erpDisplay.js';
import React,{useContext,useEffect,useLayoutEffect,useRef,useState} from 'react';
import {api,fmt,tableDateValue} from './domain';
import {SupplierLanguage,supplierText} from './SupplierLanguage';
import {openDialog,closeDialog} from './dialogCompat';
import './column-search.css';

export const supplierKeys=['supplier','supplier_code','vendor_code','supplier_no','供应商','厂商代码'];
const codeFor=r=>r.supplier??r.supplier_code??r.vendor_code??r.supplier_no??r['供应商']??r['厂商代码'];
const fold=v=>String(v??'').normalize('NFKC').trim().toLowerCase();

export function useNamedRows(rows,enabled,identity) {
  const requested=enabled?[...new Set(rows.filter(r=>r.supplier_name===undefined).map(codeFor)
    .filter(x=>typeof x==='string'&&x.trim()&&x.length<=100))]:[];
  const key=JSON.stringify([identity,requested]);
  const [state,received]=useState({});
  useEffect(()=>{
    if(!requested.length)return;
    const controller=new AbortController();
    async function lookup(){
      const names=Object.create(null);
      for(let i=0;i<requested.length;i+=100){
        const response=await api('/api/catalog/supplier-names',{codes:requested.slice(i,i+100)},controller.signal);
        if(controller.signal.aborted)return;
        Object.assign(names,response.names);
      }
      received({key,names});
    }
    lookup().catch(()=>{/* Existing codes stay readable during a directory outage. */});
    return ()=>controller.abort();
  },[key]);
  if(!requested.length||state.key!==key)return rows;
  return rows.map(row=>row.supplier_name===undefined?{...row,supplier_name:state.names[codeFor(row)]||null}:row);
}

export function searchText(row,key,english) {
  const raw=tableValue(key,row[key]), formatted=fmt(raw);
  const label=String(tableDateValue(key,formatted));
  const values=[formatted,label];
  if(key==='flow_id'&&row.id!=null&&row.id!==raw)values.push(row.id);
  if(supplierKeys.includes(key)&&row.supplier_name)values.push(row.supplier_name);
  if(english)values.push(supplierText('en',label));
  if(key==='active'||typeof raw==='boolean')values.push(english?(raw?'Yes':'No'):(raw?'是':'否'));
  return fold(values.join(' '));
}

export function matchColumns(rows,criteria,english){
  const pairs=Object.entries(criteria).filter(([,v])=>fold(v)).map(([k,v])=>[k,fold(v)]);
  return !pairs.length?rows:rows.filter(row=>pairs.every(([k,s])=>searchText(row,k,english).includes(s)));
}

export function ActiveColumns({filters,setFilters,header}) {
  const en=useContext(SupplierLanguage)==='en';
  const entries=Object.entries(filters).filter(([,value])=>Boolean(value));
  return entries.length>0?<div className="active-columns">
    {entries.map(([key,value])=><button key={key} type="button" onClick={()=>{
      const next={...filters};delete next[key];setFilters(next);
    }} aria-label={(en?'Clear ':'清除')+header(key)+(en?' filter':'筛选')}><span>{header(key)} · {value}</span> ×</button>)}
    <button type="button" className="reset-columns" onClick={()=>setFilters({})}>{en?'Clear column filters':'清空列筛选'}</button>
  </div>:null;
}

export function ColumnButton({label,active,open}){
  const en=useContext(SupplierLanguage)==='en';
  return <button type="button" title={en?'Filter '+label:'筛选'+label} aria-label={en?'Filter '+label:'筛选'+label}
    className={'filter-trigger'+(active?' has-filter':'')} aria-haspopup="dialog" onClick={e=>open(e.currentTarget)}>
    <svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M1.8 3h12.4L9.6 8.1V13l-3.2 1V8.1Z" fill={active?'currentColor':'none'} stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round"/>
    </svg></button>;
}

export function ColumnDialog({current,editors,header,filters,apply,close}) {
  const en=useContext(SupplierLanguage)==='en';
  const [key,setKey]=useState(current.key),[value,setValue]=useState(filters[key]||'');
  const popup=useRef(null);
  useLayoutEffect(()=>{
    const el=popup.current;
    openDialog(el);
    function place(){
      const box=current.button.getBoundingClientRect();
      const top=box.bottom+8+el.offsetHeight<innerHeight?box.bottom+8:box.top-el.offsetHeight-8;
      el.style.top=Math.max(8,Math.min(innerHeight-el.offsetHeight-8,top))+'px';
      el.style.left=Math.max(8,Math.min(innerWidth-el.offsetWidth-8,box.left-18))+'px';
    }
    place();window.addEventListener('resize',place);
    const observer=typeof ResizeObserver==='function'?new ResizeObserver(place):null;
    observer?.observe(el);
    return ()=>{observer?.disconnect();window.removeEventListener('resize',place);closeDialog(el)};
  },[current]);
  function set(term){
    const next={...filters};
    if(term.trim())next[key]=term.trim();else delete next[key];
    close();apply(next);
  }
  return <dialog ref={popup} className="column-search-popup" aria-label={en?'Filter by column':'按列筛选'}
    onCancel={event=>{event.preventDefault();close()}}
    onClick={event=>{if(event.target===popup.current)close()}}>
    <div>
      <div className="column-search-title"><strong>{header(key)}</strong>
        <button type="button" aria-label={en?'Close':'关闭'} onClick={close}>×</button></div>
      {current.choices&&<select aria-label={en?'Column':'选择列'} value={key} onChange={e=>{
        setKey(e.target.value);setValue(filters[e.target.value]||'');
      }}>{current.choices.map(c=><option key={c} value={c}>{header(c)}</option>)}</select>}
      {editors?.[key]?editors[key](close):<>
      <input type="search" autoFocus maxLength={100} aria-label={(en?'Keyword for ':'筛选关键词 · ')+header(key)}
        placeholder={en?'Type a keyword':'输入关键词，回车筛选'} value={value} onChange={e=>setValue(e.target.value)}
        onKeyDown={e=>{if(e.key==='Enter'&&!e.nativeEvent.isComposing){e.preventDefault();e.stopPropagation();set(value)}}}/>
      <div className="column-search-actions"><button type="button" className="quiet" onClick={()=>set('')}>{en?'Clear':'清除本列'}</button>
        <button type="button" onClick={()=>set(value)}>{en?'Apply':'筛选'}</button></div>
      </>}
    </div>
  </dialog>;
}
