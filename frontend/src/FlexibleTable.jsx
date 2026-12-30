import React,{Children,cloneElement,forwardRef,useContext,useLayoutEffect,useRef} from 'react';
import {SupplierLanguage} from './SupplierLanguage';
import './flexible-table.css';

const kept=cell=>cell.hasAttribute('data-keep')||cell.classList.contains('sticky-actions');
const limit=value=>Math.max(76,Math.min(1280,Math.round(value)));
function loadWidths(key){
  try{
    const saved=JSON.parse(localStorage.getItem(key));
    return Object.fromEntries(Object.entries(saved||{}).filter(([,v])=>Number.isFinite(v)&&limit(v)===v));
  }catch{return {}}
}
function attach(table,storageKey,english){
  const heads=Array.from(table.tHead?.rows[0]?.cells||[]);
  if(!heads.length||heads.some(h=>h.colSpan!==1))return;
  const keys=heads.map((h,i)=>h.dataset.field||String(i));
  const widths=loadWidths(storageKey);
  let start,base,tip,frame,hidden;
  const handles=[];
  function reset(){
    table.removeAttribute('data-fixed');
    table.style.removeProperty('width');
    heads.forEach(th=>th.style.removeProperty('width'));
    base=null;
  }
  function apply(){
    if(!keys.some(k=>Object.prototype.hasOwnProperty.call(widths,k))){if(base)reset();return}
    if(!base){
      if(!table.clientWidth||getComputedStyle(table).display!=='table')return;
      base=heads.map(h=>h.getBoundingClientRect().width);
    }
    const sizes=heads.map((h,i)=>kept(h)?base[i]:widths[keys[i]]??base[i]);
    table.dataset.fixed='true';
    table.style.width=sizes.reduce((a,b)=>a+b,0)+'px';
    heads.forEach((h,i)=>{
      h.style.width=sizes[i]+'px';
      handles[i]?.setAttribute('aria-valuenow',String(Math.round(sizes[i])));
    });
  }
  function save(){
    try{
      if(Object.keys(widths).length)localStorage.setItem(storageKey,JSON.stringify(widths));
      else localStorage.removeItem(storageKey);
    }catch{/* Widths still work without browser storage. */}
  }
  function close(event){
    if(event?.type==='scroll'&&event.target===tip)return;
    if(tip){
      tip.remove();tip=null;
      window.removeEventListener('scroll',close,true);
      window.removeEventListener('keydown',escape);
    }
  }
  function escape(e){if(e.key==='Escape')close()}
  function preview(e){
    const td=e.target.closest('td,th');
    if(!td||td.closest('table')!==table||kept(td))return;
    if(td.contains(e.relatedTarget)&&tip)return;
    close();
    if(start||e.target.closest('button,input,textarea,select,summary,.column-grip'))return;
    const el=td.querySelector(':scope > .table-value,:scope > .filter-heading > .heading-label')||td;
    if(![el,td,...el.querySelectorAll('a,span,div,p')].some(n=>n.clientWidth&&n.scrollWidth>n.clientWidth+1))return;
    const pieces=el.querySelector('.supplier-identity,.cert-analysis');
    const text=pieces?Array.from(pieces.children,n=>n.innerText.trim()).filter(Boolean).join(' · '):el.innerText.trim();
    if(!text)return;
    tip=document.createElement('div');tip.className='full-cell-preview';tip.role='tooltip';tip.textContent=text;
    (table.closest('dialog[open]')||document.body).append(tip);
    const r=td.getBoundingClientRect(),w=tip.offsetWidth,h=tip.offsetHeight;
    tip.style.left=Math.max(8,Math.min(r.left,innerWidth-w-12))+'px';
    tip.style.top=Math.max(8,r.bottom+h+10<innerHeight?r.bottom+5:r.top-h-5)+'px';
    if(h>innerHeight-16){
      // A full report or an unusually long note may be taller than the viewport.
      tip.classList.add('scrollable-preview');
      tip.onmouseleave=close;
    }
    window.addEventListener('scroll',close,true);
    window.addEventListener('keydown',escape);
  }
  function leave(e){
    const cell=e.target.closest('td,th');
    if(!cell?.contains(e.relatedTarget)&&!tip?.contains(e.relatedTarget))close();
  }
  function restore(i){
    delete widths[keys[i]];reset();apply();save();
    handles[i].setAttribute('aria-valuenow',String(heads[i].offsetWidth));
  }
  heads.forEach((h,i)=>{
    if(kept(h))return;
    const grip=h.querySelector(':scope > .column-grip');
    if(!grip)return;
    handles[i]=grip;
    const label=h.innerText.trim();
    grip.setAttribute('aria-label',(english?'Resize column ':'调整列宽 ')+label);
    grip.setAttribute('aria-valuenow',String(h.offsetWidth));
    grip.onpointerdown=e=>{
      if(e.button!==0||start)return;
      e.stopPropagation();e.preventDefault();close();
      start={x:e.clientX,w:h.getBoundingClientRect().width,id:e.pointerId,previous:widths[keys[i]]};
      grip.setPointerCapture(e.pointerId);
      table.classList.add('resizing-column');
    };
    grip.onpointermove=e=>{
      if(start?.id!==e.pointerId||!e.buttons)return;
      widths[keys[i]]=limit(start.w+e.clientX-start.x);
      cancelAnimationFrame(frame);frame=requestAnimationFrame(apply);
    };
    grip.onlostpointercapture=e=>{
      if(start?.id!==e.pointerId)return;
      start=null;table.classList.remove('resizing-column');cancelAnimationFrame(frame);apply();save();
    };
    grip.onpointercancel=()=>{
      if(!start)return;
      if(start.previous==null)delete widths[keys[i]];
      else widths[keys[i]]=start.previous;
    };
    grip.ondblclick=e=>{e.preventDefault();e.stopPropagation();restore(i)};
    grip.onclick=e=>e.stopPropagation();
    grip.onkeydown=e=>{
      if(!['ArrowRight','ArrowLeft','Home','Enter'].includes(e.key))return;
      e.preventDefault();e.stopPropagation();
      if(e.key==='Home'||e.key==='Enter'){restore(i);return}
      widths[keys[i]]=limit(h.offsetWidth+(e.key==='ArrowRight'?16:-16));apply();save();
    };
  });
  table.addEventListener('mouseover',preview);
  table.addEventListener('mouseout',leave);
  table.addEventListener('focusin',preview);
  table.addEventListener('focusout',leave);
  apply();
  const observer=new ResizeObserver(()=>{
    const visible=table.clientWidth>0&&getComputedStyle(table).display==='table';
    if(!visible&&base)reset();
    if(visible&&!base&&keys.some(k=>Object.prototype.hasOwnProperty.call(widths,k)))apply();
    if(visible&&hidden)heads.forEach((h,i)=>handles[i]?.setAttribute('aria-valuenow',String(h.offsetWidth)));
    hidden=!visible;
  });
  observer.observe(table);
  return ()=>{
    cancelAnimationFrame(frame);observer.disconnect();close();reset();table.classList.remove('resizing-column');
    handles.forEach(grip=>{
      grip.onpointerdown=grip.onpointermove=grip.onlostpointercapture=grip.onpointercancel=null;
      grip.ondblclick=grip.onclick=grip.onkeydown=null;
    });
    table.removeEventListener('mouseover',preview);table.removeEventListener('mouseout',leave);
    table.removeEventListener('focusin',preview);table.removeEventListener('focusout',leave);
  };
}

export const FlexibleTable=forwardRef(function FlexibleTable({tableId,children,className='',...props},ref){
  const own=useRef(null),english=useContext(SupplierLanguage)==='en';
  const title=english?'Drag to resize. Double-click to reset.':'拖动调整列宽，双击恢复默认宽度';
  const fields=[];
  const content=Children.map(children,group=>group?.type!=='thead'?group:cloneElement(group,{},Children.map(group.props.children,row=>
    row?.type!=='tr'?row:cloneElement(row,{},Children.map(row.props.children,(h,i)=>{
      if(h?.type!=='th')return h;
      fields.push(h.props['data-field']||h.key||i);
      if(h.props['data-keep']||h.props.className?.includes('sticky-actions'))return h;
      return cloneElement(h,{},h.props.children,<span className="column-grip" title={title} role="separator" tabIndex={0}
        aria-orientation="vertical" aria-valuemin="76" aria-valuemax="1280"/>);
    }))
  )));
  const signature=JSON.stringify(fields);
  useLayoutEffect(()=>attach(own.current,'gpm.widths.1.'+tableId,english),[signature,tableId,english]);
  return <table {...props} className={'flexible-grid '+className} ref={el=>{
    own.current=el;if(typeof ref==='function')ref(el);else if(ref)ref.current=el;
  }}>{content}</table>;
});
