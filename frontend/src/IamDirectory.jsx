import React,{useEffect,useState} from 'react';
import {api,localMinute} from './domain';
import {Btn,ErrorText,Field,Table} from './ui';
import {CatalogControls} from './Catalog';

const iamStates=[['','全部'],['1','已启用'],['0','已停用'],['2','已锁定'],['3','申请中'],
  ['4','审批未通过'],['5','等待中'],['7','已关闭'],['-1','已删除']];
const platformStates={missing:'未开通',enabled:'已启用',disabled:'已停用'};
const headings={account_no:'IAM 工号 / 账号',display_name:'员工姓名',status_label:'IAM 状态',
  gpm_account_state:'GPM 账号状态',source_created_at:'IAM 创建时间',source_updated_at:'IAM 更新时间'};
const emptyFilters={account_no:'',display_name:'',status:'',gpm_account_state:''};
const limit=20;

function DirectoryResults(){
  const [filters,setFilters]=useState(emptyFilters),[page,setPage]=useState(1);
  const [result,setResult]=useState(null),[attempt,setAttempt]=useState(0);
  const params=new URLSearchParams({page,limit});
  for(const [key,value] of Object.entries(filters))if(value.trim())params.set(key,value.trim());
  const url='/api/admin/iam-directory?'+params;
  useEffect(()=>{
    const controller=new AbortController();
    const timer=setTimeout(()=>{
      api(url,undefined,controller.signal).then(data=>{
        if(!controller.signal.aborted)setResult({url,attempt,data});
      }).catch(error=>{
        if(!controller.signal.aborted)setResult({url,attempt,error:error.message});
      });
    },160);
    return ()=>{clearTimeout(timer);controller.abort()};
  },[url,attempt]);
  function update(key,value){
    setPage(1);
    setFilters(old=>({...old,[key]:value}));
  }
  const current=result?.url===url&&result.attempt===attempt?result:null;
  const data=current?.data;
  const catalog={page,limit,setPage,total:data?.total||0,loading:!current};
  const rows=(data?.rows||[]).map(r=>({...r,
    source_created_at:localMinute(r.source_created_at,{alreadyLocal:true}),
    source_updated_at:localMinute(r.source_updated_at,{alreadyLocal:true}),
    gpm_account_state:platformStates[r.gpm_account_state]||'—'}));
  return <>
    <div className="toolbar">
      <Field label="工号 / IAM 账号" type="search" maxLength={196} value={filters.account_no} onChange={v=>update('account_no',v)}/>
      <Field label="员工姓名" type="search" maxLength={200} value={filters.display_name} onChange={v=>update('display_name',v)}/>
      <Field label="IAM 状态" aria-label="IAM 状态" value={filters.status} options={iamStates} onChange={v=>update('status',v)}/>
      <Field label="GPM 账号状态" aria-label="GPM 账号状态" value={filters.gpm_account_state} options={[['','全部'],...Object.entries(platformStates)]}
        onChange={v=>update('gpm_account_state',v)}/>
    </div>
    {current?.error?<><ErrorText error={current.error}/><Btn quiet onClick={()=>setAttempt(n=>n+1)}>重新读取</Btn></>:<>
      {data&&<><p className="hint">共 {data.total} 个账号 · {data.last_sync_at?'最近同步 '+localMinute(data.last_sync_at):'尚无同步记录'}</p>
        <Table rows={rows} cols={Object.keys(headings)} columnLabels={headings} label="IAM 员工账号"
          headerFilters={false} empty="没有符合条件的账号" mobileColumns={['account_no','display_name','status_label','gpm_account_state']}/></>}
      <CatalogControls catalog={catalog}/>
    </>}
  </>;
}

export default function IamDirectory(){
  const [expanded,setExpanded]=useState(false);
  return <section className="panel" aria-labelledby="iam-directory-heading">
    <details className="panel-disclosure" onToggle={e=>setExpanded(e.currentTarget.open)}>
      <summary><h2 className="panel-title" id="iam-directory-heading">IAM 员工账号目录</h2></summary>
      {expanded&&<DirectoryResults/>}
    </details>
  </section>;
}
