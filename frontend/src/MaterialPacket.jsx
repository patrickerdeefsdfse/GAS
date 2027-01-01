import SupplierFilePicker from './SupplierFilePicker';
import {FlexibleTable} from './FlexibleTable';
import ChemicalInput from './ChemicalInput';
import React,{useEffect,useId,useMemo,useRef,useState} from 'react';
import {api,decode,localMinute,percentFromPpm,terms} from './domain';
import {Btn,ErrorText,Field,Group,useApp} from './ui';
import {classes,testItems as rohsItems} from './RohsForm';
import SupplementalResults,{svhcNoteIssues} from './SupplementalResults';
import SupplierReportDraft from './SupplierReportDraft';
import {changeMsdsSource,exactPercent,mergeMsdsComponents,restoreMsdsComponent} from './msdsComponents';
import {AdditionalFiles,IngredientImport,currentSupplements,pdfIssue,stagePdf,useAutoDraft} from './MaterialIntake';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import {exactPercentSummary} from './percentMath';
import './material-form.css';
const rohsAlias={lead:'Pb',cadmium:'Cd',mercury:'Hg',cr6:'Cr6+','cr(vi)':'Cr6+',pbbs:'PBB',pbdes:'PBDE'};
const materialColors=['黑色','白色','银灰色','透明','灰色','红色','蓝色','绿色','黄色'];
const reportKinds=['TEST','HALOGEN','REACH'];
const reportTitles={TEST:'RoHS 测试报告',HALOGEN:'卤素报告',REACH:'REACH 报告',MSDS:terms.msds};
const reportYears={TEST:1,HALOGEN:1,REACH:1,MSDS:5};

function reportFields(kind) {
  return kind==='MSDS'?['issued','expires']:kind==='TEST'?['number','issued','expires','issuer']:
    ['number','issued','expires','issuer','conclusion'];
}

function mandatory(label) {
  return <span className="material-label-text">{label}<span className="material-required" aria-hidden="true"> *</span></span>;
}
function useReportReading(entry,archived) {
  const signed=entry.reading?.data;
  const saved=entry.file||entry.pending?null:archived?.supplier_reading;
  return useMemo(()=>signed?JSON.parse(signed):saved,[signed,saved]);
}
function existingTests(report) {
  const aliases=new Map(rohsItems.flatMap(([key,label])=>[[key.toLowerCase(),key],[label,key]]));
  return Object.entries(decode(report?.values_json,{})).reduce((values,[name,value])=>{
    const cleaned=name.trim().normalize('NFKC').toLowerCase();
    const key=aliases.get(cleaned)||rohsAlias[cleaned];
    if(key) values[key]=value;
    return values;
  },{});
}

const ppmNumber=/^\+?(?:\d+\.?\d*|\.\d+)(?:E[+-]?\d+)?$/i;
function validPpm(raw) {return ppmNumber.test(raw)&&Number(raw)<=1000000;}

function rohsValues(tests,required=false) {
  const results={};
  for(const [key,label] of rohsItems) {
    const raw=String(tests[key]??'').trim().toUpperCase();
    if(!raw) {
      if(required) throw Error('请填写 '+label+' ('+key+') 的检测结果。');
      continue;
    }
    if(key==='Cr6+'&&/^(?:NEGATIVE|阴性|陰性)$/.test(raw)) results[key]='Negative';
    else if(key==='Cr6+'&&/^(?:N\.?D\.?|未检出|未檢出)\s*▼?$/.test(raw)) results[key]='ND';
    else if(raw==='ND'||raw==='NA') results[key]=raw;
    else if(validPpm(raw)) {
      results[key]=Number(raw);
    } else if(key==='Cr6+')throw Error('六价铬可填 ND、Negative、NA 或有效数值。');
    else throw Error(label+' ('+key+') 只能填 ND、NA 或 0 至 1000000 之间的 ppm 数值。');
  }
  return results;
}

function expiryLimit(kind,issued) {
  if(!reportYears[kind]||!/^\d{4}-\d{2}-\d{2}$/.test(issued||'')) return '';
  const [year,month,day]=issued.split('-').map(Number),next=year+reportYears[kind];
  const lastDay=new Date(Date.UTC(next,month,0)).getUTCDate();
  const lastValid=kind==='MSDS'?Math.min(day,lastDay):day-1;
  if(next>9999)return '9999-12-31';
  return new Date(Date.UTC(next,month-1,lastValid)).toISOString().slice(0,10);
}

function chemicalIndex(chemicals) {
  const index=new Map();
  for(const c of chemicals) for(const term of [c.cas,c.name,c.name_zh,c.name_en,...(c.aliases||[])].filter(Boolean)) {
    const key=term.trim().toLowerCase();
    if(!index.has(key)) index.set(key,c.cas);else if(index.get(key)!==c.cas) index.set(key,null);
  }
  return index;
}
function selectedCas(value,resolve) {
  const number=(value||'').normalize('NFKC').trim();
  return number&&resolve(number)===number?number:null;
}
function ChemicalRow({row,change,remove,resolve,chemicals,remember,index}) {
  const t=useSupplierText();
  const known=selectedCas(row.cas,resolve);
  const candidate=chemicals.find(record=>record.cas===known);
  return <tr>
    <td data-keep="true" data-label={t('CAS No.')}><ChemicalInput value={row.cas||''} index={index} remember={remember}
      knownNumber={Boolean(known&&row.cas===known)} onChange={cas=>change({...row,cas})}/>
    {row.originalName&&<small className="material-origin">{t('原件名称：')}{row.originalName}</small>}
    {row.fromDraft&&!known&&<small className="material-origin">{t('CAS 待匹配物质库')}</small>}
    </td><td data-keep={known==='/'?'true':undefined} data-label={t('中文物质名称')}>{known==='/'?
      <input aria-label={t('其他成分名称（选填）')} placeholder={t('其他成分名称（选填）')} maxLength={200}
        value={row.name||''} onChange={e=>change({...row,name:e.target.value})}/>:candidate?.name_zh||'—'}</td>
    <td data-label={t('英文物质名称')}>{known==='/'?'—':candidate?.name_en||'—'}</td>
    <td data-keep="true" data-label={t('成分百分比（%）')}><input data-entry={'percent-'+index} aria-label={t('成分百分比')} value={row.percent??''} onChange={e=>change({...row,percent:e.target.value,percentEdited:true})} type="number" min="0" max="100" step="any"/>
      {row.originalContent&&<small className="material-origin">{t('原文')} {row.originalContent==='待核实'?t('待核实'):row.originalContent}</small>}</td>
    <td data-keep={known==='/'?'true':undefined} data-label={t('备注')}>{known==='/'?<label>{mandatory(t('其他成分备注'))}
      <input data-entry={'remark-'+index} value={row.remark||''} required maxLength={500} onChange={e=>change({...row,remark:e.target.value})}/></label>:'—'}</td>
    <td data-keep="true" data-label={t('操作')}><Btn quiet onClick={remove}>移除</Btn></td></tr>;
}
function ReportInputs({kind,current,previous,value,change,children,extra}) {
  const t=useSupplierText();
  const language=React.useContext(SupplierLanguage);
  const fileInput=useRef(null),[error,setError]=useState('');
  const supplemental=kind==='HALOGEN'||kind==='REACH';
  const set=(key,v)=>change({...value,[key]:v,...(key==='file'?{}:{edited:{...value.edited,[key]:true}})});
  const msds=kind==='MSDS';
  const hasFile=Boolean(value.file||value.pending);
  const interpretation=useReportReading(value,current);
  const autoNote=language==='en'?interpretation?.remark_en:interpretation?.remark_text;
  const reasonLabels={no_report_limit:'原件未列可比较的限值',detection_limit:'方法检出限达到或超过报告限值',loq_above_limit:'报告定量限高于限值',unverified_bound:'请核对带比较符读数的上限及适用限值',incomplete_panel:'未取得完整十项结果',unresolved:'读数或单位待核对',
    incomplete_source:'原件内容未完整识别',check_svhc_coverage:'须核对本报告覆盖的 SVHC 清单版本',at_limit:'读数达到或超过原件限值',
    svhc_above_threshold:'SVHC 实测值超过 1000 ppm，需通报核实',partial_assays:'以下项目未取得有效读数，初判仅覆盖已测项目',
    unmatched_above_threshold:'清单外项目超过 1000 ppm，须核实物质身份及通报要求',
    conclusion_conflict:'原件结论与逐项读数判断不一致',manual:'手工填报，尚无自动识别依据'};
  const statuses={pass:'符合报告限值',fail:interpretation?.preliminary?.reasons?.some(r=>r.reason==='svhc_above_threshold')?'SVHC 含量超过通报阈值':'与报告限值不符',conditional:'有条件符合，豁免待核',pending:'待核对'};
  const displayed=key=>value[key]??(!hasFile&&current?.[key]||'');
  const label=key=>hasFile?mandatory(t(key)):t(key);
  return <Group title={reportTitles[kind]}>
    {current&&<p className="hint">{t('已保存原件')} · <a href={'/api/evidence/'+current.id+'?inline=1'} target="_blank" rel="noopener noreferrer">{current.filename}</a></p>}
    {value.pending&&<p className="hint">{t('草稿附件')} · <a href={value.pending.url} target="_blank" rel="noopener noreferrer">{value.pending.filename}</a>
      {' '}<button type="button" className="link" onClick={()=>{
        fileInput.current.value='';change({pendingRemoval:true});
      }}>{t('移除草稿附件')}</button></p>}
    {previous&&<p className="hint">{t('上一发布版（第')} {previous.revision} {t('版） ·')} {msds?previous.filename:previous.number} {t('· 失效日期')} {localMinute(previous.effective_expires||previous.expires)||t('待核实')}</p>}
    <div className="field-list material-report-fields"><div className="material-file"><label>{t('PDF 原件')}
      <SupplierFilePicker data-entry={kind+'-file'} ref={fileInput} accept=".pdf,application/pdf" onChange={e=>{
        const file=e.target.files[0];if(!file)return;
        const issue=pdfIssue(file);
        setError(issue);if(issue){fileInput.current.value='';return;}
        if(supplemental&&Object.keys(value.unknownAssays||{}).length&&
          !window.confirm(t('旧草稿中部分检测值未记录来源。更换原件会清除这些值，并按新报告重新识别。手工改过并已记录的值会保留。继续更换？'))){
          fileInput.current.value='';return;
        }
        set('file',file);
      }}/></label>
      {value.file&&!value.pending&&<small>{t('已选主件 ·')} {value.file.name}</small>}
      {value.file&&!value.pending&&<button type="button" className="quiet" aria-label={t('移除待上传原件')+' · '+t(reportTitles[kind])} onClick={()=>{
        fileInput.current.value='';change({});
      }}>×</button>}</div>
      {!msds&&<Field data-entry={kind+'-number'} label={label('报告编号')} aria-required={hasFile} value={displayed('number')} onChange={v=>set('number',v)}/>}
      <Field data-entry={kind+'-issued'} label={label('生效日期')} aria-required={hasFile} type="date" value={displayed('issued')} onChange={v=>change({...value,issued:v,expires:value.edited?.expires?value.expires:expiryLimit(kind,v),edited:{...value.edited,issued:true}})}/>
      {!msds&&<Field label="检测机构名称" value={displayed('issuer')} maxLength={200} onChange={v=>set('issuer',v)}/>}
      <Field data-entry={kind+'-expires'} label="失效日期" type="date" value={displayed('expires')} onChange={v=>set('expires',v)}/>
      {supplemental&&<Field label="报告结论（按原件）" value={displayed('conclusion')} maxLength={500} onChange={v=>set('conclusion',v)}/>}</div>
    {error&&<ErrorText error={error}/>}
    {reportYears[kind]&&<p className="hint">{kind==='MSDS'?t('有效期最长 5 年。'):t('有效期最长 1 年（签发日起满 1 年减 1 天）。')}</p>}{extra}{children}
    {!msds&&(hasFile||current)&&<div className="report-interpretation">
      {interpretation?.preliminary&&<p><strong>{t('报告初判')}</strong> · {t(statuses[interpretation.preliminary.status]||'待核对')}
        {interpretation.sample&&<> · {t('样品')} {interpretation.sample}</>}</p>}
      {Boolean(interpretation?.preliminary?.reasons?.length)&&<details><summary>{t('查看初判依据')}</summary>
        <ul>{[...new Set(interpretation.preliminary.reasons.map(r=>r.reason))].map(reason=>{
          const rows=interpretation.preliminary.reasons.filter(r=>r.reason===reason);
          const projects=[...new Set(rows.flatMap(r=>r.keys||[r.key]).filter(Boolean))];
          const pages=[...new Set(rows.map(r=>r.page).filter(Boolean))];
          return <li key={reason}>{t(reasonLabels[reason]||'待核对')}{projects.length?' · '+projects.join(', '):''}{pages.length?' · p. '+pages.join(', '):''}</li>;
        })}</ul></details>}
      {autoNote&&<p className="gap-note"><strong>{t('规范核对提示')}</strong> · {autoNote}</p>}
      {interpretation?.spec_check?.status==='unavailable'&&<p className="gap-note">{t('公司规范暂不可用，原件读数已保留。')}</p>}
      {Boolean(interpretation?.additional_readings?.length)&&<details><summary>{t('报告中其他检测项目')} ({interpretation.additional_readings.length})</summary>
        <ul>{interpretation.additional_readings.map((row,i)=><li key={i}>{row.key} {row.cas||''} · {row.raw} {row.source_unit||row.unit} · {t('第')} {row.page} {t('页')}</li>)}</ul></details>}
      <label>{t('报告解读备注（选填）')}<textarea maxLength={2000} rows={2} value={value.supplier_note??(!hasFile&&current?.supplier_reading?.supplier_note||'')}
        onChange={e=>set('supplier_note',e.target.value)}/></label>
    </div>}</Group>;
}
function changedReportFields(kind,record,current) {
  if(record.supplier_note!==undefined&&record.supplier_note.trim()!==(current?.supplier_reading?.supplier_note||'').trim())return true;
  return reportFields(kind).some(key=>{
    const value=record[key]?.trim();
    if(!current) return Boolean(value);
    if(value===undefined) return false;
    if(key==='expires'&&!value&&expiryLimit(kind,current.issued)===current.expires)return false;
    return value!==(current[key]||'').trim();
  });
}

function changedUseNotes(record,current) {
  if(!record.use_notes)return false;
  const original=current?.use_notes||{};
  return [...new Set([...Object.keys(original),...Object.keys(record.use_notes)])]
    .some(key=>(record.use_notes[key]||'').trim()!==(original[key]||'').trim());
}

function changedAssays(kind,record,current) {
  if(!['HALOGEN','REACH'].includes(kind)||!current||record.assays===undefined)return false;
  const original=decode(current.values_json,{});
  const next=record.assays||{};
  const keys=new Set([...Object.keys(original),...Object.keys(next)]);
  return [...keys].some(key=>String(next[key]??'').trim()!==String(original[key]??'').trim());
}

async function readReport(kind,record,values,current,submit,replaceDraft=false) {
  const {file,pending,number,issued,expires,issuer,conclusion}=record;
  if(pending&&!submit)return null;
  if(!file&&!pending) {
    if(submit&&!current&&changedReportFields(kind,record,current)) throw Error('请上传 '+reportTitles[kind]+' 的 PDF 原件。');
    return null;
  }
  if(!issued||kind!=='MSDS'&&!number?.trim()) throw Error('请补全 '+reportTitles[kind]+
    (kind==='MSDS'?' 的生效日期。':' 的报告编号和生效日期。'));
  const cap=expiryLimit(kind,issued);
  if(expires&&(expires<issued||cap&&expires>cap)) throw Error('请核对 '+reportTitles[kind]+' 的有效期。');
  const source=pending?{draft_source_sha:pending.sha}:{staged_pdf:await stagePdf(file)};
  return {kind,...source,issued,expires,values,
    ...(replaceDraft&&current?.id?{replace_evidence_id:current.id}:{}),
    ...(kind==='REACH'&&record.use_notes?{use_notes:record.use_notes}:{}),
    ...(kind!=='MSDS'&&record.reading?{reading:record.reading}:{}),...(kind!=='MSDS'&&record.supplier_note?{supplier_note:record.supplier_note}:{}),
    ...(kind!=='MSDS'?{number:number.trim(),issuer:issuer?.trim()||''}:{}),
    ...(kind==='HALOGEN'||kind==='REACH'?{conclusion:conclusion?.trim()||''}:{}),...(record.sample?{sample:record.sample}:{}),
    ...(record.sample_proof?{sample_proof:record.sample_proof}:{})};
}
function newRequestId() {
  return globalThis.crypto.randomUUID?.()||Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
}
export default function MaterialPacket(props) {
  const {data}=useApp();
  const [generation,nextEditor]=useState(0);
  const detail=props.detail,material=detail?.material;
  const key=JSON.stringify([data.user.role,data.user.name,data.user.supplier,material?.id,
    material?.revision,detail?.draft_token,props.task?.id,generation]);
  return <MaterialPacketForm key={key} {...props} resetEditor={()=>nextEditor(value=>value+1)}/>;
}
function MaterialPacketForm({detail:initialDetail={},task=null,initialReportKind='TEST',resetEditor}) {
  const [savedDetail,setSavedDetail]=useState(null),[savedNotice,setSavedNotice]=useState('');
  const detail=savedDetail||initialDetail;
  const {data,refresh,open}=useApp(),m=detail.material||{};
  const t=useSupplierText();
  const supplierForm=data.user.role==='supplier',automaticCode=!m.id;
  const creating=supplierForm&&!initialDetail.material?.id&&!task;
  const showChecklist=!creating;
  const reportAssistance=['supplier','reviewer'].includes(data.user.role);
  const formId=useId();
  const sections=['基础信息','成分与 MSDS','测试报告'];
  function jump(index) {
    const section=document.getElementById(formId+'-section-'+index);
    section?.scrollIntoView({block:'start'});
    section?.focus({preventScroll:true});
  }
  const reports=detail.reports||[];
  const current=reports.filter(r=>r.revision===m.revision).map(r=>({...r,expires:r.effective_expires||r.expires}));
  const testReport=current.find(r=>r.kind==='TEST');
  const savedDraft=detail.draft_fields||{};
  const originalUnit=String(existingTests(testReport)['Cr6+']??'').endsWith(' µg/cm²')?'µg/cm²':'ppm';
  const [cr6Unit,setCr6Unit]=useState(savedDraft.cr6_unit||originalUnit);
  const archivedTests=()=>{
    const rows=existingTests(testReport);
    if(originalUnit!=='ppm')rows['Cr6+']=String(rows['Cr6+']).split(' ')[0];
    return rows;
  };
  const savedTests=()=>({...archivedTests(),...savedDraft.tests});
  const archivedClaims=()=>Object.fromEntries(Object.entries(testReport?.exemptions||{}).map(([key,c])=>[key,c.code]));
  const savedClaims=()=>savedDraft.claims??archivedClaims();
  function previous(kind, revision) {
    return revision&&revision!==m.revision&&reports.find(r=>r.kind===kind&&r.revision===revision);
  }
  const profile={material:m.id||'',name:m.name||'',class:m.class||'',model:m.model||'',maker:m.maker||'',color:m.color||'',
    supplier:m.supplier||task?.supplier||data.user.supplier||''};
  const [basics,setBasics]=useState(profile),[rawChange,setRawChange]=useState(savedDraft.raw_material_change===true);
  const locked=m.revision>1&&!rawChange;
  function savedComponents() {
    if(Array.isArray(savedDraft.components)) {
      const sha=detail.draft_files?.MSDS?.sha||current.find(report=>report.kind==='MSDS')?.sha;
      return savedDraft.components.length?savedDraft.components.map(row=>restoreMsdsComponent(row,sha,newRequestId())):[{}];
    }
    const rows=(detail.composition||[]).filter(r=>r.revision===m.revision);
    return rows.length?rows.map(r=>({...r,name:r.cas==='/'?(r.other_name||''):r.name,percent:percentFromPpm(r.ppm),_key:newRequestId()})):[{}];
  }
  const [components,setComponents]=useState(savedComponents);
  const [tests,setTests]=useState(savedTests);
  const [claims,setClaims]=useState(savedClaims);
  const manualClaims=useRef(new Set(Object.keys(savedClaims())));
  const detectedClaims=useRef({});
  const [claimDetails,setClaimDetails]=useState(()=>supplierForm?{}:savedDraft.claim_details||Object.fromEntries(
    Object.entries(testReport?.exemptions||{}).filter(([,c])=>c.basis_sha).map(([key,c])=>[key,
      {basis:{sha:c.basis_sha,filename:c.basis_filename},expires:c.expires,rationale:c.rationale,
        customer:c.customer,customer_acceptance:c.customer_acceptance}])));
  const [correctionNote,setCorrectionNote]=useState(savedDraft.correction_note??detail.rectification?.correction_note??''),[fileChanges,setFileChanges]=useState([]);
  const [checkingForm,setCheckingForm]=useState(false),formRef=useRef(null);
  const savedEdited=()=>new Set(savedDraft.edited_tests??Object.keys(savedDraft.tests||{}));
  const editedTests=useRef(savedEdited());
  const bulkNd=useRef(new Set(savedDraft.bulk_nd||[]));
  const [policy,setPolicy]=useState(null),[policyError,setPolicyError]=useState('');
  useEffect(()=>{
    const abort=new AbortController();
    setPolicyError('');
    const query=new URLSearchParams({category:basics.class,scope:'exemptions'});
    api('/api/material-policy?'+query,undefined,abort.signal)
      .then(v=>{if(!abort.signal.aborted)setPolicy({...v,category:basics.class});})
      .catch(e=>{if(!abort.signal.aborted){setPolicy(null);setPolicyError(e.message);}});
    return ()=>abort.abort();
  },[basics.class]);
  function pendingFile(material,kind,file) {
    return file&&{...file,material,url:'/api/material-draft-file?'+new URLSearchParams({material,kind,sha:file.sha})};
  }
  function savedProof(kind) {
    const saved=savedDraft.reports?.[kind]||{};
    const pending=pendingFile(m.id,kind,detail.draft_files?.[kind]);
    const existingReport=current.find(r=>r.kind===kind);
    const savedAssays=savedDraft.supplemental_values?.[kind];
    const assays=savedAssays!==undefined?savedAssays:
      (supplierForm&&m.state==='DRAFT'&&existingReport&&['HALOGEN','REACH'].includes(kind)?decode(existingReport.values_json,{}):undefined);
    const markers=savedDraft.supplemental_origins?.[kind];
    const editedAssays={},unknownAssays={},autoAssays={};
    for(const [key,origin] of Object.entries(markers||{}))if(origin==='manual')editedAssays[key]=true;
    for(const [key,value] of Object.entries(assays||{})){
      if(!markers||markers[key]==='unknown')unknownAssays[key]=true;
      else if(!editedAssays[key])autoAssays[key]=value;
    }
    const edited=Object.fromEntries(Object.keys(saved).map(key=>[key,true]));
    // A staged PDF may have been saved before its first reading completed.
    if(kind==='MSDS'&&pending)for(const key of ['issued','expires'])if(!saved[key])delete edited[key];
    return {...saved,assays,editedAssays,unknownAssays,autoAssays,pending,checking:Boolean(pending)&&data.user.role==='supplier',edited};
  }
  const [proof,setProof]=useState(()=>Object.fromEntries(['TEST','MSDS','HALOGEN','REACH'].map(kind=>[kind,savedProof(kind)]))),
    [error,showError]=useState(''),[saving,setSaving]=useState('');
  const rohsReading=useReportReading(proof.TEST,testReport);
  const blankTestKeys=rohsItems.map(([key])=>key).filter(key=>!String(tests[key]??'').trim());
  const confirmedNdKeys=(rohsReading?.readings||[]).filter(row=>!row.issue&&row.value==='ND'&&blankTestKeys.includes(row.key)).map(row=>row.key);
  useEffect(()=>{
    if(!supplierForm||!(proof.TEST.file||proof.TEST.pending)||policy?.category!==basics.class)return;
    const next={};
    for(const claim of rohsReading?.spec_check?.hits||[]){
      if(claim.type!=='exemption'||!claim.substance||manualClaims.current.has(claim.substance))continue;
      if(!claim.sample&&(rohsReading.available_samples?.length||0)>1)continue;
      const match=policy.clauses.find(c=>c.active&&!c.reason&&c.substance===claim.substance&&c.code===claim.key);
      if(match)next[claim.substance]=next[claim.substance]===undefined||next[claim.substance]===match.code?match.code:null;
    }
    const prior=detectedClaims.current;
    detectedClaims.current=next;
    setClaims(current=>{
      const updated={...current};
      for(const [key,code] of Object.entries(prior))if(!manualClaims.current.has(key)&&updated[key]===code)delete updated[key];
      for(const [key,code] of Object.entries(next))if(code&&!updated[key])updated[key]=code;
      return updated;
    });
  },[rohsReading,policy,basics.class,proof.TEST.file,proof.TEST.pending,supplierForm]);
  const busy=Boolean(saving),inFlight=useRef(false),active=useRef(true);
  useEffect(()=>{active.current=true;return ()=>{active.current=false;};},[]);
  const modelQueue=useRef(Promise.resolve());
  const effectiveReportKind=initialReportKind!=='TEST'?initialReportKind:(m.renewal_report_kind||'TEST');
  const [reportKind,setReportKind]=useState(effectiveReportKind);
  const reachRef=useRef(null);
  const errorRef=useRef(null);
  useEffect(()=>{if(error)errorRef.current?.scrollIntoView({block:'nearest'});},[error]);
  const [lookups,setLookups]=useState({});
  const scratchKey=supplierForm?null:JSON.stringify([data.user.name,data.user.supplier||'',m.id||'',m.revision||0,task?.id||0,detail.draft_token||'']);
  const snapshot=useMemo(()=>({cr6Unit,basics,rawChange,components,tests,claims,claimDetails,proof,fileChanges,correctionNote,lookups,
    editedTests:[...editedTests.current],bulkNd:[...bulkNd.current]}),[cr6Unit,basics,rawChange,components,tests,claims,claimDetails,proof,fileChanges,correctionNote,lookups]);
  const scratch=useAutoDraft(scratchKey,snapshot,s=>{
    setCr6Unit(s.cr6Unit||originalUnit);setBasics(s.basics);setRawChange(s.rawChange);setComponents(s.components);setTests(s.tests);setClaims(s.claims);
    setClaimDetails(s.claimDetails);setLookups(s.lookups);setFileChanges(s.fileChanges);setCorrectionNote(s.correctionNote);
    editedTests.current=new Set(s.editedTests||[]);
    bulkNd.current=new Set(s.bulkNd||[]);
    setProof(Object.fromEntries(Object.entries(s.proof).map(([k,r])=>[k,{...r,checking:Boolean(r.file||r.pending),analyzing:false}])));
  });
  const remember=useMemo(()=>records=>setLookups(previous=>({...previous,...Object.fromEntries(records.map(c=>[c.cas,c]))})),[]);
  const chemicals=useMemo(()=>[...new Map([...data.chemicals,...(detail.composition||[]).filter(r=>r.cas!=='/').map(r=>({...r,name:r.name||r.cas})),...Object.values(lookups).filter(c=>c.cas!=='/')].map(c=>[c.cas,c])).values()],[data.chemicals,detail.composition,lookups]);
  const resolve=useMemo(()=>{const index=chemicalIndex(chemicals);return text=>text.trim()==='/'?'/':index.get(text.trim().toLowerCase());},[chemicals]);
  const savedAutoTests=()=>Object.fromEntries(Object.entries(savedDraft.tests||{}).filter(([key])=>!editedTests.current.has(key)&&!bulkNd.current.has(key)));
  const autoTests=useRef(savedAutoTests());
  function applyMsds(result,part,options){
    if(options?.restoreOnly) {
      setComponents(previous=>mergeMsdsComponents(previous,result,part,true,resolve,newRequestId,options));
      return;
    }
    setProof(prev=>({...prev,MSDS:{...prev.MSDS,part:part||undefined}}));
    const resumed=proof.MSDS.pending&&(proof.MSDS.part||'')===(part||'');
    remember(result.chemicals||[]);
    setComponents(previous=>mergeMsdsComponents(previous,result,part,resumed,resolve,newRequestId));
  }
  function applyRohs(result,sample){
    // A bulk entry applies to the current sample only. Subsequent original readings take precedence.
    if(sample===null||proof.TEST.sample&&proof.TEST.sample!==sample)bulkNd.current.clear();
    const fromDraft=Object.fromEntries(rohsItems.filter(([key])=>!editedTests.current.has(key)).map(([key])=>[key,'']));
    const resumed=proof.TEST.pending&&(proof.TEST.sample||'')===sample;
    if(resumed)Object.assign(fromDraft,autoTests.current);
    let unit=resumed?cr6Unit:'ppm';
    for(const row of result.records) {
      if((row.sample||'')!==sample||editedTests.current.has(row.key))continue;
      if(resumed&&!row.issue&&!row.qualified_for_review&&row.value!=null&&autoTests.current[row.key]!=null&&autoTests.current[row.key]!=='')continue;
      const readable=!row.issue&&!row.qualified_for_review&&row.value!=null;
      fromDraft[row.key]=readable?(row.key==='Cr6+'&&row.value==='Negative'?'ND':row.value):'';
      if(readable||row.qualified_for_review)bulkNd.current.delete(row.key);
      if(row.key==='Cr6+'&&fromDraft[row.key]!==''){
        const area=/^[μu]g\/cm\^?2$/i.test(String(row.unit||'').normalize('NFKC').replace(/\s/g,''));
        unit=area?'µg/cm²':'ppm';
      }
    }
    if(!editedTests.current.has('Cr6+'))setCr6Unit(unit);
    autoTests.current=fromDraft;
    setTests(previous=>{
      const next={...previous};
      for(const [key,value] of Object.entries(fromDraft)) {
        if(!editedTests.current.has(key)&&!bulkNd.current.has(key))next[key]=value;
      }
      return next;
    });
    const sampleProof=result.sample_proofs?.[sample]||(sample===result.selected_sample?result.selected_sample_proof:undefined);
    setProof(prev=>({...prev,TEST:{...prev.TEST,sample:sample||undefined,
      reading:sample===null?undefined:result.interpretations?.[sample||'']??(resumed?prev.TEST.reading:undefined),
      sample_proof:sampleProof||(sample===prev.TEST.sample?prev.TEST.sample_proof:undefined)}}));
  }
  function metadataFilled(kind) {
    const report=proof[kind];
    return Object.entries(report.autoFields||{}).filter(([key,value])=>key!=='expires'&&!report.edited?.[key]&&report[key]===value).length;
  }
  function changeProof(kind,value){
    const old=proof[kind];
    if(value.file!==old.file||value.pending!==old.pending){
      if(!value.file&&old.file&&!value.pendingRemoval&&(detail.draft_files?.[kind]||currentFor(kind)))value=savedProof(kind);
      if(value.pendingRemoval&&!value.file)value={pendingRemoval:true};
      if(value.file&&(old.file||old.pending))value={file:value.file};
      if(value.file)value={...value,reading:undefined,supplier_note:undefined,pending:undefined,pendingRemoval:false};
      for(const key of Object.keys(value.autoFields||{})){
        if(!value.edited?.[key]&&value[key]===value.autoFields[key])value={...value,[key]:''};
      }
      value={...value,autoFields:{}};
      value={...value,analyzing:false,checking:reportAssistance&&Boolean(value.file||value.pending)};
      if(kind==='HALOGEN'||kind==='REACH'){
        if(value.file){
          const replacing=Boolean(old.file||old.pending);
          if(kind==='REACH'&&(replacing||currentFor(kind)))value={...value,use_notes:undefined};
          const editedAssays={...old.editedAssays};
          if(replacing)for(const key of Object.keys(old.bulkAssays||{}))delete editedAssays[key];
          const manual=Object.fromEntries(Object.entries(old.assays||{}).filter(([key])=>editedAssays[key]));
          value={...value,assays:manual,editedAssays,bulkAssays:replacing?{}:old.bulkAssays,unknownAssays:{},autoAssays:{}};
        }else if(!value.pending)value={...value,assays:undefined,editedAssays:{},bulkAssays:{},autoAssays:{}};
      }
      if(kind==='TEST'){
        if(value.pendingRemoval){
          setCr6Unit(originalUnit);setTests(archivedTests());
          setClaims(archivedClaims());editedTests.current.clear();bulkNd.current.clear();autoTests.current={};
        }else if(!value.file){
          setCr6Unit(savedDraft.cr6_unit||originalUnit);setTests(savedTests());
          setClaims(savedClaims());
          editedTests.current=savedEdited();
          bulkNd.current=new Set(savedDraft.bulk_nd||[]);
          autoTests.current=savedAutoTests();
        }else{
          if(old.file||old.pending||testReport)bulkNd.current.clear();
          setTests(previous=>Object.fromEntries(rohsItems.map(([key])=>[key,editedTests.current.has(key)||bulkNd.current.has(key)?previous[key]:''])));
          if(!editedTests.current.has('Cr6+'))setCr6Unit('ppm');
          if(old.file||old.pending||testReport){setClaims({});manualClaims.current.clear();detectedClaims.current={};}
          autoTests.current={};
        }
        if(!value.pending)value={...value,sample:undefined,sample_proof:undefined,sampleCount:0};
      }else if(kind==='MSDS'){
        const restored=!value.file&&!value.pendingRemoval&&(value.pending||currentFor(kind))?savedComponents():[];
        setComponents(prev=>changeMsdsSource(prev,restored,resolve));
      }
    }
    setProof(prev=>({...prev,[kind]:value}));
  }
  function applyAssays(kind,result) {
    setProof(previous=>{
      const state=previous[kind], assays={...state.assays}, automatic={};
      const edited={...state.editedAssays},bulk={...state.bulkAssays};
      for(const [key,value] of Object.entries(state.autoAssays||{})){
        if(!state.editedAssays?.[key] && assays[key]===value)delete assays[key];
      }
      for(const row of result.records||[]){
        if(result.supplemental_ambiguous || row.issue || row.qualified_for_review || row.value==null)continue;
        // A reading that arrives after a bulk fill takes precedence over its ND placeholder.
        if(!bulk[row.key]&&(edited[row.key]||String(assays[row.key]??'').trim()))continue;
        delete bulk[row.key];delete edited[row.key];
        automatic[row.key]=String(row.value);
        assays[row.key]=automatic[row.key];
      }
      const envelopes=Object.values(result.interpretations||{});
      return {...previous,[kind]:{...state,assays,editedAssays:edited,bulkAssays:bulk,autoAssays:automatic,reading:envelopes.length===1?envelopes[0]:undefined}};
    });
  }
  function editAssays(kind,values,fillBlanks=false) {
    setProof(previous=>{
      const state=previous[kind], edited={...state.editedAssays},automatic={...state.autoAssays},unknown={...state.unknownAssays};
      const assays={...state.assays},bulk={...state.bulkAssays};
      for(const key of Object.keys(values)){
        if(fillBlanks&&String(assays[key]??'').trim())continue;
        if(String(values[key]??'')===String(assays[key]??''))continue;
        assays[key]=values[key];edited[key]=true;delete automatic[key];delete unknown[key];
        if(fillBlanks)bulk[key]=true;else delete bulk[key];
      }
      return {...previous,[kind]:{...state,assays,editedAssays:edited,bulkAssays:bulk,autoAssays:automatic,unknownAssays:unknown}};
    });
  }
  function editNote(key,text) {
    setProof(previous=>{
      const state=previous.REACH;
      const use_notes={...(state.use_notes??(!state.file&&!state.pending?currentFor('REACH')?.use_notes:{}))};
      if(text)use_notes[key]=text;
      else delete use_notes[key];
      return {...previous,REACH:{...state,use_notes}};
    });
  }
  function applyFields(kind,fields,confirmedMsdsDate=false) {
    setProof(previous=>{
      const next={...previous[kind]},autoFields={...next.autoFields};
      if(kind==='MSDS'&&confirmedMsdsDate&&!next.issued){
        next.issued=fields.issued.value;
        next.edited={...next.edited,issued:true};
      }
      for(const key of reportFields(kind))if(key!=='expires'&&!next[key]&&!next.edited?.[key]&&fields[key]?.value){
        next[key]=fields[key].value;
        autoFields[key]=next[key];
      }
      if(next.issued&&!next.edited?.expires) {
        const cap=expiryLimit(kind,next.issued);
        const printed=fields.expires?.value;
        const dates=[cap,printed,next.expires].filter(date=>/^\d{4}-\d{2}-\d{2}$/.test(date||''));
        if(dates.length)next.expires=autoFields.expires=dates.sort()[0];
      }
      return {...previous,[kind]:{...next,autoFields}};
    });
  }
  function reportWorking(kind,analyzing) {
    setProof(prev=>({...prev,[kind]:{...prev[kind],analyzing}}));
  }
  function queueModel(read) {
    const queued=modelQueue.current.then(read);
    modelQueue.current=queued.catch(()=>{});
    return queued;
  }
  const requestIds=useMemo(()=>({draft:newRequestId(),submit:newRequestId()}),[snapshot,detail.draft_token,m.id]);
  const total=components.reduce((sum,c)=>sum+(Number(c.percent)||0),0);
  const exactSummary=useMemo(()=>exactPercentSummary(components),[components]);
  const totalMatches100=exactSummary?exactSummary.equals100:Math.abs(total-100)<=1e-9;
  const totalDisplay=exactSummary?exactSummary.totalText:String(Number(total.toPrecision(12)));
  const totalGapText=exactSummary?exactSummary.gapText:String(Number(Math.abs(100-total).toPrecision(10)));
  const totalOver=exactSummary?exactSummary.over:total>100;
  const currentFor=kind=>current.find(report=>report.kind===kind);
  const returned=Boolean(m.returned||detail.rectification&&!detail.rectification.resubmitted);
  const returnReason=supplierForm&&m.returned&&(
    detail.review_events?.slice().reverse().find(event=>event.action==='审核退回'&&(event.revision==null||event.revision===m.revision))?.note
    ||m.review_note||detail.rectification?.checklist?.join('\n'));
  const issues=[];
  const issue=(section,key,text,kind=null)=>issues.push({section,key,text,kind});
  const basicLabels={material:terms.materialCode,name:terms.materialName,class:terms.materialCategory,model:terms.materialModel,maker:terms.materialSupplier,supplier:terms.reportingSupplier};
  for(const [key,title] of Object.entries(basicLabels))if(!basics[key]?.trim()&&!(automaticCode&&key==='material'))
    issue(0,key,key==='class'?'请选择材料类别':'请填写'+title);
  const firstCasRow=new Map(),duplicateKeys=new Set();
  components.forEach((r,i)=>{
    const cas=selectedCas(r.cas,resolve);
    const raw=(r.cas||'').normalize('NFKC').trim();
    const number=cas||(/^\d{2,7}-\d{2}-\d$/.test(raw)?raw:null);
    if(number&&firstCasRow.has(number)){
      duplicateKeys.add('cas-'+i);
      issue(1,'cas-'+i,'第 '+(i+1)+' 行 CAS 号 '+number+' 与第 '+firstCasRow.get(number)+' 行重复，请合并两行或更正 CAS 号。');
    }else{
      if(!cas)issue(1,'cas-'+i,'第 '+(i+1)+' 行须选择字典中的 CAS 号');
      if(number&&number!=='/')firstCasRow.set(number,i+1);
    }
    if(r.percent==null||r.percent===''||!Number.isFinite(Number(r.percent))||Number(r.percent)<0||Number(r.percent)>100)
      issue(1,'percent-'+i,'第 '+(i+1)+' 行须填写 0 至 100 的百分比');
    if(cas==='/'&&!r.remark?.trim())issue(1,'remark-'+i,'第 '+(i+1)+' 行须填写其他成分备注');
  });
  if(!totalMatches100)issue(1,'total','成分合计须为 100%，'+(totalOver?'超出 ':'还差 ')+totalGapText+'%');
  const fileHistory=(detail.additional_files||[]).filter(r=>r.revision===m.revision);
  const reportPresent=kind=>Boolean(proof[kind].file||proof[kind].pending||currentFor(kind));
  for(const kind of ['MSDS',...reportKinds]){
    const rec=proof[kind],src=rec.file||rec.pending,existing=currentFor(kind),section=kind==='MSDS'?1:2;
    const add=(key,text)=>issue(section,kind+'-'+key,reportTitles[kind]+' · '+text,kind);
    const renewalRequired=m.revision>1&&effectiveReportKind===kind&&['REACH','HALOGEN'].includes(kind);
    if(!reportPresent(kind)){
      if(['MSDS','TEST'].includes(kind)||renewalRequired||changedReportFields(kind,rec,existing)||
        Object.values(rec.assays||{}).some(v=>String(v).trim())||changedUseNotes(rec,existing)||currentSupplements(kind,fileHistory,fileChanges).length)add('file','请上传主件');
      continue;
    }
    if(rec.checking||rec.analyzing)add('file','正在识别报告，请稍候');
    const issued=(rec.issued??(!src&&existing?.issued))||'';
    const expires=(rec.expires??(!src&&existing?.expires))||expiryLimit(kind,issued);
    if(kind!=='MSDS'&&!(rec.number??(!src&&existing?.number)))add('number','请填写报告编号');
    if(!issued||issued>data.today||src&&existing&&m.state!=='DRAFT'&&issued<existing.issued)add('issued','请核对生效日期');
    if(expires&&(expires<issued||expires<data.today||reportYears[kind]&&expires>expiryLimit(kind,issued)))add('expires','报告已过期或期限无效');
    if(kind==='TEST'&&src&&rec.sampleCount>1&&!rec.sample)add('file','请选择本次申报的 RoHS 样品列');
    if(kind==='REACH'&&supplierForm){
      const values=(src||m.state==='DRAFT')&&rec.assays!==undefined?rec.assays:decode(existing?.values_json,{});
      const notes=rec.use_notes??(src?{}:existing?.use_notes);
      for(const {key,field} of svhcNoteIssues(values,notes)){
        add(field+'-'+key,key+(field==='note'?' 超过 0.1%，请说明具体用途及超出原因':' 已填备注，请补充检测结果'));
      }
    }
  }
  for(const [key,label] of rohsItems){
    try{rohsValues({[key]:tests[key]},false);if(reportPresent('TEST')&&!String(tests[key]??'').trim())throw Error();}
    catch{issue(2,'test-'+key,key==='Cr6+'?'六价铬可填 ND、Negative、NA 或有效数值。':label+'（'+key+'）请填写 ND、NA 或有效读数','TEST');}
    if(!claims[key])continue;
    const c=policy?.category===basics.class&&policy.clauses.find(c=>c.substance===key&&c.code===claims[key]),d=claimDetails[key]||{};
    if(!c||!c.active||c.reason)issue(2,'claim-'+key,key+' '+(c?.reason||'条款暂不可选')+'，请重新选择。','TEST');
    if(supplierForm)continue;
    const claimIssue=(field,text)=>issue(2,'claim-'+field+'-'+key,key+' · '+text,'TEST');
    if(!d.rationale?.trim())claimIssue('rationale','请填写豁免适用性说明');
    if(!d.customer?.trim())claimIssue('customer','请填写豁免适用客户');
    if(!d.expires||d.expires<data.today||c?.expires&&d.expires>c.expires)claimIssue('expires','请核对豁免依据有效期');
    if(!(d.file||d.basis))claimIssue('basis','请上传豁免依据 PDF');
  }
  if(returned&&!correctionNote.trim())issue(0,'correction','请填写本次整改说明');
  function goToIssue(item) {
    if(item.kind&&item.kind!=='MSDS')setReportKind(item.kind);
    if(item.key.startsWith('REACH-note-')||item.key.startsWith('REACH-result-')){
      const [,field,...parts]=item.key.split('-');
      reachRef.current?.locate(parts.join('-'),field);
      return;
    }
    requestAnimationFrame(()=>{
      const field=formRef.current?.querySelector('[data-entry="'+item.key+'"]');
      if(field){field.scrollIntoView({block:'center'});field.focus({preventScroll:true});}
      else jump(item.section);
    });
  }
  const issueKey=JSON.stringify(issues.map(({key,text})=>({key,text:t(text)})));
  useEffect(()=>{
    const root=formRef.current;
    if(!root||!checkingForm)return;
    const touched=new Map();
    for(const item of JSON.parse(issueKey)){
      // REACH rows move across search results and pages. Their errors are rendered by the table.
      if(item.key.startsWith('REACH-note-')||item.key.startsWith('REACH-result-'))continue;
      const field=root.querySelector('[data-entry="'+item.key+'"]');
      if(!field)continue;
      if(touched.has(field)){touched.get(field).note.append(' '+item.text);continue;}
      const describedBy=field.getAttribute('aria-describedby');
      field.setAttribute('aria-invalid','true');const note=document.createElement('small');
      note.className='field-error';note.textContent=item.text;note.id=formId+'-error-'+item.key;
      field.setAttribute('aria-describedby',[describedBy,note.id].filter(Boolean).join(' '));
      field.after(note);touched.set(field,{note,describedBy});
    }
    return ()=>{for(const [field,{note,describedBy}] of touched){
      note.remove();field.removeAttribute('aria-invalid');
      if(describedBy)field.setAttribute('aria-describedby',describedBy);else field.removeAttribute('aria-describedby');
    }};
  },[checkingForm,issueKey,formId]);
  function extras(kind) {return <AdditionalFiles {...{kind,history:fileHistory,changes:fileChanges,update:setFileChanges,id:newRequestId}}/>;}
  function append(rows){
    setComponents(prev=>[...prev.filter(r=>r.cas||String(r.percent??'')!==''||r.remark),...rows.map(r=>({...r,_key:newRequestId()}))]);
  }
  async function save(submit) {
    if(inFlight.current||!scratch.loaded)return;
    inFlight.current=true;setSaving(submit?'submit':'draft');showError('');setSavedNotice('');
    try {
      if(submit){
        setCheckingForm(true);
        if(issues.length){
          requestAnimationFrame(()=>formRef.current?.querySelector('.material-checklist')?.focus());
          return;
        }
      }
      if((submit||data.user.role!=='supplier')&&Object.values(proof).some(report=>report.checking||report.analyzing))
        throw Error(submit?'正在识别报告，请稍候再提交。':'正在识别报告，请稍候再保存。');
      const testSource=Boolean(proof.TEST.file||proof.TEST.pending);
      const missingSample=testSource&&proof.TEST.sampleCount>1&&!proof.TEST.sample;
      if(submit&&missingSample)throw Error('请先选择本次申报的 RoHS 样品列。');
      const fields=Object.fromEntries(Object.entries(basics).map(([k,v])=>[k,v.trim()]));
      const draftComponents=components.map(r=>({cas:r.cas||'',percent:String(r.percent??''),remark:r.remark||'',
        ...(resolve(r.cas||'')==='/'&&r.name?.trim()?{name:r.name.trim()}:{}),
        original_content:r.originalContent||'',...(r.originalName?{original_name:r.originalName}:{}),
        ...(r.originalSha?{original_sha:r.originalSha}:{}),...(r.fromDraft?{from_draft:true}:{})}))
        .filter(({cas,percent,remark,original_content})=>[cas,percent,remark,original_content].some(value=>value.trim()));
      // The editable draft retains all rows. Only unambiguous rows can populate the normalized composition.
      const rawOnly=!submit&&supplierForm&&(duplicateKeys.size>0||total>100);
      const parts=rawOnly?[]:draftComponents.flatMap(row=>{
        const cas=selectedCas(row.cas,resolve),percent=row.percent.trim(),remark=cas==='/'?row.remark.trim():'';
        if(!submit&&(!cas||!percent||cas==='/'&&!remark||supplierForm&&(!Number.isFinite(Number(percent))||Number(percent)<0||Number(percent)>100)))return [];
        if(!cas) throw Error('请从字典选择成分的 CAS 号。');
        if(!percent||!Number.isFinite(Number(percent))||Number(percent)<0||Number(percent)>100) throw Error('每项成分百分比应在 0 至 100 之间。');
        if(cas==='/'&&!remark) throw Error('CAS 号为 / 时，请填写其他成分备注。');
        return [{cas,percent,remark,...(cas==='/'&&row.name?{name:row.name}:{})}];
      });
      if(submit&&!totalMatches100) throw Error('材料成分合计须等于 100%。');
      const values=rohsValues(tests,submit&&testSource);
      if(cr6Unit!=='ppm'&&values['Cr6+']!==undefined)values['Cr6+']=String(values['Cr6+'])+' µg/cm²';
      const attachments=[];
      for(const kind of [...reportKinds,'MSDS']) {
        const record=proof[kind],current=currentFor(kind);
        if(!submit&&record.file&&!record.pending&&data.user.role==='supplier') {
          attachments.push({upload:{kind,staged_pdf:await stagePdf(record.file)}});continue;
        }
        const savedReport=submit&&current&&!record.file&&!record.pending;
        const noteChange=savedReport&&kind==='REACH'&&changedUseNotes(record,current)?{use_notes:record.use_notes}:null;
        const assayChange=savedReport&&['HALOGEN','REACH'].includes(kind)&&changedAssays(kind,record,current)?{values:record.assays||{}}:null;
        if(savedReport&&changedReportFields(kind,record,current)) {
          if(data.user.role!=='supplier'||m.state!=='DRAFT'||!current.sha) {
            throw Error(reportTitles[kind]+' 的原件已进入审核记录。更新报告信息时请上传对应原件。');
          }
          const correction=Object.fromEntries(reportFields(kind).map(key=>[key,(record[key]??current[key]??'').trim()]));
          attachments.push({correction:{kind,evidence_id:current.id,source_sha:current.sha,...correction,...noteChange,...assayChange,
            ...(record.supplier_note!==undefined?{supplier_note:record.supplier_note}:{})}});continue;
        }
        if(noteChange||assayChange) {
          attachments.push({correction:{kind,evidence_id:current.id,source_sha:current.sha,...noteChange,...assayChange}});continue;
        }
        attachments.push({document:await readReport(kind,record,kind==='TEST'?values:record.assays||{},current,submit,m.state==='DRAFT')});
      }
      const documents=attachments.map(entry=>entry.document),uploads=attachments.flatMap(entry=>entry.upload?[entry.upload]:[]);
      const corrections=attachments.flatMap(entry=>entry.correction?[entry.correction]:[]);
      const removals=Object.keys(proof).filter(kind=>proof[kind].pendingRemoval);
      const selected=Object.fromEntries(Object.entries(claims).filter(([k,v])=>v&&Object.prototype.hasOwnProperty.call(values,k)));
      const details={};
      if(!supplierForm){
        for(const key of Object.keys(submit?selected:Object.fromEntries(Object.entries(claims).filter(([,v])=>v)))){
          const {file,...rest}=claimDetails[key]||{};
          details[key]={customer_acceptance:'待确认',...rest,...(file?{basis:await stagePdf(file)}:{})};
        }
      }
      const attachmentChanges=[];
      for(const c of fileChanges)attachmentChanges.push({...c,...(c.file?{file:await stagePdf(c.file)}:{})});
      if(documents[0])Object.assign(documents[0],{exemptions:selected,...(!supplierForm&&{claim_details:details})});
      const prior=Object.entries(existingTests(testReport));
      const previousClaims=Object.entries(testReport?.exemptions||{});
      let rohsCorrection,claimUpdate;
      const readingsChanged=Object.keys(values).length!==prior.length||prior.some(([k,v])=>values[k]!==v);
      const clausesChanged=previousClaims.length!==Object.keys(selected).length||previousClaims.some(([k,v])=>selected[k]!==v.code);
      const basisChanged=!supplierForm&&previousClaims.some(([k,v])=>details[k]&&(details[k].rationale!==v.rationale||
        details[k].expires!==v.expires||details[k].customer!==v.customer||
        details[k].customer_acceptance!==v.customer_acceptance||details[k].basis?.sha!==v.basis_sha));
      if(submit&&testReport&&!documents[0]&&!readingsChanged&&!clausesChanged&&basisChanged){
        claimUpdate={evidence_id:testReport.id,source_sha:testReport.sha,details};
      }else if(submit&&testReport&&!documents[0]&&(readingsChanged||clausesChanged)){
        if(!supplierForm||m.state!=='DRAFT'||!testReport.sha) {
          throw Error('请使用新的 RoHS 报告原件，或发起新修订后更正检测结果及豁免条款。');
        }
        rohsCorrection={evidence_id:testReport.id,source_sha:testReport.sha,values,exemptions:selected,...(!supplierForm&&{claim_details:details})};
      }
      if(!active.current)return;
      const payload={...fields,request_id:requestIds[submit?'submit':'draft'],
        ...(creating&&!submit?{continue_editing:true}:{}),
        components:parts,reports:documents.filter(Boolean),raw_material_change:rawChange,file_changes:attachmentChanges,
        ...(detail.draft_token?{draft_token:detail.draft_token}:{}),
        ...(returned?{correction_note:correctionNote.trim()}:{}),
        ...(uploads.length?{draft_uploads:uploads}:{}),...(removals.length?{draft_remove_files:removals}:{}),
        ...(rohsCorrection?{rohs_correction:rohsCorrection}:{}),
        ...(claimUpdate?{claim_update:claimUpdate}:{}),
        ...(corrections.length?{report_corrections:corrections}:{}),
        ...(!submit?{draft_fields:{
          cr6_unit:cr6Unit,components:draftComponents,
          supplemental_values:Object.fromEntries(['REACH','HALOGEN'].map(k=>[k,proof[k].assays||{}])),
          supplemental_origins:Object.fromEntries(['REACH','HALOGEN'].map(kind=>[kind,{
            ...Object.fromEntries(Object.keys(proof[kind].unknownAssays||{}).map(key=>[key,'unknown'])),
            ...Object.fromEntries(Object.keys(proof[kind].editedAssays||{}).map(key=>[key,'manual']))}])),
          tests:Object.fromEntries(Object.entries(tests).filter(([key])=>testSource||editedTests.current.has(key)||bulkNd.current.has(key))),
          ...(bulkNd.current.size?{bulk_nd:[...bulkNd.current]}:{}),
          edited_tests:[...editedTests.current],raw_material_change:rawChange,...(!supplierForm&&{claim_details:details}),correction_note:correctionNote,
          claims:Object.fromEntries(Object.entries(claims).filter(([,value])=>value)),
          reports:Object.fromEntries(Object.entries(proof).map(([kind,record])=>[kind,
            Object.fromEntries([...reportFields(kind),'supplier_note','reading',...(kind==='TEST'?['sample','sample_proof']:kind==='MSDS'?['part']:kind==='REACH'?['use_notes']:[])].filter(key=>record[key]!==undefined).map(key=>[key,record[key]]))])),
        }}:{}),
        ...(m.revision?{revision:m.revision}:{}),submit};
      const saved=await api('/api/action/material_packet',payload);
      if(creating&&!submit&&active.current) {
        const {material,revision,draft_token,draft_files,additional_files}=saved;
        setSavedDetail({...detail,material:{...fields,id:material,revision,state:'DRAFT'},
          draft_token,draft_files,draft_fields:payload.draft_fields,additional_files:additional_files||detail.additional_files});
        setBasics(prev=>({...prev,material}));
        setFileChanges([]);
        // Keep in-flight recognition bound to the same local File. Reuse the saved PDF on later writes.
        setProof(prev=>Object.fromEntries(Object.entries(prev).map(([kind,record])=>[kind,{
          ...record,pending:pendingFile(material,kind,draft_files?.[kind]),pendingRemoval:false,
        }])));
        setSavedNotice(material);
        await refresh();
        return;
      }
      await scratch.clear();
      if(!active.current)return;
      await refresh();
      if(!active.current)return;
      const draftIssues=!submit&&supplierForm?issues.filter(item=>!item.text.endsWith('正在识别报告，请稍候')):[];
      const important=item=>item.key==='class'||duplicateKeys.has(item.key);
      if(task)open('task',{task});else open('material',{material:saved.material||fields.material,notice:submit?'已提交审核':'草稿已保存。',
        draftIssues:[...draftIssues.filter(important),...draftIssues.filter(item=>!important(item))].map(item=>item.text)});
      if(creating)resetEditor();
    }catch(e){if(active.current)showError(e.message);}finally{
      inFlight.current=false;if(active.current)setSaving('');
    }
  }
  function toggleChange(checked) {setRawChange(checked);if(!checked)setBasics(profile);}
  const waitingMessage=!scratch.loaded?t('正在读取草稿，请稍候。'):busy?t(saving==='draft'?'正在保存草稿…':'正在提交审核…'):'';
  return <form ref={formRef} className="material-form" autoComplete={supplierForm?'off':undefined} aria-busy={busy} onChange={()=>setSavedNotice('')} onSubmit={event=>{
    event.preventDefault();
    const intent=event.nativeEvent.submitter?.value;
    if(!supplierForm&&(intent==='submit'||intent==='draft'))save(intent==='submit');
  }} noValidate>
    {!showChecklist&&checkingForm&&issues.length>0&&<section className="material-checklist" tabIndex={-1} aria-label={t('提交前检查')}>
      <strong>{t('提交前请补充或更正以下内容')}</strong>
      <ul>{issues.map((item,i)=><li key={item.key+'-'+i}><button type="button" className="link" onClick={()=>goToIssue(item)}>{t(item.text)}</button></li>)}</ul>
    </section>}
    {showChecklist&&<section className="material-checklist" tabIndex={-1} aria-label={t('提交前检查')}>
      <strong>{t('填报进度 ·')} {3-new Set(issues.map(i=>i.section)).size} {t('/ 3 个分组完成')}</strong>
      <span role="status">{supplierForm?t('点击「保存草稿」后，下次登录可继续填写。'):scratch.message}</span>
      <details open={checkingForm||undefined}><summary>{t('提交前检查 ·')} {issues.length?t(issues.length+' 项待补'):t('必填项已齐')}</summary>
        <ul>{issues.map((item,i)=><li key={item.key+'-'+i}><button type="button" className="link" onClick={()=>goToIssue(item)}>{t(item.text)}</button></li>)}</ul>
        <p>{t('测试报告齐备情况 ·')} {reportKinds.filter(reportPresent).length} {t('/ 3 类')}</p>
        <div className="actions">{reportKinds.map(kind=><button key={kind} type="button" className="link"
          onClick={()=>goToIssue({section:2,kind,key:kind+'-file'})}>{t(reportTitles[kind])} · {reportPresent(kind)?t('已提供'):kind==='TEST'?t('必填'):t('按适用要求补充')}</button>)}</div>
      </details>
    </section>}
    <div className="material-jumps" role="group" aria-label={t('跳至填报部分')}>
      {sections.map((name,index)=><button type="button" className="quiet" key={name}
        aria-label={t('跳至')+' '+t(sections[index])} aria-controls={formId+'-section-'+index} onClick={()=>jump(index)}>{t(name)} · {issues.some(i=>i.section===index)?t('待补充'):t('已完成')}</button>)}
    </div>
    <Group title={sections[0]} id={formId+'-section-0'} tabIndex={-1} disabled={busy}>
      {returnReason&&<p className="supplier-rejection-reason"><strong>{t('驳回原因')}</strong>　{returnReason}</p>}
      {returned&&<label>{t('本次整改说明（必填）')}<textarea data-entry="correction" rows={3} maxLength={2000}
        value={correctionNote} onChange={e=>setCorrectionNote(e.target.value)} placeholder={t('逐项说明如何整改，以及更新了哪些字段或报告')}/></label>}
      {m.revision>1&&<label className="material-change"><input type="checkbox" checked={rawChange} onChange={e=>toggleChange(e.target.checked)}/>{t('原材料变更')}</label>}
      <div className="grid">{Object.entries(basicLabels).map(([key,title])=>{
        const generated=key==='material'&&automaticCode;
        return key==='class'?<Field key={key} data-entry={key} label={mandatory(t(title))} required disabled={locked} options={[[ '', '请选择材料类别'],...(m.class&&!classes.includes(m.class)?[m.class]:[]),...classes]} value={basics[key]}
          onChange={value=>setBasics({...basics,class:value})}/>:
          <Field key={key} data-entry={key} required={!generated} value={basics[key]} label={generated?title:mandatory(t(title))}
            placeholder={generated?'保存后自动生成':undefined}
            readOnly={locked||key==='material'&&Boolean(m.id||generated)||key==='supplier'&&Boolean(data.user.role==='supplier'||m.id||task)}
            onChange={value=>setBasics({...basics,[key]:value})}/>;
      })}{supplierForm?<Field label="均质材料颜色" maxLength={100} readOnly={locked} value={basics.color}
        placeholder="请输入实际颜色" onChange={color=>setBasics({...basics,color})}/>:<><label>{t('均质材料颜色')}<input list={formId+'-color'} maxLength={100} readOnly={locked} value={t(basics.color||'')}
        onChange={e=>setBasics({...basics,color:materialColors.find(color=>t(color)===e.target.value)||e.target.value})} placeholder={t('选择或填写实际颜色')}/></label>
        <datalist id={formId+'-color'}>{materialColors.map(c=><option key={c} value={t(c)}/>)}</datalist></>}</div>
    </Group>
    <Group title={sections[1]} id={formId+'-section-1'} tabIndex={-1} disabled={busy}>
      <ReportInputs extra={extras("MSDS")} kind="MSDS" current={current.find(r=>r.kind==='MSDS')} previous={previous('MSDS',m.msds_expiry_revision)} value={proof.MSDS} change={value=>changeProof('MSDS',value)}>
        {reportAssistance&&<SupplierReportDraft kind="MSDS" file={proof.MSDS.file} staged={!proof.MSDS.file&&proof.MSDS.pending} current={current.find(r=>r.kind==='MSDS')} onCandidates={applyMsds}
          filled={components.filter(row=>row.fromDraft).length} pendingValues={components.filter(row=>row.fromDraft&&row.percent==='').length} metadataFilled={metadataFilled('MSDS')}
          queueModel={queueModel} canSaveWhileReading={data.user.role==='supplier'} onWorking={active=>reportWorking('MSDS',active)}
          onFields={fields=>applyFields('MSDS',fields)}
          onConfirmDate={!proof.MSDS.issued?(issued,expires)=>applyFields('MSDS',{issued,expires},true):undefined}
          onChecked={()=>setProof(prev=>({...prev,MSDS:{...prev.MSDS,checking:false}}))}/>}
      </ReportInputs>
      <IngredientImport materials={data.materials} supplier={basics.supplier} {...{remember,append}}/>
      {components.some(r=>r.fromDraft&&r.percent!==''&&exactPercent(r.originalContent)&&!/[％%]/.test(r.originalContent))&&
        <p className="hint">{t('部分读数未带 %，已按原数值预填。请核对原表单位是否为质量百分比，可直接修改。')}</p>}
      <p className="material-scroll-tip">{t('左右滑动表格可填写全部列。')}</p>
      <div className="material-table component-grid" role="region" aria-label={t('材料成分录入表')} tabIndex={0}><FlexibleTable tableId="material-components"><thead><tr>{['CAS No.','中文物质名称','英文物质名称','成分百分比（%）','备注','操作'].map(c=><th key={c} data-keep={c==='英文物质名称'?undefined:'true'}>{t(c)}</th>)}</tr></thead>
      <tbody>{components.map((row,index)=><ChemicalRow key={row._key??index} {...{row,resolve,chemicals,remember,index}}
        change={replacement=>setComponents(current=>current.map((r,i)=>i===index?{...replacement,fromDraft:false,
          originalName:replacement.cas===r.cas?r.originalName:undefined,
          originalContent:replacement.cas===r.cas?r.originalContent:undefined,
          originalSha:replacement.cas===r.cas?r.originalSha:undefined,
          name:replacement.cas===r.cas?replacement.name:'',remark:replacement.cas===r.cas?replacement.remark:''}:r))}
        remove={()=>setComponents(components.filter((_,i)=>i!==index))}/>)}</tbody></FlexibleTable></div>
      <div className="actions"><Btn quiet onClick={()=>setComponents([...components,{_key:newRequestId()}])}>添加成分</Btn>
        <span tabIndex={-1} data-entry="total" className={totalMatches100?'good':'material-total-gap'} aria-live="polite">{t('合计')} {totalDisplay}% / 100%</span></div>
    </Group>
    <Group title={sections[2]} id={formId+'-section-2'} tabIndex={-1} disabled={busy}>
      <div className="material-report-tabs" role="group" aria-label={t('测试报告类型')}>
        {reportKinds.map(kind=><button type="button" key={kind} className="quiet" aria-pressed={reportKind===kind}
          aria-controls={formId+'-report-'+kind} onClick={()=>setReportKind(kind)}>{t(reportTitles[kind])}{kind==='TEST'?' *':t('（选填）')}{(proof[kind].file||proof[kind].pending)?' · '+t('已选原件'):''}</button>)}
      </div>
      <div hidden={reportKind!=='TEST'} id={formId+'-report-TEST'}>
      <ReportInputs extra={extras("TEST")} kind="TEST" current={testReport} previous={previous('TEST',m.rohs_expiry_revision)} value={proof.TEST} change={value=>changeProof('TEST',value)}>
        {reportAssistance&&<SupplierReportDraft kind="TEST" file={proof.TEST.file} staged={!proof.TEST.file&&proof.TEST.pending} current={testReport} savedSample={proof.TEST.sample} onCandidates={applyRohs}
          filled={Object.values(autoTests.current).filter(value=>value!=='').length} metadataFilled={metadataFilled('TEST')}
          queueModel={queueModel} canSaveWhileReading={data.user.role==='supplier'} onWorking={active=>reportWorking('TEST',active)}
          onFields={fields=>applyFields('TEST',fields)}
          onChecked={sampleCount=>setProof(prev=>({...prev,TEST:{...prev.TEST,checking:false,sampleCount}}))}/>}
      </ReportInputs>
      {supplierForm?<div className="actions rohs-fill-actions">
        <Btn disabled={!blankTestKeys.length} onClick={()=>{
          for(const key of blankTestKeys){editedTests.current.delete(key);bulkNd.current.add(key);}
          setTests(prev=>({...prev,...Object.fromEntries(blankTestKeys.map(key=>[key,'ND']))}));
        }}>一键 ND（仅填空项）</Btn>
        <span className="hint">{t('请先核对原件：ND 表示未检出，未测试请填 NA。')}</span>
      </div>:<Btn quiet disabled={!confirmedNdKeys.length} onClick={()=>{
        for(const key of confirmedNdKeys)editedTests.current.add(key);
        setTests(prev=>({...prev,...Object.fromEntries(confirmedNdKeys.map(key=>[key,'ND']))}));
      }}>填入原件已证实的 ND</Btn>}
      <p className="hint">{t('对应样品的结果栏仅为 -- 时填 NA。六价铬须有一种有效结果，按重量填 ND 或实测值，按面积可填阴性、Negative 或 ND。请保留原件单位。')}</p>
      <ErrorText error={policyError}/>
      <p className="material-scroll-tip">{t('左右滑动表格可核对测试结果和豁免条款。')}</p>
      <div className="material-table rohs-grid" role="region" aria-label={t('RoHS 测试项目')} tabIndex={0}><FlexibleTable tableId="material-rohs-values"><thead><tr>{['序号','物质缩写','中文物质名称','测试结果','测试单位','豁免条款'].map(c=><th key={c} scope="col" data-keep={['测试结果','测试单位','豁免条款'].includes(c)?'true':undefined}>{t(c)}</th>)}</tr></thead><tbody>
      {rohsItems.map(([key,label],i)=>{
        const trigger=key==='Cd'?100:1000,raw=String(tests[key]??'').trim(),
          over=(key!=='Cr6+'||cr6Unit==='ppm')&&validPpm(raw)&&Number(raw)>trigger,
          clauses=(policy?.category===basics.class?policy.clauses:[]).filter(c=>(supplierForm||c.active)&&c.substance===key);
        const listed=clauses.find(c=>c.code===claims[key]);
        const selectedClause=listed||testReport?.exemptions?.[key];
        const needsReselection=supplierForm&&claims[key]&&policy?.category===basics.class&&(!listed?.active||listed.reason);
        const selectedValid=Boolean(listed?.active&&!listed.reason);
        const limitHintId=formId+'-limit-'+key;
        let nextAction='';
        if(over&&supplierForm){
          if(selectedValid)nextAction='已选择豁免条款，待审核。';
          else if(!basics.class)nextAction='请先选择材料类别，再核对豁免条款。';
          else if(policyError)nextAction='豁免条款未加载，请稍后重试。';
          else if(policy?.category!==basics.class)nextAction='正在加载豁免条款。';
          else if(clauses.some(c=>c.active&&!c.reason))nextAction='请核对原件，符合豁免条件时选择对应条款。';
          else nextAction='当前没有可选的豁免条款，请联系环保审核员。';
        }
        return <tr key={key}><td data-label={t('序号')}>{i+1}</td><td data-label={t('物质缩写')}>{key}</td><td data-label={t('中文物质名称')}>{t(label)}</td>
          <td data-keep="true" className="rohs-value" data-label={t('测试结果')}><input data-entry={'test-'+key} aria-label={key+' '+t('测试结果')} value={tests[key]??''} onChange={e=>{
            delete autoTests.current[key];bulkNd.current.delete(key);editedTests.current.add(key);setTests({...tests,[key]:e.target.value});
          }} placeholder={proof.TEST.file||proof.TEST.pending?t('未识别 / 待填'):supplierForm?undefined:t('ND / NA / 数值')}/></td>
          <td data-keep={key==='Cr6+'?'true':undefined} className="rohs-unit" data-label={t('测试单位')}>{key==='Cr6+'?<select aria-label={t('六价铬检测单位')} value={cr6Unit} onChange={e=>{setCr6Unit(e.target.value);delete autoTests.current[key];
            bulkNd.current.delete(key);editedTests.current.add(key);setTests(prev=>({...prev,[key]:''}));}}><option>ppm</option><option>µg/cm²</option></select>:<span>ppm</span>}
          {key==='Cr6+'&&cr6Unit==='µg/cm²'&&<small>{t('请按原件保留六价铬的面积读数和单位。')}</small>}</td>
          <td data-keep="true" data-label={t('豁免条款')}><select data-entry={'claim-'+key} aria-label={key+' '+t('豁免条款')}
            className={over&&supplierForm&&!selectedValid?'rohs-claim-warning':undefined}
            aria-describedby={over&&supplierForm?limitHintId:undefined} value={claims[key]||''} onChange={e=>{manualClaims.current.add(key);setClaims({...claims,[key]:e.target.value});if(!supplierForm)setClaimDetails(prev=>({...prev,[key]:{customer_acceptance:'待确认'}}));}}>
          <option value="">{t('不适用')}</option>{claims[key]&&!listed&&<option disabled={supplierForm} value={claims[key]}>{claims[key]}{t('（已存）')}</option>}
          {clauses.map(c=><option disabled={!c.active||Boolean(c.reason)} key={c.code} value={c.code}>{c.code}{c.description?' · '+t(c.description.split('\n')[0]).slice(0,80):''}{c.reason?' ('+t(c.reason)+')':''}</option>)}</select>
          {needsReselection&&<small className="error-msg">{t(listed?.reason||'已存条款暂不可选')}{t('，提交前请重新选择。')}</small>}
          {!supplierForm&&claims[key]&&selectedClause?.code===claims[key]&&<details className="exemption-conditions">
            <summary>{t('查看条款适用条件与期限')}</summary><p>{selectedClause.description}</p></details>}
          {!supplierForm&&claims[key]&&<ClaimFields substance={key} entry={claimDetails[key]||{}} limit={selectedClause?.expires} today={data.today}
            update={next=>setClaimDetails(prev=>({...prev,[key]:next}))}/>}
          {over&&supplierForm&&<small id={limitHintId} className={selectedValid?'hint':'rohs-limit-warning'}>
            {t('超过 RoHS 限值')} {trigger} ppm · {t(nextAction)}</small>}
          {over&&!supplierForm&&(claims[key]?<span className="hint">{t('检测结果超过')} {trigger} ppm。{t('请核对所选条款的适用条件。')}</span>:
            <span className="error-msg">{t('检测结果超过')} {trigger} {t('ppm，请核对并选择适用的豁免条款。')}{!clauses.some(c=>c.active&&!c.reason)&&t('当前无可选条款，请联系审核员。')}</span>)}</td></tr>;
      })}</tbody></FlexibleTable></div>
      </div>
      {reportKinds.slice(1).map(kind=>{
        const saved=current.find(report=>report.kind===kind);
        const editingResults=!saved||Boolean(proof[kind].file||proof[kind].pending)||(supplierForm&&m.state==='DRAFT');
        const currentAssays=editingResults?(proof[kind].assays??decode(saved?.values_json,{})):decode(saved.values_json,{});
        return <div key={kind} hidden={reportKind!==kind} id={formId+'-report-'+kind}>
          <ReportInputs extra={extras(kind)} kind={kind} current={saved} value={proof[kind]} change={value=>changeProof(kind,value)}>
            {reportAssistance&&<SupplierReportDraft kind={kind} file={proof[kind].file} staged={!proof[kind].file&&proof[kind].pending} current={saved} metadataFilled={metadataFilled(kind)}
              queueModel={queueModel} canSaveWhileReading={data.user.role==='supplier'} onWorking={active=>reportWorking(kind,active)}
              onFields={fields=>applyFields(kind,fields)} onCandidates={result=>applyAssays(kind,result)}
              filled={Object.keys(proof[kind].autoAssays||{}).length}
              onChecked={()=>setProof(prev=>({...prev,[kind]:{...prev[kind],checking:false}}))}/>}
          </ReportInputs>
          <SupplementalResults kind={kind} values={currentAssays}
            ref={kind==='REACH'?reachRef:null} notes={proof[kind].use_notes??(!proof[kind].file&&!proof[kind].pending?saved?.use_notes:{})}
            onNote={kind==='REACH'&&(editingResults||supplierForm)?editNote:undefined}
            readings={decode(proof[kind].reading?.data,{})?.readings||(!proof[kind].file&&!proof[kind].pending&&saved?.supplier_reading?.readings)||[]}
            fillBlankND={supplierForm&&editingResults?keys=>editAssays(kind,Object.fromEntries(keys.map(key=>[key,'ND'])),true):undefined}
            change={editingResults?values=>editAssays(kind,values):undefined}/>
        </div>;
      })}
    </Group>
    <div ref={errorRef}><ErrorText error={error}/></div><div className="modal-actions packet-actions">
      {waitingMessage&&<span role="status" id="material-form-wait">{waitingMessage}</span>}
      {!waitingMessage&&savedNotice&&<span role="status">{t('草稿已保存。')} {savedNotice}</span>}
      <button type={supplierForm?'button':'submit'} className="quiet" value="draft" formNoValidate
        title={waitingMessage||undefined} aria-describedby={waitingMessage?'material-form-wait':undefined}
        onClick={supplierForm?()=>save(false):undefined} disabled={busy||!scratch.loaded}>{t(saving==='draft'?'正在保存草稿…':'保存草稿')}</button>
      <button type={supplierForm?'button':'submit'} value="submit"
        title={waitingMessage||undefined} aria-describedby={waitingMessage?'material-form-wait':undefined}
        onClick={supplierForm?()=>save(true):undefined} disabled={busy||!scratch.loaded}>{t(saving==='submit'?'正在提交审核…':terms.materialSubmit)}</button>
    </div></form>;
}

function ClaimFields({substance,entry,limit,today,update}) {
  const [error,setError]=useState('');
  const changed=(key,value)=>update({...entry,[key]:value});
  return <div className="material-claim">
    <label>适用性说明<textarea data-entry={'claim-rationale-'+substance} rows={2} maxLength={800}
      value={entry.rationale||''} onChange={e=>changed('rationale',e.target.value)} placeholder="说明材料、用途及符合的具体条件"/></label>
    <Field data-entry={'claim-expires-'+substance} label="依据有效期至" type="date" min={today} max={limit||undefined} value={entry.expires} onChange={v=>changed('expires',v)}/>
    <Field data-entry={'claim-customer-'+substance} label="适用客户" value={entry.customer} maxLength={200} onChange={v=>changed('customer',v)}/>
    <Field label="客户接受情况" options={['待确认','接受','不接受']} value={entry.customer_acceptance||'待确认'} onChange={v=>changed('customer_acceptance',v)}/>
    <label>豁免依据 PDF（每件不超过 20 MB）<SupplierFilePicker data-entry={'claim-basis-'+substance} accept=".pdf" onChange={e=>{
      const file=e.target.files[0];if(!file)return;const message=pdfIssue(file);setError(message);
      if(message){e.target.value='';return;}changed('file',file);
    }}/></label>{(entry.file||entry.basis)&&<small>{entry.file?.name||entry.basis.filename}</small>}<ErrorText error={error}/>
  </div>;
}
