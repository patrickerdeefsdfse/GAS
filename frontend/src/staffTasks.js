import {useEffect,useMemo,useState} from 'react';
import {api,isStaffPending} from './domain';

const route='/api/staff/tasks?';
const jsonFilters=values=>JSON.stringify(Object.fromEntries(Object.entries(values).filter(([,value])=>value)));

export function taskQuery(scope,q,filters,columns){
  return new URLSearchParams({scope,q:q.trim(),filters:jsonFilters(filters),columns:jsonFilters(columns)}).toString();
}

export async function readStaffTasks(query,data,signal){
  const reply=await api(route+query,undefined,signal);
  const {tasks,total}=reply;
  const params=new URLSearchParams(query);
  const inbox=params.get('scope')==='inbox';
  const offset=Number(params.get('offset')||0),limit=Number(params.get('limit')||1);
  // Never include task rows in a different supplier/survey scope, even for a stale deep link.
  if(!Array.isArray(tasks)||!Number.isSafeInteger(total)||total<0||
      tasks.length!==Math.max(0,Math.min(total-offset,limit))||
      tasks.some(row=>row.kind==='环保调查'||inbox&&!isStaffPending(row,data.user))){
    throw Error('流程范围或数量已变化，请重新读取。');
  }
  return reply;
}

// Only show a response belonging to the current overview, filters and page.
// A refreshed overview invalidates the current page even when the same query is selected.
export function useStaffTasks(query,data,delay=0){
  const [reply,receive]=useState(null),[attempt,retry]=useState(0);
  const key=useMemo(()=>({query,data,attempt}),[query,data,attempt]);
  useEffect(()=>{
    if(!key.query)return;
    const request=new AbortController();
    const timer=setTimeout(async()=>{
      try{
        const result=await readStaffTasks(key.query,key.data,request.signal);
        if(!request.signal.aborted)receive({key,result});
      }catch(error){if(!request.signal.aborted)receive({key,error});}
    },delay);
    return ()=>{clearTimeout(timer);request.abort();};
  },[key,delay]);
  if(!query)return null;
  const current=reply?.key===key;
  const sameQuery=reply?.key?.query===query;
  return {pending:!current,result:sameQuery?reply.result:null,error:current?reply.error:null,reload:()=>retry(value=>value+1)};
}
