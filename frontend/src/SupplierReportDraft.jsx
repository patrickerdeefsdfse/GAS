import React,{useContext,useEffect,useRef,useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import './native-tables.css';
import {api} from './domain';
import {stagePdf,uploadPdf} from './MaterialIntake';
import {exactPercent} from './msdsComponents';
import {testItems as rohsItems} from './RohsForm';
import {SupplierLanguage,useSupplierText} from './SupplierLanguage';
import {useApp} from './ui';
export {exactPercent};
import './supplier-draft.css';

function validPdfHeader(buffer) {
  for(const raw of new TextDecoder().decode(buffer).split(/[\r\n]+/)) {
    const line=raw.replace(/^[\x00\t\f ]+/, '');
    if(line.startsWith('%PDF-'))return /^%PDF-\d\.\d/.test(line);
    if(line&&(!line.startsWith('%')||line.length>161))return false;
  }
  return false;
}

function componentNames(records) {
  return [...new Set(records.map(row=>row.component).filter(Boolean))];
}

function readReportDraft(file,storedSource,metadata,signal) {
  const endpoint='/api/supplier/report-draft';
  return file?uploadPdf(endpoint,file,metadata,signal):api(endpoint,{...storedSource,...metadata},signal);
}

function ReadingProgress({source,stage,job,active,canSave,cancel,cancelling,children}) {
  const t=useSupplierText(),en=useContext(SupplierLanguage)==='en';
  const [seconds,setSeconds]=useState(0);
  useEffect(()=>{
    if(!active)return;
    const start=performance.now();
    setSeconds(0);
    const timer=setInterval(()=>setSeconds(Math.floor((performance.now()-start)/1000)),1000);
    return ()=>clearInterval(timer);
  },[source,active]);
  const done=job?.pages_done,total=job?.pages_total;
  const known=Number.isInteger(total)&&total>0&&Number.isInteger(done)&&done>=0&&done<=total;
  const count=known&&`${t('已处理页数')} ${done} / ${total}`;
  return <div className="draft-progress">
    <div className="draft-progress-line">
      <div role="status"><strong>{stage}</strong>{known&&<> · {count}</>}</div>
      {active&&<span role="timer">{en?'Elapsed':'已等待'} {Math.floor(seconds/60)}:{String(seconds%60).padStart(2,'0')}</span>}
      {cancel&&<button type="button" className="link" disabled={cancelling} onClick={cancel}>
        {cancelling?(en?'Cancelling…':'正在取消…'):(en?'Cancel recognition':'取消识别')}
      </button>}
    </div>
    {active&&<progress aria-label={known?count:stage} max={known?total:1} value={known?done:undefined}/>}
    {active&&canSave&&<div>{t('现在保存会保留附件和当前已填内容。')}</div>}
    {children}
  </div>;
}

function provenSamples(draft,local=draft) {
  const verified=[...new Set([...(local?.samples||[]),...(draft?.samples||[]).filter(sample=>draft.sample_proofs?.[sample])])];
  if(local?.selected_sample_proof&&local.selected_sample&&!verified.includes(local.selected_sample))verified.push(local.selected_sample);
  return verified;
}

function draftScope(kind,draft,preferred='',local=draft) {
  const choices=kind==='MSDS'?componentNames(draft.records||[]):provenSamples(draft,local);
  return {choices,selected:choices.includes(preferred)?preferred:choices.length===1?choices[0]:'',
    canFill:choices.length<=1||choices.includes(preferred)};
}

function ReportPage({url,page,prefix=''}) {
  const t=useSupplierText();
  const label=t(prefix+'第 '+page+' 页');
  return url?<a href={url+'#page='+page} target="_blank" rel="noopener noreferrer">{label}</a>:label;
}

function DraftTable({kind,rows,pageUrl,components=false,label='原件读数'}) {
  const t=useSupplierText();
  if(!rows.length)return null;
  return <div className="report-draft-table" role="region" aria-label={t(label)} tabIndex={0}><FlexibleTable tableId={'report-draft-'+kind}><thead>
    <tr>{(kind==='MSDS'?['成分 / CAS','原文含量','核对事项','原件']:['测试项目','原件结果','样品列','原件']).map(h=><th key={h} scope="col">{t(h)}</th>)}</tr>
  </thead><tbody>{rows.map((r,i)=><tr key={i}>
    {kind==='MSDS'?<><td>{r.name||t('待核实')} · {r.cas||t('CAS 待核实')}{r.component&&<small>{r.component}</small>}</td>
      <td>{r.content||t('待核实')}</td><td>{components&&!r.component?t('部件归属待核实'):r.issues?.length?r.issues.map(t).join(' · '):r.mass_basis!==true?t('核对是否为重量百分比'):!exactPercent(r.content)?t('按原件保留范围或单位'):t('核对百分比')}</td></>:
      <><td>{r.key}{r.group_label&&r.group_label!==r.key&&<small>{r.group_label}</small>}</td><td>{r.raw}{(r.source_unit||r.unit)&&!String(r.raw).includes(r.source_unit||r.unit)?' '+(r.source_unit||r.unit):''}{r.issue&&<small>{t('核对 ·')} {t(r.issue)}</small>}</td>
        <td>{r.sample||t('原件未标注样品')}</td></>}
    <td><ReportPage url={pageUrl} page={r.page}/>
      {r.read_source==='MODEL'&&<small>{t('模型补读')}</small>}
      {Object.entries(r.field_sources||{}).map(([field,source])=><small key={field}>
        {field==='name'?t('物质名称'):t('原文含量')} · <ReportPage url={pageUrl} page={source.page} prefix="模型补读"/>
      </small>)}</td>
  </tr>)}</tbody></FlexibleTable></div>;
}

function mergeMsds(prior,model,selected,part) {
  const records=prior.records||[], priorParts=componentNames(records), modelParts=componentNames(model.records);
  if(records.length&&(priorParts.length||modelParts.length)&&(!selected||selected!==part||!priorParts.includes(part)))return null;
  if(modelParts.length&&!part)return null;
  const samePart=model.records.filter(row=>!modelParts.length||row.component===part);
  const occupied=new Set(records.map(row=>row.cas));
  const additions=samePart.filter(row=>row.cas&&!occupied.has(row.cas)
    &&samePart.filter(candidate=>candidate.cas===row.cas).length===1).map(row=>({...row,read_source:'MODEL'}));
  return additions.length?{scope:part,count:additions.length,draft:{...prior,records:[...records,...additions],
    chemicals:[...(prior.chemicals||[]),...(model.chemicals||[])]}}:null;
}

function mergeRohs(prior,model,sample) {
  const records=prior.records||[], localSamples=prior.samples||[];
  if(localSamples.length&&!localSamples.includes(sample))return null;
  if(sample&&!localSamples.length&&!model.sample_proofs?.[sample])return null;
  const sameSample=model.records.filter(row=>(row.sample||'')===sample);
  const additions=sameSample.filter(row=>!row.issue&&row.value!=null&&sameSample.filter(candidate=>candidate.key===row.key).length===1&&
      records.filter(old=>(old.sample||'')===sample&&old.key===row.key).every(old=>
        old.page===row.page&&!old.raw&&old.value==null&&old.issue==='原件结果栏为空，请核对。'))
    .map(row=>({...row,sample,read_source:'MODEL'}));
  const replaced=new Set(additions.map(row=>row.key));
  return additions.length?{scope:sample,count:additions.length,draft:{...prior,
    records:[...records.filter(row=>(row.sample||'')!==sample||!replaced.has(row.key)),...additions],
    samples:localSamples.length?localSamples:sample?[sample]:[],
    sample_proofs:{...prior.sample_proofs,...model.sample_proofs}}}:null;
}

function MsdsDateHint({field,pageUrl,onConfirm}) {
  const t=useSupplierText();
  if(!field?.value||!onConfirm)return null;
  return <p className="gap-note" role="status">
    {t('未找到明确的生效日期。')} <ReportPage url={pageUrl} page={field.page} prefix="原件"/> · {field.label} <strong>{field.value}</strong>{' '}
    <button type="button" className="quiet" onClick={()=>onConfirm(field)}>{t('确认用作生效日期')}</button>
  </p>;
}

function ModelSupplement({kind,sourceFile,storedSource,editable,localView,prior,selected,pageUrl,apply,onConfirmDate}) {
  const t=useSupplierText();
  const {vision}=localView;
  const pages=vision.pages;
  const [opened,open]=useState(false);
  const [page,setPage]=useState(pages[0]);
  const [result,showResult]=useState(null),[part,selectPart]=useState('');
  const [modelSample,selectModelSample]=useState('');
  const [sending,setSending]=useState(false),[error,setError]=useState(''),[applied,setApplied]=useState(0);
  const running=useRef(null);
  useEffect(()=>()=>running.current?.abort(),[]);
  const modelParts=kind==='MSDS'?componentNames(result?.records||[]):[];
  const rows=result?.records||[];
  const filtered=part?rows.filter(row=>row.component===part||!row.component):rows;
  const sampleChoices=kind==='TEST'&&!prior.samples?.length?result?.samples||[]:[];
  const proposal=editable&&result&&(kind==='MSDS'?mergeMsds(prior,result,selected,part):kind==='TEST'&&
    (!sampleChoices.length||modelSample)&&mergeRohs(prior,result,sampleChoices.length?modelSample:selected) ||
    result.merged&&(rows.length||result.observations?.length||Object.keys(result.fields||{}).some(key=>!prior.fields?.[key]))&&
      {scope:'',count:rows.length+(result.observations?.length||0),draft:{...prior,...result.merged}});
  const additionalFields=Object.fromEntries(Object.entries(result?.fields||{}).filter(([key,field])=>
    !prior.fields?.[key]&&field?.value&&(kind!=='MSDS'||key==='issued'&&!prior.msds_date_conflict)));
  const additionalCount=Object.keys(additionalFields).length;
  const canApply=editable&&(proposal||additionalCount>0);

  async function read() {
    if(running.current||!pages.includes(page))return;
    const ctrl=new AbortController();
    running.current=ctrl;
    setSending(true);setError('');showResult(null);setApplied(0);
    try {
      const supplement=await readReportDraft(sourceFile,storedSource,{
        kind,mode:'vision',page,confirmed:true,vision_token:vision.token,
      },ctrl.signal);
      if(ctrl.signal.aborted)return;
      if(localView.source_sha&&localView.source_sha!==supplement.source_sha)throw Error('原件已更换，请重新读取当前报告。');
      if(editable&&['HALOGEN','REACH'].includes(kind)){
        const pageReading=Object.values(supplement.interpretations||{})[0];
        const previous=Object.values(prior.interpretations||{})[0];
        if(!pageReading||!previous&&(prior.records?.length||prior.observations?.length))throw Error('报告解读凭据无效，请重新识别当前报告');
        supplement.merged=await api('/api/supplier/report-draft/merge-page',{kind,source_sha:supplement.source_sha,
          prior:previous||null,page:pageReading},ctrl.signal);
        if(ctrl.signal.aborted)return;
      }
      showResult(supplement);
      const components=componentNames(supplement.records||[]);
      selectPart(components.includes(selected)?selected:components.length===1?components[0]:'');
      selectModelSample(supplement.samples?.length===1?supplement.samples[0]:'');
    } catch(error) {
      if(!ctrl.signal.aborted)setError({message:error.message,calls:error.modelCallCount});
    } finally {
      if(!ctrl.signal.aborted){running.current=null;setSending(false);}
    }
  }

  return <div>
    {!opened?<button type="button" className="quiet" onClick={()=>open(true)}>{t('用模型补读')}</button>:
      <fieldset><legend>{t('用模型补读')}</legend>
        <p className="hint">{t('开始补读后，系统会将选中的一页转为图片，交由 DeepSeek 模型读取并生成填报候选。')}</p>
        <label>{t('补读页码')}<select value={page} disabled={sending} onChange={event=>{
          setPage(Number(event.target.value));showResult(null);setApplied(0);setError('');
        }}>{pages.map(number=><option value={number} key={number}>{t('第')} {number} {t('页')}</option>)}</select></label>
        {pageUrl&&<a href={pageUrl+'#page='+page} target="_blank" rel="noopener noreferrer">{t('查看选中的原件页')}</a>}
        <div className="actions"><button type="button" disabled={sending} onClick={read}>
          {sending?t('正在补读…'):t('开始补读')}
        </button><button type="button" className="quiet" disabled={sending} onClick={()=>open(false)}>{t('收起')}</button></div>
        {sending&&<ReadingProgress active source={page} stage={t('正在读取第')+' '+page+t('页，结果需要对照原件核对。')}/>}
        {error&&<p className="error-msg" role="alert">{t(error.message)}{' '}
          {error.calls===0?t('本次没有向模型发送请求。'):Number.isInteger(error.calls)?t(`本次已向模型发送 ${error.calls} 次请求。`):''}</p>}
        {result&&<><h5>{t('第')} {page} {t('页 · 模型补读结果')}</h5>
          {result.warning&&<p className="gap-note" role="status">{t(result.warning)}</p>}
          {modelParts.length>1&&<label>{t('核对原件部件')}<select value={part} onChange={event=>selectPart(event.target.value)}>
            <option value="">{t('查看所有部件')}</option>{modelParts.map(value=><option key={value}>{value}</option>)}
          </select></label>}
          {sampleChoices.length>1&&<label>{t('核对模型识别的样品列')}<select value={modelSample} onChange={event=>selectModelSample(event.target.value)}>
            <option value="">{t('请选择原件样品')}</option>{sampleChoices.map(value=><option key={value}>{value}</option>)}
          </select></label>}
          <DraftTable kind={kind} rows={filtered} pageUrl={pageUrl} components={modelParts.length>0} label="模型补读结果"/>
          {kind==='MSDS'&&editable&&!prior.msds_date_conflict&&!prior.fields?.issued&&!prior.fields?.date_candidate&&
            <MsdsDateHint field={result.fields?.date_candidate} pageUrl={pageUrl} onConfirm={onConfirmDate}/>}
          {Object.entries(additionalFields).map(([key,field])=><p key={key} className="hint">
            {t({number:'报告编号',issued:'生效日期',issuer:'检测机构名称',conclusion:'报告结论'}[key])} · {field.raw||field.value}
          </p>)}
          {!rows.length&&!Object.keys(result.fields||{}).length&&!result.warning&&<p className="hint">{t('该页没有可确认的成分、读数或报告信息。')}</p>}
          {Boolean(rows.length)&&<p className="hint">{canApply?t('核对原件后，可将符合条件的项目追加到填报草稿。'):t('请对照原件核对待确认的项目和样品。')}</p>}
          {canApply&&<button type="button" className="quiet" onClick={()=>{
            const draft=proposal?.draft||prior;
            apply({draft:{...draft,fields:{...draft.fields,...additionalFields}},scope:proposal?.scope??selected,
              rowsAdded:Boolean(proposal),fields:additionalFields});
            setApplied((proposal?.count||0)+additionalCount);
          }}>
            {t('已核对，填入')} {(proposal?.count||0)+additionalCount} {t('项')}
          </button>}
          {applied>0&&<p className="good" role="status">{t('已将')} {applied} {t('项补读候选加入草稿。')}</p>}
        </>}
      </fieldset>}
  </div>;
}

export default function SupplierReportDraft({kind,file,staged,current,savedSample,onCandidates,onChecked,onFields,onConfirmDate,onWorking,queueModel,canSaveWhileReading,filled=0,pendingValues=0,metadataFilled=0}) {
  const t=useSupplierText();
  const en=useContext(SupplierLanguage)==='en';
  const wholeReport=kind==='TEST';
  const supplier=useApp()?.data?.user?.role==='supplier';
  const title=({MSDS:'MSDS',TEST:'RoHS',HALOGEN:'卤素报告',REACH:'REACH 报告'})[kind];
  const supplemental=kind==='HALOGEN'||kind==='REACH';
  const [preview,setPreview]=useState(null),[error,setError]=useState(''),[attempt,retry]=useState(0);
  const [supplemented,setSupplemented]=useState(null);
  const [selection,select]=useState(''),[localPreview,setLocalPreview]=useState(null);
  const [model,setModel]=useState(null);
  const [pollAttempt,refreshJob]=useState(0);
  const fullRequest=useRef(null),jobAction=useRef(null);
  const [readingFile,setReadingFile]=useState(null);
  const candidates=useRef(onCandidates),checked=useRef(onChecked),fields=useRef(onFields),working=useRef(onWorking);
  const activeSample=useRef(selection),modelRequest=useRef(null),previousSource=useRef(null),lastAutomatic=useRef('');
  const confirmedSample=useRef('');
  candidates.current=onCandidates;
  checked.current=onChecked;
  fields.current=onFields;
  working.current=onWorking;
  activeSample.current=selection;
  const saved=current?.id;
  const stagedMaterial=staged?.material,stagedSha=staged?.sha;
  const sourceIdentity=file||stagedSha||saved;
  const view=preview?.source===sourceIdentity?preview?.result:null;
  const storedSource=staged?{draft_material:stagedMaterial,draft_sha:stagedSha}:{evidence_id:saved};
  const editable=Boolean(file||stagedSha);
  const jobId=wholeReport&&editable&&view?.vision?.job?.id;
  const canAuto=!wholeReport&&editable&&view?.vision?.auto_available===true&&typeof view.vision.token==='string'&&Boolean(view.source_sha);
  useEffect(()=>{
    if(!file){setLocalPreview(null);return;}
    let active=true,handle='';
    // A browser preview uses the local bytes. Upload and extraction use the
    // bytes received through the gateway and do not depend on this check.
    file.slice(0,1024).arrayBuffer().then(header=>{
      if(!active)return;
      if(validPdfHeader(header))handle=URL.createObjectURL(file);
      setLocalPreview({file,url:handle});
    }).catch(()=>{if(active)setLocalPreview({file,url:''});});
    return ()=>{active=false;if(handle)URL.revokeObjectURL(handle);};
  },[file]);
  useEffect(()=>{
    const source=file||stagedSha||saved;
    const changed=previousSource.current!==source;
    previousSource.current=source;
    setPreview(null);setError('');setReadingFile(null);
    if(changed||wholeReport)setModel(null);
    if(changed){
      fullRequest.current=null;
      lastAutomatic.current='';
      confirmedSample.current='';
      setSupplemented(null);select('');
    }
    if(!file&&!saved&&!stagedSha)return;
    const ctrl=new AbortController();
    (async()=>{
      const full=wholeReport&&(file||fullRequest.current===sourceIdentity);
      // Reuse the supplier's staged RoHS upload if the draft is saved during recognition.
      let shared;
      if(file&&wholeReport&&supplier){
        try{shared=await stagePdf(file);}
        catch(e){if(![404,405,501].includes(e.status))throw e;}
        if(ctrl.signal.aborted)return;
        if(shared)setReadingFile(file);
      }
      const result=await readReportDraft(shared?null:file,shared?{staged_pdf:shared}:storedSource,
        full?{kind,mode:'full'}:{kind},ctrl.signal);
      if(ctrl.signal.aborted)return;
      if(shared&&result.source_sha!==shared.sha)throw Error('原件已更换，请重新读取当前报告。');
      setPreview({source:sourceIdentity,result});
      const pendingFull=wholeReport&&result.vision?.job?.id;
      if(pendingFull)working.current?.(true);
      if((file||kind==='MSDS'&&stagedSha)&&!pendingFull)fields.current?.(result.fields||{});
      const selected=result.selected_sample||(stagedSha?savedSample:'')||result.selected_part;
      const choice=draftScope(kind,result,selected||(!changed&&activeSample.current)||'');
      if(wholeReport&&selected)confirmedSample.current=selected;
      if(changed||!activeSample.current)select(result.selected_sample||result.selected_part||choice.selected);
      if(file&&!pendingFull&&(supplemental||choice.canFill)&&(changed||!supplemented))candidates.current?.(result,choice.selected);
      if(!file&&kind==='MSDS'&&stagedSha&&result.source_sha===stagedSha&&choice.canFill&&result.records?.length)
        candidates.current?.(result,choice.selected,{restoreOnly:true});
      if(file||stagedSha)checked.current?.(kind==='TEST'?provenSamples((changed?null:supplemented)||result,result).length:0);
    })().catch(e=>{if(!ctrl.signal.aborted){setError(e.message);if(file||stagedSha)checked.current?.(0);}});
    return ()=>ctrl.abort();
  },[kind,file,saved,stagedMaterial,stagedSha,attempt,supplier]);

  useEffect(()=>{
    if(!jobId)return;
    const controller=new AbortController(),url='/api/supplier/report-draft/jobs/'+encodeURIComponent(jobId);
    const signal=controller.signal;
    let timer,misses=0,inFlight=false,finished=false;
    const action=jobAction.current?.id===jobId?jobAction.current.action:'';
    jobAction.current=null;
    setModel(previous=>({loading:true,cancelling:action==='cancel',
      job:action==='retry'?null:action==='cancel'?previous?.job:view.vision.job}));
    working.current?.(true);
    function schedule(delay){
      if(!document.hidden)timer=setTimeout(poll,delay);
    }
    function visibilityChanged(){
      clearTimeout(timer);
      if(!document.hidden)poll();
    }
    async function poll(command=''){
      if(inFlight||finished||signal.aborted||(!command&&document.hidden))return;
      inFlight=true;
      try{
        const job=await api(url+(command?'/'+command:''),command?{}:undefined,signal);
        if(signal.aborted)return;
        if(job.id!==jobId)throw Error('识别任务与当前原件不一致，请重新打开本报告。');
        misses=0;
        if(job.state==='queued'||job.state==='running'){
          setModel({loading:true,job});
          schedule(1500);
          return;
        }
        if(job.state==='cancelled'){
          finished=true;
          setModel({job});
          working.current?.(false);
          return;
        }
        const result=job.result&&view.vision.job.recognition_cached&&action!=='retry'
          ?{...job.result,recognition_cached:true,model_call_count:0}:job.result;
        if(result){
          if(result.source_sha!==view.source_sha)throw Error('原件已更换，请重新读取当前报告。');
          const choice=draftScope(kind,result,confirmedSample.current,view);
          fields.current?.(result.fields||{});
          candidates.current?.(result,choice.canFill?choice.selected:null);
          select(choice.selected);
          setSupplemented(result);
          checked.current?.(choice.choices.length);
        }
        finished=true;
        setModel({job,result,error:result?.model_error||job.error||(!result?'未取得本次识别结果。':'')});
        working.current?.(false);
      }catch(e){
        if(signal.aborted)return;
        if(!command&&(!e.status||e.status>=500||e.status===429)&&++misses<=3){
          setModel(previous=>({...previous,reconnecting:true}));
          schedule(misses*1800);
        }else{
          finished=true;
          setModel(previous=>({job:previous.job,pollError:e.message,expired:e.status===404,cancelUnconfirmed:command==='cancel'&&e.status!==404}));
          working.current?.(false);
        }
      }finally{inFlight=false}
    }
    document.addEventListener('visibilitychange',visibilityChanged);
    poll(action);
    return ()=>{
      document.removeEventListener('visibilitychange',visibilityChanged);
      clearTimeout(timer);controller.abort();working.current?.(false);
    };
  },[jobId,sourceIdentity,view?.source_sha,pollAttempt]);
  function requestJob(action) {
    jobAction.current={id:jobId,action};
    refreshJob(n=>n+1);
  }
  useEffect(()=>()=>{
    modelRequest.current?.abort();
    if(modelRequest.current)working.current?.(false);
    modelRequest.current=null;
  },[kind,file,saved,stagedMaterial,stagedSha]);

  async function readAutomatically() {
    if(!canAuto||modelRequest.current)return;
    const ctrl=new AbortController();
    modelRequest.current=ctrl;
    setModel({queued:true});working.current?.(true);
    try {
      const result=await queueModel(async()=>{
        if(ctrl.signal.aborted)return;
        setModel({loading:true});
        return readReportDraft(file,storedSource,{kind,mode:'vision_auto',confirmed:true,
          vision_token:view.vision.token},ctrl.signal);
      });
      if(ctrl.signal.aborted)return;
      if(result.source_sha!==view.source_sha)throw Error('原件已更换，请重新读取当前报告。');
      if(supplemented&&result.model_status==='UNAVAILABLE'){
        setModel({result,error:result.model_error});
        return;
      }
      const choice=draftScope(kind,result,kind==='TEST'?confirmedSample.current:activeSample.current,view);
      if(result.fields)fields.current?.(result.fields);
      if(supplemental||choice.canFill)candidates.current?.(result,choice.selected);
      else if(kind==='TEST')candidates.current?.(result,null);
      select(choice.selected);
      setSupplemented(result);
      checked.current?.(kind==='TEST'?choice.choices.length:0);
      setModel({result,error:result.model_error});
    }catch(e){if(!ctrl.signal.aborted)setModel({error:e.message,result:e.modelCallCount==null?undefined:{model_call_count:e.modelCallCount}});}
    finally{
      if(modelRequest.current===ctrl){modelRequest.current=null;working.current?.(false);}
    }
  }

  useEffect(()=>{
    if(file&&canAuto&&view.vision.auto_approved===true&&lastAutomatic.current!==view.source_sha) {
      lastAutomatic.current=view.source_sha;
      readAutomatically();
    }
  },[file,canAuto,view]);

  if(!file&&!saved&&!staged)return null;
  const pageUrl=file?(localPreview?.file===file?localPreview.url:''):staged?staged.url:'/api/evidence/'+saved+'?inline=1';
  const prior=view?(supplemented||view):null;
  const parts=kind==='MSDS'?componentNames(prior?.records||[]):[];
  const samples=provenSamples(prior,view);
  const visible=supplemental?prior?.records||[]:prior?.records?.filter(row=>kind==='MSDS'?(!selection||row.component===selection||!row.component):(row.sample||'')===selection)||[];
  const reviewRows=kind==='TEST'?prior?.records?.filter(row=>(row.sample||'')!==selection&&(row.value==null||row.issue))||[]:[];
  const canRetry=['TIMED_OUT','READ_ERROR'].includes(view?.read_status);
  const partial=kind!=='MSDS'&&visible.some(row=>row.value==null);
  const fieldsShown=Object.entries(prior?.fields||{}).filter(([key])=>kind==='MSDS'?['issued','expires'].includes(key):['number','issuer','issued','expires','conclusion'].includes(key));
  const supplementing=Boolean(model?.queued||model?.loading||jobId&&!model||file&&canAuto&&view.vision.auto_approved&&!model);
  const job=jobId&&model?.job?.id===jobId?model.job:null;
  const cancelled=job?.state==='cancelled';
  const canRestart=cancelled||model?.expired||Boolean(view?.vision?.queue_busy);
  const active=(!view&&!error)||Boolean(view&&supplementing);
  const cancellable=model?.loading&&['queued','running'].includes(job?.state);
  const jobLabel={queued:'整份报告等待识别',running:'正在自动识别整份报告',done:'整份报告已识别',
    partial:'整份报告已处理，部分页面待核对',failed:'整份报告识别未完成'}[job?.state];
  let stage;
  if(!view&&file&&supplier&&wholeReport&&readingFile!==file)stage=en?'Uploading the RoHS report…':'正在上传 RoHS 报告…';
  else if(!view&&file&&!wholeReport)stage=en?'Uploading and reading the PDF…':'正在上传并读取 PDF…';
  else if(!view)stage=t(wholeReport&&file&&!supplier?'正在上传并准备识别整份 RoHS 报告…':'正在系统内读取 PDF 文字和表格…');
  else if(model?.cancelUnconfirmed)stage=en?'Cancellation unconfirmed. Check progress again.':'暂时无法确认是否已取消，请重新获取进度。';
  else if(model?.pollError)stage=en?'Progress unavailable':'暂时无法获取进度';
  else if(model?.reconnecting)stage=en?'Reconnecting…':'正在重新获取进度…';
  else if(model?.cancelling)stage=en?'Requesting cancellation…':'正在请求取消识别…';
  else if(cancelled)stage=en?'Recognition cancelled':'已取消识别';
  else if(job?.state==='running'&&job.pages_done===job.pages_total&&job.pages_total>0)stage=en?'Combining page results…':'正在汇总各页结果…';
  else if(wholeReport)stage=jobLabel?t(jobLabel):(en?'Checking progress…':'正在获取识别进度…');
  else stage=t(model?.queued?'报告正在排队补读。':'正在准备页面并请求模型补读。');
  const canSupplement=!wholeReport&&!supplementing&&view?.vision?.available===true&&typeof view.vision.token==='string'&&view.vision.pages?.length>0;
  const needChoice=!supplemental&&!selection&&(kind==='MSDS'?parts.length>1:samples.length>1);
  const missingReadings=kind==='TEST'?rohsItems.map(([key])=>key).filter(key=>
    !visible.some(row=>row.key===key&&row.value!=null&&!row.issue)):[];
  const missingFields=kind==='TEST'?Object.entries({number:'报告编号',issued:'生效日期',issuer:'检测机构名称'}).filter(([key])=>!prior?.fields?.[key]?.value).map(([,label])=>label):[];
  const canApplyStaged=Boolean(staged&&!file&&(!jobId||canRestart)&&!needChoice&&(onCandidates&&prior?.records?.length||
    onFields&&fieldsShown.length));
  const hasCandidates=Boolean(filled||metadataFilled);
  const modelStatus=model?.result?.model_status;
  const calls=model?.result?.model_call_count;
  const attemptedPages=model?.result?.model_pages||[];
  let autoMessage='';
  if(modelStatus==='EXTRACTED')autoMessage=needChoice?'模型已返回候选，请先选择本次申报的样品或部件。':'模型已返回候选，请对照页码核对草稿。';
  else if(kind==='TEST'&&modelStatus==='PARTIAL'&&!model?.error)autoMessage=needChoice?'模型已补充原件信息，请选择本次申报的样品列核对读数。':'模型已补充部分原件信息，请按下方页码核对缺项。';
  else if(modelStatus==='NO_RELIABLE_ROWS')autoMessage=wholeReport?'请对照原件填写缺少依据的项目。':'已补读所选页面，未找到可可靠补填的新信息。可查看成分或检测结果所在页，再选择页码补读。';
  else if(modelStatus==='NOT_NEEDED')autoMessage='已使用 PDF 文字和表格生成草稿。';
  const showLocalWarning=Boolean(prior?.warning)&&(!model?.result&&!model?.error||prior.read_source==='combined'&&!model?.error);
  return <section className="report-draft" aria-label={t(title)+' '+t('原件填报草稿')}>
    <h4>{t('AI 辅助识别与填报草稿')}</h4>
    {view&&file&&localPreview?.file===file&&!pageUrl&&<p className="hint">{t('本机文件暂不能直接预览。保存草稿后，可在「草稿附件」打开系统收到的 PDF 原件并对照页码。')}</p>}
    {editable&&view&&!wholeReport&&<button type="button" className="link" disabled={Boolean(model?.loading||model?.queued)} onClick={()=>{if(canAuto)readAutomatically();else retry(n=>n+1);}}>{t('重新识别报告')}</button>}
    {wholeReport&&view&&view.vision?.available&&(canRestart||staged&&!file&&!jobId)&&<button type="button" className="link" onClick={()=>{
      working.current?.(true);
      fullRequest.current=sourceIdentity;retry(n=>n+1);
    }}>{t('自动识别整份报告')}</button>}
    {(active||job||view&&model?.pollError)&&<ReadingProgress source={sourceIdentity} stage={stage} active={active} job={job}
      canSave={editable&&canSaveWhileReading} cancelling={model?.cancelling} cancel={cancellable?()=>requestJob('cancel'):null}>
      {cancelled&&<div>{en?'Your entries are unchanged. Continue manually or read the report again.':'已保留当前填写内容。可继续手动填报，或重新识别整份报告。'}</div>}
    </ReadingProgress>}
    {view&&<p className="hint" role="status">
      {hasCandidates&&editable?[filled?t(`草稿中有 ${filled} 项${kind==='MSDS'?'成分':'检测结果'}来自原件`):'',
        metadataFilled?t(`已填入 ${metadataFilled} 项报告信息`):''].filter(Boolean).join(t('，'))+t('。请核对原件后提交。'):
        !file&&!staged?t('下方可回看归档原件的识别结果。'):''}
      {pendingValues>0&&t(`其中 ${pendingValues} 项保留原文含量，确认准确百分比后再填写。`)}
      {needChoice&&(file||staged)&&t(`原件有多个${kind==='MSDS'?'部件':'样品列'}，请先选本次申报项再填入。`)}
    </p>}
    {error&&<p role="alert">{t(error)} <button type="button" className="link" onClick={()=>retry(n=>n+1)}>{t('重新读取')}</button></p>}
    {view?.vision?.queue_busy&&<p className="gap-note" role="status">{t(view.vision.queue_message||'当前 AI 整份报告识别队列较忙，已保留系统本地读取结果；您可直接选择样品并手动填报，或稍后重新识别。')}</p>}
    {!supplementing&&(showLocalWarning||canRetry)&&<p className="gap-note" role="status">{t(prior?.warning)}
      {canRetry&&<> <button type="button" className="link" onClick={()=>retry(n=>n+1)}>{t('重新读取')}</button></>}</p>}
    {partial&&<p className="gap-note">{t('标注「核对」的项目会保留原件结果和页码。请按原件确认后填写对应项目。')}</p>}
    {kind==='TEST'&&prior&&!supplementing&&<p className="hint" role="status">
      {t('报告信息已识别')} {3-missingFields.length}{t('/3 项')}{missingFields.length>0&&t('，待核对 ')+missingFields.map(t).join(t('、'))}{t('。')}
      {!needChoice&&<>{t('RoHS 十项已识别')} {rohsItems.length-missingReadings.length}{t('/10 项')}{missingReadings.length>0&&t('，待核对 ')+missingReadings.join(t('、'))}{t('。')}</>}
    </p>}
    {kind==='MSDS'&&editable&&prior&&!supplementing&&!needChoice&&!visible.length&&<p className="gap-note">
      {en?'No ingredients were extracted. Check the composition table (usually Section 3) and enter the CAS numbers and verified percentages by weight.':
        '未识别到成分。请查看 MSDS 的成分表（通常在第 3 节），按原件填写 CAS 号和已确认的质量百分比。'}
      {canSupplement&&(en?' You can also select that page for AI extraction.':'也可用模型补读成分表所在页。')}
    </p>}
    {kind==='MSDS'&&visible.some(row=>row.cas&&!(prior.chemicals||[]).some(chemical=>chemical.cas===row.cas))&&
      <p className="gap-note">{t('部分 CAS 尚未匹配物质库。请核对原件；确需新增时，请联系麦米环保专员维护该 CAS，再提交材料。')}</p>}
    {kind==='MSDS'&&editable&&!supplementing&&onConfirmDate&&!prior?.fields?.issued&&
      (prior?.msds_date_conflict?<p className="gap-note">{t('原件日期无法唯一确定，请核对后手动填写生效日期。')}</p>:
        <MsdsDateHint field={prior?.fields?.date_candidate} pageUrl={pageUrl} onConfirm={field=>onConfirmDate(field,prior?.fields?.expires)}/>)}
    {fieldsShown.length>0&&<p className="hint">
      {fieldsShown.map(([key,field])=><span className="draft-origin-field" key={key}>
        {t({number:'报告编号',issued:'签发 / 生效日期',expires:'失效日期',issuer:kind==='MSDS'?'文件出具方':'检测机构名称',conclusion:'报告结论（按原件）'}[key]||key)} {field.raw||field.value}
        {field.page&&<> · <ReportPage url={pageUrl} page={field.page} prefix="原件"/></>}
        {field.read_source==='MODEL'&&t(' · 模型补读')}{' '}</span>)}</p>}
    {parts.length>0&&<label>{t('本次填报的原件部件')}<select value={selection} onChange={e=>{
      const chosen=e.target.value;
      select(chosen);if(editable)candidates.current?.(prior,chosen);
    }}><option value="">{t('请选择部件')}</option>{parts.map(s=><option key={s}>{s}</option>)}</select></label>}
    {!supplemental&&samples.length>1&&<label>{t('本次申报的样品列')}<select value={selection} disabled={!editable&&!!view.selected_sample} onChange={e=>{
      const chosen=e.target.value;
      confirmedSample.current=chosen;
      select(chosen);
      if(editable)candidates.current(prior,chosen||null);
    }}><option value="">{t('请选择原件样品')}</option>{samples.map(s=><option key={s}>{s}</option>)}</select></label>}
    {canAuto&&file&&!view.vision.auto_approved&&!model&&<>
      <label className="check"><input type="checkbox" onChange={e=>{if(e.target.checked)readAutomatically();}}/>{t('同意用 DeepSeek 补读此报告并填入草稿')}</label>
      <p className="hint">{t('补读只处理本报告需核对的页面。')}</p>
    </>}
    {staged&&!file&&canAuto&&!model&&<button type="button" className="quiet" onClick={readAutomatically}>{t('用模型重新识别并填入本次表单')}</button>}
    {['failed','partial'].includes(job?.state)&&job.failed_pages?.length>0&&!supplementing&&<p className="gap-note">
      {t('未成功识别的页码')}{t('：')}{job.failed_pages.join(t('、'))}{' '}
      <button type="button" className="link" onClick={()=>requestJob('retry')}>{t('重试未识别的页面')}</button>
    </p>}
    {model?.pollError&&<p className="gap-note" role="alert">{t(model.pollError)}{' '}
      {!model.expired&&<button type="button" className="link" onClick={()=>refreshJob(n=>n+1)}>{t('重新获取识别进度')}</button>}
    </p>}
    {autoMessage&&<p className="hint" role="status">{t(autoMessage)}</p>}
    {editable&&view&&!canAuto&&!model&&(!wholeReport||view.vision?.block_reason==='model_disabled')&&view.vision?.block_reason!=='page_permission'&&(!view.warning||view.page_count>0)&&<p className="hint" role="status">
      {view.vision?.block_reason==='model_disabled'?
        t('模型服务当前未启用。请联系环保系统管理员。'):
        view.vision?.auto_available===false&&view.vision.available===true&&hasCandidates?
        t('已从 PDF 文字和表格读取候选，本次没有触发自动模型补读。'):t('本次已完成系统读取，自动模型补读未启动。')}
    </p>}
    {model?.error&&<p className="gap-note" role="alert">{modelStatus==='PARTIAL'?t('部分页面补读未完成'):t('模型补读未完成')}{t('：')}{t(model.error)}{' '}
      {!wholeReport&&<button type="button" className="link" onClick={readAutomatically}>{t('重新补读')}</button>}</p>}
    {model?.result&&Number.isInteger(calls)&&<p className="hint" role="status">
      {model?.result?.recognition_cached?t('已复用同一份报告的识别结果。'):calls===0?t('本次没有向模型发送请求。'):t(`本次已向模型发送 ${calls} 次请求。`)}
      {!wholeReport&&attemptedPages.length>0&&t('补读尝试页码：')+attemptedPages.join(t('、'))+t('。')}</p>}
    {canApplyStaged&&<button type="button" className="quiet" onClick={()=>{
      fields.current?.(prior.fields||{});
      if(prior.records?.length)candidates.current?.(prior,selection);
    }}>{t('把识别结果填入草稿')}</button>}
    {canSupplement&&<ModelSupplement kind={kind} sourceFile={file} storedSource={storedSource} editable={editable} localView={view} prior={prior}
      onConfirmDate={onConfirmDate&&((field)=>onConfirmDate(field,prior?.fields?.expires))}
      selected={selection} pageUrl={pageUrl} apply={({draft,scope,rowsAdded,fields:addedFields})=>{
        if(rowsAdded)candidates.current?.(draft,scope);
        if(kind==='TEST'&&rowsAdded)confirmedSample.current=scope;
        fields.current?.(addedFields);setSupplemented(draft);select(scope);
      }}/>}
    {supplemental&&prior?.supplemental_ambiguous&&<p className="gap-note">{t('报告包含多个样品，请按本次申报样品人工填写逐项读数。')}</p>}
    <DraftTable kind={kind} rows={visible} pageUrl={pageUrl} components={parts.length>0}/>
    {reviewRows.length>0&&<><p className="gap-note">{t('其他样品的待核对读数未填入草稿。')}</p>
      <DraftTable kind={kind} rows={reviewRows} pageUrl={pageUrl} label="其他样品待核对读数"/></>}
  </section>;
}
