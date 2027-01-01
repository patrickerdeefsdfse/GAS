import {erpLabel} from './erpDisplay.js';
import React, {useContext,useEffect,useMemo,useRef,useState} from 'react';
import {api,EMPTY_DISPLAY,isBlankValue,isStaffPending,isSupplierPending,localMinute,reportLibraryStatus,staffPending,taskFlowNumber,terms} from './domain';
import {Actions, Btn, ErrorText, Panel, SearchTable, SupplierIdentity, Table, useApp} from './ui';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import ReviewActor,{actorRow,reviewerLabel} from './ReviewActor';
import {CertificationTable,DecisionButtons} from './CertificationReview';
import {readStaffTasks,useStaffTasks} from './staffTasks';

const {itemCertification:certification,materialCertification:material,survey}=terms;
const types=[certification,material,survey];
const columnLabels={flow_id:terms.flowNumber,flow_type:terms.flowType,status_name:terms.flowStatus,item:'物料编码',
  item_name:'物料名称',mpn:'厂家型号',brand:'品牌',supplier:'供应商',survey_title:terms.surveyTheme,
  issued:terms.flowIssued,due:terms.flowDue,overdue:'时限',revision:'版本',submitted_at:'供应商送审时间',
  review_note:'驳回原因',report_status:'报告状态',current_handler:'当前处理人',cert_origin:'认证来源',review_channel:'审核方式'};

const autoLabel='AI 自动审核',manualLabel='人工审核',unknownLabel='历史未记录';
function approvalLabel(record) {
  return record.approved_by==='automatic'?autoLabel:record.approved_by==='manual'?manualLabel:unknownLabel;
}

export function taskFlowType(task) {
  return task.kind==='环保调查'?survey:certification;
}

// Older tasks may have no trustworthy origin. Show the known task type only.
export function certificationOrigin(task) {
  if(task.kind==='环保调查')return '';
  if(task.kind==='变更重认证'){
    if(task.issue_source==='MES_PCN')return 'MES PCN · 变更重认证';
    if(task.issue_source==='SUPPLIER_PCN')return '供应商 PCN · 变更重认证';
    if(task.issue_source==='EMPLOYEE_PCN')return '员工 PCN · 变更重认证';
  }
  if(task.kind==='首次认证'){
    if(task.issue_source==='manual')return '员工补发 · 首次认证';
    if(task.reason==='ERP 自动发起物料认证'||task.reason==='ERP 手工发起物料认证')return 'ERP · 首次认证';
    if(task.order_no&&task.line&&task.reason==='订单触发')return '订单触发 · 首次认证';
  }
  return task.kind||'来源待核实';
}

export function statusName(task) {
  if(task.account_hold)return terms.accountHold;
  if(task.state==='CLOSED'||task.state==='PUBLISHED') return '通过';
  if(task.state==='CANCELED'||task.state==='CANCELLED') return '已终止';
  if(task.state==='REVIEW') return '待审核';
  if(task.state==='DRAFT'||task.state==='OPEN') {
    if(task.review_note||task.returned)return '驳回';
    return task.state==='DRAFT'?'草稿':'待提交';
  }
  return '待核实';
}

export function expiryText(material, kind, t=value=>value) {
  const expiry=material[kind+'_expires'], revision=material[kind+'_expiry_revision'];
  if(!expiry) {
    if(revision!=null)return t('失效日期待核实');
    return t(kind+'_expiry_revision' in material?'暂无报告记录':'尚未上传或日期待核实');
  }
  const date=localMinute(expiry);
  if(revision && Number(revision)!==Number(material.revision)) return date+t('（已发布第 {revision} 版）').replace('{revision}',revision);
  return material.state==='PUBLISHED'?date:date+t('（未发布）');
}

const formatSubmission=localMinute;

function emptyReason(row,column) {
  if(column==='review_channel')return row.flow_type===survey?'不适用':'尚未通过';
  if(column==='cert_origin'&&row.flow_type!==certification)return '不适用';
  if(column==='survey_title'&&row.flow_type!==survey)return '不适用';
  if(row.flow_type===survey && ['item','item_name','brand','mpn'].includes(column))return '不适用';
  if(row.flow_type===material && ['brand','mpn','due','overdue'].includes(column))return '不适用';
  if(column==='submitted_at')return '尚无送审时间';
  if(column==='review_note')return '暂无驳回记录';
  return '未填写';
}

function currentHandler(task,t,supplierView) {
  if(task.account_hold)return t('待开通或激活账号');
  if(task.state==='REVIEW'&&supplierView)return t(task.under_review?'审核员办理中':'待审核员领取');
  const reviewer=task.current_reviewer&&reviewerLabel(task.current_reviewer,task.reviewer_name);
  if(task.state==='REVIEW')return reviewer||t('待审核员领取');
  if(['OPEN','DRAFT'].includes(task.state))return task.supplier;
  return t('已办结');
}

function staffReviewAccess(row,user) {
  if(row.state!=='REVIEW'||row.historyRevision)return {actionable:false};
  if(user.role!=='reviewer')return {actionable:false,reason:'当前账号仅可查看'};
  const owner=row.source||row;
  if(!owner.current_reviewer||owner.current_reviewer===user.name)return {actionable:true};
  if(owner.can_reassign)return {actionable:true,reason:'原审核员已无办理权限，可接手'};
  return {actionable:false,reason:'由 '+row.current_handler.replace(/^iam:/,'')+' 办理，当前仅可查看'};
}

function ReportStatus({reports,english}) {
  const [expanded,toggle]=useState(false);
  const t=useSupplierText();
  const counts=new Map();
  for(const report of reports)for(const label of report.statuses)counts.set(label,(counts.get(label)||0)+1);
  const overview=['已过期','报告缺项','失效日期待核实','即将过期','有效'].filter(label=>counts.has(label))
    .map(label=>t(label)+' '+counts.get(label)).join(' · ');
  return <span className="flow-report-status">
    <span className="flow-report-overview"><strong>RoHS / MSDS</strong>{' · '}{overview}</span>
    <button type="button" className="link" aria-expanded={expanded} onClick={()=>toggle(!expanded)}>
      {expanded?(english?'Collapse':'收起'):(english?'Show details':'展开')}
    </button>
    {expanded&&reports.map(({summary},index)=><span key={index} style={{display:'block',paddingBlock:'.35rem',overflowWrap:'anywhere'}}>{summary}</span>)}
  </span>;
}

function asTask(task,today,reports,t,supplierView,english) {
  const status=statusName(task);
  const active=['OPEN','REVIEW'].includes(task.state);
  const reportLines=task.kind!=='环保调查'&&task.state!=='CLOSED'?reports:undefined;
  return {...task,flow_id:taskFlowNumber(task),flow_type:taskFlowType(task),
    review_channel:!supplierView&&task.state==='CLOSED'&&task.kind!=='环保调查'?approvalLabel(task):'',
    cert_origin:supplierView?'':certificationOrigin(task),
    // List, filters and CSV share this display value. Preserve the original task's supply key.
    brand:task.kind==='环保调查'?'':erpLabel(task.brand),
    mpn:task.kind==='环保调查'?'':erpLabel(task.mpn),
    report_status:task.kind==='环保调查'?t('不适用'):task.state==='CLOSED'?t('见结案报告记录'):
      reportLines?.map(report=>report.summary).join(english?', ':'、')||t('未关联均质材料'),
    reportLines,
    current_handler:currentHandler(task,t,supplierView),
    review_note:status==='驳回'?task.review_note||'':'',
    flow_name:task.survey_title,status_name:status==='草稿'?'待提交':status,submitted_at:formatSubmission(task.submitted_at)||localMinute(task.submitted_at_local,{alreadyLocal:true}),
    due:task.account_hold?t(terms.clockHeld):task.due,
    overdue:task.account_hold?terms.clockHeld:active?(!task.due?'待核实':task.due<today?'已逾期':task.due===today?'今日到期':'期限内'):'已办结'};
}

function asMaterial(entry,t,today,supplierView) {
  const links=entry.linked_items||[];
  const reportStatus=reportLibraryStatus(entry,today);
  return {source:entry,flow_id:entry.id,flow_type:material,flow_name:entry.name,material_id:entry.id,state:entry.state,
    review_channel:!supplierView&&entry.state==='PUBLISHED'?approvalLabel(entry):'',
    item:links.map(x=>x.code).join('、'),item_name:links.map(x=>x.description).join('、'),
    material_model:entry.model,supplier:entry.supplier,supplier_name:entry.supplier_name,
    revision:entry.revision,submitted_at:formatSubmission(entry.submitted_at),
    status_name:statusName(entry),returned:entry.returned,review_note:entry.review_note||(entry.returned?t('请查看审核记录'):''),
    current_handler:currentHandler(entry,t,supplierView),report_status:t(reportStatus)};
}

function flowCSV(rows,cols,labels,t,header=true) {
  const escape=value=>{
    const text=String(value??'');
    return '"'+(/^[\s\uFEFF]*[=+\-@]|^[\t\r]/.test(text)?"'":'')+text.replaceAll('"','""')+'"';
  };
  const lines=rows.map(row=>{
    const hideMaterialItem=key=>row.flow_type===material&&['item','item_name'].includes(key);
    const missing=cols.filter(key=>!hideMaterialItem(key)&&isBlankValue(row[key]));
    const values=cols.map(key=>hideMaterialItem(key)||isBlankValue(row[key])?EMPTY_DISPLAY:
      ['status_name','flow_type','overdue'].includes(key)?t(row[key]??''):
      ['issued','due','received'].includes(key)?localMinute(row[key]):row[key]);
    return [...values,missing.map(key=>t(labels[key]||key)+' · '+t(emptyReason(row,key))).join(' / ')];
  });
  if(header)lines.unshift([...cols.map(column=>t(labels[column]||column)),t('空值原因')]);
  return lines.map(row=>row.map(escape).join(',')).join('\r\n');
}

function downloadCSV(parts,t){
  const url=URL.createObjectURL(new Blob(['\uFEFF',...parts],{type:'text/csv;charset=utf-8'}));
  const file=document.createElement('a');
  file.href=url;
  file.download=t('导出流程清单')+'.csv';
  file.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function StaffFlowExport({remote,local,convert,cols,labels,t,data}){
  const request=useRef(null);
  const [progress,show]=useState(null),[error,fail]=useState('');
  const total=remote.prefix+local.length;
  useEffect(()=>()=>request.current?.abort(),[]);
  async function run(){
    if(request.current)return;
    const controller=new AbortController();
    request.current=controller;
    show(0);fail('');
    try{
      // Convert one batch at a time. Keep only the encoded CSV blobs, never all task objects.
      const parts=[];
      let before=0,n=0;
      function append(batch){
        if(!batch.length)return;
        parts.push(new Blob([parts.length?'\r\n':'',flowCSV(batch,cols,labels,t,!parts.length)]));
      }
      while(true){
        const query=remote.criteria+'&offset=0&limit=1000'+(before?'&before='+before:'');
        const page=await readStaffTasks(query,data,controller.signal);
        if(controller.signal.aborted)return;
        if(!page.tasks.length)break;
        for(const task of page.tasks){
          if(!Number.isSafeInteger(task.id)||task.id<1||before&&task.id>=before)throw Error('流程顺序有变化，请刷新列表后重新导出。');
          before=task.id;
        }
        append(page.tasks.map(convert));
        n+=page.tasks.length;
        show(n);
        if(page.tasks.length<1000)break;
      }
      for(let i=0;i<local.length;i+=1000)append(local.slice(i,i+1000));
      if(!controller.signal.aborted)downloadCSV(parts,t);
    }catch(ex){if(!controller.signal.aborted)fail(ex.message);}
    finally{request.current=null;show(null);}
  }
  const shownTotal=Math.max(total,progress??0);
  return <>
    <Btn quiet disabled={!total||progress!==null} onClick={run}>导出流程清单</Btn>
    {!total&&<small className="hint">当前没有可导出的流程。</small>}
    {progress!==null&&<><small role="status">正在导出 {progress} / {shownTotal} 条</small>
      <Btn link onClick={()=>request.current?.abort()}>取消导出</Btn></>}
    <ErrorText error={error}/>
  </>;
}

export default function TaskCenter({history=false, renderTask}) {
  const {data,open,refresh,initialTask,clearInitialTask,navigate} = useApp();
  const english=useContext(SupplierLanguage)==='en';
  const t=useSupplierText(),supplier=data.user.role==='supplier';
  const [group,setGroup]=useState(certification),[selected,select]=useState(()=>
    initialTask!=null?{id:initialTask,readOnly:history}:null);
  const [historyFilters,setHistoryFilters]=useState({});
  const [notice,setNotice]=useState(''),[editError,setEditError]=useState(''),[editing,setEditing]=useState(null);
  const [batchReceiving,setBatchReceiving]=useState(false),[batchProgress,setBatchProgress]=useState(null);
  const batchCancelled=useRef(false);
  const staffInbox=!supplier&&!history;
  const paging=!supplier&&data.task_paging;
  const memory=useRef(null);
  const scope=history?'history':'inbox';
  // Scope the source before opening a saved link, computing tabs, searching or exporting.
  const {tasks,materials}=staffInbox?staffPending(data):data;
  const localTasks=paging?tasks.filter(row=>row.kind==='环保调查'):tasks;
  const localSelection=localTasks.find(row=>row.id===selected?.id);
  const detail=useStaffTasks(paging&&selected&&!localSelection?
    new URLSearchParams({scope,id:selected.id}).toString():'',data);
  const selectedTask=localSelection||detail?.result?.tasks.find(row=>String(row.id)===String(selected?.id));
  const available=selectedTask&&(!supplier||history||isSupplierPending(selectedTask));
  useEffect(()=>{
    if(selected&&!available&&!detail){select(null);clearInitialTask();}
  },[selected,available,clearInitialTask,detail]);
  const reportsBySource=useMemo(()=>{
    const map=new Map();
    const keyOf=(sup,item)=>JSON.stringify([sup,item]);
    for(const m of data.materials){
      if(!m.linked_items?.length)continue;
      const info=[];
      if(!m.rohs_expires||!m.msds_expires)info.push(t('报告缺项'));
      if(m.report_status)info.push(t(m.report_status));
      const state=info.join(' / ')||t('日期待核实');
      const statuses=[];
      const reports=[['rohs','RoHS'],['msds','MSDS']].map(([key,name])=>{
        const field=key+'_expires',expiry=m[field];
        const status=expiry?reportLibraryStatus({[field]:expiry},data.today):
          m[key+'_expiry_revision']!=null?'失效日期待核实':'报告缺项';
        statuses.push(status);
        return name+' '+(expiry?t(status)+' ':'')+expiryText(m,key,t);
      });
      const summary=m.id+' · '+state+' ('+reports.join(' / ')+')';
      for(const item of m.linked_items){
        const key=keyOf(m.supplier,item.code);
        if(!map.has(key))map.set(key,[]);
        map.get(key).push({summary,statuses});
      }
    }
    return map;
  },[data.materials,data.today,english]);
  const convert=useMemo(()=>row=>asTask(row,data.today,reportsBySource.get(JSON.stringify([row.supplier,row.item])),t,supplier,english),
    [data.today,reportsBySource,supplier,english]);
  const records=useMemo(()=>{
    const list=[...localTasks.map(convert),
      ...materials.map(m=>asMaterial(m,t,data.today,supplier))];
    if(history) for(const m of data.materials) {
      // The current version is already listed. While its replacement is pending,
      // keep the last approval alongside it (published_flows is newest first).
      if(m.state==='PUBLISHED')continue;
      const revision=m.published_flows?.[0];
      if(!revision)continue;
      list.push({...asMaterial(m,t,data.today,supplier),flow_name:revision.name,material_model:revision.model,revision:revision.revision,
        item:revision.items.join('、'),item_name:'',status_name:'通过',state:'PUBLISHED',review_note:'',submitted_at:'',
        current_handler:t('已办结'),report_status:t('见该版本的报告'),
        review_channel:supplier?'':approvalLabel(revision),historyRevision:revision.revision});
    }
    return list;
  },[localTasks,materials,data.materials,data.today,history,supplier,convert,english]);
  function back(message){
    select(null);clearInitialTask();
    if(typeof message==='string')setNotice(message);
  }
  if(detail&&!available)return <div className="workspace-detail">
    <Btn quiet onClick={back}>返回流程列表</Btn>
    {detail.pending?<p role="status">正在读取流程…</p>:detail.error?
      <><ErrorText error={detail.error}/><Btn quiet onClick={detail.reload}>重新读取流程</Btn></>:
      <p role="status">{history?'该流程不存在或当前账号无权查看。':'该流程已不在你的待办中。请返回列表或到「流程查询」查看。'}</p>}
  </div>;
  if(available)return renderTask(selectedTask,back,selected.readOnly||Boolean(detail&&
    (data.user.role!=='reviewer'||selectedTask.state==='REVIEW'&&!isStaffPending(selectedTask,data.user))));
  const active=supplier?records.filter(isSupplierPending):records;
  const mineralCount=(supplier?data.mineral_pending_count:data.mineral_review_count)||0;
  const badge=count=><span className={count>0?'task-count-positive':undefined}>{count}</span>;
  const shown=history?records:active.filter(row=>row.flow_type===group);
  const filterValues=key=>[...new Set(shown.map(row=>row[key]).filter(Boolean))];
  const historyStatuses=({flow_type:type})=>['待审核','驳回','通过',
    ...(type===material?['草稿']:type?['待提交']:['待提交','草稿']),
    ...((!type||type===certification)&&paging?.held||shown.some(row=>(!type||row.flow_type===type)&&row.account_hold)?[terms.accountHold]:[]),
    ...((!type||type===certification)&&paging?.cancelled||shown.some(row=>(!type||row.flow_type===type)&&row.status_name==='已终止')?['已终止']:[])];
  const materialList=!history&&group===material;
  const staffReview=staffInbox&&group!==survey;
  const certificationInbox=staffInbox&&group===certification;
  const labels={...columnLabels,material_model:terms.materialModel,certification_analysis:'报告分析 · A18',...(materialList?{flow_id:terms.materialCode}:{})};
  const selectedType=history?historyFilters.flow_type:group;
  const surveyList=selectedType===survey;
  const mixedList=history&&!selectedType;
  const cols=['flow_id','flow_type','status_name'];
  const showChannel=history&&!supplier;
  if(showChannel)cols.push('review_channel');
  if(!supplier&&(mixedList||selectedType===certification))cols.push('cert_origin');
  if(surveyList||mixedList)cols.push('survey_title');
  if(!surveyList){
    cols.push('item','item_name');
    if(history||(!supplier&&materialList))cols.push('revision');
    cols.push(...(materialList?['material_model']:['brand','mpn']));
  }
  cols.push('supplier');
  if(certificationInbox)cols.push('certification_analysis');
  cols.push('submitted_at','due','overdue');
  const hasSupplierReturns=supplier&&shown.some(row=>row.status_name==='驳回'&&row.review_note);
  if(!materialList||hasSupplierReturns)cols.push('review_note');
  if(!materialList)cols.push(...(!surveyList?['report_status']:[]),'current_handler');
  const exportColumns=cols.filter(key=>key!=='certification_analysis')
    .flatMap(key=>!supplier&&key==='supplier'?['supplier','supplier_name']:[key]);
  const exportLabels=supplier?labels:{...labels,supplier:'供应商编码',supplier_name:'供应商名称'};
  const materialFlow=selectedType===material;
  const subjectColumns=mixedList?['survey_title','item']:surveyList?['survey_title']:
    materialFlow?[materialList?'material_model':'revision']:['item','item_name'];
  const mobileColumns=['flow_id','flow_type','status_name',...(showChannel?['review_channel']:[]),...(mixedList?subjectColumns:subjectColumns.slice(0,1)),
    ...(!supplier?['supplier']:[]),staffReview||materialFlow?'submitted_at':'due',...(hasSupplierReturns?['review_note']:[])];
  const compactColumns=['flow_id','status_name',...(showChannel?['review_channel']:[]),...(mixedList?['flow_type']:[]),...subjectColumns,
    ...(!supplier?['supplier']:[]),staffInbox||materialFlow?'submitted_at':'due',...(hasSupplierReturns?['review_note']:[])];
  const searchLabel=surveyList?'按环保调查主题、流程编号或供应商搜索':
    mixedList?'搜索流程号、物料、品牌、型号、调查主题、供应商等':
    materialFlow?'搜索均质编码、名称、型号、关联物料、供应商等':
    '搜索流程号、料号、名称、品牌、型号、供应商等';
  function view(row,readOnly=false) {
    setNotice('');setEditError('');
    if(row.flow_type===material) open('material',{material:row.material_id,readOnly:supplier||readOnly,historyRevision:row.historyRevision,
      historyName:row.historyRevision?row.flow_name:undefined,flowQuery:history});
    else select({id:row.id,readOnly});
  }
  async function batchReceive(rows) {
    const ids=rows.filter(r=>r.state==='OPEN'&&!r.account_hold&&!r.received&&Number.isSafeInteger(r.id)).map(r=>r.id);
    if(batchReceiving||!ids.length)return;
    if(!window.confirm(t('确认一键批量签收当前筛选结果中的 {n} 条未签收任务？').replace('{n}',ids.length)))return;
    batchCancelled.current=false;
    setBatchReceiving(true);setBatchProgress({done:0,total:ids.length});setNotice('');setEditError('');
    let received=0,skipped=0,processed=0;
    try {
      for(let i=0;i<ids.length;i+=500){
        if(batchCancelled.current)break;
        const chunk=ids.slice(i,i+500);
        const reply=await api('/api/action/batch_receive',{task_ids:chunk});
        received+=reply.received_count||0;
        skipped+=reply.skipped_count||0;
        processed+=chunk.length;
        setBatchProgress({done:processed,total:ids.length});
      }
      await refresh();
      if(batchCancelled.current){
        setNotice(t('已取消后续批量签收，已完成签收 {n} 条任务。').replace('{n}',received));
      }else if(skipped>0){
        setNotice(t('已批量签收 {n} 条任务（{s} 条状态已变化未签收）。').replace('{n}',received).replace('{s}',skipped));
      }else{
        setNotice(t('已批量签收 {n} 条任务。').replace('{n}',received));
      }
    } catch(error) {
      if(received>0){
        try{await refresh();}catch{}
        setEditError(t('已签收 {n} 条，后续批次失败：').replace('{n}',received)+t(error.message));
      }else{
        setEditError(error.message);
      }
    }
    finally {setBatchReceiving(false);setBatchProgress(null);}
  }
  async function editCertification(row) {
    if(editing!==null)return;
    if(row.state==='OPEN'){view(row);return;}
    if(!window.confirm(t('编辑会撤回本次送审。调整关联后，请重新提交审核。')))return;
    setEditing(row.id);setNotice('');setEditError('');
    try {
      await api('/api/action/task_edit',{task_id:row.id,expected_round:row.round_token??null});
      await refresh();
      view(row);
    } catch(error) {setEditError(error.message);}
    finally {setEditing(null);}
  }
  function actions(row,review,reload) {
    if(supplier&&history)return <>
      <Btn link onClick={()=>view(row,true)}>{terms.viewFlow}</Btn>
      {row.flow_type===certification&&!row.account_hold&&row.received&&['OPEN','REVIEW'].includes(row.state)&&!row.under_review&&
        <Btn link disabled={editing!==null} onClick={()=>editCertification(row)}>{row.state==='REVIEW'?'撤回并编辑':'编辑'}</Btn>}
    </>;
    if(!supplier) {
      const {actionable,reason}=staffReviewAccess(row,data.user);
      const readOnly=data.user.role!=='reviewer'||(row.state==='REVIEW'&&!actionable);
      if(certificationInbox)return <span className="cert-list-actions">
        {actionable&&<DecisionButtons key={row.id+'|'+(row.round_token||'')} review={review} flowNumber={row.flow_id} done={setNotice} reload={reload}/>}
        {!actionable&&reason&&<small>{reason}</small>}
        <Btn link onClick={()=>view(row,readOnly)}>查看资料</Btn>
      </span>;
      return <Btn link={!actionable} onClick={()=>view(row,readOnly)}>{actionable?'办理审核':terms.viewFlow}</Btn>;
    }
    if(row.flow_type===material) return <>
      <Btn link onClick={()=>view(row)}>查看</Btn>
      {row.state==='DRAFT'&&<Btn link onClick={()=>open('packet',{material:row.material_id})}>编辑</Btn>}
    </>;
    return <>
      <Btn link onClick={()=>view(row,row.flow_type!==survey||row.state!=='OPEN')}>查看</Btn>
      {row.state==='OPEN'&&<Btn link onClick={()=>view(row)}>{row.received?'编辑':terms.requestReceipt}</Btn>}
    </>;
  }
  return <div className="flow-list">
    {notice&&<p className="supplier-success" role="status">{notice}</p>}
    <ErrorText error={editError}/>
    {!history&&<div className="workbench-tabs" role="group" aria-label={t(terms.taskList)}>
      {types.map(type=><button type="button" key={type} aria-pressed={group===type} onClick={()=>setGroup(type)}>
        {t(type)}{badge(paging&&type===certification?paging.pending:active.filter(row=>row.flow_type===type).length)}</button>)}
      <button type="button" onClick={()=>navigate('冲突矿产调查',{mineralReview:!supplier&&mineralCount>0})}>
        {supplier?t('冲突矿产调查待办'):'冲突矿产调查 · 待人工审核'}{badge(mineralCount)}
      </button>
    </div>}
    <Panel title={history?'全部流程':group}>
      {showChannel&&<p className="hint">按「审核方式」查找 AI 自动审核或人工审核通过的物料和均质材料。AI 审核摘要仅供参考，未通过的流程不标记审核方式。</p>}
      <SearchTable key={history?'history':group} rows={shown} cols={cols} resultTable={certificationInbox?CertificationTable:Table}
        staffTasks={paging&&(history||certificationInbox)?{scope,data,convert,memory,enabled:mixedList||selectedType===certification}:undefined}
        initialPageSize={paging&&(history||certificationInbox)?20:undefined}
        pageSizes={certificationInbox?[10,20,30]:undefined}
        searchColumns={[...cols,'id','flow_name','material_model',...(!supplier?['supplier_name']:[])]} columnLabels={labels}
        defaultColumns={certificationInbox?['flow_id','cert_origin','item','item_name','supplier','certification_analysis','due']:
          staffInbox?['flow_id','status_name',materialList?'material_model':surveyList?'survey_title':'item',...(!materialList&&!surveyList?['item_name']:[]),'supplier','submitted_at','due','current_handler']:undefined}
        mobileColumns={certificationInbox?['flow_id','cert_origin','item_name','supplier','certification_analysis']:mobileColumns}
        compactColumns={certificationInbox?['flow_id','cert_origin','item_name','supplier','certification_analysis']:compactColumns}
        selectedFilters={history?historyFilters:undefined} onFiltersChange={history?setHistoryFilters:undefined}
        filters={staffInbox?{}:history?{flow_type:types,status_name:historyStatuses,
          ...(showChannel?{review_channel:[autoLabel,manualLabel,unknownLabel]}:{})}:{status_name:filterValues('status_name')}}
        renderCell={(column,row)=>{
          if(column==='review_channel'&&row.review_channel===autoLabel)return <ReviewActor record={{automatic:true}}/>;
          if(!supplier&&column==='supplier')return <SupplierIdentity code={row.supplier} name={row.supplier_name}/>;
          if(supplier&&history&&column==='report_status'&&row.reportLines?.length)
            return <ReportStatus key={row.flow_id} reports={row.reportLines} english={english}/>;
          if(supplier&&column==='review_note'&&row.status_name==='驳回'&&row.review_note)
            return <span className="supplier-rejection-reason">{row.review_note}</span>;
          if(!supplier&&column==='status_name'){
            const {reason}=staffReviewAccess(row,data.user);
            if(reason)return <>{t(row.status_name)} · <small className="hint">{reason}</small></>;
          }
          if(history&&row.flow_type===material&&['item','item_name'].includes(column))return EMPTY_DISPLAY;
          if(!isBlankValue(row[column]))return undefined;
          const why=emptyReason(row,column);
          return <span title={t(why)}>{EMPTY_DISPLAY}</span>;
        }}
        searchLabel={searchLabel} searchPlaceholder={searchLabel} empty={history?'暂无流程记录。':'当前没有此类待办流程。'}
        toolbarActions={!materialList?(results,pageRows,remote)=>{
          if(remote)return <StaffFlowExport key={remote.criteria} remote={remote} local={results} convert={convert} cols={exportColumns} labels={exportLabels} t={t} data={data}/>;
          const unreceived=supplier&&!history?results.filter(r=>r.state==='OPEN'&&!r.account_hold&&!r.received):[];
          return <>
            {unreceived.length>0&&<Btn disabled={batchReceiving} onClick={()=>batchReceive(unreceived)}>
              {batchReceiving&&batchProgress?t('正在批量签收…')+' '+batchProgress.done+'/'+batchProgress.total:t('批量签收未签收任务')+' ('+unreceived.length+')'}</Btn>}
            {batchReceiving&&<Btn link onClick={()=>{batchCancelled.current=true;}}>{t('取消后续')}</Btn>}
            <Btn quiet disabled={!results.length} title={!results.length?t('当前没有可导出的流程。'):undefined}
              aria-describedby={!results.length?'no-flow-export':undefined} onClick={()=>downloadCSV([flowCSV(results,exportColumns,exportLabels,t)],t)}>导出流程清单</Btn>
            {!results.length&&<small id="no-flow-export" className="hint">{t('当前没有可导出的流程。')}</small>}
          </>;
        }:undefined}
        actions={actions}/>
    </Panel>
  </div>;
}


export function TaskEvidence({detail, summary=false,readOnly=false}) {
  const {data}=useApp();
  const english=useContext(SupplierLanguage)==='en';
  const t=useSupplierText();
  const records=(detail.flow_records||[]).map(row=>({...actorRow(row),basis:row.versions&&Object.entries(row.versions).map(([k,v])=>k+' '+v).join(' / '),when:row.occurred_at?
    formatSubmission(row.occurred_at):'历史时间待核实'}));
  const controls=Object.entries(summary?{}:detail.controls||{}).map(([action,c])=>({
    operation:action==='purchase'?'采购下单':'交期回复',result:c.allowed?'允许':'阻断',
    reason:[c.supplier_status?'供应商'+c.supplier_status:'',c.frozen?'供应商已冻结':'',c.overdue?`逾期 ${c.overdue} 项`:'',c.unknown_due?`截止日期待核实 ${c.unknown_due} 项`:'',
      c.exception_until?`临时放行至 ${localMinute(c.exception_until)}`:''].filter(Boolean).join('，')||'无阻断事项'}));
  return <>
    <Panel title={terms.flowHistory}><Table rows={records} cols={['when','node','result','actor','note',...(records.some(r=>r.basis)?['basis']:[])]}
      mobileColumns={['when','node','result','actor','note']}
      columnLabels={{when:'办理时间',node:terms.flowNode,result:terms.flowResult,note:terms.flowNote,actor:'办理人',basis:'判据版本'}}
      renderCell={(column,row)=>{
        if(column==='actor'&&row.automatic)return <ReviewActor record={row}/>;
        if(data.user.role==='supplier'&&column==='note'&&row.result==='驳回'&&row.note)
          return <span className="supplier-rejection-reason">{row.note}</span>;
        if(column==='result')return t(english&&row.result==='提交'?'已提交':row.result);
        if(column==='note'&&(row.actor==='系统自动下发'&&row.note==='订单触发'||
          ['ERP 自动发起物料认证','ERP 手工发起物料认证'].includes(row.note)||row.note?.startsWith('系统自动通过。')))return t(row.note);
        if(column==='when'||column==='node'||column==='actor'&&['系统自动下发','GPM自动审核'].includes(row.actor))return t(row[column]);
      }}/></Panel>
    {!!controls.length&&<Panel title="当前供应商采购与交期卡控"><Table rows={controls} cols={['operation','result','reason']}
      columnLabels={{operation:'业务操作',result:'卡控状态',reason:'依据'}}/>
      {!readOnly&&data.user.role==='reviewer'&&<Actions names={['gate_check','freeze','exception']} initial={{supplier:detail.task.supplier}}/>}</Panel>}
  </>;
}
