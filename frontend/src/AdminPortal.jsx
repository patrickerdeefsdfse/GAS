import {sourceModel,erpLabel} from './erpDisplay.js';
import ItemLinks from './ItemLinks';
import Pager from './Pager';
import WeighingPhoto from './WeighingPhoto';
import {useCatalog,CatalogControls} from './Catalog';
import {certificationOrigin,statusName,taskFlowType,TaskEvidence} from './TaskCenter';
import {Rectification,ReviewOwner,useReviewClaim} from './FlowReview';
import React, {useCallback, useEffect, useId, useRef, useState} from 'react';
import {api, associationUsage, decode, fmt, isStaffPending, localMinute as dayTime, staffPending, taskFlowNumber, terms} from './domain';
import {Actions, Btn, ErrorText, Field, Panel, SearchTable, SupplierIdentity, Table, useApp} from './ui';
import './admin-portal.css';
import SupplierContactDirectory from './SupplierContactDirectory';
import SupplierOnboarding from './SupplierOnboarding';
import './bulk-targets.css';
import {useNamedRows} from './ColumnSearch';
import {AnnouncementContent,AnnouncementDialog,AnnouncementList,AttachmentLinks,CompanyContact,latestAnnouncements,readAnnouncementFiles,readAttachmentFiles} from './Communications';
import {SupplierLearningFile} from './LearningCenter';
import IamDirectory from './IamDirectory';
import MailLedger from './MailLedger';
import ManualVendorIssue from './ManualVendorIssue';
import PriorityTasks from './PriorityTasks';
import CertificationReview from './CertificationReview';
import ReviewArchive from './ReviewArchive';
import {LinkedMaterialActions,LinkedMaterialDecision} from './LinkedMaterialReview';
import {activityNames,activityFilters,invitationFeedback,SupplierActivityDetail} from './SupplierActivity';

const tables = {
  account: {name:'账号', role:'权限', account_status:'账号状态',display_name:'员工姓名',display_source:'姓名来源'},
  supplier: {name:'供应商名称',supplier_status:'供应商状态',account_status:'账号状态',contact_confirmed:'联系方式确认日期'},
  announcement: {title:'标题', publication:'发布状态', published_time:'发布时间', updated_time:'更新时间'},
  survey: {title:terms.surveyTheme, due:terms.flowDue, task_count:'已下发', open_count:'待反馈', review_count:'待审核', closed_count:'已通过'},
};

function nextWeek(today) {
  const date = new Date(`${today}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate()+7);
  return date.toISOString().slice(0,10);
}

function useAdminWorkspace(page) {
  const section={工作台:'home',系统管理:'notices',系统设置:'settings',供应商管理:'suppliers',环保调查:'surveys'}[page];
  const {data,refresh} = useApp();
  const enabled = ['reader','reviewer'].includes(data.user.role);
  const [workspace,setWorkspace] = useState(null);
  const [loading,setLoading] = useState(enabled);
  const [error,setError] = useState(null);
  const load = useCallback(async signal => {
    if (!enabled) return;
    const result = await api('/api/admin/workspace?'+new URLSearchParams({section,paged:'1'}),undefined,signal);
    if (!signal?.aborted) setWorkspace(result);
  },[enabled,section]);
  useEffect(() => {
    setWorkspace(null);setError(null);setLoading(enabled);
    const request = new AbortController();
    load(request.signal).catch(e=>{if(!request.signal.aborted)setError(e);})
      .finally(()=>{if(!request.signal.aborted)setLoading(false);});
    return ()=>request.abort();
  },[enabled,load]);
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
  const submitting=useRef(false);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState(null);
  const [message,setMessage] = useState('');
  async function submit(event,operation) {
    event.preventDefault();
    if (busy||submitting.current) return;
    submitting.current=true;
    setBusy(true);setError(null);setMessage('');
    try {setMessage(await operation());}
    catch (e) {setError(e);}
    finally {submitting.current=false;setBusy(false);}
  }
  const feedback = <><ErrorText error={error}/>{message&&<p className="admin-success" role="status">{message}</p>}</>;
  return {busy,submit,feedback,error,clearError:()=>setError(null)};
}

function WorkspaceState({loading,error}) {
  return <>{loading&&<p role="status">正在读取页面数据…</p>}<ErrorText error={error}/></>;
}

function Dashboard({workspace,loading,error}) {
  const {data,navigate} = useApp();
  const {tasks:reviewTasks,total}=staffPending(data);
  const announcements=(workspace?.announcements || []).filter(a=>a.published_at);
  const preparation=[
    [!(data.catalog_available?.suppliers??data.suppliers?.length),'等待 ERP 同步厂商主数据','供应商管理','查看供应商'],
    [!(data.catalog_available?.boms??data.boms?.length),'等待 ERP 接入项目 BOM','产品管理','查看产品'],
    [!data.rules?.some(rule=>rule.customer==='公司'&&rule.active),'尚无已发布的公司标准','麦米环保标准','查看标准'],
    [!data.templates?.some(template=>template.active),'尚无已发布的客户模板','产品管理','查看模板'],
  ].filter(([missing])=>missing);
  return <div className="admin-workspace">
    <div className="admin-metrics"><button type="button" className="admin-metric" onClick={()=>navigate?.(terms.taskList)}>
      <span>{terms.taskList}</span><strong>{total}</strong>
    </button><button type="button" className="admin-metric ops-home" onClick={()=>navigate?.('运营看板')}>
      <span>运营看板 · 系统巡检</span>
      <strong>{!workspace?.inspection?'查看看板':workspace.inspection.stale?'巡检未更新':
        workspace.inspection.alerts?workspace.inspection.alerts+' 项需关注':'暂无异常'}</strong>
    </button>{data.mes_pending_environmental>0&&<a className="admin-metric" href={'?'+new URLSearchParams({page:'变更',mes:'pending'})}>
      <span>MES 环保变更待转评估物料（未终止）</span><strong>{data.mes_pending_environmental}</strong></a>}</div>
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

const emptyAnnouncement={title:'',content:'',published:false,email_suppliers:false};

function AnnouncementArchive({workspace,onView}) {
  const [page,setPage]=useState(1);
  const [result,setResult]=useState(null);
  const [error,setError]=useState(null);
  useEffect(()=>{
    const controller=new AbortController();
    setResult(null);setError(null);
    api('/api/admin/announcement-archive?page='+page,undefined,controller.signal)
      .then(data=>{if(!controller.signal.aborted)setResult(data);})
      .catch(e=>{if(!controller.signal.aborted)setError(e);});
    return ()=>controller.abort();
  },[page,workspace]);
  return <>
    <WorkspaceState loading={!result&&!error} error={error}/>
    {result&&<>
      <Table rows={result.rows.map(r=>({...r,archived_time:dayTime(r.archived_at),revision_time:dayTime(r.revision)}))}
        cols={['title','reason','revision_time','archived_time','read_count']}
        columnLabels={{title:'标题',reason:'归档原因',revision_time:'版本时间',archived_time:'归档时间',read_count:'已读账号数'}}
        empty="暂无归档公告。" actions={r=><Btn link aria-haspopup="dialog" onClick={()=>onView(r)}>查看归档</Btn>}/>
      <Pager label="归档公告" page={page} pages={Math.ceil(result.total/10)}
        count={'共 '+result.total+' 条'} onChange={setPage}/>
    </>}
  </>;
}

function Announcements({workspace,loading,error,save}) {
  const [archiveOpen,setArchiveOpen]=useState(false);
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
        email_suppliers:Boolean(edit.published&&!edit.wasPublished&&edit.email_suppliers),
        new_attachments:await readAnnouncementFiles(files),remove_attachments:removed});
      choose(emptyAnnouncement);
      return edit.published?'公告已发布。':'公告已保存为未发布。';
    });
  }
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    {workspace?.can_manage&&<MailLedger/>}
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
        <label className="check"><input type="checkbox" checked={edit.published} onChange={e=>setEdit({...edit,published:e.target.checked,email_suppliers:false})}/>发布给所有供应商</label>
        {edit.published&&!edit.wasPublished&&<label className="check"><input type="checkbox" checked={Boolean(edit.email_suppliers)}
          onChange={e=>setEdit({...edit,email_suppliers:e.target.checked})}/>同时邮件提醒供应商</label>}
        <div className="actions"><button disabled={form.busy||!edit.title.trim()||!edit.content.trim()}>{form.busy?'正在保存…':'保存公告'}</button>
          {edit.id&&<Btn quiet disabled={form.busy} onClick={()=>choose(emptyAnnouncement)}>取消编辑</Btn>}
        </div>
        {form.feedback}
      </form>
    </Panel>}
    <Panel title="公告列表"><SearchTable rows={records} cols={['title','publication','published_time','updated_time']} columnLabels={tables.announcement}
      filters={{publication:['已发布','未发布']}} pageSizes={[8,16,32]} initialPageSize={8} actions={r=><>
        <Btn link aria-haspopup="dialog" onClick={()=>setView(r)}>查看</Btn>
        {workspace?.can_manage&&<Btn link onClick={()=>choose({id:r.id,title:r.title,content:r.content,published:Boolean(r.published_at),wasPublished:Boolean(r.published_at),attachments:r.attachments})}>编辑</Btn>}
      </>}/></Panel>
    {workspace?.can_manage&&<details onToggle={e=>setArchiveOpen(e.currentTarget.open)}>
      <summary>归档公告</summary>
      <p className="hint">可查阅到期、撤下及修订前的已发布版本。归档内容仅管理员可见。</p>
      {archiveOpen&&<AnnouncementArchive workspace={workspace} onView={setView}/>}
    </details>}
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
  const [enabled,setEnabled]=useState(Boolean(user.enabled));
  const form=useSubmit();
  return <form className="admin-form" onSubmit={e=>form.submit(e,async()=>{
    await save('user_role',{name:user.name,role:'reviewer',enabled});
    onCancel();
    return enabled?'员工账号已启用。':'员工账号已停用，原登录已失效。';
  })}>
    <Field label="员工账号" value={user.name} readOnly/>
    <Field label="员工姓名" value={user.display_name||'—'} readOnly/>
    <label className="check"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>允许访问系统</label>
    <div className="actions"><button disabled={form.busy||enabled===Boolean(user.enabled)}>保存账号状态</button><Btn quiet disabled={form.busy} onClick={onCancel}>关闭编辑</Btn></div>
    {form.feedback}
  </form>;
}

function AnnouncementRetention({months,save,editable}) {
  const [value,setValue]=useState(String(months));
  const form=useSubmit();
  return <Panel title="公告保留期">
    <p className="hint">保留期控制供应商可见时长。公告到期后自动下架，正文、附件和已读记录永久归档。调整期限仅影响仍在展示的公告，已归档的公告不会重新发布。</p>
    {editable?<form className="admin-form" onSubmit={event=>form.submit(event,async()=>{
      await save('announcement_retention',{months:Number(value)},{updateOverview:true});
      return '公告保留期已保存。';
    })}>
      <Field label="展示月数" required type="number" min={1} max={36} step={1} value={value} onChange={setValue}/>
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
    return {...u,role:'管理员',display_source:usable?(u.name_source==='iam'?'IAM 同步':'管理员补录'):'待补录',account_status:u.enabled?'已启用':'已停用'};
  });
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    {workspace?.can_manage&&<MailLedger/>}
    <Panel title="自动提醒设置">
      <p className="hint">提醒周期适用于尚未完成的流程和需要更新的报告。发送结果可在下方「通知投递记录」查看。</p>
      {(workspace?.reminder_policies||[]).map(policy=><PolicyEditor key={policy.kind} policy={policy} save={save} editable={workspace.can_manage}/>)}
      {workspace&&!workspace.reminder_policies?.length&&<p className="hint">暂无提醒规则。</p>}
    </Panel>
    {workspace&&<AnnouncementRetention months={workspace.announcement_retention_months||6} save={save} editable={workspace.can_manage}/>}
    {workspace&&<CompanyContact editable={workspace.can_manage}/>}
    {workspace?.can_manage_users&&<Panel title="员工权限" collapsible={actors.length>10}>
      <p className="hint">已获 IAM 授权并启用的员工统一拥有管理员权限。停用账号将立即结束该员工的登录。</p>
      {selected&&<RoleEditor key={selected.name} user={selected} save={save} onCancel={()=>setSelected(null)}/>}
      {nameEditor&&<EmployeeNameEditor key={nameEditor.name} user={nameEditor} save={save} close={()=>setNameEditor(null)}/>}
      <SearchTable rows={actors} cols={['name','display_name','display_source','role','account_status']} columnLabels={tables.account}
        filters={{account_status:['已启用','已停用']}}
        actions={r=><>{r.display_source!=='IAM 同步'&&<Btn link onClick={()=>{setSelected(null);setNameEditor(r)}}>{r.display_source==='待补录'?'补录姓名':'更新姓名'}</Btn>}
          {r.name!==data.user.name&&r.can_edit!==false&&<Btn link onClick={()=>{setNameEditor(null);setSelected(r)}}>调整账号状态</Btn>}</>}/>
    </Panel>}
    {workspace?.can_manage_users&&<IamDirectory/>}
    {children}
  </div>;
}

function SupplierAccountEditor({current,save,onCancel,onSaved}) {
  const [recoveryEmail,setRecoveryEmail]=useState(current.recovery_email||'');
  const [enabled,setEnabled]=useState(current.account_name?Boolean(current.enabled):true);
  const form=useSubmit();
  return <form className="admin-form" onSubmit={e=>form.submit(e,async()=>{
    const send=e.nativeEvent.submitter?.value==='invite'||!current.account_name;
    await save('supplier_account',{supplier:current.supplier_code,enabled,recovery_email:recoveryEmail,email_activation:!current.account_name});
    onSaved();
    if(send){
      try{const result=await api('/api/admin/supplier-invite',{supplier:current.supplier_code});onSaved();return invitationFeedback(result);}
      catch(err){throw Error('账号资料已保存。'+err.message);}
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

function SupplierExport({catalog}) {
  const request=useRef(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(null),[notice,setNotice]=useState('');
  const filters=JSON.stringify(catalog.filters);
  useEffect(()=>{
    setBusy(false);setError(null);setNotice('');
    return ()=>{request.current?.abort();request.current=null;};
  },[filters]);
  async function download(){
    if(request.current||catalog.loading||catalog.error||!catalog.total)return;
    const controller=new AbortController();
    request.current=controller;
    setBusy(true);setError(null);setNotice('');
    try{
      const response=await fetch('/api/admin/suppliers.xlsx',{method:'POST',signal:controller.signal,
        headers:{'Content-Type':'application/json','X-Workbench':'1'},body:filters});
      if(!response.ok||!response.headers.get('Content-Type')?.includes('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')){
        const result=await response.json().catch(()=>({}));
        throw Error(result.error||'供应商导出失败，请稍后重试。');
      }
      const blob=await response.blob();
      if(controller.signal.aborted)return;
      const href=URL.createObjectURL(blob),link=document.createElement('a');
      link.href=href;link.download='供应商清单.xlsx';
      document.body.append(link);link.click();link.remove();
      window.setTimeout(()=>URL.revokeObjectURL(href),3000);
      setNotice('已导出 '+(response.headers.get('X-Supplier-Count')||catalog.total)+' 家供应商。');
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(request.current===controller){request.current=null;setBusy(false);}}
  }
  return <div className="toolbar">
    <Btn disabled={busy||catalog.loading||!!catalog.error||!catalog.total} onClick={download}>
      {busy?'正在导出…':'导出供应商清单（Excel）'}</Btn>
    {!catalog.loading&&!catalog.error&&<span className="hint">导出全部匹配的 {catalog.total} 家供应商，包含其他页。</span>}
    {notice&&<span role="status" className="admin-success">{notice}</span>}
    <ErrorText error={error}/>
  </div>;
}

function MissingSupplierMasters({query}) {
  const [response,setResponse]=useState(null);
  const term=query.trim();
  useEffect(()=>{
    const controller=new AbortController();
    const timer=setTimeout(async()=>{
      try{
        const result=await api('/api/admin/supplier-gaps?q='+encodeURIComponent(term),undefined,controller.signal);
        if(!controller.signal.aborted)setResponse({term,result});
      }catch(error){if(!controller.signal.aborted)setResponse({term,error});}
    },term?300:0);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[term]);
  if(response?.term!==term)return null;
  if(response.error)return <p role="status" className="hint">暂未取得 MES 缺档清单，ERP 名单可正常查询。</p>;
  const {total,rows}=response.result;
  if(!total)return null;
  return <details className="supplier-gaps" key={term} open={Boolean(term)}>
    <summary>MES 有送检记录，待补 ERP 主档（{total} 条）</summary>
    <p className="hint">按厂商代码或名称搜索。以下记录来自近一年已同步的送检数据，未计入正式名单。请由 ERP 补发供应商主档，核准后再开通账号。</p>
    {total>rows.length&&<p>仅列出前 {rows.length} 条，请输入代码或名称缩小范围。</p>}
    <Table rows={rows} cols={['code','name','last_day']}
      columnLabels={{code:'厂商代码',name:'MES 供应商名称',last_day:'最近送检日期'}}/>
  </details>;
}

function Suppliers({workspace,loading,error,save}) {
  const [selected,setSelected] = useState('');
  const [contactSupplier,setContactSupplier] = useState({key:0});
  const [trainingSupplier,setTrainingSupplier] = useState('');
  const trainingSection=useRef(null),contactSection=useRef(null);
  function locate(ref){requestAnimationFrame(()=>ref.current?.scrollIntoView({block:'start'}));}
  const [contactQuery,setContactQuery] = useState('');
  const [contactState,setContactState]=useState('');
  const [supplierQuery,setSupplierQuery]=useState('');
  const [supplierState,setSupplierState]=useState('');
  const [accountState,setAccountState]=useState('');
  const [activity,setActivity]=useState('all'),[detailCode,setDetailCode]=useState('');
  const manages=Boolean(workspace?.can_manage);
  const catalog=useCatalog('suppliers',{q:supplierQuery,active:supplierState,contact:contactQuery,account:accountState,directory:'management',
    ...(manages?{activity,contact_state:contactState}: {})});
  const suppliers=catalog.rows.map(s=>{
    return {...s,supplier_code:s.code,synced_at:dayTime(s.synced_at),
      activity_label:activityNames[s.activity_status],display_login:s.last_login_at?dayTime(s.last_login_at):'从未登录',display_action:dayTime(s.last_action_at),
      contact_names:s.contact_names||'未登记',
      supplier_status:s.active===undefined||s.active?'有效':'停用', contact_confirmed:s.confirmed_on||'待首次确认',
      account_status:manages?(s.account_name?(s.enabled?'已启用':'已停用'):'未创建'):null};
  });
  const current = suppliers.find(s=>s.supplier_code===selected);
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    <Panel title="供应商账号与主数据">
      <p className="hint">显示 ERP 已同步的全部厂商，包含停用厂商。停用厂商可查阅、导出，不能新开账号或下发任务。内部测试请搜索完整 QA 编码。</p>
      {manages&&catalog.activitySummary&&<div className="admin-metrics activity-counts">{activityFilters.map(([code,title])=>
        <button type="button" className="admin-metric" aria-pressed={activity===code} key={code}
          onClick={()=>setActivity(code===activity?'all':code)}><span>{title}</span><strong>{catalog.activitySummary[code]??0}</strong></button>)}</div>}
      {manages&&current&&!!current.active&&<SupplierAccountEditor key={current.supplier_code} current={current} save={save} onSaved={catalog.retry} onCancel={()=>setSelected('')}/>}
      <Field label="按联系人筛选供应商" placeholder="姓名、邮箱、电话或职务" value={contactQuery} onChange={setContactQuery}/>
      <div className="toolbar">
        <Field label="搜索厂商代码、账号或名称" type="search" value={supplierQuery} onChange={setSupplierQuery}/>
        <Field label="供应商状态" value={supplierState} onChange={setSupplierState}
          options={[['','全部'],['1','有效'],['0','停用']]}/>
        {manages&&<Field label="联系人情况" value={contactState} onChange={setContactState}
          options={[['','全部'],['registered','已登记'],['reference','待核实（含补充资料）'],['missing','未登记']]}/>}
        {workspace?.can_manage&&<Field label="账号状态" value={accountState} onChange={setAccountState}
          options={[['','全部'],['missing','未创建'],['enabled','已启用'],['disabled','已停用']]}/>}
        {manages&&<Field label="账号活跃度" value={activity} onChange={setActivity} options={[['all','全部'],...activityFilters]}/>}
      </div>
      {manages&&<SupplierExport catalog={catalog}/>}
      {manages&&<MissingSupplierMasters query={supplierQuery}/>}
      <Table {...catalog.tableFilters} rows={suppliers} cols={['supplier_code','name',...(manages?['activity_label','display_login','display_action']:[]),'address','source','synced_at','supplier_status','contact_names',...(manages?['account_status','contact_confirmed']:[])]}
        columnLabels={{...tables.supplier,contact_names:'联系人',activity_label:'活跃状态',display_login:'最近登录',display_action:'最近业务操作'}} actions={s=><div className="supplier-list-actions">
          {manages&&<Btn link onClick={()=>setDetailCode(s.supplier_code)}>活跃明细</Btn>}
          {workspace?.can_manage&&!!s.active&&<Btn link onClick={()=>setSelected(s.supplier_code)}>{s.account_name?'编辑账号':'开通账号'}</Btn>}
          <Btn link onClick={()=>{setContactSupplier(prev=>({key:prev.key+1,code:s.supplier_code,name:s.name}));locate(contactSection)}}>查看联系人</Btn>
          <Btn link onClick={()=>{setTrainingSupplier(s.supplier_code);locate(trainingSection)}}>查看培训档案</Btn>
        </div>}/>
      <CatalogControls catalog={catalog}/>
    </Panel>
    {manages&&detailCode&&<SupplierActivityDetail key={detailCode} supplier={detailCode} onClose={()=>setDetailCode('')}
      onChange={catalog.retry} save={save}/>}
    <div ref={trainingSection}><SupplierLearningFile supplier={trainingSupplier}/></div>
    <div ref={contactSection}><Panel title="环保联系人">
      {manages&&<SupplierOnboarding/>}
      <SupplierContactDirectory key={contactSupplier.key} supplier={contactSupplier.code} supplierName={contactSupplier.name} management/>
    </Panel></div>
  </div>;
}

export function SurveyReview({task,save,attachments,replyAttachments,rectification,reviewStage,onDecided}) {
  const {data,refresh} = useApp();
  const [reason,setReason]=useState('');
  const [decision,setDecision]=useState('approve');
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
        expected_round:claimed.round_token};
      if(save) await save('survey_review',payload,{updateOverview:true});
      else {
        await api('/api/admin/survey_review',payload);
        await refresh();
      }
      const message=decision==='approve'?'已审核通过。':'已驳回，供应商可补充后重新提交。';
      onDecided?.(message);
      return message;
    });
  }
  return <article className="admin-review">
    <h4>{title}</h4>
    <p className="admin-survey-prompt">{task.survey_prompt}</p>
    <ErrorText error={fileError}/>
    {!files&&!fileError&&<p className="hint" role="status">正在读取调查附件…</p>}
    {!!files?.length&&<><h5>需求附件</h5><AttachmentLinks files={files} downloadButtons/></>}
    <dl><dt>供应商</dt><dd><SupplierIdentity code={task.supplier} name={task.supplier_name}/></dd>
      <dt>{terms.flowNumber}</dt><dd>{task.id}</dd><dt>{terms.flowStatus}</dt><dd>{statusName(task)}</dd>
      <dt>{terms.flowDue}</dt><dd>{fmt(dayTime(task.due))}</dd>
      {response&&<><dt>供应商反馈</dt><dd>{response}</dd></>}
      {task.review_note&&<><dt>{terms.flowNote}</dt><dd>{task.review_note}</dd></>}</dl>
    {!!replies?.length&&<><h5>供应商回传文件</h5><AttachmentLinks files={replies} downloadButtons/></>}
    <Rectification detail={rectification??loadedCase} displayedNote={task.review_note} record={{task_id:task.id}} employee={data.user.role==='reviewer'}/>
    {task.state==='REVIEW'&&data.user.role==='reviewer'&&<ReviewOwner stage={stage}/>}
    {task.state==='REVIEW'&&available&&data.user.role==='reviewer'&&<form onSubmit={review}>
      {decision==='return'&&<label>驳回意见<textarea autoFocus required rows={3} maxLength={2000}
        placeholder="请告诉供应商需要修改或补充的内容" value={reason} onChange={e=>setReason(e.target.value)}/></label>}
      <div className="review-decision-bar"><button disabled={form.busy||(decision==='return'&&!reason.trim())}>{decision==='return'?'确认驳回':'同意'}</button>
        {decision==='approve'?<button className="review-reject" type="button" disabled={form.busy} onClick={()=>setDecision('return')}>驳回</button>:
        <Btn quiet disabled={form.busy} onClick={()=>{setDecision('approve');setReason('')}}>取消驳回</Btn>}</div>
    </form>}
    {form.feedback}
  </article>;
}

export function AdminTaskDetail({task,history=false,readOnly=false,onDecided}) {
  const {data,refresh} = useApp();
  const [detail,setDetail]=useState(null);
  const [error,setError]=useState(null);
  const [intent,chooseMaterial]=useState(null);
  const [message,notify]=useState('');
  const [generation,reload]=useState(0);
  async function updateMaterials(result){
    chooseMaterial(null);
    notify(result);
    reload(n=>n+1);
    try{await refresh();}
    catch{notify(result+' 待办列表刷新失败，请刷新页面查看最新状态。');}
  }
  useEffect(()=>{
    const request=new AbortController();
    setError(null);setDetail(null);
    api('/api/tasks/'+encodeURIComponent(task.id),undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setDetail(result);})
      .catch(e=>{if(!request.signal.aborted)setError(e);});
    return ()=>request.abort();
  },[task.id,task.state,task.account_hold,task.submitted_at,task.round_token,generation]);
  const record=detail?.task||task;
  if(!history&&onDecided&&detail&&!isStaffPending(record,data.user)){
    return <p role="status">该流程已不在你的待办中。请返回列表刷新，或到「流程查询」查看。</p>;
  }
  const fromSnapshot=detail?.evidence_source==='certification_snapshot';
  const materials=new Map(data.materials.map(row=>[row.id,row]));
  const linked=(detail?.links||[]).map(row=>{
    const current=materials.get(row.material);
    const same=!fromSnapshot&&current?.revision===row.revision&&current?.state===row.state;
    return {...row,...associationUsage(row),flow_status:statusName(same?current:row)};
  });
  return <div className="admin-task-detail">
    {record.kind==='环保调查'&&record.state==='REVIEW'&&data.user.role==='reader'&&<p className="hint">当前账号仅可查看。办理审核需要“内部审核”权限。</p>}
    {record.kind==='环保调查'&&detail&&<SurveyReview key={[task.id,record.state,detail.review_stage?.round_token].join('|')} task={record} onDecided={onDecided}
      reviewStage={detail.review_stage} rectification={detail.rectification} attachments={detail.survey_attachments||[]}
      replyAttachments={detail.survey_reply_attachments||[]}/>}
    {message&&<p className="good" role="status">{message}</p>}
    <ErrorText error={error}/>
    {error&&<Btn quiet onClick={()=>reload(n=>n+1)}>重新读取流程</Btn>}
    {!detail&&!error&&<p role="status">正在读取流程 {taskFlowNumber(task)}…</p>}
    {detail&&<>
      {record.kind!=='环保调查'&&<>
        <Panel title="流程基本信息">
          {!!record.account_hold&&<p className="hint">ERP 自动申请已暂存。请到「供应商管理」核实账号开通、激活和首次登录情况。供应商取得办理权限后，系统才开始计算办理期限，无需重复补发。</p>}
          <dl className="supplier-facts cert-task-facts">
            <div><dt>{terms.flowNumber}</dt><dd>{taskFlowNumber(record)}</dd></div>
            <div><dt>物料编码</dt><dd>{fmt(record.item)}</dd></div>
            <div><dt>物料名称</dt><dd>{fmt(detail.description||record.item_name)}</dd></div>
            <div><dt>供应商</dt><dd><SupplierIdentity code={record.supplier} name={record.supplier_name}/></dd></div>
            <div><dt>办理状态</dt><dd>{statusName(record)}{readOnly||data.user.role==='reader'?' · 仅查看':''}</dd></div>
            <div><dt>{terms.flowDue}</dt><dd>{record.account_hold?terms.clockHeld:fmt(dayTime(record.due))}</dd></div>
            <div><dt>供应商送审时间</dt><dd>{fmt(dayTime(record.submitted_at))}</dd></div>
            <div><dt>{terms.flowType}</dt><dd>{taskFlowType(record)}</dd></div>
            <div><dt>认证来源</dt><dd>{certificationOrigin(record)}</dd></div>
            {record.issue_source==='MES_PCN'&&record.reason&&<div><dt>变更依据</dt><dd>{record.reason}</dd></div>}
            <div><dt>厂家型号 / 品牌</dt><dd className={!record.mpn||!record.brand?'error-msg':undefined}>{erpLabel(record.mpn)||'—'} / {erpLabel(record.brand)||'—'}</dd></div>
            <div><dt>{terms.flowIssued}</dt><dd>{record.account_hold?'暂未下发':fmt(dayTime(record.issued))}</dd></div>
            <div><dt>{terms.flowReceived}</dt><dd>{fmt(dayTime(record.received))}</dd></div>
            <div><dt>{terms.itemWeight}</dt><dd>{Number.isFinite(detail.item_weight_g)?fmt(detail.item_weight_g)+' g':linked.length?'待核实':'—'}</dd></div>
            <WeighingPhoto taskId={record.id} photo={detail.weighing_photo}/>
          </dl>
        </Panel>
        <Panel title={terms.linkSection+'（'+linked.length+' 条）'}>
          {detail.links_caption&&detail.links_caption!==terms.linkSection&&<p className="hint">{detail.links_caption}</p>}
          <Table rows={linked} cols={['material','name','revision','subpart','totalWeight','unit','flow_status']}
            columnLabels={{material:terms.materialCode,name:terms.materialName,revision:'版本',subpart:terms.subpart,
              totalWeight:terms.totalWeight,unit:terms.weightUnit,flow_status:terms.flowStatus}}
            empty="本流程暂无关联均质材料。" mobileColumns={['material','name','revision','subpart','totalWeight','unit','flow_status']}
            actions={row=><LinkedMaterialActions row={row} current={materials.get(row.material)}
              task={record} detail={detail} history={history} readOnly={readOnly} choose={chooseMaterial}/>}/>
          {intent&&<LinkedMaterialDecision intent={intent} task={record} close={()=>chooseMaterial(null)} done={updateMaterials}/>}
        </Panel>
        <CertificationReview key={[task.id,record.state,detail.review_stage?.round_token].join('|')} task={record} detail={detail}
          readOnly={readOnly} done={onDecided}/>
        {data.user.role==='reviewer'&&<ReviewArchive key={record.id} reference={{task_id:record.id}}/>}
      </>}
      {record.kind!=='环保调查'||record.state==='REVIEW'?<details className="admin-content-detail"><summary>查看办理记录与采购卡控</summary>
        <TaskEvidence detail={detail} readOnly={record.kind!=='环保调查'}/></details>:<TaskEvidence detail={detail}/>}
    </>}
  </div>;
}


function SurveyRecipients({picked,suppliers,toggle,clear,disabled}) {
  const {data}=useApp();
  const [page,go]=useState(1);
  const pages=Math.ceil(picked.size/8),current=Math.min(page,pages);
  const visible=new Set(suppliers.map(s=>s.code));
  const entries=[...picked].slice((current-1)*8,current*8).map(([supplier,supplier_name])=>({supplier,supplier_name}));
  const rows=useNamedRows(entries,true,data.user.name);
  return <>
    <ul>{rows.map(({supplier,supplier_name})=><li key={supplier}>
      <span>{supplier_name&&supplier_name!==supplier?supplier_name+' · ':''}{supplier}
        {!visible.has(supplier)&&<small>（不在当前页）</small>}</span>
      <Btn link disabled={disabled} aria-label={'移除 '+supplier} onClick={()=>toggle(supplier,false)}>移除</Btn>
    </li>)}</ul>
    <div className="bulk-targets-heading">
      {pages>1&&<Pager label="已选名单" page={current} pages={pages} disabled={disabled}
        previousLabel="上一组" nextLabel="下一组" onChange={go}/>}
      <Btn link disabled={disabled} onClick={clear}>清空已选</Btn>
    </div>
  </>;
}

function Surveys({workspace,loading,error,save}) {
  const {data,navigate} = useApp();
  const [title,setTitle]=useState('');
  const [prompt,setPrompt]=useState('');
  const [due,setDue]=useState(()=>nextWeek(data.today));
  const [picked,setPicked]=useState(()=>new Map());
  const [query,setQuery]=useState('');
  const [reviewId,setReviewId]=useState(null);
  const [reviewMessage,setReviewMessage]=useState('');
  const [files,setFiles]=useState([]);
  const filePicker=useRef(null);
  const supplierPicker=useRef(null);
  const fileHelp=useId();
  const form=useSubmit();
  const term=query.trim();
  const catalog=useCatalog('suppliers',{active:'1',directory:'management',target_q:term,order:'name'},!!workspace?.can_manage);
  const suppliers=catalog.rows;
  const hasEligible=data.catalog_available?.active_suppliers;
  const [selecting,setSelecting]=useState(false),[selectionError,setSelectionError]=useState('');
  const [activeCount,setActiveCount]=useState(0);
  const selection=useRef(null),sending=useRef(false);
  useEffect(()=>()=>selection.current?.abort(),[]);
  useEffect(()=>{
    if(!term&&!catalog.loading&&!catalog.error)setActiveCount(catalog.total);
  },[term,catalog.loading,catalog.error,catalog.total]);
  const locked=selecting||form.busy;
  const hidden=picked.size-suppliers.filter(s=>picked.has(s.code)).length;
  const warning=activeCount&&picked.size===activeCount?'已选择全部启用供应商。':picked.size>=100?'本次将批量通知大量供应商。':'';
  function toggle(code,checked,name){
    setPicked(previous=>{
      const next=new Map(previous);
      if(checked)next.set(code,name);else next.delete(code);
      return next;
    });
  }
  async function selectScope(all) {
    if(selection.current||sending.current||(!all&&(!term||!catalog.total||catalog.loading||catalog.error)))return;
    const controller=new AbortController();
    selection.current=controller;setSelecting(true);setSelectionError('');
    try {
      const url='/api/catalog/active-supplier-codes'+(all?'':'?'+new URLSearchParams({target_q:term}));
      const result=await api(url,undefined,controller.signal);
      if(controller.signal.aborted)return;
      const codes=result.codes;
      if(!Array.isArray(codes)||!codes.length||codes.some(c=>typeof c!=='string'||!c.trim())||
        new Set(codes).size!==codes.length||(!all&&(result.target_q!==term||codes.length!==catalog.total))){
        catalog.retry();
        throw Error('供应商名单已变化或查询结果不完整，原有选择已保留，请核对后重试。');
      }
      if(all){
        setActiveCount(codes.length);
        if(!window.confirm('确定选择全部 '+codes.length+' 家启用供应商？\n此操作会忽略搜索条件并替换当前名单。点击「下发调查」并确认后才会发送。'))return;
      }
      const names=new Map(suppliers.map(s=>[s.code,s.name]));
      setPicked(new Map(codes.map(code=>[code,names.get(code)??picked.get(code)])));
    } catch(e) { if(!controller.signal.aborted)setSelectionError(e.message); }
    finally {selection.current=null;if(!controller.signal.aborted)setSelecting(false);}
  }
  const tasks=(data.tasks||[]).filter(t=>t.kind==='环保调查');
  const selected=tasks.find(t=>t.id===reviewId);
  function submit(e) {
    e.preventDefault();
    if(sending.current||selection.current||!picked.size||catalog.loading||!title.trim()||!prompt.trim())return;
    const codes=[...picked.keys()];
    const names=codes.slice(0,8).map(c=>picked.get(c)&&picked.get(c)!==c?picked.get(c)+' · '+c:c);
    const summary=[warning,'确认向 '+codes.length+' 家供应商下发「'+title.trim()+'」？',
      hidden?'其中 '+hidden+' 家不在当前列表页，仍会收到调查。':'',
      ...names,codes.length>8?'完整名单请在页面核对。':'','确认后会创建任务并按联系方式发送通知。'];
    if(!window.confirm(summary.filter(Boolean).join('\n')))return;
    sending.current=true;
    form.submit(e,async()=>{
      const newAttachments=await readAttachmentFiles(files,'调查');
      const result=await save('survey',{title:title.trim(),prompt:prompt.trim(),due,suppliers:codes,
        new_attachments:newAttachments},{updateOverview:true});
      const count=result.task_count??picked.size;
      setTitle('');setPrompt('');setPicked(new Map());setQuery('');setFiles([]);setSelectionError('');
      if(filePicker.current)filePicker.current.value='';
      if(supplierPicker.current)supplierPicker.current.open=false;
      return `已向 ${count} 家供应商下发环保调查。`;
    }).finally(()=>{sending.current=false;});
  }
  return <div className="admin-workspace">
    <WorkspaceState loading={loading} error={error}/>
    {workspace?.can_manage&&!hasEligible&&<Panel title="发起环保调查"><p className="hint">同步有效供应商后，可选择接收调查的厂商。</p>
      <Btn quiet onClick={()=>navigate?.('供应商管理')}>查看供应商</Btn></Panel>}
    {workspace?.can_manage&&!!hasEligible&&<Panel title="发起环保调查"><form className="admin-form" onSubmit={submit}>
      <fieldset className="survey-fields" disabled={locked}>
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
          <Field label="搜索供应商" type="search" value={query} maxLength={200} onChange={value=>{setQuery(value);setSelectionError('');}}
            onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}} placeholder="编码或名称"/>
          <Btn quiet disabled={!term||!catalog.total||catalog.loading||!!catalog.error} onClick={()=>selectScope(false)}>
            仅选搜索结果{term&&!catalog.loading?'（'+catalog.total+' 家）':''}</Btn>
          <Btn link onClick={()=>selectScope(true)}>全选所有启用供应商</Btn>
        </div>
        <p className="hint">全选仅包含已启用的正式供应商，忽略搜索条件。逐家勾选可跨页累加，「仅选搜索结果」会替换已选名单。内部测试请搜索完整 QA 编码并单独下发。</p>
        <div className="admin-supplier-picker" role="group" aria-label="可选供应商">{suppliers.map(s=><label key={s.code} className="check">
          <input type="checkbox" checked={picked.has(s.code)} onChange={e=>toggle(s.code,e.target.checked,s.name)}/>
          {s.name} · {s.code}
        </label>)}</div>
        {!catalog.loading&&!catalog.error&&!suppliers.length&&<p className="hint">没有匹配的供应商。</p>}
        <CatalogControls catalog={catalog}/>
      </details>
      </fieldset>
      {selecting&&<p role="status">正在核对供应商名单…</p>}
      <ErrorText error={selectionError}/>
      {picked.size>0&&<div className="bulk-targets">
        <strong role="status">实际接收名单 · {picked.size} 家供应商</strong>
        {(warning||hidden>0&&!catalog.loading)&&<p className="bulk-targets-warning" role="alert">{warning}
          {hidden>0&&!catalog.loading?'有 '+hidden+' 家不在当前列表页，仍会收到调查。':''}</p>}
        <SurveyRecipients picked={picked} suppliers={suppliers} toggle={toggle} disabled={locked} clear={()=>setPicked(new Map())}/>
      </div>}
      <div className="actions"><button disabled={locked||catalog.loading||!picked.size||!title.trim()||!prompt.trim()}>{form.busy?'正在下发…':'下发调查'+(picked.size?'（'+picked.size+' 家）':'')}</button></div>
      {form.feedback}
    </form></Panel>}
    <Panel title="调查批次"><SearchTable rows={workspace?.survey_batches||[]} cols={['title','due','task_count','open_count','review_count','closed_count']} columnLabels={tables.survey}/></Panel>
    <Panel title="供应商调查反馈">
      {reviewMessage&&<p role="status">{reviewMessage}</p>}
      {selected&&<><SurveyReview key={selected.id+'|'+(selected.round_token||'')} task={selected} save={save} onDecided={message=>{setReviewMessage(message);setReviewId(null)}}/><Btn quiet onClick={()=>setReviewId(null)}>收起反馈</Btn></>}
      <SearchTable rows={tasks.map(t=>({...t,title:t.survey_title||t.reason,flow_status:statusName(t)}))}
        cols={['id','title','supplier','due','flow_status']} columnLabels={{...tables.survey,id:terms.flowNumber,flow_status:terms.flowStatus}}
        searchLabel="按环保调查主题、流程编号或供应商搜索" searchPlaceholder="按环保调查主题、流程编号或供应商搜索"
        searchColumns={['title','id','supplier','supplier_name']}
        renderCell={(column,row)=>column==='supplier'?<SupplierIdentity code={row.supplier} name={row.supplier_name}/>:undefined}
        filters={{flow_status:[...new Set(tasks.map(statusName))]}} actions={t=><Btn link onClick={()=>setReviewId(t.id)}>{
          t.state==='REVIEW'&&data.user.role==='reviewer'?'审核反馈':terms.viewFlow}</Btn>}/>
    </Panel>
  </div>;
}

export {bomKey} from './ItemLinks';

export function ProductLookup({selectedBom,selectBom,disabled}) {
  return <Panel title="按料号或 BOM 查询环保资料">
    <ItemLinks scope="all" selectedBom={selectedBom} selectBom={selectBom} disabled={disabled}/>
  </Panel>;
}

const sourceKey=r=>JSON.stringify([r.supplier,r.mpn,r.brand]);
const pendingIssue=r=>r.task_id&&['OPEN','REVIEW'].includes(r.task_status);
const completeSource=r=>[r.supplier,r.mpn,r.brand].every(v=>typeof v==='string'&&v.trim()&&v.length<=1000);
function issueLabel(r){
  const state=pendingIssue(r)?'已有流程 '+(r.flow_no||'#'+r.task_id):r.exempt?'免认证':!completeSource(r)?'资料不全':'';
  return [r.supplier,r.supplier_name,erpLabel(r.source_brand||r.manufacturer_name||r.brand),sourceModel(r),state].filter(Boolean).join(' · ');
}

function ErpCheckMessage({text}){
  const [notice,setNotice]=useState('');
  async function copy(){
    try{await navigator.clipboard.writeText(text);setNotice('已复制，可发给 ERP 同事。');}
    catch{setNotice('浏览器未允许复制，请手动复制上方文字。');}
  }
  return <div className="hint">
    <span>{text}</span> <Btn link onClick={copy}>复制 ERP 核对说明</Btn> <span role="status">{notice}</span>
  </div>;
}

export function ManualIssue() {
  const {data,refresh,navigate}=useApp();
  const [vendorMode,setVendorMode]=useState(false);
  const [item,setItem]=useState('');
  const [source,setSource]=useState('');
  const [reason,setReason]=useState('');
  const [receipt,setReceipt]=useState(null);
  const [showFeedback,setShowFeedback]=useState(false);
  const itemId=useId(),hintId=useId();
  const form=useSubmit();
  const reviewer=data.user.role==='reviewer';
  const code=item.trim(),enabled=reviewer&&!!code;
  // The overview flag can be absent or stale. Check this exact item in the live catalog.
  const itemOptions=useCatalog('items',{q:code},enabled);
  const sourceOptions=useCatalog('relations',{item:code,eligible:'1',profile:'1'},enabled&&!vendorMode,100);
  const missing=enabled&&!vendorMode&&!sourceOptions.loading&&!sourceOptions.error&&!sourceOptions.total;
  const allSources=useCatalog('relations',{item:code},missing);
  if(!reviewer)return null;
  const sources=sourceOptions.rows;
  const available=sources.filter(r=>completeSource(r)&&!pendingIssue(r)&&!r.exempt);
  const only=available.length===1&&sourceOptions.total===sources.length?available[0]:null;
  const selected=source?sources.find(r=>sourceKey(r)===source):only;
  const focus=selected||(sources.length===1?sources[0]:null);
  const pending=focus&&pendingIssue(focus);
  const itemMatch=itemOptions.rows.find(i=>i.code===code);
  const flowId=receipt?.task_id||(pending&&focus.task_id);
  const flowNo=receipt?.number||focus?.flow_no||'#'+flowId;
  const incomplete=focus&&!completeSource(focus);
  const reading=sourceOptions.loading||missing&&(allSources.loading||itemOptions.loading);
  const failed=sourceOptions.error||missing&&allSources.error;
  let check='';
  if(missing&&!reading&&!failed){
    const reason=allSources.total
      ?allSources.rows.some(r=>r.active)?'存在供货关系，但供应商已停用':'供货关系或对应供应商已停用'
      :itemMatch?'尚未匹配到供货关系':'未查到有效供货来源';
    check='GPM 物料 '+code+' '+reason+'。请核对 ERP 和 MES 的分销商代码、启用状态及制造商型号，已停用的关系需另行核实。';
  }else if(incomplete&&!pending){
    check='GPM 物料 '+code+' 的供货资料不全。请 ERP 核对并补齐供应商代码、品牌和厂家型号后重新同步。';
  }
  const hint=!code?'请输入完整物料编码，或从候选中选择。':
    reading?'正在核对物料和供货关系…':failed?'供货关系读取失败，请重新读取。':
    flowId?'该来源已有认证任务，不能重复下发。':
    missing&&!itemMatch&&!allSources.total&&!itemOptions.error?
      (itemOptions.total?'请从候选中选择完整物料编码。':'未找到该物料，请核对完整料号。'):
    focus?.exempt?'该供货来源免认证，不能补发。':
    check?'缺少供货关系时，可按厂商号码查找。':
    !selected?'请选择供货来源，核对供应商、品牌和厂家型号。':
    !reason.trim()?'请填写补发原因。':'';
  function reset(){
    setReason('');setReceipt(null);setShowFeedback(false);
  }
  function changeItem(value){
    setItem(value);
    if(value.trim()!==code){
      setSource('');reset();itemOptions.setPage(1);sourceOptions.setPage(1);
    }
  }
  async function issue(){
    const result=await api('/api/admin/manual_issue',{item:code,supplier:selected.supplier,mpn:selected.mpn,brand:selected.brand,reason:reason.trim()});
    setReason('');
    let updated,warning='';
    try{updated=await refresh();}catch{warning=' 列表刷新失败，请稍后刷新查看。';}
    const number=result.flow_no||taskFlowNumber(updated?.tasks?.find(task=>task.id===result.task_id))||result.task_id;
    setReceipt({...result,number});
    return (result.existing?'已有待办任务 '+number+'。':'任务 '+number+' 已下发。')+warning;
  }
  const itemInput=<>
    <Field label="物料编码" value={item} disabled={form.busy} onChange={changeItem} list={itemId} required/>
    <datalist id={itemId}>{itemOptions.rows.map(i=><option key={i.code} value={i.code}>{i.description}</option>)}</datalist>
  </>;
  return <Panel title="补发物料环保认证">
    <div className="actions">{['按供货关系选择','按厂商号码查找'].map((label,i)=>
      <Btn key={label} disabled={form.busy} quiet={vendorMode!==!!i} aria-pressed={vendorMode===!!i}
        onClick={()=>{setVendorMode(!!i);setSource('');reset();}}>{label}</Btn>)}</div>
    {vendorMode?<ManualVendorIssue itemInput={itemInput} code={code} form={form}/>:<>
    <p className="hint">只有一条可用来源时自动选中。未找到目标供应商时，可按厂商号码从全库查找。</p>
    <form className="admin-inline-fields" onSubmit={e=>{
      if(hint||form.busy)return e.preventDefault();
      setShowFeedback(true);form.submit(e,issue);
    }}>
      {itemInput}
      <Field label="供货来源" required disabled={form.busy||!sources.length} value={selected?sourceKey(selected):''}
        onChange={value=>{setSource(value);reset();}} options={[[ '',sources.length?'请选择':reading?'正在读取…':!code?'请先输入物料编码':'暂无可选来源'],
          ...sources.map(r=>[sourceKey(r),issueLabel(r)])]}/>
      <Field label="补发原因" value={reason} required maxLength={1000} disabled={form.busy||!selected||!!flowId||incomplete}
        onChange={value=>{setReason(value);setShowFeedback(false);}}/>
      <button disabled={form.busy||!!hint} aria-describedby={hintId}>{form.busy?'正在下发…':'下发任务'}</button>
    </form>
    <p id={hintId} className="hint" role="status">
      {itemMatch&&<span>{itemMatch.description}　</span>}
      {pending&&!receipt&&<span>{statusName({state:focus.task_status,returned:focus.returned})}　</span>}
      {hint}
      {flowId&&<Btn link onClick={()=>navigate(terms.history,{task:flowId})}>查看流程 {flowNo}</Btn>}
      {code&&!reading&&!failed&&<Btn quiet disabled={form.busy} onClick={()=>{
        reset();setSource('');sourceOptions.retry();itemOptions.retry();if(missing)allSources.retry();
      }}>刷新供货关系</Btn>}
    </p>
    {check&&<ErpCheckMessage key={check} text={check}/>}
    {(itemOptions.error||itemOptions.total>itemOptions.limit)&&<div aria-label="候选物料"><CatalogControls catalog={itemOptions}/></div>}
    {code&&!sourceOptions.loading&&<CatalogControls catalog={sourceOptions}/>}
    {missing&&allSources.error&&<CatalogControls catalog={allSources}/>}
    {showFeedback&&form.feedback}
    </>}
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
  const hasOriginal=current?.customer==='公司'&&Object.prototype.hasOwnProperty.call(originals,current.version);
  const requirements=Array.isArray(rules)?rules.map(r=>({...r,rule_path:r.path,limit:r.ppm??r.op,
    review_method:r.manual?'人工核对适用条件与原件':'按适用用途与基材自动比对'})):[];
  const publishedCompany=standards.find(r=>r.customer==='公司'&&r.active);
  const publishedCustomers=standards.filter(r=>r.customer!=='公司'&&r.active);
  return <div className="admin-workspace">
    <Panel title="麦米物料环保认证规范">
      {publishedCompany&&Object.prototype.hasOwnProperty.call(originals,publishedCompany.version)?<>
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
  const state=useAdminWorkspace(page);
  const Screen=workspacePages[page];
  return Screen?<Screen {...state}>{children}</Screen>:children;
}
