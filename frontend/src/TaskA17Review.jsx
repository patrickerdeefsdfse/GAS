import React, {useState} from 'react';
import {api, localMinute} from './domain';
import {ErrorText} from './ui';
import './a17-review.css';

export default function TaskA17Review({task,card,customer,versions,editable,ensureReview,refreshChecks}) {
  const {record,requirements=[],nd_by_application={},nd_unit_notes={},cr6_nd_unit,scope_by_application={}}=card.a17_review;
  const version=card.a17_review.version||record?.standard_version||'A17';
  const [application,setApplication]=useState(record?.application||'');
  const [note,setNote]=useState(record?.note||'');
  const [bounds,setBounds]=useState(record?.nd_bounds||{});
  const [scopeProofs,setScopeProofs]=useState(record?.scope_checks||{});
  const [confirmedCrUnit,setConfirmedCrUnit]=useState(record?.nd_bounds?.['Cr6+']?.unit==='ppm');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const nd=nd_by_application[application]||[];
  const unitNotes=nd_unit_notes[application]||[];
  const priorBounds=Object.entries(record?.nd_bounds||{});
  const scopes=scope_by_application[application]||[];
  const signedScopes=scope_by_application[record?.application]||[];
  function changeScope(key,field,value) {
    setScopeProofs(previous=>({...previous,[key]:{...previous[key],[field]:value}}));
  }
  const checkCrUnit=cr6_nd_unit==='unknown';
  function changeBound(key,field,value) {
    setBounds(previous=>({...previous,[key]:{...previous[key],[field]:value}}));
  }
  async function save(event) {
    event.preventDefault();
    if(busy)return;
    setBusy(true);setError('');
    try {
      if(!application||!note.trim())throw Error('请选择用途并填写本次复核依据。');
      const scopeChecks={};
      for(const scope of scopes) {
        const proof=scopeProofs[scope.key]||{};
        if(!proof.decision||!proof.source)throw Error('请逐条选择成分适用范围结论和证据来源。');
        if(proof.decision==='适用且不符合')throw Error('有适用条款不符合要求，请标记材料需补正。');
        scopeChecks[scope.key]=proof.source==='受控记录'?
          {decision:proof.decision,source:proof.source,record:(proof.record||'').trim()}:
          {decision:proof.decision,source:proof.source,page:Number(proof.page)};
      }
      const confirmedBounds={};
      for(const key of nd){
        if(key==='Cr6+'&&checkCrUnit&&!confirmedCrUnit)continue;
        const entry=bounds[key]||{};
        if(!String(entry.ppm??'').trim()&&!String(entry.page??'').trim())continue;
        const ppm=Number(entry.ppm),page=Number(entry.page);
        if(!(ppm>0&&ppm<=1000000&&Number.isInteger(page)&&page>=1))
          throw Error(key+' 的检出限和报告页码须一起填写。');
        confirmedBounds[key]={ppm,page,...(key==='Cr6+'&&checkCrUnit?{unit:'ppm'}:{})};
      }
      const stage=await ensureReview();
      await api('/api/action/a17_review',{task:task.id,material:card.material,revision:card.revision,customer,
        basis:card.basis,expected_round:stage.round_token,expected_versions:versions,a17_application:application,
        a17_review_note:note.trim(),a17_nd_bounds:confirmedBounds,...(version==='A18'&&{scope_checks:scopeChecks})});
      await refreshChecks();
    }catch(err){setError(err.message)}finally{setBusy(false)}
  }
  return <details className="a17-review" data-a17-review>
    <summary>{version} 特殊条款复核 · {record?'已记录':'待复核'}</summary>
    {record&&<details className="a17-reference"><summary>查看已登记的复核依据</summary>
      <p>{record.application} · {record.note}</p><small>{record.reviewer}　{localMinute(record.reviewed_at)}</small>
      {!!priorBounds.length&&<><p>当时人工登记的检出限</p><ul>{priorBounds.map(([key,b])=>
        <li key={key}>{key}　{b.ppm} ppm　报告第 {b.page} 页</li>)}</ul></>}
      {signedScopes.some(s=>record.scope_checks?.[s.key])&&<ul>{signedScopes.map(s=>{
        const proof=record.scope_checks?.[s.key];
        return proof&&<li key={s.key}>{s.name}（{s.cas}）· {s.scope} · {proof.decision} ·
          {proof.source==='受控记录'?' 受控记录 '+proof.record:' '+(proof.source==='TEST'?'RoHS':'MSDS')+' 原件第 '+proof.page+' 页'}</li>;
      })}</ul>}
    </details>}
    {editable&&<form className="admin-form" onSubmit={save}>
      <p className="a17-purpose">先选择材料实际用在哪里，再记录你核对的条款和报告页码。</p>
      <label>本次材料用途<select required value={application} onChange={e=>setApplication(e.target.value)}>
        <option value="">请选择用途</option>{Object.keys(nd_by_application).map(use=><option key={use}>{use}</option>)}</select></label>
      <label>复核依据<textarea required rows={2} maxLength={2000} value={note} onChange={e=>setNote(e.target.value)}
        placeholder="填写实际使用位置、核对的条款和原件页码。"/></label>
      {scopes.length>0&&<section aria-label="成分适用范围复核"><h4>逐条确认成分适用范围</h4>
        {scopes.map(s=>{
          const proof=scopeProofs[s.key]||{};
          return <fieldset key={s.key}><legend>{s.name}（{s.cas}）· 申报 {s.ppm} ppm</legend>
            <p>{s.reference} · {s.scope}</p><p>{s.requirement}</p>
            <label>适用范围结论<select required value={proof.decision||''} onChange={e=>changeScope(s.key,'decision',e.target.value)}>
              <option value="">请选择结论</option>{!s.exceeds&&<option>适用且符合</option>}
              {s.outside_allowed&&<option>不适用</option>}<option>适用且不符合</option></select></label>
            <label>证据来源<select required value={proof.source||''} onChange={e=>changeScope(s.key,'source',e.target.value)}>
              <option value="">请选择来源</option><option value="MSDS">MSDS 原件</option>
              <option value="TEST">RoHS 原件</option><option>受控记录</option></select></label>
            {proof.source==='受控记录'?<label>受控记录编号<input required maxLength={150} value={proof.record||''}
              onChange={e=>changeScope(s.key,'record',e.target.value)}/></label>:proof.source&&
              <label>证据页码<input type="number" required min="1" step="1" value={proof.page??''}
                onChange={e=>changeScope(s.key,'page',e.target.value)}/></label>}
          </fieldset>;
        })}</section>}
      {!!unitNotes.length&&<div className="a17-unit-note">{unitNotes.map(n=><p key={n}>{n}</p>)}</div>}
      {nd.length>0&&<details key={application} className="a17-bounds"><summary>按报告补充检出限 · {nd.join('、')}</summary>
        <p>对照同一样品的 MDL（方法检出限）栏填写 mg/kg 或 ppm 数值。原件未列数值时留空；如果本项因此无法判定，请向供应商补要适用报告。</p>
        {nd.some(key=>record?.nd_bounds?.[key])&&<p className="gap-note">已有数值来自上次人工登记。保存前请核对本版报告上的数值、单位和页码。</p>}
        {nd.map(key=>{
          const needsUnit=key==='Cr6+'&&checkCrUnit;
          return <fieldset key={key} className="a17-bound"><legend>{key}</legend>
            {needsUnit&&<label className="check"><input type="checkbox" checked={confirmedCrUnit} onChange={e=>setConfirmedCrUnit(e.target.checked)}/>已核实原件检出限单位为 mg/kg 或 ppm</label>}
            {(!needsUnit||confirmedCrUnit)&&<div className="a17-bound-inputs">
              <label>检出限（ppm）<input aria-label={key+' 检出限（ppm）'} type="number" min="0" step="any" max="1000000"
                value={bounds[key]?.ppm??''} onChange={e=>changeBound(key,'ppm',e.target.value)}/></label>
              <label>报告页码<input aria-label={key+' 原件页码'} type="number" min="1" step="1"
                value={bounds[key]?.page??''} onChange={e=>changeBound(key,'page',e.target.value)}/></label></div>}
          </fieldset>;
        })}</details>}
      <details className="a17-reference"><summary>查看 {version} 条款和标准原文</summary>
        <a href={'/api/standard-reference/'+version.toLowerCase()} target="_blank" rel="noreferrer">打开 {version} 认证规范</a>
        {requirements.length>0&&<ul>{requirements.map(item=><li key={item}>{item}</li>)}</ul>}</details>
      <button type="submit" disabled={busy}>{busy?'正在保存…':'保存 '+version+' 复核依据'}</button>
      <ErrorText error={error}/>
    </form>}
  </details>;
}
