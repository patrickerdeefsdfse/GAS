import React,{useEffect,useState} from 'react';
import {api,localMinute} from './domain';
import {Btn,ErrorText,Field,Panel,Table} from './ui';

export default function AuditRegister(){
  const [fields,setFields]=useState({actor:'',action:'',start:'',end:''}),[filter,setFilter]=useState(fields);
  const [pages,setPages]=useState(['']),[list,setList]=useState(null),[error,setError]=useState('');
  const qs=new URLSearchParams(filter).toString();
  useEffect(()=>{
    const ctrl=new AbortController();
    setList(null);setError('');
    api('/api/audit-register?'+qs+'&before='+pages.at(-1),undefined,ctrl.signal).then(setList).catch(e=>{if(!ctrl.signal.aborted)setError(e.message)});
    return ()=>ctrl.abort();
  },[qs,pages]);
  return <Panel title="操作记录"><form className="toolbar" onSubmit={e=>{e.preventDefault();setFilter(fields);setPages([''])}}>
    {Object.entries({actor:'姓名或工号',action:'动作',start:'开始日期',end:'结束日期'}).map(([key,label])=><Field key={key} label={label}
      type={['start','end'].includes(key)?'date':'search'} value={fields[key]} onChange={v=>setFields({...fields,[key]:v})}/>)}
    <button>查询</button><a href={'/api/audit-register?'+qs+'&export=1'}>导出当前查询</a></form><ErrorText error={error}/>
    {list&&<><Table rows={list.records} cols={['created','actor','action']} columnLabels={{created:'操作时间（北京时间）'}}
      renderCell={(column,row)=>column==='created'?localMinute(row.created,{alreadyLocal:true}):undefined}/>
      <div className="actions"><Btn quiet disabled={pages.length<=1} onClick={()=>setPages(pages.slice(0,-1))}>上一页</Btn>
        <span>第 {pages.length} 页</span><Btn quiet disabled={!list.next_before} onClick={()=>setPages([...pages,list.next_before])}>下一页</Btn></div></>}
  </Panel>;
}
