import React,{useEffect,useRef,useState} from 'react';
import {api} from './domain';
import {Btn,ErrorText,Field,Panel,SearchTable} from './ui';
import {classes,testItems} from './RohsForm';
import {pdfIssue,stagePdf} from './MaterialIntake';

const emptyForm=()=>({substance:'Pb',code:'',description:'',categories:[],expires:'',
  rationale:'',customer:'',customer_acceptance:'待确认',basisExpiry:'',basisFilename:'',basisFile:null,removeBasis:false});

export default function ExemptionAdmin() {
  const [clauses,setClauses]=useState([]),[configs,setConfigs]=useState([]);
  const [form,setForm]=useState(emptyForm),[editing,setEditing]=useState(null),[expanded,setExpanded]=useState(null);
  const [busy,setBusy]=useState(false),[ready,setReady]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const editor=useRef(null),fileInput=useRef(null);
  async function read(openLinked=false){
    const [catalog,detail]=await Promise.all([api('/api/material-policy?scope=exemptions&category='),api('/api/material-policy/clause-config')]);
    setClauses(catalog.clauses);setConfigs(detail.configs);setReady(true);
    if(openLinked){
      const params=new URLSearchParams(window.location.search);
      if(params.has('substance')&&params.has('clause')){
        const selected=catalog.clauses.find(c=>c.substance===params.get('substance')&&c.code===params.get('clause'));
        if(selected)edit(selected,detail.configs);
        else setError('该条款已移除，请返回材料审核核对当前条款。');
      }
    }
  }
  useEffect(()=>{read(true).catch(e=>setError(e.message));},[]);
  const field=(key,value)=>setForm(prev=>({...prev,[key]:value}));
  function reset(){
    setEditing(null);setForm(emptyForm());
    if(fileInput.current)fileInput.current.value='';
  }
  function edit(row,availableConfigs=configs){
    const c=availableConfigs.find(item=>item.substance===row.substance&&item.code===row.code)||{};
    setEditing(row);setNotice('');setError('');
    if(fileInput.current)fileInput.current.value='';
    setForm({...emptyForm(),substance:row.substance,code:row.code,description:row.description,
      categories:row.categories||[],expires:row.config_expires||'',customer:c.customer||'',customer_acceptance:c.customer_acceptance||'待确认',
      rationale:c.rationale||'',basisExpiry:c.expires||'',basisFilename:c.basis_filename||''});
    requestAnimationFrame(()=>{editor.current?.scrollIntoView({block:'start'});editor.current?.focus({preventScroll:true});});
  }
  async function save(row=null){
    if(busy||!ready)return;
    setBusy(true);setError('');setNotice('');
    try{
      if(row){
        await api('/api/material-policy/clause',{substance:row.substance,code:row.code,description:row.description,active:!row.active});
        if(editing?.substance===row.substance&&editing?.code===row.code)reset();
      }else{
        if(!editing&&clauses.some(r=>r.substance===form.substance&&r.code===form.code.trim()))throw Error('条款已存在，请从列表点击「编辑配置」。');
        if(form.basisFile&&pdfIssue(form.basisFile))throw Error(pdfIssue(form.basisFile));
        const config={rationale:form.rationale,customer:form.customer,customer_acceptance:form.customer_acceptance,expires:form.basisExpiry};
        if(form.basisFile)config.basis=await stagePdf(form.basisFile);
        else if(form.removeBasis)config.basis=null;
        await api('/api/material-policy/clause',{substance:form.substance,code:form.code,description:form.description,
          categories:form.categories,expires:form.expires,active:editing?Boolean(editing.active):true,review_config:config});
        reset();
      }
      await read();setNotice(row?(row.active?'条款已停用。':'条款已启用。'):'条款配置已保存。');
    }catch(e){setError(e.message);}finally{setBusy(false);}
  }
  function conditions(column,row){
    if(column!=='description')return null;
    const key=[row.substance,row.code].join(':'),summary=row.description.split('\n')[0].slice(0,120);
    if(summary===row.description)return summary;
    return <span><button type="button" className="link" aria-expanded={expanded===key} onClick={()=>setExpanded(expanded===key?null:key)}>
      {expanded===key?'收起适用条件':summary+(summary.length===120?'…':'')}</button>
      {expanded===key&&<span style={{display:'block',whiteSpace:'pre-wrap'}}>{row.description}</span>}</span>;
  }
  const rows=clauses.map(c=>({...c,review_status:!c.active?'未启用':c.reason||'已启用',deadline:c.expires||'未列明'}));
  return <Panel title="RoHS 豁免条款">
    <SearchTable rows={rows} cols={['substance','code','description','deadline','review_status']}
      columnLabels={{substance:'检测项目',code:'条款编号',description:'适用条件',deadline:'有效期至',review_status:'状态'}}
      filters={{review_status:['已启用','未启用','条款已到期']}} empty="尚未登记豁免条款。" renderCell={conditions}
      actions={r=><><Btn quiet disabled={busy||!ready} onClick={()=>edit(r)}>编辑配置</Btn>
        <Btn quiet disabled={busy||!ready} onClick={()=>save(r)}>{r.active?'停用':'启用'}</Btn></>}/>
    <form ref={editor} tabIndex={-1} onSubmit={e=>{e.preventDefault();save();}}>
      <fieldset disabled={busy||!ready}><legend>{editing?'编辑条款配置':'新增豁免条款'}</legend>
        <div className="grid"><Field label="检测项目" disabled={Boolean(editing)} options={testItems} value={form.substance} onChange={v=>field('substance',v)}/>
          <Field label="条款编号" required readOnly={Boolean(editing)} maxLength={120} value={form.code} onChange={v=>field('code',v)}/>
          <label className="wide">条款名称及适用条件<textarea required maxLength={4000} rows={4} value={form.description} onChange={e=>field('description',e.target.value)}/></label>
          <label>适用材料类别（可多选）<select multiple value={form.categories}
            onChange={e=>field('categories',Array.from(e.target.selectedOptions,o=>o.value))}>{[...new Set([...classes,'玻璃陶瓷','塑胶/油墨等'])].map(c=><option key={c}>{c}</option>)}</select></label>
          <Field label="公司设定截止日期" type="date" max={editing?.source_expires||undefined} value={form.expires} onChange={v=>field('expires',v)}/>
        </div>
        {editing&&<p>清单期限 · {editing.source_expiry_text||'未列明'}{editing.source_dates?.length>1&&'。涉及多种设备类别，填报时采用较早截止日。'}</p>}
      </fieldset>
      <fieldset disabled={busy||!ready}><legend>内部审核依据（选填）</legend>
        <p className="hint">默认沿用上方条款条件。客户有额外要求或依据有单独期限时，在这里设置一次，后续材料会自动带出。</p>
        <div className="grid"><label className="wide">补充适用说明<textarea placeholder="留空沿用条款条件" maxLength={800} rows={2} value={form.rationale} onChange={e=>field('rationale',e.target.value)}/></label>
          <Field label="依据截止日期（留空长期沿用）" type="date" value={form.basisExpiry} onChange={v=>field('basisExpiry',v)}/>
          <Field label="适用客户" maxLength={200} value={form.customer} onChange={v=>field('customer',v)}/>
          <Field label="客户接受情况" options={['待确认','接受','不接受']} value={form.customer_acceptance} onChange={v=>field('customer_acceptance',v)}/>
          <label>豁免依据 PDF（每件不超过 20 MB）<input ref={fileInput} type="file" accept="application/pdf,.pdf"
            onChange={e=>{const file=e.target.files?.[0]||null;const issue=file&&pdfIssue(file);setError(issue||'');
              if(issue)e.target.value='';setForm(prev=>({...prev,basisFile:issue?null:file}));}}/></label>
        </div>
        {editing&&form.basisFilename&&!form.removeBasis&&!form.basisFile&&<div className="actions">
          <a href={'/api/material-policy/clause-basis?'+new URLSearchParams({substance:editing.substance,code:editing.code})} download>{form.basisFilename}</a>
          <Btn quiet onClick={()=>field('removeBasis',true)}>移除依据附件</Btn></div>}
      </fieldset>
      <ErrorText error={error}/>{notice&&<p role="status">{notice}</p>}
      <div className="actions"><button disabled={busy||!ready}>{busy?'保存中…':editing?'保存条款配置':'保存并启用条款'}</button>
        {editing&&<Btn quiet disabled={busy} onClick={reset}>取消编辑</Btn>}</div>
    </form></Panel>;
}
