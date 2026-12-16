import React,{useEffect,useState} from 'react';
import Pager from './Pager';
import {api,localMinute} from './domain';
import {ErrorText,Field,Panel,Table} from './ui';

export default function AuditRegister(){
  const [fields,setFields]=useState({actor:'',action:'',start:'',end:''}),[filter,setFilter]=useState(fields);
  const [paging,setPaging]=useState({page:1}),[list,setList]=useState(null),[error,setError]=useState('');
  const qs=new URLSearchParams(filter).toString();
  useEffect(()=>{
    const ctrl=new AbortController();
    setList(null);setError('');
    api('/api/audit-register?'+qs+'&'+new URLSearchParams(paging),undefined,ctrl.signal)
      .then(data=>{if(!ctrl.signal.aborted)setList(data)}).catch(e=>{if(!ctrl.signal.aborted)setError(e.message)});
    return ()=>ctrl.abort();
  },[qs,paging]);
  return <Panel title="操作记录"><form className="toolbar" onSubmit={e=>{e.preventDefault();setFilter(fields);setPaging({page:1})}}>
    {Object.entries({actor:'姓名或工号',action:'动作',start:'开始日期',end:'结束日期'}).map(([key,label])=><Field key={key} label={label}
      type={['start','end'].includes(key)?'date':'search'} value={fields[key]} onChange={v=>setFields({...fields,[key]:v})}/>)}
    <button>查询</button><a href={'/api/audit-register?'+qs+'&export=1'}>导出当前查询</a></form><ErrorText error={error}/>
    {list&&<><Table rows={list.records} cols={['created','actor','action']} columnLabels={{created:'操作时间（北京时间）'}}
      renderCell={(column,row)=>column==='created'?localMinute(row.created,{alreadyLocal:true}):undefined}/>
      <Pager label="操作记录" page={list.page} pages={Math.ceil(list.total/list.page_size)} count={'共 '+list.total+' 条'}
        onChange={page=>setPaging({page,through:list.through})}/></>}
  </Panel>;
}
