import {statusName,taskFlowType,TaskEvidence} from './TaskCenter';
import {Basis,emptyReturn,Rectification,ReturnFields,ReviewOwner,toReturn,useReviewClaim,versionsFor} from './FlowReview';
import React, {useCallback, useEffect, useId, useMemo, useRef, useState} from 'react';
import {api, associationUsage, can, decode, fmt, localMinute as dayTime, terms} from './domain';
import {Actions, Btn, ErrorText, Field, Panel, SearchTable, Table, useApp} from './ui';
import './admin-portal.css';
import {AnnouncementContent,AnnouncementDialog,AnnouncementList,AttachmentLinks,CompanyContact,latestAnnouncements,readAnnouncementFiles,readAttachmentFiles} from './Communications';
import {SupplierLearningFile} from './LearningCenter';
import PriorityTasks from './PriorityTasks';
import TaskA17Review from './TaskA17Review';
import EngineerReportReview from './EngineerReportReview';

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

function reviewInstruction(gap,material){
  const text=gap.startsWith(material+'：')?gap.slice(material.length+1):gap;
  if(text==='请复核并确认此材料的使用位置')return '打开均质材料档案，核对「关联物料与使用位置」中的部件及材料版本。';
  if(text==='请先审核通过该均质材料')return '这份均质材料尚未通过审核，请先办理对应的均质材料认证流程。';
  return text;
}

function needsA17(card){
  return card.a17_review?.required&&!card.a17_review.record;
}

function materialAction(card){
  if(card.manual?.decision==='确认')return {status:'已确认',target:'conclusion'};
  const verification=card.engineer_reports?.find(report=>report.third_party?.blocking)?.third_party;
  if(verification)return {status:verification.label,target:'verification',
    hint:verification.status==='AWAITING_COMPARISON'?'机构原件已经取得，请完成两份文件的比对。':'请查看机构核验明细，并退回有差异的报告补正。'};
  if(card.report_state!=='有效')return {status:'RoHS 报告'+card.report_state,target:'report',
    hint:'核对报告编号和有效期。需要供应商更新报告时，可退回整单。'};
  const association=card.gaps?.find(gap=>gap.includes('使用位置')||gap.includes('先审核通过该均质材料'));
  if(association)return {status:'待核对材料关联',target:'archive',hint:reviewInstruction(association,card.material)};
  if(needsA17(card))return {status:'待选材料用途',target:'a17',hint:'选择本次材料用途，填写报告编号、页码或其他复核依据，然后保存。'};
  if(card.verdict==='FAIL')return {status:'检测结果超限',target:'readings',hint:'核对检测结果与适用限值，再决定是否退回供应商。'};
  const a17=card.a17_review;
  if(a17?.record&&card.verdict!=='PASS'){
    const unresolved=(card.details||[]).filter(rule=>rule.source==='公司'&&rule.version===(a17.version||'A17')&&rule.path==='test'&&rule.verdict==='PENDING');
    const keys=(a17.nd_by_application?.[a17.record.application]||[]).filter(key=>
      unresolved.some(rule=>rule.substances?.includes(key)));
    if(keys.length)return {status:'待核对 '+keys.join('、')+' 检出限',target:'bounds',key:keys[0],
      hint:'打开 RoHS 原件，核对相应样品的检出限、单位和页码。当前报告不足以判定时，可退回供应商补充。'};
  }
  if(card.verdict!=='PASS'&&card.gaps?.length)return {status:'待补充核对',target:'gaps',hint:reviewInstruction(card.gaps[0],card.material)};
  if(card.verdict!=='PASS')return {status:'检测判据待核对',target:'readings',hint:'查看这份材料的检测读数和未通过的判据，对照原件确认。'};
  if(card.manual?.decision==='需补正')return {status:'已标记该材料需补正',target:'conclusion',hint:card.manual.note};
  return {status:'待确认材料',target:'conclusion',hint:'核对报告和读数后，保存这份材料的核对结论。'};
}

function CertificationReview({task,detail,customer,changeCustomer,history,readOnly}){
  const {data,navigate,refresh,open}=useApp();
  const [returning,setReturning]=useState(false),[reason,setReason]=useState(''),[fix,setFix]=useState(emptyReturn);
  const [result,setResult]=useState(null),[checkError,setCheckError]=useState('');
  const [showHistory,setShowHistory]=useState(false),[saving,setSaving]=useState(false);
  const cardNodes=useRef(new Map());
  const approvalButton=useRef(null),focusAfterDecision=useRef(false);
  const {stage,available,ensureReview}=useReviewClaim({task_id:task.id},detail.review_stage);
  const form=useSubmit();
  const pending=task.state==='REVIEW';
  const reviewable=pending&&data.user.role==='reviewer'&&available&&!readOnly;
  const versions=versionsFor(data,customer);
  const route='/api/tasks/'+encodeURIComponent(task.id)+'/material-checks?customer='+encodeURIComponent(customer);
  useEffect(()=>{
    if(!pending&&!showHistory)return;
    const request=new AbortController();
    setCheckError('');
    api(route,undefined,request.signal).then(value=>{if(!request.signal.aborted)setResult(value);})
      .catch(error=>{if(!request.signal.aborted)setCheckError(error.message);});
    return ()=>request.abort();
  },[pending,showHistory,route,task.submitted_at,stage?.round_token]);
  const cards=result?.materials||[];
  const confirmed=cards.filter(card=>card.manual?.decision==='确认').length;
  const outstanding=cards.filter(card=>card.manual?.decision!=='确认');
  const next=outstanding.find(card=>!card.manual)||outstanding[0];
  const nextAction=next&&materialAction(next);
  const materialName=card=>(detail.links||[]).find(link=>link.material===card.material)?.name
    ||data.materials?.find(item=>item.id===card.material)?.name||card.material;
  const ready=result?.verdict==='PASS'&&cards.length>0&&confirmed===cards.length;
  const busy=form.busy||saving;
  useEffect(()=>{
    if(!focusAfterDecision.current||busy)return;
    focusAfterDecision.current=false;
    if(!ready||!reviewable||!approvalButton.current)return;
    approvalButton.current.focus({preventScroll:true});
    approvalButton.current.scrollIntoView({block:'center'});
  },[result,busy,ready,reviewable]);
  function locateNext(){
    const card=cardNodes.current.get(next?.material);
    if(!card)return;
    card.open=true;
    const a17Action=['a17','bounds'].includes(nextAction.target);
    const selector=a17Action?'[data-a17-review]':'[data-review-part="'+nextAction.target+'"]';
    let part=card.querySelector(selector);
    if(part?.tagName==='DETAILS')part.open=true;
    if(nextAction.target==='bounds'){
      const bounds=part?.querySelector('.a17-bounds');
      if(bounds){
        bounds.open=true;
        part=[...bounds.querySelectorAll('fieldset')].find(row=>row.querySelector('legend')?.textContent===nextAction.key)||bounds;
      }
    }
    const focus=part?.querySelector('select,input,button,a[href]')||part?.querySelector('summary')||part||card.querySelector('summary');
    focus?.focus({preventScroll:true});
    (part||card).scrollIntoView({block:'center'});
  }
  async function approve(event){
    await form.submit(event,async()=>{
      const current=await api(route);
      setResult(current);
      if(current.verdict!=='PASS'||!current.materials.length||current.materials.some(card=>card.manual?.decision!=='确认'))
        throw Error('材料判定已更新，请按当前提示核对后再同意整单。');
      const claimed=await ensureReview();
      await api('/api/action/close',{task:task.id,expected_submission:task.submitted_at??null,
        expected_round:claimed.round_token,customer,expected_versions:versions});
      await refresh();
      return '整单认证已通过。';
    });
  }
  async function reject(event){
    await form.submit(event,async()=>{
      const claimed=await ensureReview();
      const rectification=toReturn(fix);
      await api('/api/admin/task_return',{task_id:task.id,reason:reason.trim()||rectification.checklist[0],
        expected_submission:task.submitted_at??null,expected_round:claimed.round_token,rectification});
      setReason('');setReturning(false);await refresh();
      return '整单已驳回供应商，补充后可以重新提交。';
    });
  }
  async function refreshChecks(){
    setResult(await api(route));setCheckError('');form.clearError();
  }
  return <section className="cert-review">
    {pending&&<section className="cert-next" aria-label="本次审核">
      <div className="cert-next-head"><h3>{reviewable?'下一步':'审核进度'}</h3>
        {result&&<span>已确认 {confirmed} / {cards.length} 种材料</span>}</div>
      <ReviewOwner stage={stage}/>
      {!reviewable&&data.user.role==='reader'&&<p>当前账号仅可查看。办理审核需要内部审核权限。</p>}
      {next&&<><strong className="cert-next-material">{materialName(next)}{materialName(next)!==next.material?' · '+next.material:''}</strong>
        <p>{nextAction.status}{nextAction.hint?'。'+nextAction.hint:''}</p></>}
      {ready&&<p>所有材料已确认，可以同意整单。</p>}
      {!result&&!checkError&&<p role="status">正在读取材料核对进度…</p>}
      {result&&!next&&!ready&&<p>{cards.length?'请核对整单仍缺少的资料。':'当前流程没有关联的材料，请核对供货关系或退回供应商补充。'}</p>}
      <ErrorText error={checkError}/>
      {checkError&&<Btn quiet onClick={refreshChecks}>重新读取材料</Btn>}
      {!returning&&<div className="review-decision-bar">
        {next&&<button type="button" disabled={busy} onClick={locateNext}>{reviewable?'核对下一份材料':'查看待核对材料'}</button>}
        {reviewable&&ready&&<form onSubmit={approve}><button ref={approvalButton} disabled={busy}>同意整单</button></form>}
        {reviewable&&<button type="button" className="review-reject" disabled={busy} onClick={()=>{form.clearError();setReturning(true);}}>驳回供应商</button>}
      </div>}
      {returning&&reviewable&&<form className="admin-form cert-return" onSubmit={reject}>
        <h4>驳回整单给供应商</h4><ReturnFields value={fix} onChange={setFix}/>
        <details><summary>另写驳回意见（选填）</summary><label>驳回意见<textarea value={reason} maxLength={2000} rows={2} onChange={e=>setReason(e.target.value)}/></label></details>
        <div className="actions"><button className="review-reject" disabled={busy}>确认驳回</button>
          <Btn quiet disabled={busy} onClick={()=>{setReturning(false);setReason('');form.clearError();}}>取消驳回</Btn></div>
      </form>}
      {form.feedback}
    </section>}
    {pending&&<details className="cert-disclosure"><summary>适用标准 · {customer==='公司'?'仅公司标准':customer}</summary>
      <Basis customer={customer} change={changeCustomer}/></details>}
    <TaskMaterialChecks task={task} result={result} customer={customer} route={route} history={history} readOnly={readOnly}
      reviewable={reviewable} ensureReview={ensureReview} cardNodes={cardNodes} materialName={materialName} open={open}
      showHistory={showHistory} setShowHistory={setShowHistory} busy={busy} setSaving={setSaving} checkError={checkError}
      applyResult={value=>{focusAfterDecision.current=!ready;setResult(value);form.clearError();}} refreshChecks={refreshChecks}/>
    {(task.supplier_feedback||task.review_note||detail.rectification)&&<details className="cert-disclosure"><summary>供应商反馈与整改记录</summary>
      <dl>{task.supplier_feedback&&<><dt>供应商反馈</dt><dd>{fmt(task.supplier_feedback)}</dd></>}
        {task.review_note&&<><dt>{terms.flowNote}</dt><dd>{fmt(task.review_note)}</dd></>}</dl>
      <Rectification detail={detail.rectification} record={{task_id:task.id}} employee={data.user.role==='reviewer'}/>
    </details>}
    {reviewable&&form.error?.message.includes('缺少已批准的标准版本')&&<Btn link onClick={()=>navigate('麦米环保标准')}>查看麦米环保标准</Btn>}
    {reviewable&&form.error?.message.includes('供应商已重新提交')&&<Btn link onClick={refresh}>刷新流程</Btn>}
  </section>;
}

function TaskMaterialChecks({task,result,customer,route,history,readOnly,reviewable,ensureReview,cardNodes,materialName,open,
  showHistory,setShowHistory,busy,setSaving,checkError,applyResult,refreshChecks}){
  const [error,setError]=useState(null);
  const pending=task.state==='REVIEW',Container=pending?'section':'details';
  const cards=result?.materials||[];
  const materialGaps=new Set(cards.flatMap(card=>card.gaps||[]));
  const generalGaps=result?.gaps.filter(gap=>!materialGaps.has(gap))||[];
  async function decide(event,card){
    event.preventDefault();
    if(busy)return;
    const values=new FormData(event.currentTarget);
    const decision=values.get('decision'),note=String(values.get('note')||'').trim();
    if(decision==='需补正'&&!note){setError({material:card.material,message:'请写明这份材料需要补充什么。'});return;}
    setSaving(true);setError(null);
    try{
      const claimed=await ensureReview();
      applyResult(await api(route,{material:card.material,basis:card.basis,decision,note,expected_round:claimed.round_token}));
    }catch(err){setError({material:card.material,message:err.message});}finally{setSaving(false);}
  }
  return <Container className="review-material-list" {...(!pending&&{onToggle:e=>{if(e.target===e.currentTarget)setShowHistory(e.currentTarget.open);}})}>
    {pending?<h3>逐项核对材料</h3>:<summary>查看材料核对结论与报告</summary>}
    {!pending&&<ErrorText error={checkError}/>}
    {!pending&&showHistory&&!result&&!checkError&&<p role="status">正在读取材料判定依据…</p>}
    {!!generalGaps.length&&<ul className="cert-gaps">{generalGaps.map(gap=><li key={gap}>{gap}</li>)}</ul>}
    {!pending&&result&&<p>{result.snapshot?'结案时':'当前'}整单判定 · {fmt(result.verdict)}</p>}
    {cards.map(card=>{
      const action=materialAction(card);
      const gaps=(card.gaps||[]).filter(gap=>!needsA17(card)||
        !(gap.includes('本轮物料认证第一阶段登记 '+(card.a17_review?.version||'A17'))||gap.endsWith('：此材质及判定路径缺少适用的公司标准')));
      const editable=reviewable&&!result.snapshot;
      return <details className="review-material-card" key={card.material} ref={node=>{
        if(node)cardNodes.current.set(card.material,node);else cardNodes.current.delete(card.material);
      }}>
        <summary><strong>{materialName(card)}</strong><span>{action.status}</span></summary>
        <div className="cert-material-body">
          <div className="cert-report-line" data-review-part="report" tabIndex={-1}><span>{card.material} · 第 {card.revision} 版</span>
            <span>RoHS 报告 {card.evidence?<a href={'/api/evidence/'+card.evidence+'?inline=1'} target="_blank" rel="noreferrer">{card.number||'打开原件'}</a>:'未提交'}</span>
            <span>{card.report_state}{card.expires?' · 有效至 '+dayTime(card.expires):''}</span></div>
          {!!card.engineer_reports?.length&&<div data-review-part="verification" tabIndex={-1}>
            <EngineerReportReview card={card} task={task.id} customer={customer} editable={editable} refresh={refreshChecks}/>
          </div>}
          {!!gaps.length&&<div data-review-part="gaps" tabIndex={-1}><ul className="cert-gaps">{gaps.map((gap,i)=><li key={i}>{reviewInstruction(gap,card.material)}</li>)}</ul></div>}
          {card.a17_review&&(card.a17_review.required||card.a17_review.record)&&<TaskA17Review
            key={'a17|'+card.basis+'|'+customer} task={task} card={card} customer={customer} versions={result.versions}
            editable={editable&&card.a17_review.required} ensureReview={ensureReview} refreshChecks={refreshChecks}/>}
          <details className="cert-disclosure" data-review-part="readings"><summary>原始检测读数与判定依据</summary>
            <p>{Object.entries(card.readings).map(([k,v])=>k+' '+(typeof v==='number'?v+' ppm':fmt(v))).join('　')}</p>
            {!!card.details.length&&<Table rows={card.details} cols={['source','version','substances','measured','op','limit','verdict']}/>}
            {card.details.filter(r=>r.scope_limits?.length).map((r,index)=><details key={index}>
              <summary>{r.substances.join('、')} · {r.reference}</summary>
              <p>{r.note}</p>
              <ul>{r.scope_limits.map((s,i)=><li key={i}>{s.scope}：{s.requirement}</li>)}</ul>
            </details>)}
            {!!card.gaps?.length&&<ul>{card.gaps.map((gap,i)=><li key={i}>{gap}</li>)}</ul>}
          </details>
          {card.manual&&<p className="cert-saved">已保存 · {card.manual.decision==='确认'?'已确认该材料':'已标记该材料需补正'}
            {card.manual.note?' · '+card.manual.note:''}　{card.manual.actor}　{dayTime(card.manual.decided_at)}</p>}
          {editable&&<form className="admin-inline-fields cert-material-decision" data-review-part="conclusion"
            key={card.basis+'|'+customer+'|'+card.verdict} onSubmit={event=>decide(event,card)}>
            <label>本材料结论<select name="decision" defaultValue={card.manual?.decision||(card.verdict==='PASS'?'确认':'需补正')}>
              {card.verdict==='PASS'&&<option value="确认">确认该材料</option>}<option value="需补正">标记该材料需补正</option></select></label>
            <label>核对意见<input name="note" maxLength={2000} required={card.engineer_reports?.some(r=>r.needs_note)}
              placeholder={card.engineer_reports?.some(r=>r.needs_note)?'填写差异核实依据及原件页码':'需补正时，写明要补什么'} defaultValue={card.manual?.note||''}/></label>
            <button disabled={busy||!editable}>保存材料结论</button>
            <small>标记需补正只记录本材料意见。需要供应商补交时，请在整单上选择「驳回供应商」。</small>
          </form>}
          {error?.material===card.material&&<ErrorText error={error.message}/>}
          <div data-review-part="archive"><Btn link onClick={()=>open('material',{material:card.material,flowQuery:history,
            readOnly:readOnly||history||result.snapshot||!reviewable,historyRevision:result.snapshot?card.revision:undefined})}>
            {history||result.snapshot?'查看本版材料':'打开均质材料档案'}</Btn></div>
        </div>
      </details>;
    })}
  </Container>;
}

export function AdminTaskDetail({task,history=false,readOnly=false}) {
  const {data,open} = useApp();
  const [detail,setDetail]=useState(null);
  const [customer,setCustomer]=useState('公司');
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
      {record.kind!=='环保调查'&&<Panel title={'物料认证 · 流程 '+record.id+' · '+record.item}>
        {detail.description&&<p className="cert-item-name">{detail.description}</p>}
        <dl className="supplier-facts cert-task-facts">
          <div><dt>供应商</dt><dd>{fmt(record.supplier)}</dd></div>
          <div><dt>{terms.flowDue}</dt><dd>{fmt(dayTime(record.due))}</dd></div>
          <div><dt>办理状态</dt><dd>{statusName(record)}{readOnly||data.user.role==='reader'?' · 仅查看':''}</dd></div>
        </dl>
        <CertificationReview key={[task.id,record.state,detail.review_stage?.round_token,customer].join('|')} task={record} detail={detail}
          customer={customer} changeCustomer={setCustomer} history={history} readOnly={readOnly}/>
        <details className="admin-content-detail"><summary>查看流程基本信息</summary><dl className="supplier-facts">
          <div><dt>{terms.flowNumber}</dt><dd>{record.id}</dd></div>
          <div><dt>{terms.flowType}</dt><dd>{taskFlowType(record)}</dd></div>
          <div><dt>供应商送审时间</dt><dd>{fmt(dayTime(record.submitted_at))}</dd></div>
          <div><dt>厂家型号 / 品牌</dt><dd className={!record.mpn||!record.brand?'error-msg':undefined}>{record.mpn||'待 ERP 回填'} / {record.brand||'待 ERP 回填'}</dd></div>
          <div><dt>{terms.flowIssued}</dt><dd>{fmt(dayTime(record.issued))}</dd></div>
          <div><dt>{terms.flowReceived}</dt><dd>{fmt(dayTime(record.received))}</dd></div>
          <div><dt>{terms.itemWeight}</dt><dd>{Number.isFinite(detail.item_weight_g)?fmt(detail.item_weight_g)+' g':linked.length?'待核实':'—'}</dd></div>
        </dl></details>
        <details className="review-linked-materials"><summary>{detail.links_caption||terms.linkSection}（{linked.length} 条）</summary>
        <Table rows={linked} cols={['material','name','revision','subpart','totalWeight','unit','flow_status']}
          columnLabels={{material:terms.materialCode,name:terms.materialName,revision:'版本',subpart:terms.subpart,
            totalWeight:terms.totalWeight,unit:terms.weightUnit,flow_status:terms.flowStatus}}
          empty="此供应商尚未关联均质材料。" mobileColumns={['material','name','revision','subpart','totalWeight','unit','flow_status']}
          actions={r=><Btn link onClick={()=>open('material',{material:r.material,
            historyRevision:fromSnapshot?r.revision:undefined,historyName:r.name,flowQuery:history,readOnly:readOnly||history||fromSnapshot})}>查看</Btn>}/></details>
      </Panel>}
      {record.kind!=='环保调查'||record.state==='REVIEW'?<details className="admin-content-detail"><summary>查看办理记录与采购卡控</summary>
        <TaskEvidence detail={detail}/></details>:<TaskEvidence detail={detail}/>}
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
          <a href={'/api/item?'+new URLSearchParams({item:item.code,export:'1'})}>导出物料明细</a></>}/></>}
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
