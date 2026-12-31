import React,{useEffect,useState} from 'react';
import {api,localMinute} from './domain';
import {AnnouncementDialog} from './Communications';
import {Btn,ErrorText,Table} from './ui';

export const activityNames={missing:'未建账号',disabled:'账号已停用',pending_activation:'待激活',
  activated_no_login:'已激活未登录',active_30d:'近 30 天活跃',inactive_30d:'超过 30 天未活跃',zombie:'长期未活跃'};
export const activityFilters=[['enabled','已启用'],['pending_activation','待激活或首次登录'],
  ['active_30d','近 30 天活跃'],['inactive_30d','超过 30 天未活跃'],['zombie','长期未活跃']];
export const activityOptions=[['all','全部'],...activityFilters,['missing',activityNames.missing],
  ['disabled',activityNames.disabled],['awaiting_activation',activityNames.pending_activation],
  ['activated_no_login',activityNames.activated_no_login]];
export const supplierOptions=[['','全部'],['1','有效'],['0','停用']];
const loginOptions=[['','全部'],['seen','已登录'],['never','从未登录'],['range','日期区间']];

function DirectoryFilter({title,options,value,dates,onApply,close}){
  const [choice,choose]=useState(value);
  const [start,setStart]=useState(dates?.login_from||''),[end,setEnd]=useState(dates?.login_to||'');
  const range=choice==='range';
  const error=range&&(!start&&!end?'至少选择一个日期':start&&end&&start>end?'开始日期不能晚于结束日期':'');
  function apply(next){
    close();
    onApply(next,next==='range'?{login_from:start,login_to:end}:{});
  }
  return <>
    <select aria-label={title+'筛选'} autoFocus value={choice} onChange={e=>choose(e.target.value)}>
      {options.map(([key,name])=><option key={key} value={key}>{name}</option>)}
    </select>
    {range&&<>
      <label>开始日期<input type="date" value={start} max={end||'9999-12-31'} onChange={e=>setStart(e.target.value)}/></label>
      <label>结束日期<input type="date" value={end} min={start} max="9999-12-31" onChange={e=>setEnd(e.target.value)}/></label>
      <span className="hint" role="status">{error||'按北京时间筛选，含起止当天。'}</span>
    </>}
    <div className="column-search-actions">
      <button type="button" className="quiet" onClick={()=>apply(options[0][0])}>清除本列</button>
      <button type="button" disabled={!!error} onClick={()=>apply(choice)}>筛选</button>
    </div>
  </>;
}

// Header and toolbar use the same source of truth. Only ordinary text searches
// belong in catalog.columns; the three structured filters have dedicated API keys.
export function supplierTableFilters(table,manages,supplierState,setSupplierState,activity,setActivity,login,setLogin){
  const columnFilters={...table.columnFilters},columnEditors={};
  function add(key,title,options,value,onApply,dates){
    columnEditors[key]=close=><DirectoryFilter key={key} {...{title,options,value,onApply,dates,close}}/>;
    if(value!==options[0][0])columnFilters[key]=value==='range'?
      (dates.login_from||'不限')+' 至 '+(dates.login_to||'不限'):options.find(([id])=>id===value)?.[1];
  }
  add('supplier_status','供应商状态',supplierOptions,supplierState,setSupplierState);
  if(manages){
    add('activity_label','活跃状态',activityOptions,activity,setActivity);
    add('display_login','最近登录',loginOptions,login.login||'',
      (value,dates)=>setLogin(value?{login:value,...dates}:{}),login);
  }
  function onColumnFiltersChange({supplier_status,activity_label,display_login,...text}){
    if(!supplier_status)setSupplierState('');
    if(!activity_label)setActivity('all');
    if(!display_login)setLogin({});
    table.onColumnFiltersChange(text);
  }
  return {columnFilters,columnEditors,onColumnFiltersChange,filterColumns:[...table.filterColumns,...Object.keys(columnEditors)]};
}

export function invitationFeedback(result){
  const label=result.purpose==='activate'?'首次激活链接':result.purpose==='recover'?'密码重置链接':'密码设置链接';
  const seconds=result.expires_in;
  const valid=Number.isInteger(seconds)&&seconds>0?
    (seconds%86400===0?seconds/86400+' 天':seconds%3600===0?seconds/3600+' 小时':Math.ceil(seconds/60)+' 分钟'):'';
  return label+'已发至登记邮箱'+(valid?'，'+valid+'内有效':'')+'。';
}

export function SupplierActivityDetail({supplier,onClose,onChange,save,canManageAccounts}){
  const [record,setRecord]=useState(null),[error,setError]=useState(null),[feedback,setFeedback]=useState('');
  const [busy,setBusy]=useState(false),[confirm,setConfirm]=useState(false),[refresh,setRefresh]=useState(0);
  useEffect(()=>{
    const request=new AbortController();
    setRecord(null);setError(null);
    api('/api/admin/supplier-activity?'+new URLSearchParams({supplier}),undefined,request.signal)
      .then(r=>{if(!request.signal.aborted)setRecord(r);})
      .catch(e=>{if(!request.signal.aborted)setError(e);});
    return ()=>request.abort();
  },[supplier,refresh]);
  async function act(action){
    if(busy||!canManageAccounts)return;
    setBusy(true);setError(null);setFeedback('');
    try{
      if(action==='disable'){
        await save('supplier_account',{supplier,enabled:false});
        setFeedback('账号已停用，已有登录会话已失效。');
      }else{
        const result=await api('/api/admin/supplier-invite',{supplier,purpose:action});
        setFeedback(invitationFeedback(result));
      }
      setConfirm(false);onChange();setRefresh(n=>n+1);
    }catch(e){setError(e);}
    finally{setBusy(false);}
  }
  return <AnnouncementDialog title={supplier+' · 账号活跃明细'} onClose={onClose}>
    <ErrorText error={error}/>{!record&&error&&<Btn quiet onClick={()=>setRefresh(n=>n+1)}>重新加载</Btn>}
    {!record&&!error&&<p role="status">正在读取账号活动…</p>}
    {record&&<>
      <dl className="admin-inline-fields">
        <div><dt>活跃状态</dt><dd>{activityNames[record.activity_status]}</dd></div>
        <div><dt>最近登录</dt><dd>{record.last_login_at?localMinute(record.last_login_at):'从未登录'}</dd></div>
        <div><dt>最近业务操作</dt><dd>{record.last_action_label||'—'} {localMinute(record.last_action_at)}</dd></div>
        <div><dt>最近邀请</dt><dd>{localMinute(record.last_invite_at)||'—'}</dd></div>
      </dl>
      <h3>最近登录</h3>
      <Table rows={record.logins.map(r=>({...r,time:localMinute(r.at)}))} cols={['time','ip','device']}
        columnLabels={{time:'登录时间',ip:'登录 IP',device:'设备'}} empty="暂无登录记录"/>
      <h3>最近业务操作</h3>
      <Table rows={record.actions.map(r=>({...r,time:localMinute(r.at)}))} cols={['time','label','summary']}
        columnLabels={{time:'操作时间',label:'操作',summary:'业务摘要'}} empty="暂无业务操作记录"/>
      {canManageAccounts&&<div className="actions">
        {record.can_resend_activation&&<Btn quiet disabled={busy} onClick={()=>act('activate')}>重发激活邀请</Btn>}
        {record.can_send_recovery&&<Btn quiet disabled={busy} onClick={()=>act('recover')}>发送密码重置链接</Btn>}
        {!['disabled','missing'].includes(record.activity_status)&&!confirm&&<Btn quiet disabled={busy} onClick={()=>setConfirm(true)}>停用账号</Btn>}
        {confirm&&<><span>停用将结束本账号的现有会话。</span>
          <Btn disabled={busy} onClick={()=>act('disable')}>确认停用</Btn><Btn quiet disabled={busy} onClick={()=>setConfirm(false)}>取消</Btn></>}
      </div>}
    </>}
    {feedback&&<p role="status">{feedback}</p>}
  </AnnouncementDialog>;
}
