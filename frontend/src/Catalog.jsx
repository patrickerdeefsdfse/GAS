import Pager from './Pager';
import React,{useEffect,useRef,useState} from 'react';
import {api} from './domain';
import {Btn,ErrorText,Field,Table,useApp} from './ui';

const searchable={
  'directory-contacts':['supplier','name','job','email','phone','origin'],
  suppliers:['code','name','address','source','synced_at','contact_names'],
  items:['code','description'],boms:['project','bom'],relations:['item','supplier','supplier_name','mpn','brand','exempt'],
  contacts:['supplier','name','job','email','phone'],'role-contacts':['supplier','name','role','email','phone']
};
function sourceKey(kind,key){
  if(kind==='suppliers'&&key==='supplier_code'||kind==='items'&&key==='item_code')return 'code';
  return key;
}

export function useCatalog(kind,filters={},enabled=true,limit=20) {
  const {data}=useApp();
  const [columns,setColumns]=useState({});
  const keys=searchable[kind]||[];
  const active=Object.entries(columns).map(([k,v])=>[sourceKey(kind,k),v]).filter(([k])=>keys.includes(k));
  const tableFilters={columnFilters:columns,onColumnFiltersChange:setColumns,
    filterColumns:[...keys,...(kind==='items'?['item_code']:kind==='suppliers'?['supplier_code']:[])]};
  if(active.length)filters={...filters,columns:JSON.stringify(Object.fromEntries(active))};
  const query=new URLSearchParams(filters).toString();
  const key=kind+'?'+query;
  const [position,setPosition]=useState(null);
  const page=position?.key===key?position.page:1;
  const [state,setState]=useState(null);
  const [attempt,retry]=useState(0);
  const summary=useRef(null);
  const url='/api/catalog/'+kind+'?'+new URLSearchParams({...filters,page,limit});
  useEffect(()=>{
    if(!enabled)return;
    const controller=new AbortController();
    const timer=setTimeout(()=>{
      const cached=summary.current;
      const reuse=kind==='suppliers'&&filters.activity&&cached?.key===key&&
        cached.url!==url&&cached.data===data&&cached.attempt===attempt;
      api(reuse?url+'&activity_summary=0':url,undefined,controller.signal).then(result=>{
        if(controller.signal.aborted)return;
        const counts=result.activity_summary??(reuse?cached.counts:undefined);
        if(counts)summary.current={key,url,data,attempt,counts};
        setState({url,...result,activity_summary:counts});
      }).catch(error=>{if(!controller.signal.aborted)setState({url,error});});
    },query?120:0);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[url,query,enabled,data,attempt]);
  const current=enabled&&state?.url===url?state:null;
  return {filters,tableFilters,hasColumns:active.length>0,rows:current?.rows||[],total:current?.total||0,loading:enabled&&!current,error:current?.error,
    supplierChoices:current?.supplier_choices||[],moreSupplierChoices:current?.more_supplier_choices,
    activitySummary:current?.activity_summary,page,limit,setPage:page=>setPosition({key,page}),retry:()=>retry(n=>n+1)};
}

export function CatalogControls({catalog}) {
  const {page,limit,total,loading,error,setPage,retry}=catalog;
  if(loading)return <p role="status" className="hint">正在读取…</p>;
  if(error)return <><ErrorText error={error}/><Btn quiet onClick={retry}>重新读取</Btn></>;
  if(total<=limit&&page===1)return null;
  const pages=Math.max(1,Math.ceil(total/limit));
  return <Pager page={page} pages={pages} count={'共 '+total+' 条'} onChange={setPage}/>;
}

export function CatalogTable({kind,filters={},prepare=rows=>rows,searchLabel='搜索编码或名称',...tableProps}) {
  const [query,setQuery]=useState('');
  const catalog=useCatalog(kind,{...filters,q:query});
  return <>
    <Field label={searchLabel} type="search" value={query} onChange={setQuery}/>
    {(!catalog.loading&&!catalog.error||catalog.hasColumns)&&<Table {...tableProps} {...catalog.tableFilters} rows={prepare(catalog.rows)} empty={catalog.loading?'正在读取…':'暂无数据'}/>}
    <CatalogControls catalog={catalog}/>
  </>;
}
