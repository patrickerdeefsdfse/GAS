import {erpLabel} from './erpDisplay.js';
import SupplierFilePicker from './SupplierFilePicker';
import WeighingPhoto from './WeighingPhoto';
import {prepareWeighingPhoto} from './prepareWeighingPhoto';
import React, {useEffect, useRef, useState} from 'react';
const MineralInvestigations = React.lazy(()=>import('./MineralInvestigations'));
import {Rectification} from './FlowReview';
import {api, associationUsage, decode, fmt, formatGrams, isSupplierPending, localMinute as dateTime, reportLibraryStatus, reportLibraryStatuses, supplierPendingCount, taskFlowNumber, terms} from './domain';
import {Actions, Btn, Chip, ErrorText, Panel, SearchTable, Table, useApp} from './ui';
import {TaskMaterials} from './Archive';
import TaskCenter, {expiryText, statusName, taskFlowType, TaskEvidence} from './TaskCenter';
import MaterialPacket from './MaterialPacket';
import {clearLegacySupplierDrafts} from './MaterialIntake';
import {AttachmentLinks,CompanyContact,readAttachmentFiles,SupplierAnnouncements} from './Communications';
import './supplier-portal.css';
import PriorityTasks from './PriorityTasks';
import LearningCenter,{SupplierGuide} from './LearningCenter';
import {AccountSecurity} from './SupplierAccess';
import SupplierContacts from './SupplierContacts';
import {useSupplierText} from './SupplierLanguage';


function reportNeedsUpdate(row,today) {
  if(row.report_updates_due?.length||['EXPIRED','PENDING_UPDATE'].includes(row.library_status))return true;
  const hasPublished=row.state==='PUBLISHED'||['rohs','msds'].some(kind=>
    row[kind+'_expiry_revision']&&Number(row[kind+'_expiry_revision'])<Number(row.revision));
  return hasPublished&&['已过期','即将过期'].includes(reportLibraryStatus(row,today));
}

function SupplierHome({tasks, materials, navigate}) {
  const {data} = useApp();
  const t=useSupplierText();
  const openTasks = tasks.filter(isSupplierPending);
  const metrics = [
    [terms.taskList, supplierPendingCount(data), terms.taskList],
    ['冲突矿产调查待办', data.mineral_pending_count||0, '冲突矿产调查'],
    ['均质库报告待更新', materials.filter(row=>reportNeedsUpdate(row,data.today)).length, terms.materialLibrary, {reportUpdates:true}],
  ];
  const announcements = data.announcements || [];
  return <>
    <div className="supplier-metrics">
      {metrics.map(([label, value, page, intent]) => <button className="supplier-metric" type="button" key={label} onClick={() => navigate(page,intent)}>
        <span>{t(label)}</span><strong className={value>0?'supplier-pending-number':undefined}>{value}</strong>
      </button>)}
    </div>
    {data.contact_confirmation?.due && <div className="supplier-reminder">
      <span>{t('请确认环保联系信息，确保能收到任务和报告更新邮件。')}</span>
      <Btn link onClick={() => navigate('账户信息')}>确认联系信息</Btn>
    </div>}
    {materials.some(m=>reportLibraryStatus(m,data.today)==='已过期'&&m.linked_items?.length>0)&&
      <details className="supplier-reminder"><summary>{t('过期报告影响的物料')}</summary><ul>{materials.filter(m=>reportLibraryStatus(m,data.today)==='已过期'&&m.linked_items?.length>0).map(m=>
        <li key={m.id}>{m.name}（{m.id}） · {m.linked_items.map(i=>i.code).join('、')}</li>)}</ul></details>}
    <PriorityTasks tasks={openTasks} today={data.today}/>
    <CompanyContact/>
    <SupplierAnnouncements announcements={announcements}/>
  </>;
}

function SupplierTasks({history=false}) {
  return <TaskCenter history={history} renderTask={(task, done, readOnly)=>
    <SupplierTaskDetail key={task.id} task={task} done={done} readOnly={readOnly} history={history}/>}/>;
}

function SupplierTaskDetail({task, done, readOnly, history}) {
  const {data, open, refresh, navigate} = useApp();
  const t = useSupplierText();
  const id = task.id;
  const url = '/api/tasks/' + encodeURIComponent(id);
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState('');
  const [loadError, setLoadError] = useState('');
  const [retry, retryTask] = useState(0);
  const unavailable = useRef(false);
  const [actionError, setActionError] = useState('');
  const [photoError,setPhotoError]=useState('');
  const [adjustedPhotoSha,setAdjustedPhotoSha]=useState('');
  const [weightDrafts,setWeightDrafts]=useState({});
  const [weightMessage,setWeightMessage]=useState('');
  const [weightError,setWeightError]=useState('');
  const [notice, setNotice] = useState('');
  const [reply, setReply] = useState(task.survey_response || task.supplier_feedback || '');
  const [replyFiles,setReplyFiles]=useState([]);
  const hasReply=Boolean(reply.trim()||replyFiles.length);
  const [correction,setCorrection]=useState('');
  const detailHeading=useRef(null);
  useEffect(()=>{detailHeading.current?.focus();},[id]);

  useEffect(() => {
    // Overview refreshes must still update valid links, but must not replay
    // missing tasks or continually refresh an inbox whose status is stale.
    if(unavailable.current)return;
    const controller = new AbortController();
    setLoading(true);
    setLoadError('');
    api(url, undefined, controller.signal)
      .then(async next => {
        if(controller.signal.aborted)return;
        if(!history&&!isSupplierPending(next.task)){
          unavailable.current=true;
          setDetail(null);setLoading(false);
          setLoadError('流程状态已变更，请返回流程列表。');
          await refresh();
        }else setDetail(next);
      })
      .catch(err => {
        if(controller.signal.aborted)return;
        if(err.status===404||err.status===403)unavailable.current=true;
        setDetail(null);setLoadError(err.message);
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [url, data, history, refresh, retry]);

  const record = {...task, ...detail?.task};
  const editable = !readOnly && Boolean(detail) && !loadError && !record.account_hold && record.state === 'OPEN';
  const needsCorrection=Boolean(record.review_note||detail?.rectification);
  const correctionMissing=needsCorrection&&!correction.trim();
  const correctionId='task-correction-'+id;
  const correctionField=needsCorrection&&<label>{t('整改说明')}<textarea id={correctionId} required maxLength={4000}
    value={correction} onChange={e=>setCorrection(e.target.value)}/></label>;
  const correctionHint=correctionMissing&&<p className="hint" id={'missing-'+correctionId}>
    <a href={'#'+correctionId}>{t('请填写本次整改说明，再提交审核。')}</a></p>;
  const type = taskFlowType(record);
  const survey = type===terms.survey;
  const currentMaterials = new Map(data.materials.map(row=>[row.id,row]));
  const linkedMaterials = (detail?.links || []).map(row=>{
    const current=detail.evidence_source==='certification_snapshot'?null:currentMaterials.get(row.material);
    return {...row,...associationUsage(row,t('直接关联')),flow_status:statusName(current||row)};
  });
  const associationId='cert-associations-'+id;
  const weightId='task-weights-'+id;
  const editedWeights=Object.values(weightDrafts);
  const dirty=editedWeights.length>0;
  const canEditWeights=editable&&detail.can_unlink&&detail.evidence_source==='current';
  const invalidWeight=value=>!Number.isFinite(Number(value))||Number(value)<=0||Number(value)>1e12;
  const invalidEdits=editedWeights.some(change=>invalidWeight(change.total));
  const staleWeights=dirty&&(!canEditWeights||editedWeights.some(change=>
    !linkedMaterials.some(link=>link.id===change.link_id&&link.weight_version===change.weight_version)));
  const certIssues=[];
  if(dirty)certIssues.push({text:t('请先保存或取消重量修改。'),target:weightId});
  if(!survey&&detail?.weighing_photo_required&&!detail.weighing_photo)
    certIssues.push({text:t('请上传物料称重照片后再提交认证。'),target:'weighing-photo-'+id});
  else if(photoError&&detail?.weighing_photo)
    certIssues.push({text:t('请重新上传或确认保留原照片。'),target:'weighing-photo-'+id});
  if(!linkedMaterials.length)certIssues.push({text:t('请先关联本物料使用的均质材料。'),target:associationId});
  const missingWeights=linkedMaterials.filter(row=>!(row.grams>0));
  if(missingWeights.length)certIssues.push({text:t('请核对使用位置的均质材料使用总重量和重量单位')+' · '+[...new Set(missingWeights.map(r=>r.material))].join(' / '),target:associationId});
  const pendingMaterials=linkedMaterials.filter(row=>!['REVIEW','PUBLISHED'].includes(row.state));
  if(pendingMaterials.length)certIssues.push({text:t('请先在均质库将以下材料提交审核')+' · '+[...new Set(pendingMaterials.map(r=>r.material))].join(' / '),page:terms.materialLibrary});
  if(detail?.training_required)certIssues.push({text:t('请先完成供应商填报员测验。'),page:'培训与知识库'});
  const weight=Number.isFinite(detail?.item_weight_g)?formatGrams(detail.item_weight_g):
    linkedMaterials.length?t('待核实'):'—';

  async function complete(action, apply, message, finish=false) {
    if (working) return;
    setWorking(action);
    setActionError('');
    setNotice('');
    try {
      await apply();
      await refresh();
      if(finish) done(message);
      else setNotice(message);
    } catch (error) {
      setActionError(error.message);
    } finally {
      setWorking('');
    }
  }

  function acknowledge() {
    return complete('receive', () => api('/api/action/receive', {task:id}), t('任务已签收。'));
  }

  function submitReply(event) {
    event.preventDefault();
    if (!hasReply||correctionMissing) return;
    return complete('reply',async()=>{
      const attachments=await readAttachmentFiles(replyFiles,t('供应商回传文件'));
      return api('/api/action/survey_reply', {task_id:id,response:reply.trim(),correction_note:correction.trim(),attachments});
    },t('调查反馈已提交审核。'),true);
  }

  async function uploadPhoto(file) {
    if(working||loading)return;
    setPhotoError('');
    setWorking('photo');
    try {
      const prepared=await prepareWeighingPhoto(file);
      const {weighing_photo,photo_adjusted}=await api(url+'/weighing-photo',prepared);
      if(!weighing_photo?.sha)throw Error('未收到称重照片上传结果，请重新上传。');
      setAdjustedPhotoSha(prepared!==file||photo_adjusted?weighing_photo.sha:'');
      setDetail(prev=>prev&&{...prev,weighing_photo});
    } catch(error) {
      setPhotoError(error.message||'未收到称重照片上传结果，请重新上传。');
    } finally {
      setWorking('');
    }
  }

  function submitCertification(event) {
    event.preventDefault();
    if(correctionMissing||certIssues.length)return;
    return complete('certification', () => api('/api/action/task_submit', {task_id:id, response:reply.trim(),correction_note:correction.trim(),
      ...(detail?.weighing_photo?.sha&&{weighing_photo_sha:detail.weighing_photo.sha})}), t('认证流程已提交审核。'), true);
  }

  function resetWeights() {
    setWeightDrafts({});
    setWeightMessage('');
    setWeightError('');
  }

  function editWeight(row,value) {
    setWeightMessage('');
    setWeightError('');
    setWeightDrafts(previous=>{
      const next={...previous};
      if(value===String(row.totalWeight??''))delete next[row.id];
      else next[row.id]={link_id:row.id,total:value,weight_version:previous[row.id]?.weight_version??row.weight_version};
      return next;
    });
  }

  async function saveWeights() {
    if(!dirty||working||loading||invalidEdits||staleWeights)return;
    setWorking('weights');
    setWeightError('');
    try {
      const result=await api('/api/action/task_material_weights',{task_id:id,changes:editedWeights});
      setDetail(prev=>prev&&{...prev,links:result.links,item_weight_g:result.item_weight_g});
      setWeightDrafts({});
      setWeightMessage('使用重量已保存。');
    } catch(error) {
      setWeightError(error.message);
    } finally {
      setWorking('');
    }
  }

  function weightCell(column,row) {
    if(column!=='totalWeight'||!canEditWeights||!row.weight_version)return;
    const change=weightDrafts[row.id];
    return <input className="task-weight-input" type="number" step="any" inputMode="decimal" min="0" max="1000000000000"
      aria-label={[t(terms.totalWeight),row.material,row.subpart,row.unit].join(' · ')}
      aria-invalid={!!change&&invalidWeight(change.total)} disabled={!!working||loading||staleWeights}
      value={change?.total??row.totalWeight??''} onChange={event=>editWeight(row,event.currentTarget.value)}/>;
  }

  function detach(row) {
    if(!window.confirm(t('确认删除这条物料与均质材料的关联？'))) return;
    return complete('detach', () => api('/api/action/task_material_detach', {task_id:id, link_id:row.id}),
      t('已删除材料关联。'));
  }

  return <section ref={detailHeading} className="workspace-detail" tabIndex={-1} aria-label={t(terms.workflow)+' · '+taskFlowNumber(record)}>
    <div className="supplier-task-toolbar"><Btn quiet disabled={working==='weights'} onClick={()=>{
      if(!dirty||window.confirm(t('重量修改尚未保存，确定离开？')))done();
    }}>返回流程列表</Btn></div>
    <Panel title={record.survey_title || record.item || terms.workflow}>
      <dl className="supplier-facts">
        <div><dt>{t(terms.flowNumber)}</dt><dd>{taskFlowNumber(record)}</dd></div>
        <div><dt>{t(terms.flowType)}</dt><dd>{t(type)}</dd></div>
        <div><dt>{t(terms.flowStatus)}</dt><dd>{t(statusName(record))}</dd></div>
        <div><dt>{t(terms.flowIssued)}</dt><dd>{record.account_hold?t('暂未下发'):fmt(dateTime(record.issued))}</dd></div>
        <div><dt>{t(terms.flowDue)}</dt><dd>{record.account_hold?t(terms.clockHeld):fmt(dateTime(record.due))}</dd></div>
        <div><dt>{t(terms.flowReceived)}</dt><dd>{fmt(dateTime(record.received))}</dd></div>
        {!survey&&<div><dt>{t(terms.itemWeight)}</dt><dd><span>{weight}</span>
          {detail?.weighing_photo&&<div className="hint">{t(terms.weightNote)}</div>}</dd></div>}
        {!survey&&detail&&(detail.weighing_photo_required!==undefined||detail.weighing_photo)&&
          <WeighingPhoto taskId={id} photo={detail.weighing_photo} required={detail.weighing_photo_required}
            editable={editable&&Boolean(record.received)} working={working||loading} error={photoError}
            adjusted={adjustedPhotoSha===detail.weighing_photo?.sha}
            onUpload={uploadPhoto} onKeep={()=>setPhotoError('')}/>}
      </dl>
      {detail?.description && <p>{detail.description}</p>}
      {!survey&&<p className={!record.mpn||!record.brand?'error-msg':'hint'}>{t('品牌')} · {erpLabel(record.brand)||'—'}　{t('厂家型号')} · {erpLabel(record.mpn)||'—'}</p>}
      {record.reason && !survey && !history && <p className="supplier-note-text">{t(record.reason)}</p>}
      {survey && <p className="supplier-note-text">{record.survey_prompt || t('请按本调查要求填写反馈。')}</p>}
      {survey&&!!detail?.survey_attachments?.length&&<div>
        <h3>{t('需求附件')}</h3><AttachmentLinks files={detail.survey_attachments} downloadButtons/>
      </div>}
      {record.review_note && (statusName(record)==='驳回'
        ?<p className="supplier-rejection-reason"><strong>{t('驳回原因')}</strong>　{record.review_note}</p>
        :!history&&<p className="supplier-note-text">{t(terms.flowNote)}　{record.review_note}</p>)}
      <Rectification detail={detail?.rectification} record={{task_id:id}}
        displayedNote={survey&&(!history||statusName(record)==='驳回')?record.review_note:null}/>
      {record.state==='REVIEW'&&detail&&(detail.review_stage?.under_review
        ?<p className="hint">{t('审核员已开始办理，请联系审核员处理。')}</p>
        :<Btn quiet disabled={Boolean(working)} onClick={()=>{
          if(window.confirm(t('撤回本次送审并回到可编辑状态？')))complete('withdraw',()=>api('/api/reviews/withdraw',
            {task_id:id,expected_round:detail.review_stage?.round_token??null}), t('已撤回送审。'),true);
        }}>撤回送审</Btn>)}
      <div className="actions">
        {editable && !record.received && <Btn id={'receive-'+id} aria-busy={working==='receive'} disabled={Boolean(working)} onClick={acknowledge}>
          {working === 'receive' ? '正在签收…' : terms.requestReceipt}
        </Btn>}
      </div>
      <ErrorText error={actionError || loadError}/>
      {loadError&&<Btn quiet disabled={loading} onClick={()=>{unavailable.current=false;retryTask(n=>n+1);}}>重新读取流程</Btn>}
      {notice && <p className="supplier-success" role="status">{notice}</p>}
      {editable && !record.received && <p className="hint"><a href={'#receive-'+id}>{t('请先签收，再填写资料或调查反馈。')}</a></p>}
      {!survey && editable && detail?.training_required && <div className="gap-note" role="status">
        <strong>{t('首单提交前需完成供应商填报员测验')}</strong>{' '}
        {t('（仅 3 道选择题，约 1 分钟）。建议在新标签页完成测验后返回提交，避免丢失已填内容。')}{' '}
        <a href={'?page='+encodeURIComponent('培训与知识库')} target="_blank" rel="noopener noreferrer">{t('新窗口打开培训测验')}</a>
      </div>}
    </Panel>
    {survey && editable && record.received && <Panel title="填写调查反馈">
      <form className="supplier-reply" onSubmit={submitReply}>
        {correctionField}
        <label>{t('反馈内容')}<textarea id={'survey-feedback-'+id} rows={4} value={reply} onChange={event => setReply(event.target.value)} maxLength={12000}/></label>
        <fieldset className="survey-reply-files" disabled={Boolean(working)}>
          <legend>{t('供应商回传文件')}</legend>
          <label>{t('选择回传文件')}<SupplierFilePicker multiple onChange={event=>{
            const picked=Array.from(event.currentTarget.files);
            setReplyFiles(previous=>[...previous.filter(file=>!picked.some(newFile=>newFile.name===file.name)),...picked]);
            event.currentTarget.value='';
          }}/></label>
          <p className="hint">{t('文件随本次反馈提交，每次合计最多 24 MB。')}</p>
          {!!replyFiles.length&&<ul className="survey-file-list">{replyFiles.map((file,i)=><li key={i}>
            <span>{file.name}</span><button type="button" className="quiet" aria-label={t('移除')+' '+file.name}
              onClick={()=>setReplyFiles(files=>files.filter((_,index)=>index!==i))}>{t('移除')}</button></li>)}</ul>}
        </fieldset>
        {correctionHint}
        {!hasReply&&<p className="hint" id={'missing-feedback-'+id}>{t('请填写反馈内容或选择回传文件。')}</p>}
        <button type="submit" disabled={!hasReply||correctionMissing||Boolean(working)}
          aria-describedby={[correctionMissing&&'missing-'+correctionId,!hasReply&&'missing-feedback-'+id].filter(Boolean).join(' ')||undefined}
          title={correctionMissing?t('请填写本次整改说明，再提交审核。'):!hasReply?t('请填写反馈内容或选择回传文件。'):undefined}>
          {t(working === 'reply' ? '正在提交…' : '提交审核')}</button>
      </form>
    </Panel>}
    {survey && (readOnly || record.state !== 'OPEN') && record.survey_response && <Panel title="已提交的调查反馈"><p className="supplier-note-text">{record.survey_response}</p></Panel>}
    {survey&&!!detail?.survey_reply_attachments?.length&&<Panel title="已提交的回传文件">
      <AttachmentLinks files={detail.survey_reply_attachments} downloadButtons/></Panel>}
    {!survey && detail && <Panel title={terms.linkSection}>
      {detail.evidence_source==='certification_snapshot'&&<p className="hint">{t('显示认证结案时的记录。')}</p>}
      {detail.evidence_source==='legacy_current'&&<p className="hint">{t('此历史流程未保存结案快照，以下为当前关联。')}</p>}
      {(dirty||canEditWeights&&linkedMaterials.some(row=>row.weight_version))&&
        <div className="task-weight-controls" id={weightId} tabIndex={-1}>
          {dirty?<div className="actions">
            <Btn disabled={!!working||loading||staleWeights||invalidEdits} onClick={saveWeights}>保存重量</Btn>
            <Btn quiet disabled={!!working} onClick={resetWeights}>取消修改</Btn>
            <span className="hint">{t('未保存的重量修改')} · {editedWeights.length}</span>
          </div>:<span className="hint">{t('可直接修改下表的使用总重量，修改后请保存。')}</span>}
          {dirty&&staleWeights&&<p className="error-msg" role="alert">{t('材料关联已变化，请刷新后重新核对重量。')}</p>}
          {invalidEdits&&<p className="error-msg" role="alert">{t('请填写大于零且不超过一万亿的重量。')}</p>}
          <ErrorText error={weightError}/>
          {weightMessage&&<span className="supplier-success" role="status">{t(weightMessage)}</span>}
          <strong>{t(terms.itemWeight)} · {weight}</strong>
        </div>}
      <Table rows={linkedMaterials} renderCell={weightCell}
        cols={['material','name','subpart','totalWeight','unit','flow_status']}
        columnLabels={{material:terms.materialCode,name:terms.materialName,subpart:terms.subpart,totalWeight:terms.totalWeight,unit:terms.weightUnit,flow_status:terms.flowStatus}}
        mobileColumns={['material','name','subpart','totalWeight','unit','flow_status']}
        actions={row => <>
          <Btn link onClick={() => open('material', {material:row.material,readOnly:true,compactRelated:true,
            historyRevision:detail.evidence_source==='certification_snapshot'?row.revision:undefined,historyName:row.name})}>查看</Btn>
          {editable&&detail.can_unlink&&<Btn link disabled={Boolean(working)||dirty} onClick={()=>detach(row)}>删除</Btn>}
        </>}/>
    </Panel>}
    {!survey && editable && record.received && <section className="supplier-material-actions" id={associationId} tabIndex={-1}>
      <TaskMaterials task={record} taskLinks={detail.links} canLink={detail.can_unlink}/>
    </section>}
    {!survey && editable && record.received && <Panel title={terms.itemSubmit}>
      <p className="hint">{t('请填写所有关联均质材料的使用重量，并将材料提交审核。')}</p>
      <form className="supplier-reply" onSubmit={submitCertification}>
        {correctionField}
        <label>{t('认证反馈（可选）')}<textarea rows={4} value={reply} onChange={event => setReply(event.target.value)} maxLength={12000}/></label>
        {correctionHint}
        {certIssues.length>0&&<ul className="hint" id={'cert-issues-'+id}>{certIssues.map(issue=><li key={issue.text}>
          {issue.page?<button type="button" className="link" onClick={()=>{
            if(!dirty||window.confirm(t('重量修改尚未保存，确定离开？')))navigate(issue.page);
          }}>{issue.text}</button>:<a href={'#'+issue.target}>{issue.text}</a>}
          {issue.page==='培训与知识库'&&<> · <a href={'?page='+encodeURIComponent(issue.page)} target="_blank" rel="noopener noreferrer">{t('新窗口打开')}</a></>}
        </li>)}</ul>}
        <button type="submit" disabled={Boolean(working)||correctionMissing||certIssues.length>0}
          aria-describedby={[correctionMissing&&'missing-'+correctionId,certIssues.length>0&&'cert-issues-'+id].filter(Boolean).join(' ')||undefined}
          title={correctionMissing?t('请填写本次整改说明，再提交审核。'):certIssues[0]?.text}>{t(working === 'certification' ? '正在提交…' : terms.itemSubmit)}</button>
      </form>
    </Panel>}
    {!survey && (readOnly || record.state !== 'OPEN') && record.supplier_feedback && <Panel title="已提交的认证反馈">
      <p className="supplier-note-text">{record.supplier_feedback}</p>
    </Panel>}
    {loading&&!detail&&<p className="hint" role="status">{t('正在读取流程记录…')}</p>}
    {detail&&(history||survey)&&<TaskEvidence detail={detail} summary/>}
  </section>;
}

function SupplierLibrary({materials}) {
  const {data,open,refresh}=useApp(),t=useSupplierText();
  const [filters,setFilters]=useState(()=>new URLSearchParams(location.search).get('reportUpdates')==='1'?{report_scope:'待更新'}:{});
  function changeFilters(next){
    setFilters(next);
    const url=new URL(location.href);
    if(next.report_scope==='待更新')url.searchParams.set('reportUpdates','1');
    else url.searchParams.delete('reportUpdates');
    if(url.href!==location.href)history.replaceState(history.state,'',url);
  }
  const [selected,setSelected]=useState(()=>new Map()),[busy,setBusy]=useState(false);
  const [error,setError]=useState(''),[notice,setNotice]=useState(null);
  const rows=materials.map(row=>{
    const status=reportLibraryStatus(row,data.today),due=reportNeedsUpdate(row,data.today);
    // Keep the expiry status visible even when a draft or a policy reminder also needs attention.
    return {...row,flow_status:statusName(row),report_status:status,report_scope:due?[status,'待更新']:[status],
      'RoHS 失效日期':expiryText(row,'rohs',t),
      'MSDS 失效日期':expiryText(row,'msds',t),
      到期提醒:row.report_updates_due?.length?row.report_updates_due.join('、'):due?'待更新':'暂无到期提醒'};
  });
  const isSelected=row=>row.can_delete&&selected.has(row.id)&&selected.get(row.id)===row.revision;
  function clearSelection(){if(selected.size)setSelected(new Map());}
  async function deleteDrafts(drafts) {
    const hasRenewal=drafts.some(row=>row.revision>1);
    const promptText=t(hasRenewal?'确认删除所选草稿？已发布版本和原件会保留，但已触发的变更重认证待办仍会保留。':'确认删除所选草稿？已发布版本和原件会保留。');
    if(busy||!drafts.length||!window.confirm(promptText+'\n'+drafts.map(row=>row.id+' · '+row.name).join('\n')))return;
    setBusy(true);setError('');setNotice(null);
    const done=[],errors=[];
    try {
      for(const row of drafts){
        try {
          await api('/api/action/delete_material',{material:row.id,revision:row.revision});
          done.push(row.id);
        }catch(e){errors.push(row.id+' · '+e.message);}
      }
      setSelected(previous=>{
        const next=new Map(previous);
        for(const id of done)next.delete(id);
        return next;
      });
      if(done.length)setNotice({label:'已删除草稿',value:done.length});
      await refresh();
    }catch(e){errors.push(e.message);}
    finally{setBusy(false);setError(errors.join('；'));}
  }
  async function withdraw(row) {
    if(busy||!window.confirm(t('撤回本次送审并回到可编辑状态？')+'\n'+row.id+' · '+row.name))return;
    setBusy(true);setError('');setNotice(null);
    const errors=[];
    try{
      await api('/api/reviews/withdraw',{material:row.id,revision:row.revision,expected_round:row.review_round??null});
      setNotice({label:'已撤回，可编辑后重新送审',value:row.id});
    }catch(e){errors.push(e.message);}
    try{await refresh();}catch(e){errors.push(e.message);}
    finally{setBusy(false);setError(errors.join('；'));}
  }
  return <>
    <Panel title="均质材料与报告">
      {notice&&<p className="good" role="status">{t(notice.label)} · {notice.value}</p>}
      <ErrorText error={error}/>
      <SearchTable rows={rows} cols={['select','id','name','report_status','flow_status','到期提醒','class','model','color','revision','RoHS 失效日期','MSDS 失效日期']}
        defaultColumns={['select','id','name','report_status','flow_status','到期提醒']}
        searchLabel="搜索编码、名称、报告编号或状态" searchPlaceholder="搜索编码、名称、报告编号或状态"
        searchColumns={['id','name','class','model','report_status','flow_status','到期提醒','report_numbers']}
        columnLabels={{color:"均质材料颜色",select:'选择',id:terms.materialCode,name:terms.materialName,model:terms.materialModel,class:terms.materialCategory,revision:'版本',report_status:terms.reportStatus,report_scope:terms.reportStatus,flow_status:terms.flowStatus}}
        mobileColumns={['select','id','name','report_status','flow_status','到期提醒']}
        empty="尚未建档。请从材料填报进入创建均质材料。"
        filters={{report_scope:['待更新',...reportLibraryStatuses],flow_status:['草稿','待审核','驳回','通过']}}
        selectedFilters={filters} onFiltersChange={changeFilters}
        onScopeChange={clearSelection}
        toolbarActions={(_,pageRows)=>{
          const drafts=pageRows.filter(isSelected);
          return rows.some(row=>row.can_delete)&&<>
            <Btn quiet disabled={busy||!drafts.length}
              onClick={()=>deleteDrafts(drafts)}>{t('删除所选草稿')}{drafts.length>0&&' ('+drafts.length+')'}</Btn>
            {drafts.length>0&&<small role="status">{t('仅删除本页勾选的草稿。更改筛选或翻页会取消勾选。')}</small>}
          </>;
        }}
        renderCell={(column,row)=>{
          if(column==='select')return row.can_delete?<input className="material-draft-checkbox" type="checkbox" disabled={busy}
            aria-label={t('选择草稿')+' '+row.id} checked={isSelected(row)} onChange={e=>{
              const checked=e.target.checked;
              setSelected(previous=>{
                const next=new Map(previous);
                if(checked)next.set(row.id,row.revision);else next.delete(row.id);
                return next;
              });
            }}/>:null;
          if((column==='class'||column==='color')&&row[column])return t(row[column]);
          if(column==='flow_status'&&row.returned&&row.review_note)return <><Chip value={row.flow_status}/>
            <small className="supplier-rejection-reason library-return-note">{t('驳回原因')} · {row.review_note}</small></>;
          return ['report_status','flow_status'].includes(column)?<Chip value={row[column]}/>:undefined;
        }}
        actions={row=><>
          {row.archive_gap&&row.state==='REVIEW'&&row.review_round&&!row.under_review
            ?<Btn link onClick={()=>open('material',{material:row.id})}>{t('核对送审资料')}</Btn>
            :<Btn link onClick={()=>open('material',{material:row.id,readOnly:true})}>{t('查看')}</Btn>}
          {row.state==='DRAFT'&&<Btn link onClick={()=>open('packet',{material:row.id})}>{t('编辑')}</Btn>}
          {row.state==='PUBLISHED'&&<Btn link onClick={()=>open('material',{material:row.id})}>{t('更新报告')}</Btn>}
          {row.state==='REVIEW'&&<Btn quiet disabled={busy} onClick={()=>withdraw(row)}>{t('撤回送审')}</Btn>}
          {row.state==='DRAFT'&&<button type="button" className="review-reject" disabled={busy||!row.can_delete}
            onClick={()=>deleteDrafts([row])}>{t('删除草稿')}</button>}
          {row.state==='DRAFT'&&row.delete_block_reason&&<small className="library-action-note">{t(row.delete_block_reason)}</small>}
        </>}/>
    </Panel>
  </>;
}

function SupplierAccount({supplier, contacts,onboarding}) {
  const {data}=useApp(),t=useSupplierText();
  const contactList=<SupplierContacts contacts={contacts} confirmation={data.contact_confirmation||{}} onboarding={onboarding}/>;
  return <>
    {onboarding&&contactList}
    <Panel title="供应商资料">
      <dl className="supplier-facts">
        <div><dt>{t('厂商代码')}</dt><dd>{data.user.supplier}</dd></div>
        <div><dt>{t('供应商名称')}</dt><dd>{fmt(supplier?.name)}</dd></div>
        <div><dt>{t('地址')}</dt><dd>{fmt(supplier?.address)}</dd></div>
      </dl>
    </Panel>
    {!onboarding&&contactList}
    <AccountSecurity/>
  </>;
}

export default function SupplierPortal({page, navigate, contactPrompt, closeContactPrompt, finishContactSetup,completedFirstContacts}) {
  const t=useSupplierText();
  const {data} = useApp();
  const code = data.user.supplier;
  useEffect(()=>{
    if(data.user.role==='supplier')void clearLegacySupplierDrafts(data.user.name,code);
  },[data.user.name,data.user.role,code]);
  if (!code || data.user.role !== 'supplier') return null;
  const tasks = (data.tasks || []).filter(task => task.supplier === code);
  const materials = (data.materials || []).filter(material => material.supplier === code);
  const contacts = (data.contacts || []).filter(contact => contact.supplier === code);
  const supplier = (data.suppliers || []).find(company => company.code === code);
  let content;
  if(data.contact_confirmation?.first_required) return <div className="supplier-portal">
    <SupplierAccount supplier={supplier} contacts={contacts}
      onboarding={{prompt:contactPrompt,closePrompt:closeContactPrompt,complete:finishContactSetup}}/></div>;
  switch (page) {
    case '待办任务': content = <SupplierTasks key={page}/>; break;
    case '冲突矿产调查': content = <MineralInvestigations/>; break;
    case '创建均质': content = <Panel title="填写均质材料"><MaterialPacket/></Panel>; break;
    case '均质库': content = <><SupplierLibrary materials={materials}/><ChangeNotices/></>; break;
    case '账户信息': content = <SupplierAccount supplier={supplier} contacts={contacts}/>; break;
    case '培训与知识库': content = <LearningCenter/>; break;
    case '流程查询': content = <SupplierTasks key={page} tasks={tasks} history/>; break;
    default: content = <SupplierHome tasks={tasks} materials={materials} navigate={navigate}/>;
  }
  return <div className="supplier-portal">{content}<SupplierGuide navigate={navigate} home={page==='工作台'} popup={!completedFirstContacts}/></div>;
}
import ChangeNotices from './ChangeNotices';
