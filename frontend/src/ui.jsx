import {tableValue} from './erpDisplay.js';
import Pager from './Pager';
import {taskQuery,useStaffTasks} from './staffTasks';
import React,{createContext,useContext,useDeferredValue,useEffect,useId,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {can,EMPTY_DISPLAY,fmt,forms,isBlankValue,labels,pathLabel,tableDateValue} from './domain';
import {SupplierLanguage,supplierText,useSupplierText} from './SupplierLanguage';
import {ColumnButton,ColumnDialog,ActiveColumns,matchColumns,searchText,supplierKeys,useNamedRows} from './ColumnSearch';
import {FlexibleTable} from './FlexibleTable';
export function SupplierIdentity({code,name}) {
  return <span className="supplier-identity"><span>{code||EMPTY_DISPLAY}</span>
    {name&&name!==code&&<span className="supplier-full-name">{name}</span>}</span>;
}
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
function cell(key,raw,t) {
  const value=tableValue(key,raw);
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
function useLanguageChange(english,clear) {
  const previous=useRef(english);
  useLayoutEffect(()=>{
    if(previous.current===english)return;
    previous.current=english;
    clear();
  },[english,clear]);
}

export function Table({rows:inputRows=[],cols,actions,columnFilters,onColumnFiltersChange,filterColumns,columnEditors,headerFilters=true,columnLabels={},mobileColumns,compactColumns,defaultColumns,empty='暂无数据',label,renderCell,rowDetail,onScopeChange}) {
  const t=useSupplierText();
  const title=useContext(PanelContext),surface=useRef(null),body=useRef(null);
  const user=useContext(Context)?.data?.user,account=user?.name||'guest';
  const employee=['reviewer','reader'].includes(user?.role);
  const named=employee&&cols.some(c=>supplierKeys.includes(c))&&!(cols.includes('supplier_code')&&cols.includes('name'));
  const english=useContext(SupplierLanguage)==='en';
  const [own,setOwn]=useState({}),[editing,edit]=useState(null);
  useLanguageChange(english,()=>{edit(null);setOwn({});});
  const criteria=columnFilters??own, setCriteria=onColumnFiltersChange??setOwn;
  const namedRows=useNamedRows(inputRows,named&&columnFilters===undefined,user?.help_history_scope);
  const rows=columnFilters===undefined?matchColumns(namedRows,own,english):namedRows;
  function closeFilter(){const trigger=editing?.button;edit(null);requestAnimationFrame(()=>{if(trigger?.isConnected)trigger.focus({preventScroll:true})})}
  const filterable=headerFilters?(filterColumns??cols).filter(c=>c!=='select'&&c!=='certification_analysis'&&cols.includes(c)):[];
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
  const initial=cols;
  const visible=cols.filter(c=>(Array.isArray(stored)&&stored.some(k=>cols.includes(k))?stored:initial).includes(c));
  const hidden=cols.filter(c=>!visible.includes(c));
  function choose(next){
    if(!next.length)return;
    if(visible.includes('select')&&!next.includes('select'))onScopeChange?.();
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
  const applied=<ActiveColumns filters={criteria} setFilters={setCriteria} header={header}/>;
  if(!hasRows)return <>{applied}<div className="empty" role="status">{t(Object.keys(criteria).length?'没有符合搜索条件的记录。':empty)}</div></>;
  return <>
    {applied}
    {editing&&<ColumnDialog current={editing} editors={columnEditors} header={header} filters={criteria} apply={setCriteria} close={closeFilter}/>}
    {narrow&&filterable.length>0&&<button type="button" className="quiet mobile-column-filter"
      onClick={e=>edit({button:e.currentTarget,key:filterable[0],choices:filterable})}>{english?'Filter by column':'按列筛选'}</button>}
    {cols.length>2&&(adapt||narrow||typeof title==='string'&&title.includes('均质材料'))&&<details className="column-options" open><summary>{t('列设置')}</summary>
      {cols.map(c=><label key={c} className="check"><input type="checkbox" checked={visible.includes(c)}
        disabled={visible.length===1&&visible[0]===c} onChange={e=>choose(e.target.checked?[...visible,c]:visible.filter(k=>k!==c))}/>{header(c)}</label>)}
      <button type="button" className="link" onClick={()=>choose(initial)}>{t('恢复默认字段')}</button></details>}
    {overflow.x&&<p className="scroll-hint" id={hint}>{t('左右滚动可查看其他列。')}</p>}
    <div ref={surface} className="scroll scroll-table scroll-cards"
      data-overflow-x={overflow.x||undefined} tabIndex={overflow.x||overflow.y?0:undefined}
      role={overflow.x||overflow.y?'region':undefined} aria-label={overflow.x||overflow.y?caption:undefined}
      aria-describedby={overflow.x?hint:undefined}>
      <FlexibleTable ref={body} tableId={pref} className="workbench-table" role="table" aria-label={caption}>
        <thead role="rowgroup"><tr role="row">{visible.map(c=><th key={c} data-field={c} data-keep={c==='select'||undefined} scope="col" role="columnheader">{filterable.includes(c)?
          <span className="filter-heading"><span className="heading-label">{header(c)}</span><ColumnButton label={header(c)} active={!!criteria[c]} open={button=>edit({key:c,button})}/></span>:header(c)}</th>)}
          {(actions||!!hidden.length)&&<th scope="col" role="columnheader" className="sticky-actions">{t('操作')}</th>}</tr></thead>
        <tbody role="rowgroup">{rows.map((row,i)=>{
          const detail=rowDetail?.(row);
          return <React.Fragment key={i}><tr role="row" className={row.delta&&row.delta!=='相同'?'changed':''}>
          {visible.map(c=><td role="cell" key={c}>
            <span className="mobile-cell-label" aria-hidden="true">{header(c)}</span>
            <span className="table-value">{renderCell?.(c,row)??(named&&supplierKeys.includes(c)&&row[c]?
              <SupplierIdentity code={row[c]} name={row.supplier_name}/>:cell(c,row[c],t))}</span></td>)}
          {(actions||!!hidden.length)&&<td role="cell" className="sticky-actions">{actions?.(row)}
            {!!hidden.length&&<details className="row-more"><summary>{t('更多')}</summary><dl>{hidden.map(c=><React.Fragment key={c}>
              <dt>{header(c)}</dt><dd>{renderCell?.(c,row)??(named&&supplierKeys.includes(c)&&row[c]?
              <SupplierIdentity code={row[c]} name={row.supplier_name}/>:cell(c,row[c],t))}</dd></React.Fragment>)}</dl></details>}</td>}
        </tr>
        {detail&&<tr role="row" className="expanded-record"><td data-keep="true" role="cell"
          colSpan={visible.length+(actions||hidden.length?1:0)}>{detail}</td></tr>}
        </React.Fragment>;})}</tbody>
      </FlexibleTable>
    </div>
  </>;
}
export function SearchTable({rows:inputRows=[],cols,actions,headerFilters=true,filterColumns,filters={},selectedFilters,onFiltersChange,columnLabels={},mobileColumns,compactColumns,defaultColumns,empty,searchLabel,searchPlaceholder='搜索编码、名称或状态',searchColumns=cols,paginate=true,pageSizes=[10,20,40],initialPageSize,toolbarActions,renderCell,resultTable:ResultTable=Table,onScopeChange,staffTasks}) {
  const panel=useContext(PanelContext);
  const english=useContext(SupplierLanguage)==='en';
  const t=useSupplierText();
  const user=useContext(Context)?.data?.user;
  const saved=staffTasks?.memory.current;
  const [columnFilters,updateColumns]=useState(()=>saved?.columnFilters??{});
  const enriched=useNamedRows(inputRows,['reviewer','reader'].includes(user?.role)&&cols.some(c=>supplierKeys.includes(c)),user?.help_history_scope);
  const rows=matchColumns(enriched,columnFilters,english);
  const [q,query]=useState(()=>saved?.q??''),[localFilters,setLocalFilters]=useState({}),[page,setPage]=useState(()=>saved?.page??0);
  const chosen=selectedFilters??localFilters,filter=onFiltersChange??setLocalFilters;
  const [pageSize,setPageSize]=useState(()=>saved?.pageSize??initialPageSize??(window.matchMedia('(max-width: 640px)').matches?pageSizes[0]:pageSizes[1]??pageSizes[0]));
  const top=useRef(null);
  // Free-text filters refer to the labels in the previous language. Keep structured selections.
  useLanguageChange(english,()=>{query('');updateColumns({});setPage(0);onScopeChange?.();});
  const choices=(options,selection=chosen)=>typeof options==='function'?options(selection):options;
  function changeFilter(key,value){
    const next={...chosen,[key]:value};
    for(const [column,options] of Object.entries(filters)){
      if(next[column]&&!choices(options,next).includes(next[column]))delete next[column];
    }
    onScopeChange?.();filter(next);setPage(0);
  }
  const rawTerm=q.trim().toLowerCase(),deferredTerm=useDeferredValue(rawTerm);
  const term=onScopeChange||staffTasks?rawTerm:deferredTerm;
  const result=useMemo(()=>{
    const active=Object.entries(chosen).filter(([,v])=>v);
    if(!term&&!active.length)return rows;
    return rows.filter(r=>active.every(([k,v])=>[].concat(r[k]||[]).includes(v))&&(!term||searchColumns.some(k=>{
      if(supplierKeys.includes(k)&&searchText(r,k,english).includes(term))return true;
      const value=fmt(tableValue(k,r[k]));
      return value.toLowerCase().includes(term)||String(tableDateValue(k,value)).toLowerCase().includes(term)
        ||(english&&supplierText('en',value).toLowerCase().includes(term));
    })));
  },[rows,chosen,term,searchColumns,english]);
  const filtered=Boolean(term||Object.values(chosen).some(Boolean)||staffTasks&&Object.values(columnFilters).some(Boolean));
  const criteria=staffTasks?.enabled?taskQuery(staffTasks.scope,q,chosen,columnFilters):'';
  const remote=useStaffTasks(criteria&&criteria+'&offset='+page*pageSize+'&limit='+pageSize,staffTasks?.data,q.trim()?250:0);
  const prefix=remote?.result?.total||0;
  const total=prefix+result.length;
  const pages=paginate?Math.max(1,Math.ceil(total/pageSize)):1;
  const shownPage=Math.min(page,pages-1);
  const memory=staffTasks?.memory;
  useEffect(()=>{
    if(memory)memory.current={q,columnFilters,page,pageSize};
  },[memory,q,columnFilters,page,pageSize]);
  useEffect(()=>{
    if(remote?.result&&page!==shownPage)setPage(shownPage);
  },[remote?.result,page,shownPage]);
  const start=shownPage*pageSize;
  const end=Math.min(start+pageSize,total);
  // Certifications come first. Only a page crossing that boundary also needs local rows.
  const pageRows=remote?[
    ...(remote.result?.tasks||[]).map(staffTasks.convert),
    ...result.slice(Math.max(0,start-prefix),Math.max(0,end-prefix))
  ]:paginate?result.slice(start,end):result;
  const waiting=remote&&(remote.pending||page!==shownPage);
  const count=remote?.error?'':waiting?'正在读取流程…':english
    ? (pages>1?`${start+1}–${end} of ${total} records`:`${total} ${total===1?'record':'records'}`)
    : `${pages>1?`第 ${start+1}–${end} 条，共 `:'共 '}${total} 条`;
  function move(next,returnToTop=false) {
    onScopeChange?.();
    setPage(next);
    if(returnToTop) requestAnimationFrame(()=>{
      top.current?.scrollIntoView({block:'start'});
      top.current?.focus({preventScroll:true});
    });
  }
  function controls(returnToTop=false) {
    return <Pager page={shownPage+1} pages={pages} onChange={n=>move(n-1,returnToTop)}
      label={english?`${t(panel||'记录')} pagination`:`${panel||'记录'}翻页`}
      previousLabel={t('上一页记录')} nextLabel={t('下一页记录')}/>;
  }
  return <><div ref={top} tabIndex={-1} className="toolbar search-toolbar"><input type="search" aria-label={t(searchLabel)||(english?`Search ${t(panel||'记录')}`:`搜索${panel||'记录'}`)} placeholder={t(searchPlaceholder)} maxLength={staffTasks?200:undefined} value={q} onChange={e=>{onScopeChange?.();query(e.target.value);setPage(0)}}/>
    {Object.entries(filters).map(([k,options])=>{
      const field=columnLabels[k]||labels[k]||k;
      return <select key={k} aria-label={t(field)} value={chosen[k]||''} onChange={e=>changeFilter(k,e.target.value)}>
        <option value="">{english?`All ${t(field)}`:`全部${field}`}</option>{choices(options).map(v=><option key={v} value={v}>{t(fmt(tableDateValue(k,v)))}</option>)}</select>;
    })}
      {filtered&&<Btn quiet onClick={()=>{onScopeChange?.();query('');filter({});updateColumns({});setPage(0);}}>{t('清除筛选')}</Btn>}
      {!waiting&&!remote?.error&&toolbarActions?.(result,pageRows,remote?{criteria,prefix}:undefined)}
      <small className="table-count" role="status">{count}</small></div>
    {remote?.error?<div className="actions"><ErrorText error={remote.error}/><Btn quiet onClick={remote.reload}>重新读取流程列表</Btn></div>:!waiting&&<>
    {paginate&&total>pageSizes[0]&&<div className="table-paging">
      <label>{t('每页')}<select value={pageSize} onChange={e=>{onScopeChange?.();setPageSize(Number(e.target.value));setPage(0)}}>
        {pageSizes.map(n=><option key={n} value={n}>{english?n:`${n} 条`}</option>)}</select></label>
      {pages>1&&controls()}
    </div>}
    <ResultTable key={shownPage} headerFilters={headerFilters} columnFilters={columnFilters} filterColumns={filterColumns}
      onColumnFiltersChange={values=>{onScopeChange?.();updateColumns(values);setPage(0)}} onScopeChange={onScopeChange} rows={pageRows} cols={cols} actions={actions} columnLabels={columnLabels}
      mobileColumns={mobileColumns} compactColumns={compactColumns} defaultColumns={defaultColumns} empty={filtered?'没有符合搜索条件的记录。':empty} renderCell={renderCell} />
    {pages>1&&mobileColumns&&<div className="mobile-table-paging">{controls(true)}</div>}</>}</>;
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
  if(result.diff)return <><p>{t('重开的认证任务')} {fmt(result.tasks)}</p><Table rows={result.diff} cols={['field','before','after']}/></>;
  return result.saved?<p className="good">{t('已保存')}</p>:<Table rows={[result]} cols={Object.keys(result)}/>;
}
