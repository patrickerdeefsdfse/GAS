import {statusName,taskFlowType,TaskEvidence} from './TaskCenter';
import {emptyReturn,Rectification,ReturnFields,ReviewOwner,toReturn,useReviewClaim} from './FlowReview';
import React, {useCallback, useEffect, useId, useMemo, useRef, useState} from 'react';
import {api, associationUsage, can, decode, fmt, localMinute as dayTime, terms} from './domain';
import {Actions, Btn, ErrorText, Field, Panel, SearchTable, Table, useApp} from './ui';
import './admin-portal.css';
import {AnnouncementContent,AnnouncementDialog,AnnouncementList,AttachmentLinks,CompanyContact,latestAnnouncements,readAnnouncementFiles,readAttachmentFiles} from './Communications';
import {SupplierLearningFile} from './LearningCenter';
import PriorityTasks from './PriorityTasks';
import CertificationReview from './CertificationReview';

const tables = {
  account: {name:'账号', role:'权限', account_status:'账号状态',display_name:'员工姓名',display_source:'姓名来源'},
  supplier: {name:'供应商名称',supplier_status:'供应商状态',account_status:'账号状态',contact_confirmed:'联系方式确认日期'},
  announcement: {title:'标题', publication:'发布状态', published_time:'发布时间', updated_time:'更新时间'},
  survey: {title:terms.surveyTheme, due:terms.flowDue, task_count:'已下发', open_count:'待反馈', review_count:'待审核', closed_count:'已通过'},
  contact: {name:'联系人', job:'职务'},
};

function nextWeek(today) {
  const date = new Date(`${today}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate()+7);
  return date.toISOString().slice(0,10);
}

function useAdminWorkspace() {
  const {data,refresh} = useApp();
  const enabled = ['reader','reviewer'].includes(data.user.role);
  const [workspace,setWorkspace] = useState(null);
  const [loading,setLoading] = useState(enabled);
  const [error,setError] = useState(null);
  const load = useCallback(async signal => {
    if (!enabled) return;
    const result = await api('/api/admin/workspace',undefined,signal);
    if (!signal?.aborted) setWorkspace(result);
  },[enabled]);
  useEffect(() => {
    const request = new AbortController();
    load(request.signal).catch(e=>{if(!request.signal.aborted)setError(e);})
      .finally(()=>{if(!request.signal.aborted)setLoading(false);});
    return ()=>request.abort();
  },[load]);
  const save = async (operation,body,{updateOverview=false}={}) => {
    const result = await api('/api/admin/'+operation,body);
    try {
      await load();
      if (updateOverview) await refresh();
      setError(null);
    } catch (e) {
      setError(`操作已保存，列表刷新失败。${e.message}`);
    }
    return result;
  };
  return {workspace,loading,error,save};
}

function useSubmit() {
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState(null);
  const [message,setMessage] = useState('');
  async function submit(event,operation) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);setError(null);setMessage('');
    try {setMessage(await operation());}
    catch (e) {setError(e);}
    finally {setBusy(false);}
  }
  const feedback = <><ErrorText error={error}/>{message&&<p className="admin-success" role="status">{message}</p>}</>;
  return {busy,submit,feedback,error,clearError:()=>setError(null)};
}

function WorkspaceState({loading,error}) {
  return <>{loading&&<p role="status">正在读取页面数据…</p>}<ErrorText error={error}/></>;
}

function Dashboard({workspace,loading,error}) {
  const {data,navigate} = useApp();
  const reviewTasks = (data.tasks||[]).filter(task=>task.state==='REVIEW');
  const reviewMaterials = (data.materials||[]).filter(material=>material.state==='REVIEW').length;
  const announcements=(workspace?.announcements || []).filter(a=>a.published_at);
  const preparation=[
    [!data.suppliers?.length,'等待 ERP 同步厂商主数据','供应商管理','查看供应商'],
    [!data.boms?.length,'等待 ERP 接入项目 BOM','产品管理','查看产品'],
    [!data.rules?.some(rule=>rule.customer==='公司'&&rule.active),'尚无已发布的公司标准','麦米环保标准','查看标准'],
    [!data.templates?.some(template=>template.active),'尚无已发布的客户模板','产品管理','查看模板'],
  ].filter(([missing])=>missing);
  return <div className="admin-workspace">
    <div className="admin-metrics"><button type="button" className="admin-metric" onClick={()=>navigate?.(terms.taskList)}>
      <span>{terms.taskList}</span><strong>{reviewTasks.length+reviewMaterials}</strong>
    </button></div>
    <div className="admin-dashboard">
      <PriorityTasks tasks={reviewTasks} today={data.today}/>
      <Panel title="常用入口"><div className="admin-shortcuts">
        {[terms.taskList,'产品管理','供应商管理','环保调查','监控日志'].map(page=><Btn key={page} quiet onClick={()=>navigate?.(page)}>{page}</Btn>)}
      </div></Panel>
    </div>
      <Panel title="系统公告">
        <WorkspaceState loading={loading} error={error}/>
        {!loading&&!error&&<AnnouncementList announcements={announcements}/>}
      </Panel>
    <CompanyContact/>
    {!!preparation.length&&<Panel title="接入准备事项"><ul className="readiness-list">
      {preparation.map(([,note,page,action])=><li key={note}><span>{note}</span><Btn link onClick={()=>navigate?.(page)}>{action}</Btn></li>)}
    </ul></Panel>}
  </div>;
}

const emptyAnnouncement={title:'',content:'',published:false};

function Announcements({workspace,loading,error,save}) {
  const [edit,setEdit] = useState(emptyAnnouncement);
  const [view,setView] = useState(null);
  const [files,setFiles] = useState([]),[removed,setRemoved] = useState([]);
  const [inputVersion,setInputVersion] = useState(0);
  function choose(record) {
    setEdit(record);setFiles([]);setRemoved([]);setInputVersion(n=>n+1);
  }
  const form = useSubmit();
  const records = latestAnnouncements(workspace?.announcements || []).map(a=>({
    ...a,publication:a.published_at?'已发布':'未发布',published_time:dayTime(a.published_at),updated_time:dayTime(a.updated_at||a.created_at),
  }));
  function submit(event) {
    form.submit(event,async()=>{
      await save('announcement',{id:edit.id,title:edit.title.trim(),content:edit.content.trim(),published:edit.published,
        new_attachments:await readAnnouncementFiles(files),remove_attachments:removed});
      choose(emptyAnnouncement);
      return edit.published?'公告已发布。':'公告已保存为未发布。';
    });
  }
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    {workspace?.can_manage&&<Panel title={edit.id?'编辑公告':'新建公告'}>
      <form className="admin-form" onSubmit={submit}>
        <Field label="标题" required maxLength={150} value={edit.title} onChange={title=>setEdit({...edit,title})}/>
        <label>正文<textarea value={edit.content} required rows={4} maxLength={12000} onChange={e=>setEdit({...edit,content:e.target.value})}/></label>
        <label>添加附件（可多选，合计最多 24 MB）<input key={inputVersion} type="file" multiple
          disabled={form.busy} onChange={e=>setFiles(Array.from(e.target.files||[]))}/></label>
        {edit.attachments?.map(file=>{
          const sha=file.url.split('/').pop();
          return <label className="check" key={sha}><input type="checkbox" checked={removed.includes(sha)}
            onChange={e=>setRemoved(e.target.checked?[...removed,sha]:removed.filter(x=>x!==sha))}/>移除 {file.filename}</label>;
        })}
        <label className="check"><input type="checkbox" checked={edit.published} onChange={e=>setEdit({...edit,published:e.target.checked})}/>发布给所有供应商</label>
        <div className="actions"><button disabled={form.busy||!edit.title.trim()||!edit.content.trim()}>{form.busy?'正在保存…':'保存公告'}</button>
          {edit.id&&<Btn quiet disabled={form.busy} onClick={()=>choose(emptyAnnouncement)}>取消编辑</Btn>}
        </div>
        {form.feedback}
      </form>
    </Panel>}
    <Panel title="公告列表"><SearchTable rows={records} cols={['title','publication','published_time','updated_time']} columnLabels={tables.announcement}
      filters={{publication:['已发布','未发布']}} pageSizes={[8,16,32]} initialPageSize={8} actions={r=><>
        <Btn link aria-haspopup="dialog" onClick={()=>setView(r)}>查看</Btn>
        {workspace?.can_manage&&<Btn link onClick={()=>choose({id:r.id,title:r.title,content:r.content,published:Boolean(r.published_at),attachments:r.attachments})}>编辑</Btn>}
      </>}/></Panel>
    {view&&<AnnouncementDialog title={view.title} onClose={()=>setView(null)}><AnnouncementContent note={view}/></AnnouncementDialog>}
  </div>;
}

function PolicyEditor({policy,save,editable}) {
  const [entry,setEntry] = useState({...policy,enabled:Boolean(policy.enabled)});
  const form=useSubmit();
  const title = {task:'流程到期提醒',report:'报告到期提醒'}[policy.kind] || policy.kind;
  return <form className="admin-policy" onSubmit={e=>form.submit(e,async()=>{
    await save('reminder_policy',{kind:entry.kind,lead_days:Number(entry.lead_days),interval_days:Number(entry.interval_days),enabled:entry.enabled});
    return '提醒规则已保存。';
  })}>
    <h4>{title}</h4>
    <div className="admin-inline-fields">
      <Field label="提前提醒（天）" type="number" min={0} max={365} step={1} required readOnly={!editable} value={entry.lead_days}
        onChange={lead_days=>setEntry({...entry,lead_days})}/>
      <Field label="重复提醒间隔（天）" type="number" min={1} max={365} step={1} required readOnly={!editable} value={entry.interval_days}
        onChange={interval_days=>setEntry({...entry,interval_days})}/>
      <label className="check"><input type="checkbox" checked={entry.enabled} disabled={!editable} onChange={e=>setEntry({...entry,enabled:e.target.checked})}/>启用</label>
      {editable&&<button disabled={form.busy}>保存规则</button>}
    </div>
    {form.feedback}
  </form>;
}

function RoleEditor({user,save,onCancel}) {
  const [role,setRole]=useState(user.role);
  const [enabled,setEnabled]=useState(Boolean(user.enabled));
  const form=useSubmit();
  return <form className="admin-form" onSubmit={e=>form.submit(e,async()=>{
    await save('user_role',{name:user.name,role,enabled});
    return '员工账号权限已保存。';
  })}>
    <Field label="员工账号" value={user.name} readOnly/>
    <Field label="系统权限" value={role} onChange={setRole} options={[[ 'reader','只读'],['reviewer','内部审核']]}/>
    <label className="check"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>允许访问系统</label>
    <div className="actions"><button disabled={form.busy}>保存权限</button><Btn quiet disabled={form.busy} onClick={onCancel}>关闭编辑</Btn></div>
    {form.feedback}
  </form>;
}

function AnnouncementRetention({months,save,editable}) {
  const [value,setValue]=useState(String(months));
  const form=useSubmit();
  return <Panel title="公告保留期">
    <p className="hint">公告及附件从发布日期起保留，到期后自动下架并定期清理。修改保留期会应用到已发布的公告。</p>
    {editable?<form className="admin-form" onSubmit={event=>form.submit(event,async()=>{
      await save('announcement_retention',{months:Number(value)},{updateOverview:true});
      return '公告保留期已保存。';
    })}>
      <Field label="保留月数" required type="number" min={1} max={36} step={1} value={value} onChange={setValue}/>
      <div className="actions"><button disabled={form.busy||Number(value)===months}>保存保留期</button></div>
      {form.feedback}
    </form>:<p>{months} 个月</p>}
  </Panel>;
}

function EmployeeNameEditor({user,save,close}) {
  const [value,setValue]=useState(user.display_name||'');
  const form=useSubmit();
  return <form className="admin-form" onSubmit={e=>form.submit(e,async()=>{
    await save('user_display',{name:user.name,display_name:value,expected_name:user.display_name??null});
    close();return '已保存员工姓名。';
  })}>
    <Field label="员工账号" value={user.name} readOnly/>
    <Field label="员工姓名" value={value} onChange={setValue} required maxLength={120}/>
    <p className="hint">补录后，历史操作记录和监控日志将显示姓名及工号。IAM 回传姓名时将自动同步。</p>
    <div className="actions"><button disabled={form.busy}>保存姓名</button><Btn quiet disabled={form.busy} onClick={close}>取消</Btn></div>{form.feedback}
  </form>;
}

function Settings({workspace,loading,error,save,children}) {
  const {data} = useApp();
  const [selected,setSelected] = useState(null);
  const [nameEditor,setNameEditor]=useState(null);
  const actors=(workspace?.users||[]).map(u=>{
    const usable=u.display_name&&![u.name,u.name.slice(4)].some(s=>s.toLowerCase()===u.display_name.toLowerCase());
    return {...u,display_source:usable?(u.name_source==='iam'?'IAM 同步':'管理员补录'):'待补录',account_status:u.enabled?'已启用':'已停用'};
  });
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    <Panel title="自动提醒设置">
      <p className="hint">提醒周期适用于尚未完成的流程和需要更新的报告。发送结果可在待办任务页面查看。</p>
      {(workspace?.reminder_policies||[]).map(policy=><PolicyEditor key={policy.kind} policy={policy} save={save} editable={workspace.can_manage}/>)}
      {workspace&&!workspace.reminder_policies?.length&&<p className="hint">暂无提醒规则。</p>}
    </Panel>
    {workspace&&<AnnouncementRetention months={workspace.announcement_retention_months||6} save={save} editable={workspace.can_manage}/>}
    {workspace&&<CompanyContact editable={workspace.can_manage}/>}
    {workspace?.can_manage_users&&<Panel title="员工权限" collapsible={actors.length>10}>
      {selected&&<RoleEditor key={selected.name} user={selected} save={save} onCancel={()=>setSelected(null)}/>}
      {nameEditor&&<EmployeeNameEditor key={nameEditor.name} user={nameEditor} save={save} close={()=>setNameEditor(null)}/>}
      <SearchTable rows={actors} cols={['name','display_name','display_source','role','account_status']} columnLabels={tables.account}
        filters={{account_status:['已启用','已停用']}}
        actions={r=><>{r.display_source!=='IAM 同步'&&<Btn link onClick={()=>{setSelected(null);setNameEditor(r)}}>{r.display_source==='待补录'?'补录姓名':'更新姓名'}</Btn>}
          {r.name!==data.user.name&&<Btn link onClick={()=>{setNameEditor(null);setSelected(r)}}>编辑权限</Btn>}</>}/>
    </Panel>}
    {children}
  </div>;
}

function SupplierAccountEditor({current,save,onCancel}) {
  const [recoveryEmail,setRecoveryEmail]=useState(current.recovery_email||'');
  const [enabled,setEnabled]=useState(current.account_name?Boolean(current.enabled):true);
  const form=useSubmit();
  return <form className="admin-form" onSubmit={e=>form.submit(e,async()=>{
    const send=e.nativeEvent.submitter?.value==='invite'||!current.account_name;
    await save('supplier_account',{supplier:current.supplier_code,enabled,recovery_email:recoveryEmail,email_activation:!current.account_name});
    if(send){
      try{await api('/api/admin/supplier-invite',{supplier:current.supplier_code});}
      catch(err){throw Error('账号资料已保存。'+err.message);}
      return '密码设置链接已发至登记邮箱，10 分钟内有效。';
    }
    return '供应商账号已保存。';
  })}>
    <Field label="登录账号（供应商编码）" value={current.supplier_code} readOnly/>
    <Field label="登记邮箱（激活与找回密码）" type="email" maxLength={254} value={recoveryEmail} onChange={setRecoveryEmail} required={!current.account_name}/>
    <label className="check"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>启用供应商账号</label>
    <div className="actions"><button disabled={form.busy}>{current.account_name?'保存账号':'开通并发送激活链接'}</button>
      {current.account_name&&<button value="invite" disabled={form.busy||!enabled||!recoveryEmail}>保存并发送密码设置链接</button>}
      <Btn quiet disabled={form.busy} onClick={onCancel}>关闭编辑</Btn></div>
    {form.feedback}
  </form>;
}

function Suppliers({workspace,loading,error,save}) {
  const {data,open} = useApp();
  const [selected,setSelected] = useState('');
  const [contactSupplier,setContactSupplier] = useState('');
  const [contactQuery,setContactQuery] = useState('');
  const directory = new Map();
  for(const row of [...(data.role_contacts||[]),...(data.contacts||[])]){
    if(!directory.has(row.supplier))directory.set(row.supplier,[]);
    directory.get(row.supplier).push(row);
  }
  const contactKey=contactQuery.trim().toLowerCase();
  const supplierAccounts = new Map((workspace?.supplier_accounts||[]).map(a=>[a.supplier,a]));
  const confirmations = new Map((workspace?.supplier_confirmations||[]).map(r=>[r.supplier,r.confirmed_on]));
  const suppliers=(data.suppliers||[]).map(s=>{
    const a=supplierAccounts.get(s.code);
    const contact_rows=directory.get(s.code)||[];
    const matching=contact_rows.filter(c=>[c.name,c.email,c.phone,c.role,c.job].filter(Boolean).some(text=>String(text).toLowerCase().includes(contactKey)));
    return {...s,contact_matches:matching.length,contact_names:[...new Set(matching.map(c=>c.name).filter(Boolean))].join('、'),
      supplier_code:s.code,synced_at:dayTime(s.synced_at),account_name:a?.name,enabled:a?.enabled,recovery_email:a?.recovery_email,
      supplier_status:s.active===undefined||s.active?'有效':'停用', contact_confirmed:confirmations.get(s.code)||'待首次确认',
      account_status:workspace?.can_manage?(a?(a.enabled?'已启用':'已停用'):'未创建'):null};
  });
  const current = suppliers.find(s=>s.supplier_code===selected);
  const contacts=(data.contacts||[]).filter(c=>!contactSupplier||c.supplier===contactSupplier);
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    <Panel title="供应商账号与主数据">
      {workspace?.can_manage&&current&&<SupplierAccountEditor key={current.supplier_code} current={current} save={save} onCancel={()=>setSelected('')}/>}
      <Field label="按联系人筛选供应商" placeholder="姓名、邮箱、电话或职务" value={contactQuery} onChange={setContactQuery}/>
      <SearchTable rows={suppliers.filter(s=>!contactKey||s.contact_matches)} searchLabel="搜索厂商代码、账号或名称" searchPlaceholder="厂商代码、账号或供应商名称"
        searchColumns={['supplier_code','account_name','name','address','source']} cols={['supplier_code','name','address','source','synced_at','supplier_status','contact_names',...(workspace?.can_manage?['account_status','contact_confirmed']:[])]}
        columnLabels={{...tables.supplier,contact_names:'联系人'}} filters={{supplier_status:['有效','停用'],...(workspace?.can_manage?{account_status:['未创建','已启用','已停用']}:{})}} actions={s=><>
          {workspace?.can_manage&&<Btn link onClick={()=>setSelected(s.supplier_code)}>{s.account_name?'编辑账号':'开通账号'}</Btn>}
          <Btn link onClick={()=>setContactSupplier(s.supplier_code)}>查看联系人</Btn>
          <Btn link onClick={()=>setContactSupplier(s.supplier_code)}>查看培训档案</Btn>
        </>}/>
    </Panel>
    <SupplierLearningFile supplier={contactSupplier}/>
    <Panel title="环保联系人">
      <div className="admin-inline-fields">
        <Field label="供应商" value={contactSupplier} onChange={setContactSupplier} options={[[ '','全部供应商'],...suppliers.map(s=>[s.supplier_code,`${s.supplier_code} · ${s.name}`])]}/>
        {can(data,'contact')&&<Btn onClick={()=>open('action',{action:'contact',supplier:contactSupplier})}>新增联系人</Btn>}
      </div>
      <h4>供应商负责人</h4>
      <SearchTable rows={(data.role_contacts||[]).filter(c=>!contactSupplier||c.supplier===contactSupplier)}
        cols={['supplier','role','name','email','phone']} columnLabels={{role:'负责人类型',name:'姓名'}}/>
      <h4>其他联系人</h4>
      <SearchTable rows={contacts} cols={['supplier','name','job','email','phone']} columnLabels={tables.contact}
        actions={can(data,'contact')?r=><>
          <Btn link onClick={()=>open('action',{...r,action:'contact'})}>编辑</Btn>
          <Btn link onClick={()=>open('action',{...r,action:'remove_contact'})}>移除</Btn>
        </>:undefined}/>
    </Panel>
  </div>;
}

export function SurveyReview({task,save,attachments,replyAttachments,rectification,reviewStage}) {
  const {data,refresh} = useApp();
  const [reason,setReason]=useState('');
  const [decision,setDecision]=useState('approve');
  const [fix,setFix]=useState(emptyReturn);
  const {stage,available,ensureReview}=useReviewClaim({task_id:task.id},
    reviewStage??{reviewer:task.current_reviewer,round_token:task.round_token,can_reassign:task.can_reassign});
  const [loadedFiles,setLoadedFiles]=useState(null);
  const [loadedReplies,setLoadedReplies]=useState(null);
  const [loadedCase,setLoadedCase]=useState(null);
  const [fileError,setFileError]=useState(null);
  const form=useSubmit();
  const title=task.survey_title||task.reason||'环保调查';
  const response=task.survey_response;
  useEffect(()=>{
    if(attachments!==undefined)return;
    const controller=new AbortController();
    api('/api/tasks/'+encodeURIComponent(task.id),undefined,controller.signal)
      .then(result=>{if(!controller.signal.aborted){setLoadedFiles(result.survey_attachments||[]);
        setLoadedReplies(result.survey_reply_attachments||[]);setLoadedCase(result.rectification);}})
      .catch(error=>{if(!controller.signal.aborted)setFileError(error);});
    return ()=>controller.abort();
  },[task.id,attachments]);
  const files=attachments??loadedFiles;
  const replies=replyAttachments??loadedReplies;
  async function review(e) {
    await form.submit(e,async()=>{
      const claimed=await ensureReview();
      const payload={task_id:task.id,approve:decision==='approve',reason:reason.trim(),
        expected_round:claimed.round_token,...(decision==='return'?{rectification:toReturn(fix)}:{})};
      if(save) await save('survey_review',payload,{updateOverview:true});
      else {
        await api('/api/admin/survey_review',payload);
        await refresh();
      }
      return decision==='approve'?'已审核通过。':'已驳回，供应商可补充后重新提交。';
    });
  }
  return <article className="admin-review">
    <h4>{title} · {task.supplier}</h4>
    <p className="admin-survey-prompt">{task.survey_prompt}</p>
    <ErrorText error={fileError}/>
    {!files&&!fileError&&<p className="hint" role="status">正在读取调查附件…</p>}
    {!!files?.length&&<><h5>需求附件</h5><AttachmentLinks files={files} downloadButtons/></>}
    <dl><dt>{terms.flowNumber}</dt><dd>{task.id}</dd><dt>{terms.flowStatus}</dt><dd>{statusName(task)}</dd>
      <dt>{terms.flowDue}</dt><dd>{fmt(dayTime(task.due))}</dd>
      {response&&<><dt>供应商反馈</dt><dd>{response}</dd></>}
      {task.review_note&&<><dt>{terms.flowNote}</dt><dd>{task.review_note}</dd></>}</dl>
    {!!replies?.length&&<><h5>供应商回传文件</h5><AttachmentLinks files={replies} downloadButtons/></>}
    <Rectification detail={rectification??loadedCase} record={{task_id:task.id}} employee={data.user.role==='reviewer'}/>
    {task.state==='REVIEW'&&data.user.role==='reviewer'&&<ReviewOwner stage={stage}/>}
    {task.state==='REVIEW'&&available&&data.user.role==='reviewer'&&<form onSubmit={review}>
      {decision==='return'&&<><ReturnFields value={fix} onChange={setFix}/>
        <Field label="驳回意见" value={reason} onChange={setReason} required maxLength={2000}/></>}
      <div className="review-decision-bar"><button disabled={form.busy}>{decision==='return'?'确认驳回':'同意'}</button>
        {decision==='approve'?<button className="review-reject" type="button" disabled={form.busy} onClick={()=>setDecision('return')}>驳回</button>:
        <Btn quiet disabled={form.busy} onClick={()=>{setDecision('approve');setReason('')}}>取消驳回</Btn>}</div>
    </form>}
    {form.feedback}
  </article>;
}

export function AdminTaskDetail({task,history=false,readOnly=false,onDecided}) {
  const {data,open} = useApp();
  const [detail,setDetail]=useState(null);
  const [error,setError]=useState(null);
  useEffect(()=>{
    const request=new AbortController();
    setError(null);setDetail(null);
    api('/api/tasks/'+encodeURIComponent(task.id),undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setDetail(result);})
      .catch(e=>{if(!request.signal.aborted)setError(e);});
    return ()=>request.abort();
  },[task.id,task.state,task.submitted_at,task.round_token]);
  const record=detail?.task||task;
  const fromSnapshot=detail?.evidence_source==='certification_snapshot';
  const materials=new Map(data.materials.map(row=>[row.id,row]));
  const linked=(detail?.links||[]).map(row=>({...row,...associationUsage(row),flow_status:statusName((!fromSnapshot&&materials.get(row.material))||row)}));
  return <div className="admin-task-detail">
    {record.kind==='环保调查'&&record.state==='REVIEW'&&data.user.role==='reader'&&<p className="hint">当前账号仅可查看。办理审核需要“内部审核”权限。</p>}
    {record.kind==='环保调查'&&detail&&<SurveyReview key={[task.id,record.state,detail.review_stage?.round_token].join('|')} task={record}
      reviewStage={detail.review_stage} rectification={detail.rectification} attachments={detail.survey_attachments||[]}
      replyAttachments={detail.survey_reply_attachments||[]}/>}
    <ErrorText error={error}/>
    {!detail&&!error&&<p role="status">正在读取流程 {task.id}…</p>}
    {detail&&<>
      {record.kind!=='环保调查'&&<>
        <Panel title="流程基本信息">
          <dl className="supplier-facts cert-task-facts">
            <div><dt>{terms.flowNumber}</dt><dd>{record.id}</dd></div>
            <div><dt>物料编码</dt><dd>{fmt(record.item)}</dd></div>
            <div><dt>物料名称</dt><dd>{fmt(detail.description||record.item_name)}</dd></div>
            <div><dt>供应商</dt><dd>{fmt(record.supplier)}</dd></div>
            <div><dt>办理状态</dt><dd>{statusName(record)}{readOnly||data.user.role==='reader'?' · 仅查看':''}</dd></div>
            <div><dt>{terms.flowDue}</dt><dd>{fmt(dayTime(record.due))}</dd></div>
            <div><dt>供应商送审时间</dt><dd>{fmt(dayTime(record.submitted_at))}</dd></div>
            <div><dt>{terms.flowType}</dt><dd>{taskFlowType(record)}</dd></div>
            <div><dt>厂家型号 / 品牌</dt><dd className={!record.mpn||!record.brand?'error-msg':undefined}>{record.mpn||'待 ERP 回填'} / {record.brand||'待 ERP 回填'}</dd></div>
            <div><dt>{terms.flowIssued}</dt><dd>{fmt(dayTime(record.issued))}</dd></div>
            <div><dt>{terms.flowReceived}</dt><dd>{fmt(dayTime(record.received))}</dd></div>
            <div><dt>{terms.itemWeight}</dt><dd>{Number.isFinite(detail.item_weight_g)?fmt(detail.item_weight_g)+' g':linked.length?'待核实':'—'}</dd></div>
          </dl>
        </Panel>
        <Panel title={terms.linkSection+'（'+linked.length+' 条）'}>
          {detail.links_caption&&detail.links_caption!==terms.linkSection&&<p className="hint">{detail.links_caption}</p>}
          <Table rows={linked} cols={['material','name','revision','subpart','totalWeight','unit','flow_status']}
            columnLabels={{material:terms.materialCode,name:terms.materialName,revision:'版本',subpart:terms.subpart,
              totalWeight:terms.totalWeight,unit:terms.weightUnit,flow_status:terms.flowStatus}}
            empty="本流程暂无关联均质材料。" mobileColumns={['material','name','revision','subpart','totalWeight','unit','flow_status']}
            actions={r=><Btn link onClick={()=>open('material',{material:r.material,
              historyRevision:fromSnapshot?r.revision:undefined,historyName:r.name,flowQuery:history,readOnly:true})}>查看</Btn>}/>
        </Panel>
        <CertificationReview key={[task.id,record.state,detail.review_stage?.round_token].join('|')} task={record} detail={detail}
          readOnly={readOnly} done={onDecided}/>
      </>}
      {record.kind!=='环保调查'||record.state==='REVIEW'?<details className="admin-content-detail"><summary>查看办理记录与采购卡控</summary>
        <TaskEvidence detail={detail} readOnly={record.kind!=='环保调查'}/></details>:<TaskEvidence detail={detail}/>}
    </>}
  </div>;
}

const supplierNameOrder=new Intl.Collator('zh-CN-u-co-pinyin',{numeric:true,sensitivity:'base'});

function Surveys({workspace,loading,error,save}) {
  const {data,navigate} = useApp();
  const [title,setTitle]=useState('');
  const [prompt,setPrompt]=useState('');
  const [due,setDue]=useState(()=>nextWeek(data.today));
  const [picked,setPicked]=useState(()=>new Set());
  const [query,setQuery]=useState('');
  const [reviewId,setReviewId]=useState(null);
  const [files,setFiles]=useState([]);
  const filePicker=useRef(null);
  const supplierPicker=useRef(null);
  const fileHelp=useId();
  const form=useSubmit();
  const filter=query.toLowerCase().trim();
  const eligible=useMemo(()=>(data.suppliers||[]).filter(s=>s.active===undefined||s.active)
    .sort((a,b)=>supplierNameOrder.compare(a.name||a.code,b.name||b.code)||supplierNameOrder.compare(a.code,b.code)),[data.suppliers]);
  const suppliers=eligible.filter(s=>`${s.code} ${s.name}`.toLowerCase().includes(filter));
  const supplierNames=useMemo(()=>new Map((data.suppliers||[]).map(s=>[s.code,s.name])),[data.suppliers]);
  const tasks=(data.tasks||[]).filter(t=>t.kind==='环保调查');
  const selected=tasks.find(t=>t.id===reviewId);
  function submit(e) {
    form.submit(e,async()=>{
      const newAttachments=await readAttachmentFiles(files,'调查');
      const result=await save('survey',{title:title.trim(),prompt:prompt.trim(),due,suppliers:[...picked],
        new_attachments:newAttachments},{updateOverview:true});
      const count=result.task_count??picked.size;
      setTitle('');setPrompt('');setPicked(new Set());setQuery('');setFiles([]);
      if(filePicker.current)filePicker.current.value='';
      if(supplierPicker.current)supplierPicker.current.open=false;
      return `已向 ${count} 家供应商下发环保调查。`;
    });
  }
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    {workspace?.can_manage&&!eligible.length&&<Panel title="发起环保调查"><p className="hint">同步有效供应商后，可选择接收调查的厂商。</p>
      <Btn quiet onClick={()=>navigate?.('供应商管理')}>查看供应商</Btn></Panel>}
    {workspace?.can_manage&&!!eligible.length&&<Panel title="发起环保调查"><form className="admin-form" onSubmit={submit}>
      <div className="admin-inline-fields">
        <Field label={terms.surveyTheme} required value={title} maxLength={150} onChange={setTitle}/>
        <Field label={terms.flowDue} type="date" required min={data.today} value={due} onChange={setDue}/>
      </div>
      <label>调查要求<textarea required value={prompt} rows={4} maxLength={12000} onChange={e=>setPrompt(e.target.value)}/></label>
      <label>添加调查附件<input ref={filePicker} type="file" multiple disabled={form.busy} aria-describedby={fileHelp}
        onChange={e=>{
          const additions=Array.from(e.currentTarget.files);
          setFiles(previous=>[...previous.filter(file=>!additions.some(next=>next.name===file.name)),...additions]);
          e.currentTarget.value='';
        }}/></label>
      <p id={fileHelp} className="hint">可一次选多份，也可分次追加。同名文件重新选择后替换。附件合计最多 24 MB。</p>
      {!!files.length&&<ul className="survey-upload-list">{files.map(file=><li key={file.name}>
        {file.name} <Btn quiet disabled={form.busy} onClick={()=>setFiles(previous=>previous.filter(entry=>entry.name!==file.name))}
          aria-label={'移除 '+file.name}>移除</Btn></li>)}</ul>}
      <details ref={supplierPicker} className="admin-supplier-disclosure">
        <summary>选择供应商（已选 {picked.size} 家）</summary>
        <div className="admin-inline-fields">
          <Field label="搜索供应商" type="search" value={query} onChange={setQuery} placeholder="编码或名称"/>
          <Btn quiet disabled={picked.size===eligible.length} onClick={()=>setPicked(new Set(eligible.map(s=>s.code)))}>全选所有供应商</Btn>
          <Btn quiet disabled={!picked.size} onClick={()=>setPicked(new Set())}>清空已选</Btn>
        </div>
        <div className="admin-supplier-picker" role="group" aria-label="可选供应商">{suppliers.map(s=><label key={s.code} className="check">
          <input type="checkbox" checked={picked.has(s.code)} onChange={e=>{
            const checked=e.target.checked;
            setPicked(value=>{
              const next=new Set(value);
              if(checked)next.add(s.code);
              else next.delete(s.code);
              return next;
            });
          }}/>
          {s.name} · {s.code}
        </label>)}</div>
        {!suppliers.length&&<p className="hint">没有匹配的供应商。</p>}
      </details>
      <div className="actions"><button disabled={form.busy||!picked.size||!title.trim()||!prompt.trim()}>{form.busy?'正在下发…':'下发调查'}</button></div>
      {form.feedback}
    </form></Panel>}
    <Panel title="调查批次"><SearchTable rows={workspace?.survey_batches||[]} cols={['title','due','task_count','open_count','review_count','closed_count']} columnLabels={tables.survey}/></Panel>
    <Panel title="供应商调查反馈">
      {selected&&<><SurveyReview key={selected.id+'|'+(selected.round_token||'')} task={selected} save={save}/><Btn quiet onClick={()=>setReviewId(null)}>收起反馈</Btn></>}
      <SearchTable rows={tasks.map(t=>({...t,title:t.survey_title||t.reason,supplier_name:supplierNames.get(t.supplier),flow_status:statusName(t)}))}
        cols={['id','title','supplier','due','flow_status']} columnLabels={{...tables.survey,id:terms.flowNumber,flow_status:terms.flowStatus}}
        searchLabel="按环保调查主题、流程编号或供应商搜索" searchPlaceholder="按环保调查主题、流程编号或供应商搜索"
        searchColumns={['title','id','supplier','supplier_name']}
        filters={{flow_status:[...new Set(tasks.map(statusName))]}} actions={t=><Btn link onClick={()=>setReviewId(t.id)}>{
          t.state==='REVIEW'&&data.user.role==='reviewer'?'审核反馈':terms.viewFlow}</Btn>}/>
    </Panel>
  </div>;
}

export const bomKey=({project,bom})=>JSON.stringify([project,bom]);

function ItemDossierDownload({item}) {
  const [suppliers,setSuppliers]=useState([]),[supplier,setSupplier]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState(null),[notice,setNotice]=useState('');
  const request=useRef(null);
  useEffect(()=>()=>request.current?.abort(),[]);

  async function download() {
    if(request.current)return;
    const controller=new AbortController();
    request.current=controller;
    setBusy(true);setError(null);setNotice('');
    try {
      const params=new URLSearchParams({item,export:'dossier'});
      if(supplier)params.set('supplier',supplier);
      const {blob,warnings}=await api('/api/item?'+params,undefined,controller.signal,{downloadInfo:true});
      if(controller.signal.aborted)return;
      const href=URL.createObjectURL(blob);
      const link=document.createElement('a');
      link.href=href;link.download=[item,supplier,'环保资料'].filter(Boolean).join('-')+'.zip';
      document.body.append(link);link.click();link.remove();
      window.setTimeout(()=>URL.revokeObjectURL(href),3000);
      setNotice(warnings?'已下载现有资料。请在 Excel 的「资料提示」查看需核对的内容。':'已下载物料明细及报告。');
    } catch (e) {
      if(controller.signal.aborted)return;
      if(e.suppliers?.length){setSuppliers(e.suppliers);setSupplier('');}
      else setError(e);
    } finally {
      if(!controller.signal.aborted){request.current=null;setBusy(false);}
    }
  }
  return <>
    {!!suppliers.length&&<label>选择供货供应商
      <select value={supplier} disabled={busy} onChange={e=>{setSupplier(e.target.value);setError(null);setNotice('');}}>
        <option value="">请选择供应商</option>
        {suppliers.map(s=><option key={s.code} value={s.code}>{s.name&&s.name!==s.code?s.name+' · ':''}{s.code}</option>)}
      </select>
    </label>}
    <Btn link disabled={busy||!!suppliers.length&&!supplier} onClick={download}>{busy?'正在打包…':'导出明细及报告'}</Btn>
    {notice&&<p className="hint" role="status">{notice}</p>}<ErrorText error={error}/>
  </>;
}

export function ProductLookup({selectedBom,selectBom,disabled}) {
  const {data,open} = useApp();
  const [query,setQuery] = useState('');
  const needle=query.trim().toLowerCase();
  const boms=data.boms||[];
  const items=data.items||[];
  const foundItems=needle?items.filter(i=>`${i.code} ${i.description||''}`.toLowerCase().includes(needle)):[];
  const foundBoms=needle?boms.filter(b=>`${b.bom} ${b.project}`.toLowerCase().includes(needle)):[];
  const [limit,setLimit]=useState(20);
  return <Panel title="按料号或 BOM 查询环保资料">
    <Field label="料号、品名、BOM 编号或项目" type="search" placeholder="输入编号或名称" value={query} onChange={v=>{setQuery(v);setLimit(20);}}/>
    {needle&&<div className="admin-product-results" aria-live="polite">
      {!foundItems.length&&!foundBoms.length&&<p className="hint">没有匹配的物料或 BOM。</p>}
      {!!foundItems.length&&<><h4>物料（{foundItems.length}）</h4><Table rows={foundItems.slice(0,limit)} cols={['code','description']}
        actions={item=><><Btn link onClick={()=>open('item',{item:item.code})}>查看环保资料</Btn>
          {['reader','reviewer'].includes(data.user.role)?<ItemDossierDownload key={item.code} item={item.code}/>:
            <a href={'/api/item?'+new URLSearchParams({item:item.code,export:'1'})}>导出物料明细</a>}</>}/></>}
      {!!foundBoms.length&&<><h4>项目与 BOM（{foundBoms.length}）</h4><Table rows={foundBoms.slice(0,limit)} cols={['project','bom']}
        actions={b=><Btn link disabled={disabled} onClick={()=>selectBom(bomKey(b))}>{bomKey(b)===selectedBom?'查看当前 BOM':'选择并查看'}</Btn>}/></>}
      {Math.max(foundItems.length,foundBoms.length)>limit&&<Btn quiet onClick={()=>setLimit(limit+30)}>继续显示</Btn>}
    </div>}
  </Panel>;
}

export function ManualIssue() {
  const {data,refresh} = useApp();
  const [item,setItem] = useState('');
  const [source,setSource] = useState('');
  const [reason,setReason] = useState('');
  const itemId=useId();
  const form=useSubmit();
  if (data.user.role!=='reviewer') return null;
  if (!data.relations?.some(r=>r.active)) return <Panel title="补发物料环保认证">
    <p className="empty">ERP 同步有效的物料和供货关系后，可在此为漏发的认证任务补发。</p>
  </Panel>;
  const inactive=new Set((data.suppliers||[]).filter(s=>s.active===0||s.active===false).map(s=>s.code));
  const sources=(data.relations||[]).filter(r=>r.item===item.trim()&&r.active&&!inactive.has(r.supplier));
  const selected=sources.find(r=>source===JSON.stringify([r.supplier,r.mpn,r.brand]));
  return <Panel title="补发物料环保认证">
    <p className="hint">ERP 未下发时可在这里选择有效供货来源，注明补发原因。</p>
    <form className="admin-inline-fields" onSubmit={e=>form.submit(e,async()=>{
      const result=await api('/api/admin/manual_issue',{item:item.trim(),supplier:selected.supplier,mpn:selected.mpn,brand:selected.brand,reason:reason.trim()});
      setReason('');
      await refresh();
      return result.existing?`已有待办任务 ${result.task_id}。`:`任务 ${result.task_id} 已下发。`;
    })}>
      <Field label="物料编码" value={item} onChange={value=>{setItem(value);setSource('');}} list={itemId} required/>
      <datalist id={itemId}>{(data.items||[]).map(i=><option key={i.code} value={i.code}>{i.description}</option>)}</datalist>
      <Field label="供货来源" required value={source} onChange={setSource} options={[[ '','请选择'],...sources.map(r=>[JSON.stringify([r.supplier,r.mpn,r.brand]),`${r.supplier} · ${r.brand} · ${r.mpn}`])]}/>
      <Field label="补发原因" value={reason} required maxLength={1000} onChange={setReason}/>
      <button disabled={form.busy||!selected||!reason.trim()}>{form.busy?'正在下发…':'下发任务'}</button>
    </form>
    {item.trim()&&!sources.length&&<p className="hint">没有匹配的有效供货来源。</p>}
    {form.feedback}
  </Panel>;
}

import ExemptionAdmin from './ExemptionAdmin';

export function StandardsPage() {
  const {data} = useApp();
  const standards=(data.rules||[]).map(r=>({...r,publication:r.active?'生效':'历史'}));
  const [selection,setSelection]=useState(null);
  const current=selection&&standards.find(r=>r.customer===selection.customer&&r.version===selection.version);
  const rules=current?.rules?decode(current.rules,[]):[];
  const originals={A17:'2025-06-20',A18:'2026-11-16'};
  const hasOriginal=current?.customer==='公司'&&Object.hasOwn(originals,current.version);
  const requirements=Array.isArray(rules)?rules.map(r=>({...r,rule_path:r.path,limit:r.ppm??r.op,
    review_method:r.manual?'人工核对适用条件与原件':'按适用用途与基材自动比对'})):[];
  const publishedCompany=standards.find(r=>r.customer==='公司'&&r.active);
  const publishedCustomers=standards.filter(r=>r.customer!=='公司'&&r.active);
  return <div className="admin-workspace">
    <Panel title="麦米物料环保认证规范">
      {publishedCompany&&Object.hasOwn(originals,publishedCompany.version)?<>
        <p>M-3-WI-QA-019 · {publishedCompany.version} · 发行日期 {dayTime(originals[publishedCompany.version])}</p>
        <a href={'/api/standard-reference/'+publishedCompany.version.toLowerCase()} target="_blank" rel="noreferrer">打开认证规范原件</a>
      </>:<p>当前公司标准：{publishedCompany?.version||'尚未发布'}</p>}
      <p className="hint">在物料认证第一阶段，按第 4.1 节核对报告的检测值、单位和适用范围。同一物质有多个限值时，先按最严值筛查，再由审核员按实际用途确定适用条款。</p>
    </Panel>
    <Actions names={['standard']}/>
    {data.user.role==='reviewer'&&<ExemptionAdmin/>}
    <Panel title="公司及客户标准版本">
      <p className="hint">{publishedCompany?`公司生效标准 ${publishedCompany.version}`:'公司生效标准 · 暂无数据'}</p>
      {!publishedCustomers.length&&<p className="hint">客户生效标准 · 暂无数据</p>}
      <SearchTable rows={standards} cols={['customer','version','anchor','publication']} columnLabels={{publication:'版本状态'}}
        filters={{publication:['生效','历史']}} actions={r=><Btn link onClick={()=>setSelection(r)}>查看版本</Btn>}/>
    </Panel>
    {current&&<Panel title={`${current.customer} · ${current.version}`}>
      <p>{current.anchor}</p>
      {hasOriginal&&<a href={'/api/standard-reference/'+current.version.toLowerCase()} target="_blank" rel="noreferrer">打开 {current.version} 原件</a>}
      {requirements.length>0?<Table rows={requirements} cols={['scope','rule_path','substances','op','limit',...(hasOriginal?['review_method','reference']:[])]}
        columnLabels={{review_method:'核对方式',reference:'原件依据'}}/>:
        <p className="hint">当前列表记录此标准的版本和依据。</p>}
      <Btn quiet onClick={()=>setSelection(null)}>收起版本</Btn>
    </Panel>}
  </div>;
}

const workspacePages={工作台:Dashboard,系统管理:Announcements,系统设置:Settings,供应商管理:Suppliers,环保调查:Surveys};

export default function AdminPortal({page,children}) {
  const state=useAdminWorkspace();
  const Screen=workspacePages[page];
  return Screen?<Screen {...state}>{children}</Screen>:children;
}
