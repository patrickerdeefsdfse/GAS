import React,{createContext,useContext,useEffect,useId,useRef,useState} from 'react';
import {can,EMPTY_DISPLAY,fmt,forms,isBlankValue,labels,pathLabel,tableDateValue} from './domain';
import {SupplierLanguage,supplierText,useSupplierText} from './SupplierLanguage';
export const Context=createContext(null);
export const useApp=()=>useContext(Context);
export function Btn({children,onClick,quiet=false,link=false,disabled=false,...attributes}) {
  const {alert}=useApp();
  const t=useSupplierText();
  return <button type="button" {...attributes} disabled={disabled} className={link?'link':quiet?'quiet':''} onClick={()=>Promise.resolve().then(onClick).catch(alert)}>{t(children)}</button>;
}
export function Field({label,value,onChange,options,required=false,readOnly=false,...props}) {
  const t=useSupplierText();
  const common={value:value??'',required,readOnly,onChange:e=>onChange?.(e.target.value)};
  return <label>{t(label)}{options ? <select {...common} {...props}>{options.map(option=>{
    const [key,name]=Array.isArray(option)?option:[option,fmt(option)];
    return <option key={key} value={key}>{t(name)}</option>;
  })}</select>:<input {...common} {...props} placeholder={t(props.placeholder)}/>}</label>;
}
export function Group({title,children,...props}) {
  const t=useSupplierText();
  return <fieldset {...props}><legend>{t(title)}</legend>{children}</fieldset>;
}
const PanelContext=createContext('');
export function Panel({title,children,collapsible=false}) {
  const t=useSupplierText();
  const id=useId();
  const heading=<h2 className="panel-title" id={id}>{t(title)}</h2>;
  const content=<PanelContext.Provider value={title}>{children}</PanelContext.Provider>;
  return <section className="panel" aria-labelledby={id}>
    <details className="panel-disclosure" open={!collapsible}><summary>{heading}</summary>{content}</details></section>;
}
const chipStyles={
  FAIL:'fail',PASS:'pass',PUBLISHED:'pass',PENDING:'pending',REVIEW:'pending',DECLARE:'pending',
  待审核:'pending',审核中:'pending',待签收:'pending',待更新:'pending',即将过期:'pending',已逾期:'fail',过期:'fail',已过期:'fail',
  退回待补充:'pending',驳回:'fail',已完成:'pass',有效:'pass',通过:'pass',待供应商提交:'info',待处理:'info',
};
export function Chip({value}) {
  const t=useSupplierText();
  const css=chipStyles[value]||'';
  const title=({FAIL:'✕ 超出标准',PASS:'✓ 符合',PENDING:'待定',DECLARE:'需申报'})[value]||fmt(value);
  return <span className={'status '+css}>{t(title)}</span>;
}
function cell(key,value,t) {
  if(isBlankValue(value))return EMPTY_DISPLAY;
  const displayed=tableDateValue(key,value);
  if(displayed!==value)return displayed;
  if(['state','verdict','task_status','library_state','资料状态'].includes(key)) return <Chip value={value}/>;
  if(['kind','type','received_state','link_state','surveys','flow_type','status_name','flow_status','overdue','current_handler','report_status','report_due','到期提醒'].includes(key)){
    return Array.isArray(value)?fmt(value.map(t)):t(fmt(value));
  }
  if(key==='path' && (Array.isArray(value)||typeof value==='string'&&value.startsWith('['))) return t(pathLabel(value));
  if(key==='active'||typeof value==='boolean') return t(value?'是':'否');
  return fmt(value);
}
export function Table({rows=[],cols,actions,columnLabels={},mobileColumns,compactColumns,defaultColumns,empty='暂无数据',label,renderCell}) {
  const t=useSupplierText();
  const title=useContext(PanelContext),surface=useRef(null),body=useRef(null);
  const account=useContext(Context)?.data?.user?.name||'guest';
  const adapt=Boolean(compactColumns);
  const [layout,setLayout]=useState(()=>window.innerWidth<=768?'phone':adapt&&window.innerWidth<=1440?'compact':'wide');
  useEffect(()=>{
    const phone=window.matchMedia('(max-width: 768px)');
    const compact=adapt&&window.matchMedia('(max-width: 1440px)');
    const queries=compact?[phone,compact]:[phone];
    const sync=()=>setLayout(phone.matches?'phone':compact&&compact.matches?'compact':'wide');
    queries.forEach(query=>query.addEventListener('change',sync));sync();
    return ()=>queries.forEach(query=>query.removeEventListener('change',sync));
  },[adapt]);
  const narrow=layout==='phone';
  const pref='gas.columns.v1.'+JSON.stringify([account,title,label,cols,layout==='compact'?'compact':narrow]);
  const [changed,updated]=useState({});
  let stored=changed[pref];
  if(!stored){try{
    let saved=localStorage.getItem(pref);
    if(!saved&&(title==='均质材料与报告'||title==='均质材料清单')){
      const previousColumns=[...cols,'surveys'];
      const titles=title==='均质材料与报告'?[title,supplierText('en',title)]:[title];
      for(const previousTitle of titles){
        const key=keys=>'gas.columns.v1.'+JSON.stringify([account,previousTitle,label,keys,narrow]);
        saved=localStorage.getItem(key(cols))||localStorage.getItem(key(previousColumns));
        if(saved)break;
      }
    }
    stored=JSON.parse(saved);
  }catch{/* browser storage is optional */}}
  const initial=narrow?(mobileColumns||defaultColumns||cols.slice(0,4)):(layout==='compact'&&compactColumns||defaultColumns||cols);
  const visible=cols.filter(c=>(Array.isArray(stored)&&stored.some(k=>cols.includes(k))?stored:initial).includes(c));
  const hidden=cols.filter(c=>!visible.includes(c));
  function choose(next){
    if(!next.length)return;
    updated({...changed,[pref]:next});
    try{localStorage.setItem(pref,JSON.stringify(next));}catch{/* keep selection for this visit */}
  }
  const [overflow,setOverflow]=useState({x:false,y:false});
  const hint=useId();
  const caption=t(label||title||'记录列表');
  const header=c=>t(columnLabels[c]||labels[c]||c);
  const hasRows=Boolean(rows.length);
  useEffect(()=>{
    if(!hasRows)return;
    const node=surface.current,table=body.current;
    function check() {
      const next={x:node.scrollWidth>node.clientWidth+1,y:node.scrollHeight>node.clientHeight+1};
      setOverflow(previous=>previous.x===next.x&&previous.y===next.y?previous:next);
    }
    const observer=new ResizeObserver(check);
    observer.observe(node);observer.observe(table);check();
    return ()=>observer.disconnect();
  },[hasRows]);
  if(!hasRows)return <div className="empty" role="status">{t(empty)}</div>;
  return <>
    {cols.length>2&&(adapt||narrow||typeof title==='string'&&title.includes('均质材料'))&&<details className="column-options"><summary>{t('列设置')}</summary>
      {cols.map(c=><label key={c} className="check"><input type="checkbox" checked={visible.includes(c)}
        disabled={visible.length===1&&visible[0]===c} onChange={e=>choose(e.target.checked?[...visible,c]:visible.filter(k=>k!==c))}/>{header(c)}</label>)}
      <button type="button" className="link" onClick={()=>choose(initial)}>{t('恢复默认字段')}</button></details>}
    {overflow.x&&<p className="scroll-hint" id={hint}>{t('左右滚动可查看其他列。')}</p>}
    <div ref={surface} className="scroll scroll-table scroll-cards"
      data-overflow-x={overflow.x||undefined} tabIndex={overflow.x||overflow.y?0:undefined}
      role={overflow.x||overflow.y?'region':undefined} aria-label={overflow.x||overflow.y?caption:undefined}
      aria-describedby={overflow.x?hint:undefined}>
      <table ref={body} className="workbench-table" role="table" aria-label={caption}>
        <thead role="rowgroup"><tr role="row">{visible.map(c=><th key={c} scope="col" role="columnheader">{header(c)}</th>)}
          {(actions||!!hidden.length)&&<th scope="col" role="columnheader" className="sticky-actions">{t('操作')}</th>}</tr></thead>
        <tbody role="rowgroup">{rows.map((row,i)=><tr role="row" key={i} className={row.delta&&row.delta!=='相同'?'changed':''}>
          {visible.map(c=><td role="cell" key={c}>
            <span className="mobile-cell-label" aria-hidden="true">{header(c)}</span>
            <span className="table-value">{renderCell?.(c,row)??cell(c,row[c],t)}</span></td>)}
          {(actions||!!hidden.length)&&<td role="cell" className="sticky-actions">{actions?.(row)}
            {!!hidden.length&&<details className="row-more"><summary>{t('更多')}</summary><dl>{hidden.map(c=><React.Fragment key={c}>
              <dt>{header(c)}</dt><dd>{renderCell?.(c,row)??cell(c,row[c],t)}</dd></React.Fragment>)}</dl></details>}</td>}
        </tr>)}</tbody>
      </table>
    </div>
  </>;
}
export function SearchTable({rows=[],cols,actions,filters={},selectedFilters,onFiltersChange,columnLabels={},mobileColumns,compactColumns,defaultColumns,empty,searchLabel,searchPlaceholder='搜索编码、名称或状态',searchColumns=cols,paginate=true,pageSizes=[10,20,40],initialPageSize,toolbarActions,renderCell,resultTable:ResultTable=Table}) {
  const panel=useContext(PanelContext);
  const english=useContext(SupplierLanguage)==='en';
  const t=useSupplierText();
  const [q,query]=useState(''),[localFilters,setLocalFilters]=useState({}),[page,setPage]=useState(0);
  const chosen=selectedFilters??localFilters,filter=onFiltersChange??setLocalFilters;
  const [pageSize,setPageSize]=useState(()=>initialPageSize??(window.matchMedia('(max-width: 640px)').matches?pageSizes[0]:pageSizes[1]??pageSizes[0]));
  const top=useRef(null);
  const choices=(options,selection=chosen)=>typeof options==='function'?options(selection):options;
  function changeFilter(key,value){
    const next={...chosen,[key]:value};
    for(const [column,options] of Object.entries(filters)){
      if(next[column]&&!choices(options,next).includes(next[column]))delete next[column];
    }
    filter(next);setPage(0);
  }
  const term=q.trim().toLowerCase();
  const result=rows.filter(r=>searchColumns.some(k=>{
    const value=fmt(r[k]);
    return value.toLowerCase().includes(term)||String(tableDateValue(k,value)).toLowerCase().includes(term)
      ||(english&&t(value).toLowerCase().includes(term));
  })&&Object.entries(chosen).every(([k,v])=>!v||[].concat(r[k]||[]).includes(v)));
  const filtered=Boolean(term||Object.values(chosen).some(Boolean));
  const pages=paginate?Math.max(1,Math.ceil(result.length/pageSize)):1;
  const shownPage=Math.min(page,pages-1);
  const start=shownPage*pageSize;
  const end=Math.min(start+pageSize,result.length);
  const count=english
    ? (pages>1?`${start+1}–${end} of ${result.length} records`:`${result.length} ${result.length===1?'record':'records'}`)
    : `${pages>1?`第 ${start+1}–${end} 条，共 `:'共 '}${result.length} 条`;
  function move(next,returnToTop=false) {
    setPage(next);
    if(returnToTop) requestAnimationFrame(()=>{
      top.current?.scrollIntoView({block:'start'});
      top.current?.focus({preventScroll:true});
    });
  }
  function controls(returnToTop=false) {
    return <div className="table-page-controls" role="group" aria-label={english?`${t(panel||'记录')} pagination`:`${panel||'记录'}翻页`}>
      <button type="button" className="quiet" disabled={shownPage===0} aria-label={t('上一页记录')} onClick={()=>move(shownPage-1,returnToTop)}>{t('上一页')}</button>
      <span aria-live="polite" aria-atomic="true">{shownPage+1} / {pages}</span>
      <button type="button" className="quiet" disabled={shownPage+1>=pages} aria-label={t('下一页记录')} onClick={()=>move(shownPage+1,returnToTop)}>{t('下一页')}</button>
    </div>;
  }
  return <><div ref={top} tabIndex={-1} className="toolbar search-toolbar"><input type="search" aria-label={t(searchLabel)||(english?`Search ${t(panel||'记录')}`:`搜索${panel||'记录'}`)} placeholder={t(searchPlaceholder)} value={q} onChange={e=>{query(e.target.value);setPage(0)}}/>
    {Object.entries(filters).map(([k,options])=>{
      const field=columnLabels[k]||labels[k]||k;
      return <select key={k} aria-label={t(field)} value={chosen[k]||''} onChange={e=>changeFilter(k,e.target.value)}>
        <option value="">{english?`All ${t(field)}`:`全部${field}`}</option>{choices(options).map(v=><option key={v} value={v}>{t(fmt(tableDateValue(k,v)))}</option>)}</select>;
    })}
      {filtered&&<Btn quiet onClick={()=>{query('');filter({});setPage(0);}}>{t('清除筛选')}</Btn>}
      {toolbarActions?.(result)}
      <small className="table-count" role="status">{count}</small></div>
    {paginate&&result.length>pageSizes[0]&&<div className="table-paging">
      <label>{t('每页')}<select value={pageSize} onChange={e=>{setPageSize(Number(e.target.value));setPage(0)}}>
        {pageSizes.map(n=><option key={n} value={n}>{english?n:`${n} 条`}</option>)}</select></label>
      {pages>1&&controls()}
    </div>}
    <ResultTable key={shownPage} rows={paginate?result.slice(start,start+pageSize):result} cols={cols} actions={actions} columnLabels={columnLabels}
      mobileColumns={mobileColumns} compactColumns={compactColumns} defaultColumns={defaultColumns} empty={filtered?'没有符合搜索条件的记录。':empty} renderCell={renderCell} />
    {pages>1&&mobileColumns&&<div className="mobile-table-paging">{controls(true)}</div>}</>;
}
export function Actions({names,initial={}}) {
  const {data,open}=useApp();
  const t=useSupplierText();
  return <div className="actions">{names.filter(k=>can(data,k)).map(k=><Btn key={k} quiet onClick={()=>open(k==='link'?'link':'action',{action:k,...initial})}>{t(forms[k][0])}</Btn>)}</div>;
}
export function RowEditor({specs,rows,change,defaults={}}) {
  const t=useSupplierText();
  const id=useId();
  return <div className="field-list">{rows.map((row,index)=><div className="row-fields" key={row._key??index}>
    {specs.map(([key,label,props])=><Field key={key} label={label} value={row[key]} {...props} onChange={value=>change(rows.map((r,i)=>index===i?{...r,[key]:value}:r))}/>)}
    <Btn quiet onClick={()=>change(rows.filter((r,i)=>i!==index))}>{t('移除')}</Btn></div>)}
    <div><Btn quiet onClick={()=>change([...rows,{...defaults,_key:id+crypto.getRandomValues(new Uint32Array(1))[0]}])}>{t('添加一行')}</Btn></div></div>;
}
export function ErrorText({error}) {
  const t=useSupplierText();
  return error?<p className="error-msg" role="alert">{t(error.message||error)}</p>:null;
}
export function Result({result}) {
  const t=useSupplierText();
  if('verdict' in result) return <><p className="document-summary"><Chip value={result.verdict}/>标准版本 {fmt(result.versions)}</p>
    {(result.gaps||[]).map((s,i)=><p key={i} className="hint">{s}</p>)}<Table rows={(result.details||[]).map(r=>({...r,rule_path:r.path}))} cols={['material','source','version','anchor','substances','rule_path','measured','op','limit','verdict','report','missing']}/></>;
  if('allowed' in result) return <><h3>{result.allowed?'允许该动作':'业务动作已阻断'}</h3>{result.overdue?.length>0&&<Table rows={result.overdue} cols={['id','due']}/>}
    {result.unknown_due?.length>0&&<Panel title="历史办理期限待核实"><Table rows={result.unknown_due.map(r=>({...r,issued_on:r.issued}))} cols={['id','issued_on']}/></Panel>}
    {result.freeze&&<p>冻结原因 {result.freeze.reason}</p>}{result.exception&&<p>放行责任人 {result.exception.actor}</p>}</>;
  if(result.diff)return <><p>重开的认证任务 {fmt(result.tasks)}</p><Table rows={result.diff} cols={['field','before','after']}/></>;
  return result.saved?<p className="good">{t('已保存')}</p>:<Table rows={[result]} cols={Object.keys(result)}/>;
}
