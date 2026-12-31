import {testItems,displayLimit,overLimit} from './RohsForm';
import AutomaticReviewHint from './AutomaticReviewHint';
import {Rectification,ReviewOwner,useReviewClaim} from './FlowReview';
import SupplementalResults from './SupplementalResults';
import ReviewArchive from './ReviewArchive';
import ReviewActor,{actorRow} from './ReviewActor';
import React,{useEffect,useRef,useState} from 'react';
import {api,associationUsage,can,decode,fmt,formatGrams,linkState,localMinute,percentFromPpm,terms} from './domain';
import {SupplierIdentity,Actions,Btn,Chip,ErrorText,Field,Panel,SearchTable,Table,useApp} from './ui';
import {EvidenceAuthenticity,useEvidenceCheck} from './EvidenceAuthenticity';
import IssuerCheckResult,{issuerLabel} from './IssuerCheckResult';
import {compareMsdsContent} from './msdsConcentration';
import {statusName} from './TaskCenter';
import {useSupplierText} from './SupplierLanguage';
import {reportHistory,retainedExtras,compareIdentity} from './reportHistory';

const materialColumns={id:terms.materialCode,material:terms.materialCode,name:terms.materialName,class:terms.materialCategory,
  color:"均质材料颜色",model:terms.materialModel,maker:terms.materialSupplier,supplier:terms.reportingSupplier,flow_status:terms.flowStatus};
const usageColumns={id:terms.usageId,link_id:terms.usageId,item:'物料编码',path:terms.subpart,
  weight:terms.unitWeight,unit:terms.weightUnit,quantity:terms.materialCount,valid_revision:'关联版本'};
const reportColumns={report_version:'版本',revision:'版本',kind:'报告类型',issuer:'检测机构',qr_result:'二维码核验',issued:'生效日期',expires:'失效日期',conclusion:'报告结论（按原件）'};

function LinkedItemTable({links,flowQuery=false,showStatus=false,actions}) {
  const rows=(links||[]).map(link=>({...link,subpart:associationUsage(link).subpart}));
  const cols=flowQuery?['item','subpart']:['item','subpart','weight','unit'];
  if(showStatus&&!flowQuery)cols.push('link_state');
  return <Table rows={rows} cols={cols} columnLabels={{...usageColumns,subpart:terms.subpart}} actions={actions}/>;
}

function reportNumber(report) {
  const sha=report.sha||report.source_sha;
  return report.kind==='MSDS'&&sha&&report.number==='MSDS-'+sha.slice(0,24).toUpperCase()?null:report.number;
}
const qrReport=kind=>['TEST','ROHS','REACH','HALOGEN'].includes(kind);
const reportRow=report=>({...report,number:reportNumber(report),expires:report.effective_expires||report.expires,
  qr_result:qrReport(report.kind)?issuerLabel(report.issuer_check):'—'});
const qrCell=(column,row)=>column==='qr_result'&&qrReport(row.kind)?<IssuerCheckResult result={row.issuer_check}/>:undefined;

function CompositionDiff({rows,a,b}) {
  const t=useSupplierText();
  const values=rev=>new Map(rows.filter(x=>x.revision===rev&&x.cas!=='/').map(x=>[x.cas,x.ppm]));
  const others=[a.revision,b.revision].flatMap(rev=>rows.filter(x=>x.revision===rev&&x.cas==='/')
    .map(x=>({...x,revision:rev===a.revision?a.report_version:b.report_version,name:x.other_name,percent:displayPercent(x.ppm)})));
  const older=values(a.revision),newer=values(b.revision);
  const compared=[...new Set([...older.keys(),...newer.keys()])].sort().map(cas=>({
    cas,old_ppm:older.get(cas),new_ppm:newer.get(cas),delta:!older.has(cas)?'新增':!newer.has(cas)?'移除':older.get(cas)!==newer.get(cas)?'含量变化':'相同'}));
  return <><h4>{t('MSDS 成分对比 · 第')} {a.report_version} {t('版 → 第')} {b.report_version} {t('版')}</h4>{a.revision===b.revision?
    <p className="hint">{t('两份 MSDS 文件属于均质材料的同一版本，共用一份填报成分。可下载 PDF 核对各份原件。')}</p>:
    <><p className="hint">{t('浓度取自各版本的 CAS 填报记录。报告原文可在上方下载。')}</p>{compared.length>0&&
      <Table rows={compared} cols={['cas','old_ppm','new_ppm','delta']} renderCell={(key,row)=>key==='delta'?t(row.delta):undefined}/>}
      {others.length>0&&<><h5>{t('其他成分（CAS 为 /）')}</h5><Table rows={others} cols={['revision','name','percent','remark']}
        columnLabels={{revision:'版本',name:'物质名称',percent:'成分百分比',remark:'备注'}}/></>}</>}</>;
}
function ComparePair({rows,composition}) {
  const t=useSupplierText();
  const [old,setOld]=useState(String(rows[1].id)),[current,setCurrent]=useState(String(rows[0].id));
  const [changes,show]=useState(null),[failure,fail]=useState(''),[busy,setBusy]=useState(false);
  const pending=useRef(null);
  useEffect(()=>()=>pending.current?.abort(),[]);
  const a=rows.find(r=>String(r.id)===old),b=rows.find(r=>String(r.id)===current);
  const choices=rows.map(r=>[String(r.id),t('第 '+r.report_version+' 版')]);
  function reset(){
    pending.current?.abort();pending.current=null;show(null);fail('');setBusy(false);
  }
  async function compare(){
    reset();
    if(a.kind==='MSDS'){show([]);return;}
    const request=new AbortController();
    pending.current=request;setBusy(true);
    try{
      const [from,to]=await Promise.all([a,b].map(r=>api('/api/report-identity/'+r.id,{},request.signal)));
      if(!request.signal.aborted)show(compareIdentity(from.fields,to.fields));
    }catch(e){
      if(!request.signal.aborted)fail(e.message);
    }finally{
      if(pending.current===request){setBusy(false);pending.current=null;}
    }
  }
  return <><div className="toolbar"><Field label="旧版" value={old} options={choices} onChange={v=>{reset();setOld(v)}}/>
    <Field label="新版" value={current} options={choices} onChange={v=>{reset();setCurrent(v)}}/>
    <Btn disabled={old===current||busy} onClick={compare}>{busy?'正在读取报告…':'对比字段差异'}</Btn></div>
    <ErrorText error={failure}/>
    {changes&&(a.kind==='MSDS'?<CompositionDiff rows={composition} a={a} b={b}/>:
      <><Table rows={changes} cols={['field','before','after','delta']} columnLabels={{field:'对比项',before:'旧版',after:'新版',delta:'对比结果'}}
        renderCell={(key,row)=>key==='field'||key==='delta'?t(row[key]):row[key]||t('未识别')}/>
        {changes.some(r=>r.delta==='待核对')&&<p className="hint">{t('未识别的项目请核对上方报告原件。')}</p>}</>)}</>;
}
function ReportComparison({reports,composition}) {
  const kinds=['TEST','MSDS'].filter(k=>reports.filter(r=>r.kind===k).length>1);
  const [selected,change]=useState('');
  const kind=kinds.includes(selected)?selected:kinds[0];
  if(!kind)return null;
  const rows=reports.filter(r=>r.kind===kind);
  return <><Field label="报告类型" value={kind} options={kinds} onChange={change}/>
    <ComparePair key={kind+rows.map(r=>r.id).join(',')} rows={rows} composition={composition}/></>;
}
function MaterialBasics({material,compact=false}) {
  const t=useSupplierText();
  return <Panel title="均质材料基础信息" collapsible={compact}><Table rows={[material]} cols={['id','name','class','model','color','maker','supplier']} columnLabels={materialColumns}
    renderCell={(key,row)=>(key==='class'||key==='color')&&row[key]?t(row[key]):undefined}/></Panel>;
}
function MaterialComposition({components,collapsible=false}) {
  return <Panel title="均质材料成分" collapsible={collapsible}>
    <Table rows={components.map((r,i)=>({...r,seq:i+1,name_zh:r.name_zh||(r.name_en?null:r.other_name),percent:displayPercent(r.ppm)}))}
      cols={['seq','cas','name_zh','name_en','percent','remark']} columnLabels={{seq:'序号',cas:'CAS No.',name_zh:'中文物质名称',name_en:'英文物质名称',percent:'成分百分比',remark:'备注'}}
      empty="没有保存这一版的材料成分。"/></Panel>;
}
function displayPercent(ppm) {
  const percent=percentFromPpm(ppm);
  return percent===''?null:percent+'%';
}
function recordedExemption(claim) {
  if(!claim?.approved_by)return '';
  if(claim.customer_acceptance==='接受')return claim.customer?'适用且客户接受':'本材料适用豁免';
  if(claim.customer_acceptance==='不接受')return claim.customer?'客户不接受':'本次不采用豁免';
  return '';
}
function RohsResults({report,compact=false,collapsible=false,historical=false,comparison,reading,reportError,startReturn,comparisonRef}) {
  const t=useSupplierText();
  const {data}=useApp();
  const supplierView=data.user.role==='supplier';
  const advice=useReviewAdvice(comparison?.id);
  if(!report) return null;
  const values=decode(report.values_json,{});
  const notes=new Map((comparison?.records||[]).map(row=>[row.key,row]));
  const guidance=advice.result||comparison?.ai_advice;
  const policy=report.rohs_policy?.version&&!['A17','A18'].includes(report.rohs_policy.version)?report.rohs_policy:null;
  const findings=testItems.flatMap(([key,name],i)=>{
    const value=values[key],rule=policy?.limits?.[key],review=notes.get(key);
    const claim=report.exemptions?.[key];
    const recorded=supplierView?'':recordedExemption(claim);
    if(value===undefined&&!review&&!recorded)return [];
    const original=review?.raw_value??review?.report_value;
    const ai=review&&guidance?.checks.find(check=>check.item.split(' · ').slice(1).join(' · ').split('、').includes(review.substance));
    const exceeds=overLimit(value,rule);
    const limitNote=exceeds&&(recorded?'读数超出填报时限值':t('超限，待核实豁免适用性'));
    const note=[limitNote,t(review?.comparison),
      original!=null&&t('原件读数')+' '+[original,review?.read_unit].filter(v=>v!=null&&v!=='').join(' '),
      review?.read_sample&&t('样品')+' '+review.read_sample,
      review?.read_note!==comparison?.read_warning&&t(review?.read_note),ai?.focus].filter(Boolean).join(' · ');
    const limit=t(displayLimit(rule));
    const clause=claim?(compact||supplierView||!claim.description?claim.code:claim.code+' · '+claim.description):'—';
    const recordedLabel=recorded?(historical?'该版核定':'已记录核定')+' · '+recorded+' · 审核人 '+claim.approved_by:'';
    const validity=recorded&&claim.customer_acceptance==='接受'&&(
      !historical&&claim.review_action?.can_accept===false?claim.review_action.accept_reason:
      claim.expires&&claim.expires<data.today?'核定依据已到期':'');
    return [{seq:i+1,key,name:t(name),value,limit,clause:[clause,recordedLabel,validity].filter(Boolean).join('；'),
      note:note||'—',page:review?.read_page}];
  });
  return <Panel title="RoHS 测试结果" collapsible={collapsible}><div ref={comparisonRef} tabIndex={comparisonRef?-1:undefined}>
    {!compact&&policy&&<p className="hint">{t('填报时麦米标准版本')} {policy.version}</p>}
    {reading&&<p className="hint" role="status">{t('正在读取 RoHS 报告…')}</p>}
    <ErrorText error={reportError}/>
    {comparison?.read_warning&&<p className="gap-note">{t(comparison.read_warning)}</p>}
    <Table rows={findings} cols={compact?['seq','key','name','value','clause']:['seq','key','name','value',...(policy?['limit']:[]),'clause','note']}
      columnLabels={{seq:'序号',key:'物质缩写',name:'中文物质名称',value:'测试结果（未标单位为 ppm）',limit:'麦米限定标准',clause:'豁免条款',note:'核对提示'}}
      renderCell={(col,row)=>col==='note'&&row.page?<>{row.note} · <PdfPage id={report.id} page={row.page}/></>:undefined}/>
    {comparison?.ai_configured&&!guidance&&<Btn quiet disabled={advice.busy} onClick={advice.generate}>{advice.busy?'正在生成…':'生成 AI 核对提示'}</Btn>}
    {!guidance&&<ErrorText error={advice.error||comparison?.ai_error}/>}
    {startReturn&&comparison&&<details className="admin-content-detail"><summary>{t('拟写驳回意见')}</summary>
      <ReturnDraft key={report.id} initial={comparison.return_draft} suggestion={guidance?.return_draft} startReturn={startReturn}/></details>}
  </div></Panel>;
}
function ReviewEvents({events,compact=false}) {
  const t=useSupplierText();
  const supplier=useApp().data.user.role==='supplier';
  const transitions={'提交审核':['资料填报','提交'],'审核通过':['环保审核','通过'],'审核退回':['环保审核','驳回'],
    '发起更新':['材料更新','发起'],'发布存档':['历史存档','通过']};
  const records=events.map(event=>{
    const [node,result]=transitions[event.action]||[event.action,''];
    return {...actorRow(event),node:t(node),result:t(result),note:event.action==='发布存档'?t(event.note):event.note,basis:event.versions&&Object.entries(event.versions).map(([k,v])=>k+' '+v).join(' / ')};
  });
  return records.length>0&&<Panel title="材料审核记录" collapsible={compact}><Table rows={records} cols={['occurred_at','node','result','actor','note',...(records.some(r=>r.basis)?['basis']:[])]}
    columnLabels={{occurred_at:'办理时间',node:terms.flowNode,result:terms.flowResult,note:terms.flowNote,actor:'办理人',basis:'判据版本'}}
    renderCell={(column,row)=>column==='actor'&&row.automatic?<ReviewActor record={row}/>:
      supplier&&column==='note'&&row.action==='审核退回'&&row.note
      ?<span className="supplier-rejection-reason">{row.note}</span>:undefined}/></Panel>;
}
function HistoricalArchive({detail,revision,readOnly=false,flowQuery=false}) {
  const {open,data}=useApp();
  const t=useSupplierText();
  const check=useEvidenceCheck();
  const recorded=detail.revisions?.find(r=>r.revision===revision);
  const snapshot=recorded?.snapshot,material=snapshot?.material;
  if(!material) return <p className="gap-note">{t('找不到第')} {revision} {t('版发布快照，请联系员工核查。')}</p>;
  const reports=detail.reports.filter(r=>r.revision===revision);
  const events=(detail.review_events||[]).filter(e=>e.revision===revision);
  if(!events.some(e=>e.action==='审核通过')) events.push({occurred_at:recorded.captured_at,actor:recorded.actor,actor_name:recorded.actor_name,automatic:recorded.actor==='GPM自动审核',
    action:'发布存档',note:recorded.captured_at?'早期记录未记录该版的审核节点':'早期已发布档案，审核时间未记录'});
  return <>
    <p className="document-summary"><strong>{material.id}</strong>{t('第 '+revision+' 版')}<Chip value="通过"/></p>
    <p className="hint">{t('这里展示所选版本的发布资料和该版原件。')}</p>
    <MaterialBasics material={material}/>
    {data.user.role!=='supplier'&&<Panel title="发布时关联物料与使用位置"><LinkedItemTable links={snapshot.links} flowQuery={flowQuery}/></Panel>}
    <MaterialComposition components={detail.composition.filter(r=>r.revision===revision)}/>
    <RohsResults report={reports.find(r=>r.kind==='TEST')} historical/>
    {reports.filter(r=>['REACH','HALOGEN'].includes(r.kind)).map(r=><Panel key={r.id} title={fmt(r.kind)+' · '+r.number}><SupplementalResults kind={r.kind} values={decode(r.values_json,{})} notes={r.use_notes}/></Panel>)}
    <ReviewEvents events={events}/>
    <Panel title="本版报告原件"><Table rows={reports.map(reportRow)}
      cols={['kind','number','issuer',...(data.user.role==='supplier'?[]:['qr_result']),'issued','expires',...(reports.some(r=>r.conclusion)?['conclusion']:[]),'filename']}
      columnLabels={reportColumns} renderCell={qrCell}
      actions={r=><><a href={'/api/evidence/'+r.id} download>{t(terms.originalDownload)}</a>
        {data.user.role==='reviewer'&&<Btn link onClick={()=>check.openCheck(r)}>真伪核验</Btn>}</>} empty="该版没有保存报告原件。"/>
      {data.user.role==='reviewer'&&check.id&&reports.some(r=>r.id===check.id)&&<EvidenceAuthenticity key={check.id} id={check.id} close={check.closeCheck}/>}</Panel>
    <Btn quiet onClick={()=>open('material',{material:material.id,readOnly})}>查看当前均质材料档案</Btn>
  </>;
}
function gapsFor(detail,today,includeUsage=true) {
  const {material:m,links,reports,composition}=detail, gaps=[];
  for(const kind of ['TEST','MSDS']) {
    const file=reports.find(r=>r.revision===m.revision&&r.kind===kind);
    if(!file) gaps.push('补本版本的'+fmt(kind)+'原件');
    else if((file.effective_expires||file.expires)<today) gaps.push('更新已到期的'+fmt(kind));
  }
  if(!composition.some(c=>c.revision===m.revision)) gaps.push('填本版本的 CAS 成分和含量');
  if(!includeUsage)return gaps;
  const missing=links.filter(l=>l.weight==null||!(l.weight>0)).length;
  if(missing) gaps.push('补填 '+missing+' 处使用位置的均质材料使用总重量');
  if(!links.length) gaps.push('建立物料使用位置');
  return gaps;
}
function History({detail,showLinkHistory=true}) {
  const {data}=useApp();
  const [record,pick]=useState(null);
  return <>{detail.revisions?.length>0&&<Panel title="已发布版本快照">
    <Table rows={detail.revisions.map(actorRow)} cols={['revision','actor','action','captured_at']} columnLabels={{revision:'版本'}}
      renderCell={(column,row)=>column==='actor'&&row.actor==='GPM自动审核'?<ReviewActor record={{...row,automatic:true}}/>:undefined}
      actions={r=><Btn link onClick={()=>pick({type:'revision',data:r})}>查看发布时资料</Btn>}/></Panel>}
    {showLinkHistory&&data.user.role!=='supplier'&&detail.link_history?.length>0&&<Panel title="使用位置变更记录"><Table rows={detail.link_history.map(actorRow)} cols={['link_id','occurred_at','actor','action']} columnLabels={usageColumns}
      actions={r=><Btn link onClick={()=>pick({type:'link',data:r})}>查看变更</Btn>}/></Panel>}
    {record?.type==='revision'&&<Panel title={'第 '+record.data.revision+' 版发布快照'}><Table
      rows={[{...record.data.snapshot.material,flow_status:'通过'}]} cols={['name','model','color','maker','class','supplier','flow_status']} columnLabels={materialColumns}/>
      {data.user.role!=='supplier'&&<LinkedItemTable links={record.data.snapshot.links}/>}</Panel>}
    {record?.type==='link'&&<Panel title={'使用位置 #'+record.data.link_id+' 变更明细'}>{[['变更前',record.data.before],['变更后',record.data.after]].map(([label,r])=>
      r&&<section key={label}><h4>{label}</h4><Table rows={[r]} cols={['item','path','quantity','weight','unit','valid_revision']} columnLabels={usageColumns}/></section>)}</Panel>}</>;
}
const readingSources={TABLE:'PDF 结果栏',TEXT:'PDF 文字层'};

function PdfPage({id,page}) {
  const t=useSupplierText();
  const hasPage=Number.isInteger(page)&&page>0;
  return <a href={'/api/evidence/'+id+'?inline=1'+(hasPage?'#page='+page:'')} target="_blank" rel="noopener noreferrer">
    {hasPage?t('查看第 '+page+' 页'):t('打开原件')}</a>;
}

function ReturnDraft({initial,suggestion,startReturn}) {
  const [draft,setDraft]=useState(initial||'');
  return <div className="review-draft">
    <label>驳回意见草稿<textarea rows={5} maxLength={1000} value={draft}
      placeholder="请按原件核对情况填写需要供应商补充的内容" onChange={e=>setDraft(e.target.value)}/></label>
    <div className="actions">
      {suggestion&&suggestion!==draft&&<Btn quiet onClick={()=>setDraft(suggestion)}>采用建议措辞替换草稿</Btn>}
      <Btn disabled={!draft.trim()} onClick={()=>startReturn(draft)}>检查并确认驳回</Btn>
    </div>
  </div>;
}

function MSDSComparison({result,composition,startReturn}) {
  const request=useRef(null);
  const [busy,setBusy]=useState(false),[recorded,setRecorded]=useState(Boolean(result.acknowledged)),[error,setError]=useState('');
  useEffect(()=>()=>request.current?.abort(),[]);
  const entries=Array.isArray(result.records)?result.records:[];
  const entered=new Map(composition.filter(row=>row.cas&&row.cas!=='/').map(row=>[row.cas,row]));
  const columns=[...(entries.some(row=>row.component)?['component']:[]),'name','cas','declared','content','read_reference','confirmation'];
  const frequencies=new Map();
  for(const row of entries) frequencies.set(row.cas,(frequencies.get(row.cas)||0)+1);
  const rows=entries.map(row=>{
    const declaration=entered.get(row.cas);
    const compared=!declaration?null:frequencies.get(row.cas)>1?
      {manual:true,text:'原件有多行同一 CAS，请核对部件及适用行'}:compareMsdsContent(row,declaration.ppm);
    const issues=[...(row.issues||[])];
    if(row.cas==='/')issues.push('请按名称和备注逐项对照无 CAS 号的申报成分');
    else if(row.cas&&!declaration)issues.push('本版本申报未匹配到该 CAS');
    if(compared)issues.push(compared.text);
    else if(declaration&&row.content)issues.push('请按原文核对含量写法');
    const delta=compared?.mismatch?'含量差异':compared?.manual||row.issues?.length||!declaration||!compared?'待核对':null;
    return {
      component:row.component,name:row.name??'未识别',cas:row.cas??'未识别',content:row.content??'未识别',page:row.page,
      declared:declaration?displayPercent(declaration.ppm):!row.cas||row.cas==='/'?'缺 CAS，待核对':'申报中未匹配',
      read_reference:[row.page&&`第 ${row.page} 页`,readingSources[row.read_source]].filter(Boolean).join(' · '),
      confirmation:issues.length?issues.join(' · '):row.status,delta,
    };
  }).sort((a,b)=>({含量差异:0,待核对:1}[a.delta]??2)-({含量差异:0,待核对:1}[b.delta]??2));
  const flagged=rows.filter(row=>row.delta).length;
  async function acknowledge() {
    if(request.current||recorded||!result.review_token) return;
    const controller=new AbortController();
    request.current=controller;setBusy(true);setError('');
    try {
      const response=await api(`/api/msds-review/${result.id}/acknowledge`,{review_token:result.review_token},controller.signal);
      if(!response?.acknowledged) throw Error('人工确认没有记录成功，请重试。');
      if(!controller.signal.aborted) setRecorded(true);
    } catch(e) {
      if(!controller.signal.aborted) setError(e.message);
    } finally {
      request.current=null;
      if(!controller.signal.aborted) setBusy(false);
    }
  }
  return <>
    <h4>MSDS 成分核对{reportNumber(result)?' · '+reportNumber(result):''}</h4>
    <p className="hint">系统在本地读取报告成分表，保留原文含量及范围。未识别的字段请查原件，不按零计算。<a href={'/api/evidence/'+result.id}>下载本份原件</a></p>
    {result.read_warning&&<p className="gap-note">{result.read_warning}</p>}
    {flagged>0&&<p className="gap-note">{flagged} 行有缺项或需要进一步核对，请查看表中标记。</p>}
    <Table rows={rows} cols={columns} mobileColumns={columns} label="MSDS 成分提取结果"
      actions={row=><PdfPage id={result.id} page={row.page}/>}
      columnLabels={{component:'报告部件',name:'物质名称',cas:'CAS 号',declared:'同 CAS 申报含量',content:'原文含量',read_reference:'原件位置',confirmation:'人工核对事项'}}
      empty="未提取到可列出的成分，请打开原件手动核对。"/>
    {result.review_token&&<div className="actions">
      {!recorded&&<Btn quiet disabled={busy} onClick={acknowledge}>{busy?'正在记录…':'已核对原件，记录人工确认'}</Btn>}
      {recorded&&<span className="good" role="status">已记录人工确认。</span>}
    </div>}
    <ErrorText error={error}/>
    <p className="hint">人工确认只留痕，不改写供应商填报或审核结论。</p>
    {startReturn&&<ReturnDraft startReturn={startReturn} initial={flagged?
      ['请核对 MSDS 报告 '+result.number+' 与申报成分。',...rows.filter(row=>row.delta).slice(0,6).map(row=>
        [row.read_reference,row.name,row.cas,'申报：'+row.declared,'原件：'+row.content,row.confirmation].filter(Boolean).join(' · '))].join('\n').slice(0,1000):''}/>}
  </>;
}

function useReviewAdvice(reportId) {
  const request=useRef(null);
  const [busy,setBusy]=useState(false),[advice,setAdvice]=useState(null),[error,setError]=useState('');
  useEffect(()=>{
    setAdvice(null);setError('');setBusy(false);
    return ()=>{request.current?.abort();request.current=null;};
  },[reportId]);

  async function generate() {
    if(!reportId||request.current) return;
    const controller=new AbortController();
    request.current=controller;
    setBusy(true);setError('');setAdvice(null);
    try {
      const result=await api('/api/report-review/'+reportId+'/ai',{},controller.signal);
      if(controller.signal.aborted) return;
      if(result?.enabled===false) {
        setError('AI 复核建议尚未启用，可以继续用原件和检测值核对。');
        return;
      }
      if(typeof result?.summary!=='string'||!Array.isArray(result.checks)) {
        throw Error('AI 建议暂时无法读取，请稍后重试。');
      }
      const checks=result.checks.filter(check=>typeof check?.item==='string'&&typeof check?.focus==='string');
      setAdvice({checks,return_draft:result.return_draft});
    } catch(e) {
      if(!controller.signal.aborted)setError(e.message);
    } finally {
      if(request.current===controller){request.current=null;setBusy(false);}
    }
  }

  return {busy,result:advice,error,generate};
}

export function Archive(props) {
  if(props.compactRelated) return <RelatedMaterial detail={props.detail} revision={props.historyRevision??props.detail.material.revision}/>;
  return props.historyRevision?<HistoricalArchive {...props} revision={props.historyRevision}/>:<CurrentArchive key={[props.detail.material.id,props.detail.material.revision,props.detail.review_stage?.round_token].join('|')} {...props}/>;
}
function RelatedMaterial({detail,revision}) {
  const t=useSupplierText();
  const {data}=useApp();
  const reports=detail.reports.filter(report=>report.revision===revision);
  const test=reports.find(report=>report.kind==='TEST');
  const msds=reports.find(report=>report.kind==='MSDS');
  const supplemental=['HALOGEN','REACH'].map(kind=>reports.find(report=>report.kind===kind)).filter(Boolean);
  return <>
    <p className="document-summary"><strong>{detail.material.id}</strong>{t('第 '+revision+' 版')}</p>
    {data.user.role!=='supplier'&&detail.material.state==='REVIEW'&&detail.material.revision===revision&&
      <AutomaticReviewHint hint={detail.automatic_review_hint} revision={revision} stage={detail.review_stage}/>}
    <RohsResults report={test} compact/>
    <Panel title="RoHS 测试报告">
      {test&&data.user.role!=='supplier'&&<p>二维码核验　<IssuerCheckResult result={test.issuer_check}/></p>}
      <SummaryReport report={test}/></Panel>
    {supplemental.map(report=><Panel key={report.kind} title={fmt(report.kind)}><SummaryReport report={report}/><SupplementalResults kind={report.kind} values={decode(report.values_json,{})} notes={report.use_notes}/></Panel>)}
    <MaterialComposition components={detail.composition.filter(row=>row.revision===revision)}/>
    <Panel title={terms.msds}><SummaryReport report={msds}/></Panel>
  </>;
}
function SummaryReport({report}) {
  const t=useSupplierText();
  return <Table rows={report?[reportRow(report)]:[]}
    cols={report&&report.kind!=='MSDS'?['number','filename','issued','expires']:['filename','issued','expires']} columnLabels={reportColumns}
    empty="本版本暂无报告原件。" actions={row=><a href={'/api/evidence/'+row.id} download>{t(terms.originalDownload)}</a>}/>;
}
function CurrentArchive({detail:original,notice,draftIssues,readOnly=false,flowQuery=false,showLinkHistory=true}) {
  const [updatedDetail,setUpdatedDetail]=useState(null);
  const detail=updatedDetail||original;
  const {data,open,refresh}=useApp(),m=detail.material,mid=m.id,role=data.user.role;
  const compact=m.state==='REVIEW'&&['reviewer','reader'].includes(role);
  const gaps=gapsFor(detail,data.today,role!=='supplier'&&!compact);
  const t=useSupplierText();
  const check=useEvidenceCheck();
  const archiveRequest=useRef(null),[actionBusy,setActionBusy]=useState(false),[actionError,setActionError]=useState('');
  const [exemptionFeedback,setExemptionFeedback]=useState(null);
  const [reading,setReading]=useState(null),[comparison,setComparison]=useState(null),[reportError,setReportError]=useState(null);
  const rohsResult=useRef(null),msdsResult=useRef(null),reviewRequest=useRef(null),focusReview=useRef(false);
  const history=reportHistory(detail.reports),extras=retainedExtras(detail.additional_files);
  const currentTest=detail.reports.find(r=>r.kind==='TEST'&&r.revision===m.revision);
  const currentMsds=detail.reports.find(r=>r.kind==='MSDS'&&r.revision===m.revision);
  const {stage,ensureReview,available}=useReviewClaim({material:mid,revision:m.revision},detail.review_stage);
  async function beginDecision(action,reason){
    setActionBusy(true);setActionError('');
    try{
      const claimed=await ensureReview();
      open('action',{action,material:mid,revision:m.revision,review_token:detail.review_token,expected_round:claimed.round_token,
        ...(reason?{reason,draftSource:'复核意见草稿'}:{})});
    }catch(error){setActionError(error.message);}finally{setActionBusy(false);}
  }
  const compared=detail.reports.find(r=>r.id===comparison?.id);
  const canDraftReturn=compact&&role==='reviewer'&&!readOnly&&available&&compared&&[currentTest?.id,currentMsds?.id].includes(compared.id);
  const startReturn=canDraftReturn?reason=>beginDecision('reject',reason):null;
  const autoReport=m.state==='REVIEW'&&role==='reviewer'?currentTest?.id:null;
  useEffect(()=>{if(autoReport)compare({id:autoReport,kind:'TEST'},false);},[autoReport]);
  useEffect(()=>()=>{reviewRequest.current?.abort();archiveRequest.current?.abort();},[]);
  useEffect(()=>{
    if(focusReview.current&&(comparison||reportError)) {
      const result=(comparison?.kind||reportError?.kind)==='MSDS'?msdsResult.current:rohsResult.current;
      const panel=result?.closest('details.panel-disclosure');
      if(panel)panel.open=true;
      result?.focus({preventScroll:true});
      result?.scrollIntoView({block:'start'});
    }
  },[comparison,reportError]);
  async function updateArchive(action,payload,view,target) {
    if(archiveRequest.current)return;
    const request=new AbortController();
    archiveRequest.current=request;setActionBusy(true);setActionError('');
    try {
      await api(action.startsWith('/')?action:'/api/action/'+action,payload,request.signal);
      if(request.signal.aborted)return;
      await refresh();
      if(!request.signal.aborted)open(view,target);
    } catch (error) {
      if(!request.signal.aborted)setActionError(error.message);
    } finally {
      archiveRequest.current=null;
      if(!request.signal.aborted)setActionBusy(false);
    }
  }
  function confirm(id) {
    return updateArchive('confirm_link',{link_id:id,review_token:detail.review_token??undefined},
      'material',{material:mid,showLinkHistory,notice:'关联变更已确认。'});
  }
  async function reviewExemption(key,acceptance) {
    if(archiveRequest.current)return;
    const request=new AbortController();
    archiveRequest.current=request;
    setActionBusy(true);
    setExemptionFeedback({key,message:acceptance?'正在保存核定结果…':'正在读取最新依据…'});
    try {
      if(acceptance){
        const claim=currentTest.exemptions[key];
        const claimed=await ensureReview();
        if(request.signal.aborted)return;
        const saved=await api('/api/material-policy/confirm',{
          evidence_id:currentTest.id,substance:key,acceptance,
          basis_token:claim.review_config?.basis_token,claim_token:claim.review_action.claim_token,
          expected_round:claimed.round_token
        },request.signal);
        if(request.signal.aborted)return;
        setUpdatedDetail({...detail,review_token:saved.review_token,reports:detail.reports.map(r=>r.id===currentTest.id
          ?{...r,exemptions:{...r.exemptions,[key]:saved.claim}}:r)});
        setExemptionFeedback({key,message:'本项核定结果已保存。'});
      }else{
        const latest=await api('/api/material?material='+encodeURIComponent(mid),undefined,request.signal);
        if(request.signal.aborted)return;
        if(latest.material.revision!==m.revision)throw Error('材料已更新到新版本，请返回待办任务，打开最新版本。');
        setUpdatedDetail(latest);
        setExemptionFeedback({key,message:'已读取本项的最新依据和核定结果。'});
      }
    }catch(error){
      if(!request.signal.aborted)setExemptionFeedback({key,error:error.message});
    }finally{
      if(archiveRequest.current===request)archiveRequest.current=null;
      if(!request.signal.aborted)setActionBusy(false);
    }
  }
  async function compare({id,kind},moveFocus=true) {
    if(reviewRequest.current) return;
    const controller=new AbortController();
    reviewRequest.current=controller;focusReview.current=moveFocus;
    setReading({id,kind});setReportError(null);setComparison(null);
    try {
      const withGuidance=!moveFocus&&!readOnly&&available&&autoReport===id&&kind==='TEST';
      const result=await api((kind==='MSDS'?'/api/msds-review/':'/api/report-review/')+id,
        withGuidance?{include_advice:true}:{},controller.signal);
      if(!controller.signal.aborted) setComparison({...result,kind});
    }
    catch(e) { if(!controller.signal.aborted) setReportError({kind,message:e.message}); }
    finally {
      reviewRequest.current=null;
      if(!controller.signal.aborted) setReading(null);
    }
  }
  function renew(kind) {
    return updateArchive('revise',{material:mid,revision:m.revision,next_revision:m.next_revision,report_kind:kind},
      'packet',{material:mid,...(['HALOGEN','REACH'].includes(kind)?{initialReportKind:kind}:{})});
  }
  const mayRenew=!readOnly&&!flowQuery&&role==='supplier'&&m.state==='PUBLISHED'&&can(data,'revise');
  const submitted=notice==='已提交审核'||role==='supplier'&&m.state==='REVIEW'&&!flowQuery;
  const status=statusName(m);
  const hasLinkHistory=showLinkHistory&&role!=='supplier'&&Boolean(detail.link_history?.length);
  return <>{notice&&<p className="good" role="status">{t(notice)}</p>}<p className="document-summary"><strong>{mid}</strong>{t('第 '+m.revision+' 版')}<Chip value={status}/></p>
    <ErrorText error={actionError}/>
    {compact&&<section className="review-brief" aria-label={t('本次均质材料审核')}>
      <h3>{m.name||mid} {t('· 均质材料审核')}</h3>
      <AutomaticReviewHint hint={detail.automatic_review_hint} revision={m.revision} stage={stage}/>
      <p><SupplierIdentity code={m.supplier} name={m.supplier_name}/> · {m.model} · {t('第 '+m.revision+' 版')}</p>
      {currentTest&&<p>RoHS 二维码核验　<IssuerCheckResult result={currentTest.issuer_check}/></p>}
      <p>{t('对照 MSDS 核对成分和含量，对照 RoHS 报告核对样品与十项读数。')}{!readOnly&&available&&role==='reviewer'&&t('资料一致可点「同意」，需要供应商修改可点「驳回」并写明要改的项目。')}</p>
      {gaps.length>0&&<p className="gap-note">{t('资料待补：')}{gaps.map(t).join(t('；'))}{t('。')}</p>}
      {reading?.kind==='TEST'&&<p role="status">{t('正在对照 RoHS 原件…')}</p>}
      {comparison?.kind==='TEST'&&comparison.records?.some(r=>!['一致','选测未填'].includes(r.comparison))&&
        <p className="gap-note">{t('请打开 RoHS 原件核对')}{comparison.records.filter(r=>!['一致','选测未填'].includes(r.comparison)).map(r=>r.key).join('、')}{t('。逐项原因可在「RoHS 测试结果」查看。')}</p>}
      {reportError?.kind==='TEST'&&<p className="gap-note">{t('自动核对未完成，请对照 RoHS 原件查看读数。')}</p>}
      <div className="actions">{currentMsds&&<a href={'/api/evidence/'+currentMsds.id+'?inline=1'} target="_blank" rel="noreferrer">{t('打开 MSDS 原件')}</a>}
        {currentTest&&<a href={'/api/evidence/'+currentTest.id+'?inline=1'} target="_blank" rel="noreferrer">{t('打开 RoHS 原件')}</a>}
        {role==='reviewer'&&currentTest?.id&&currentTest.issuer_check?.can_open&&
          <a href={'/api/evidence/'+currentTest.id+'/authenticity/official'} target="_blank" rel="noreferrer noopener">打开报告扫码页</a>}</div>
    </section>}
    {m.state==='REVIEW'&&role==='reader'&&<p className="hint">{t('当前账号仅可查看。办理审核需要“内部审核”权限。')}</p>}
    {m.state==='REVIEW'&&role==='reviewer'&&<div className="review-decision-bar">
      <ReviewOwner stage={stage}/>{!readOnly&&available&&<><button type="button" disabled={actionBusy} onClick={()=>beginDecision('approve')}>{t('同意')}</button>
        <button type="button" className="review-reject" disabled={actionBusy} onClick={()=>beginDecision('reject')}>{t('驳回')}</button></>}
    </div>}
    <Rectification detail={detail.rectification} record={{material:mid,revision:m.revision}} employee={role==='reviewer'}/>
    {m.state==='REVIEW'&&role==='supplier'&&detail.reconfirmation_basis&&!readOnly&&!flowQuery&&
      <div className="gap-note">
        <strong>{t('本版缺少送审归档')}</strong>
        <p>{t('请核对材料信息、成分和报告。确认后按当前时间重新送审，原记录和版本保留。如需修改，请先撤回。')}</p>
        <Btn disabled={actionBusy} onClick={async()=>{
          if(window.confirm(t('已核对本版资料并确认重新送审？')+'\n'+mid+' · '+m.name))
            await updateArchive('reconfirm_material',{material:mid,revision:m.revision,basis:detail.reconfirmation_basis},
              'material',{material:mid,notice:'已重新送审并归档。'});
        }}>{t('确认资料并重新送审')}</Btn>
      </div>}
    {m.state==='REVIEW'&&role==='supplier'&&!readOnly&&!flowQuery&&<Btn quiet disabled={actionBusy} onClick={async()=>{
      if(window.confirm(t('撤回本次送审并回到可编辑状态？')))await updateArchive('/api/reviews/withdraw',
        {material:mid,revision:m.revision,expected_round:stage?.round_token??null},'packet',{material:mid});
    }}>撤回送审</Btn>}
    {draftIssues?.length>0&&m.state==='DRAFT'?<div className="gap-note">
      <strong>{t('提交前请补充或更正以下内容')}</strong>
      <ul>{draftIssues.slice(0,2).map((text,index)=><li key={index}>{t(text)}</li>)}</ul>
      {draftIssues.length>2&&<details><summary>{t('查看其余待补项')}（{draftIssues.length-2}）</summary>
        <ul>{draftIssues.slice(2).map((text,index)=><li key={index}>{t(text)}</li>)}</ul></details>}
    </div>:!compact&&!submitted&&gaps.length>0&&<p className="gap-note">{t('资料待补：')}{gaps.map(t).join(t('；'))}{t('。')}</p>}
    {!readOnly&&m.state==='DRAFT'&&can(data,'material')&&<Btn onClick={()=>open('packet',{detail})}>编辑</Btn>}
    {!readOnly&&m.state==='PUBLISHED'&&!flowQuery&&<Actions names={role==='supplier'?['revise']:['revise','link']} initial={{material:mid,revision:m.revision,next_revision:m.next_revision}}/>}
    <MaterialBasics material={m} compact={compact}/>
    {role!=='supplier'&&!submitted&&<Panel title={terms.linkedItems} collapsible={compact}><LinkedItemTable links={detail.links.map(l=>({...l,link_state:linkState(l,m)}))} flowQuery={flowQuery} showStatus actions={flowQuery?undefined:r=>{
      const edit=!readOnly&&role==='reviewer';
      return <><Btn link onClick={()=>open('item',{item:r.item})}>查看物料拆分</Btn>
        {can(data,'evaluate')&&<Btn link onClick={()=>open('action',{action:'evaluate',item:r.item})}>按客户标准判定</Btn>}
        {edit&&m.state!=='REVIEW'&&<Btn link onClick={()=>open('link',{material:mid,link_id:r.id})}>编辑使用位置</Btn>}
        {!readOnly&&role==='reviewer'&&m.state==='PUBLISHED'&&r.valid_revision===0&&<Btn link disabled={actionBusy} onClick={()=>confirm(r.id)}>确认关联变更</Btn>}</>;
    }}/></Panel>}
    <MaterialComposition components={detail.composition.filter(row=>row.revision===m.revision)} collapsible={compact}/>
    <RohsResults report={comparison?.kind==='TEST'?compared:currentTest} collapsible={compact} comparison={comparison?.kind==='TEST'?comparison:null}
      reading={reading?.kind==='TEST'} reportError={reportError?.kind==='TEST'?reportError.message:null}
      startReturn={startReturn} comparisonRef={rohsResult}/>
    {detail.reports.filter(r=>r.revision===m.revision&&['REACH','HALOGEN'].includes(r.kind)).map(r=><Panel key={r.id} collapsible={compact} title={fmt(r.kind)+' · '+r.number}><SupplementalResults kind={r.kind} values={decode(r.values_json,{})} notes={r.use_notes}/></Panel>)}
    <ReviewEvents events={detail.review_events||[]} compact={compact}/>
    {role==='reviewer'&&<ReviewArchive key={mid+'-'+m.revision} reference={{material:mid,revision:m.revision}}/>}
    {role!=='supplier'&&Object.keys(currentTest?.exemptions||{}).length>0&&<Panel title="RoHS 豁免适用性审核">
      {Object.entries(currentTest.exemptions).map(([key,c])=>{
        const info=c.review_config||c;
        const action=c.review_action;
        const decisionLabel=recordedExemption(c);
        const customer=action?action.customer:info.customer;
        const condition=action?.rationale||info.rationale||c.description||'';
        const [summary,...more]=condition.split('\n').filter(Boolean);
        const validUntil=[action?action.basis_expires:info.expires,action?.clause_expires].filter(Boolean).sort()[0];
        const configUrl='/?'+new URLSearchParams({page:'麦米环保标准',substance:key,clause:c.code});
        const feedback=exemptionFeedback?.key===key?exemptionFeedback:null;
        const basisUrl=c.review_config?'/api/material-policy/clause-basis?'+new URLSearchParams({substance:key,code:c.code}):
          '/api/material-attachment?'+new URLSearchParams({material:mid,sha:c.basis_sha||''});
        return <section key={key} className="material-claim">
        <strong>{key} · {c.code}</strong>
        {summary&&<p>{summary}</p>}
        {!!more.length&&<details><summary>查看完整条款条件</summary><p style={{whiteSpace:'pre-line'}}>{more.join('\n')}</p></details>}
        <p>{customer?'适用客户 · '+customer:'适用范围 · 本次材料'}　{validUntil?'有效至 '+localMinute(validUntil):'内部配置长期沿用'}</p>
        {info.basis_sha&&<a href={basisUrl}>{t('查看依据 ·')} {info.basis_filename}</a>}
        <p><strong>本次核定结果 · {decisionLabel||'待核定'}</strong>{decisionLabel&&<> · 审核人 {c.approved_by}</>}</p>
        {!readOnly&&role==='reviewer'&&m.state==='REVIEW'&&available&&action&&<>
          {!action.can_accept&&<p className="gap-note">{action.accept_reason} <a href={configUrl} target="_blank" rel="noreferrer">查看此条款配置</a></p>}
          <div className="actions">
            <Btn disabled={actionBusy||!action.can_accept} onClick={()=>reviewExemption(key,'接受')}>{customer?'确认适用且客户接受':'确认本次适用'}</Btn>
            <Btn quiet disabled={actionBusy} onClick={()=>reviewExemption(key,'不接受')}>{action.customer?'标记客户不接受':'本次不采用豁免'}</Btn>
            <Btn link disabled={actionBusy} onClick={()=>reviewExemption(key,null)}>刷新本项依据</Btn>
          </div>
        </>}
        {feedback&&(feedback.error?<p role="alert" className="gap-note">{feedback.error}</p>:<p role="status">{feedback.message}</p>)}
      </section>;})}</Panel>}
    <Panel title={terms.reportArchive} collapsible={compact}><p className="hint">{t('原件长期保留，报告有效期只影响判定。历史版本及已到期报告仍可在此下载，新版上传不会覆盖旧版原件。')}</p>
      {mayRenew&&<div className="actions"><Btn quiet disabled={actionBusy} onClick={()=>renew('TEST')}>更新 RoHS 测试报告</Btn>
        <Btn quiet disabled={actionBusy} onClick={()=>renew('MSDS')}>更新 MSDS 文件</Btn>
        <Btn quiet disabled={actionBusy} onClick={()=>renew('HALOGEN')}>更新 / 补充卤素报告</Btn>
        <Btn quiet disabled={actionBusy} onClick={()=>renew('REACH')}>更新 / 补充 REACH 报告</Btn></div>}
      <Table rows={history.map(reportRow)}
      cols={['report_version','kind','number','issuer',...(role==='supplier'?[]:['qr_result']),'issued','expires',...(detail.reports.some(r=>r.conclusion)?['conclusion']:[]),'filename']}
      columnLabels={reportColumns} renderCell={qrCell}
      actions={r=><><a href={'/api/evidence/'+r.id}>{t(terms.originalDownload)}</a>
        {role==='reviewer'&&<Btn link onClick={()=>check.openCheck(r)}>真伪核验</Btn>}
        {role==='reviewer'&&['TEST','MSDS'].includes(r.kind)&&<Btn link disabled={reading!==null} onClick={()=>compare(r)}>
          {reading?.id===r.id?'读取中…':r.kind==='MSDS'?'识别 MSDS 成分':'识别并核对'}</Btn>}</>}/>
      {extras.length>0&&<details><summary>{t('补充件')}</summary>
        <Table rows={extras} cols={['kind','filename']} columnLabels={reportColumns}
          actions={r=><a href={'/api/material-attachment?'+new URLSearchParams({material:mid,sha:r.sha})}>{t('下载此版')}</a>}/></details>}
      {role==='reviewer'&&check.id&&detail.reports.some(r=>r.id===check.id)&&<EvidenceAuthenticity key={check.id} id={check.id} close={check.closeCheck}/>}
      {(reading?.kind==='MSDS'||comparison?.kind==='MSDS'||reportError?.kind==='MSDS')&&<section className="report-review-result" ref={msdsResult} tabIndex={-1}>
        {reading?.kind==='MSDS'&&<p className="hint" role="status">{t('正在读取 MSDS 成分资料…')}</p>}
        <ErrorText error={reportError?.kind==='MSDS'?reportError.message:null}/>
        {comparison?.kind==='MSDS'&&<MSDSComparison key={comparison.id} result={comparison}
          composition={detail.composition.filter(row=>row.revision===compared?.revision)} startReturn={startReturn}/>}
      </section>}
      <ReportComparison reports={history} composition={detail.composition}/></Panel>
      {compact?(!!detail.revisions?.length||hasLinkHistory)&&<details><summary>{t(hasLinkHistory?'查看历史版本和使用位置变更':'查看历史版本')}</summary><History detail={detail} showLinkHistory={showLinkHistory}/></details>:<History detail={detail} showLinkHistory={showLinkHistory}/>}</>;
}
export function ItemDetail({detail:r}) {
  const {data,open}=useApp(),gaps=[];
  const t=useSupplierText();
  const materials=new Map(data.materials.map(row=>[row.id,row]));
  const linked=r.links.map(row=>({...row,flow_status:statusName(materials.get(row.material)||row)}));
  if(!r.links.length) gaps.push('先建立材料使用位置');
  const missing=r.links.filter(l=>l.weight==null||!(l.weight>0)).length;
  const unpublished=new Set(r.links.filter(l=>l.state!=='PUBLISHED').map(l=>l.material));
  if(missing) gaps.push(missing+' 处使用位置待补填均质材料使用总重量');
  if(unpublished.size) gaps.push(unpublished.size+' 项材料待发布，可打开档案补报告并送审');
  if(!data.rules.some(s=>s.customer==='公司'&&s.active)) gaps.push('请内部人员在「麦米环保标准」发布正式公司标准');
  return <><p>{t(terms.itemWeight)} {r.weight_gap|| (r.total_g==null?t('待补重量'):formatGrams(r.total_g))}</p>{gaps.length>0&&<p className="gap-note">下一步：{gaps.map(t).join(t('；'))}{t('。')}</p>}
    <Table rows={linked} label={terms.linkSection} cols={['material','name','supplier','path','weight','unit','grams','percent','flow_status']}
      columnLabels={{...materialColumns,...usageColumns}} renderCell={(key,row)=>key==='path'&&row.path!=null?t(associationUsage(row).subpart):undefined}
      actions={l=><Btn link onClick={()=>open('material',{material:l.material})}>查看</Btn>}/>
    {r.weight_gap&&r.by_supplier&&<Panel title="各供应商拆分重量"><Table rows={Object.entries(r.by_supplier).map(([supplier,grams])=>({supplier,grams}))} cols={['supplier','grams']}/></Panel>}
    <Panel title="子部件重量汇总"><Table rows={Object.entries(r.groups).map(([name,grams])=>({name,grams}))} cols={['name','grams']} columnLabels={{name:terms.subpart}}/></Panel></>;
}
export {default as TaskMaterials} from './TaskMaterials';
