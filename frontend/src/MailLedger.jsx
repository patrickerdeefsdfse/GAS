import React,{useEffect,useState} from 'react';
import {api,localMinute} from './domain';
import {Btn,ErrorText,Field,SupplierIdentity,Table,useApp} from './ui';
import {AnnouncementDialog} from './Communications';
import Pager from './Pager';
import './mail-ledger.css';

const kinds=['任务下发','任务退回','认证催办','调查催办','报告更新','新公告','矿产调查下发','矿产调查退回',
  '矿产调查整改','矿产调查到期提醒','矿产调查逾期催办','矿产调查移除计划到期提醒','矿产调查移除计划逾期催办'];
const statuses=['已投递','投递中','待核实','投递失败','待重试','未投递'];
const columns={time:'投递时间',vendor:'供应商',recipient:'收件邮箱',subject:'邮件主题',kind:'通知类型',notice_count:'通知数',status:'投递状态'};
const emptyFilters={q:'',status:'',kind:'',start:'',end:''};

function MailRead({path,children}) {
  const [result,setResult]=useState(null),[error,setError]=useState(null),[attempt,retry]=useState(0);
  useEffect(()=>{
    const request=new AbortController();
    setResult(null);setError(null);
    api('/api/admin/mail-ledger'+path,undefined,request.signal)
      .then(data=>{if(!request.signal.aborted)setResult(data);})
      .catch(err=>{if(!request.signal.aborted)setError(err);});
    return ()=>request.abort();
  },[path,attempt]);
  if(error)return <><ErrorText error={error}/><Btn quiet onClick={()=>retry(n=>n+1)}>重新读取</Btn></>;
  return result?children(result):<p role="status">正在读取邮件记录…</p>;
}

function mailCell(key,row) {
  if(key==='time')return localMinute(row.sent_at||row.created_at)||'—';
  if(key==='vendor')return <SupplierIdentity code={row.supplier} name={row.supplier_name}/>;
  if(key==='subject')return row.has_body?row.subject:<span className="hint">历史通知未留存邮件原文</span>;
  if(key==='status'){
    const tone=row.status==='已投递'?'pass':['投递失败','未投递'].includes(row.status)?'fail':'pending';
    return <span className={'status '+tone}>{row.status}</span>;
  }
}

function MailDetail({row}) {
  return <div className="mail-detail">
    {row.subject&&<h3>{row.subject}</h3>}
    <dl>
      <dt>供应商</dt><dd>{mailCell('vendor',row)}</dd>
      <dt>收件邮箱</dt><dd>{row.recipient}</dd>
      <dt>投递状态</dt><dd>{mailCell('status',row)}</dd>
      <dt>尝试时间</dt><dd>{localMinute(row.created_at)||'—'}</dd>
      <dt>成功时间</dt><dd>{localMinute(row.sent_at)||'—'}</dd>
      {row.attachments?.length>0&&<><dt>附件名称</dt><dd>{row.attachments.map((name,i)=><div key={i}>{name}</div>)}</dd></>}
    </dl>
    {row.has_body?<><h3>邮件原文</h3><div className="mail-body">{row.body}</div></>:
      <p className="hint">历史通知未留存邮件原文，仅可查看已有投递信息。这条通知可能与其他通知合并发送。</p>}
    <h3>通知明细</h3>
    {row.notices.map(note=>{
      const label=[note.kind,note.ref,'通知编号 '+note.notice_id].filter(Boolean).join(' · ');
      return row.has_body&&note.body?<details key={note.notice_id}><summary>{label}</summary>
        <div className="mail-body">{note.body}</div></details>:<p key={note.notice_id}>{label}</p>;
    })}
  </div>;
}

function MailList() {
  const [draft,setDraft]=useState(emptyFilters),[filters,setFilters]=useState(emptyFilters);
  const [page,setPage]=useState(1),[refresh,setRefresh]=useState(0),[selected,setSelected]=useState(null);
  const field=key=>({value:draft[key],onChange:value=>setDraft({...draft,[key]:value})});
  const params=new URLSearchParams({page,limit:20});
  for(const [key,value] of Object.entries(filters))if(value.trim())params.set(key,value.trim());
  function search(next){
    setDraft(next);setFilters(next);setPage(1);setRefresh(n=>n+1);
  }
  const invalid=draft.start&&draft.end&&draft.start>draft.end;
  return <>
    <p className="hint">仅记录供应商业务通知，不收录验证码、账号激活和密码重置邮件。新记录按每次投递展示，历史记录按通知展示。</p>
    <form className="mail-filters" onSubmit={e=>{e.preventDefault();if(!invalid)search(draft);}}>
      <Field label="搜索邮件" type="search" maxLength={200} placeholder="供应商代码、名称、邮箱、主题、业务编号或正文" {...field('q')}/>
      <Field label="通知类型" options={[[ '', '全部类型' ],...kinds]} {...field('kind')}/>
      <Field label="投递状态" options={[[ '', '全部状态' ],...statuses]} {...field('status')}/>
      <Field label="开始日期" type="date" {...field('start')}/>
      <Field label="结束日期" type="date" {...field('end')}/>
      <button type="submit" disabled={!!invalid}>查询邮件</button>
      <Btn quiet onClick={()=>search(emptyFilters)}>重置</Btn>
    </form>
    {invalid&&<ErrorText error="开始日期不能晚于结束日期。"/>}
    <p className="hint">时间按北京时间显示。已投递表示邮件服务器已接收，无法判断收件人是否已读。未成功时显示尝试时间。</p>
    <MailRead key={refresh+'-'+page} path={'?'+params}>{result=><>
      <Table rows={result.rows} cols={Object.keys(columns)} label="业务邮件记录" columnLabels={columns}
        headerFilters={false} renderCell={mailCell} empty="没有符合条件的业务邮件记录。"
        actions={row=><Btn link aria-haspopup="dialog" onClick={()=>setSelected(row.id)}>{row.has_body?'查看原文':'查看详情'}</Btn>}/>
      <Pager label="业务邮件分页" page={result.page} pages={Math.ceil(result.total/result.limit)} count={'共 '+result.total+' 条记录'} onChange={setPage}/>
    </>}</MailRead>
    {selected&&<AnnouncementDialog title="业务邮件详情" onClose={()=>setSelected(null)}>
      <MailRead key={selected} path={'/'+encodeURIComponent(selected)}>{row=><MailDetail row={row}/>}</MailRead>
    </AnnouncementDialog>}
  </>;
}

export default function MailLedger() {
  const {data:{user}}=useApp(),[open,setOpen]=useState(false);
  if(user.role!=='reviewer'||user.supplier)return null;
  return <section className="panel" aria-label="业务邮件台账">
    <details className="panel-disclosure" onToggle={e=>setOpen(e.currentTarget.open)}>
      <summary><h2 className="panel-title">业务邮件台账</h2></summary>
      {open&&<MailList key={user.name}/>}
    </details>
  </section>;
}
