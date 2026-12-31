import React,{useEffect,useId,useState} from 'react';
import {api,terms} from './domain';
import {Btn,ErrorText,Field,Panel,SupplierIdentity,useApp} from './ui';
import {useCatalog,CatalogControls} from './Catalog';
import {erpLabel,sourceModel} from './erpDisplay.js';
import './manual-vendor-issue.css';

const endpoint='/api/certifications/vendor';
const limit=100;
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


const available=r=>completeSource(r)&&!pendingIssue(r)&&!r.exempt&&r.active!==0;
const sameModel=(a,b)=>a&&b&&a.brand===b.brand&&a.mpn===b.mpn;
const model=row=>row.preview?.choices[row.index];
function ready(row){
  const p=row.preview;
  if(!p?.token||p.disabled||row.error)return false;
  return p.choices.length?model(row)&&!model(row).blocked:!p.linked&&(!row.mpn.trim()||!!row.brand.trim());
}

function OtherSuppliers({selected,onToggle}){
  const [query,setQuery]=useState('');
  const [revision,setRevision]=useState(0);
  const [result,setResult]=useState(null);
  const term=query.trim();
  useEffect(()=>{
    if(!term)return;
    const controller=new AbortController();
    const timer=setTimeout(async()=>{
      try{
        const data=await api(endpoint+'?'+new URLSearchParams({q:term}),undefined,controller.signal);
        if(!controller.signal.aborted)setResult({data});
      }catch(error){
        if(!controller.signal.aborted)setResult({error});
      }
    },180);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[term,revision]);
  const matches=result?.data;
  return <div className="issue-lookup">
    <Field label="厂商号码或名称" type="search" placeholder="搜索全部正式厂商" autoComplete="off" maxLength={100}
      value={query} onChange={value=>{if(value.trim()!==term)setResult(null);setQuery(value);}}/>
    <div className="hint" role="status">{term&&!result?'正在查找…':
      matches?.total>matches?.rows.length?'仅显示前 30 家，请输入更完整的号码或名称。':
      matches&&!matches.rows.length?'没有匹配的正式厂商。':'勾选后加入下方清单，可继续搜索其他厂商。'}</div>
    {result?.error&&<><ErrorText error={result.error}/>
      <Btn quiet onClick={()=>{setResult(null);setRevision(n=>n+1);}}>重新查找</Btn></>}
    {!!matches?.rows.length&&<div className="issue-options" aria-label="全库搜索结果">
      {matches.rows.map(({code,name})=>{
        const picked=selected.some(r=>r.supplier===code);
        return <label key={code} className="check"><input type="checkbox" checked={picked}
          disabled={!picked&&selected.length>=limit} onChange={()=>onToggle(code,name)}/>
          <span>{code} · {name}</span></label>;
      })}
    </div>}
  </div>;
}

function Recipient({code,row,onChange,onRemove}){
  const {supplier,name,preview,source,error}=row;
  useEffect(()=>{
    const controller=new AbortController();
    api(endpoint+'?'+new URLSearchParams({item:code,supplier}),undefined,controller.signal).then(p=>{
      if(controller.signal.aborted)return;
      if(p.item!==code||p.supplier!==supplier||(name&&p.name!==name))
        throw Error('料号或厂商信息已变化，请刷新供货关系。');
      const index=source?p.choices.findIndex(x=>sameModel(x,source)):p.choices.length===1?0:-1;
      if(source&&(!p.linked||index<0))throw Error('供货来源已变化，请刷新供货关系。');
      onChange({preview:p,index:index<0?'':String(index)});
    }).catch(err=>{if(!controller.signal.aborted)onChange({error:err});});
    return ()=>controller.abort();
  },[code,supplier]);
  const blocked=preview?.disabled||model(row)?.blocked;
  return <li>
    <div className="issue-heading">
      <SupplierIdentity code={supplier} name={preview?.name||name}/>
      <Btn link aria-label={'移除 '+supplier} onClick={onRemove}>移除</Btn>
    </div>
    {error?<ErrorText error={error}/>:!preview?<span role="status">正在核对当前料号与所选厂商…</span>:<>
      {preview.bom_only&&<p className="hint">使用产品 BOM 的料号和名称。{preview.description}</p>}
      {!preview.linked&&<p className="issue-verify">未登记该料号与厂商的供货关系。请核实实际供货情况，本次补发不会新增长期供货关系。</p>}
      {!preview.disabled&&<div className="issue-model">
        {preview.choices.length===1?<span>{preview.choices[0].label}</span>:preview.choices.length?
          <Field label="厂家及型号" aria-label={'厂家及型号 '+supplier} value={row.index} onChange={index=>onChange({index})}
            options={[[ '', '请选择厂家及型号'],...preview.choices.map((option,i)=>[String(i),option.label])]}/>:<>
          <Field label="厂家名称（选填）" value={row.brand} maxLength={200} onChange={brand=>onChange({brand})}/>
          <Field label="厂家型号（选填）" value={row.mpn} maxLength={200} onChange={mpn=>onChange({mpn})}/>
          {row.mpn.trim()&&!row.brand.trim()&&<span className="hint">填写厂家型号时请同时填写厂家名称。</span>}
        </>}
      </div>}
      {blocked&&<span role="alert" className="error-msg">{blocked}</span>}
    </>}
  </li>;
}

function Selection({code,items,form,onReset}){
  const {refresh,navigate}=useApp();
  const [picked,setPicked]=useState(null);
  const [other,setOther]=useState(false);
  const [reason,setReason]=useState('');
  const [confirmed,setConfirmed]=useState(false);
  const [attempt,setAttempt]=useState(false);
  const [receipt,setReceipt]=useState(null);
  const hintId=useId();
  const sources=useCatalog('relations',{item:code,eligible:'1',profile:'1'},!!code,100);
  const missing=code&&!sources.loading&&!sources.error&&!sources.total;
  const all=useCatalog('relations',{item:code},!!missing);
  const selected=picked||[];
  const item=items.rows.find(r=>r.code===code);
  const choices=sources.rows.filter(available);
  const only=choices.length===1&&sources.total===sources.rows.length?choices[0]:null;
  const fresh=(supplier,name,source)=>({supplier,name,source,brand:'',mpn:'',index:''});
  useEffect(()=>{
    if(code&&picked===null&&!sources.loading&&!sources.error)
      setPicked(only?[fresh(only.supplier,only.supplier_name,only)]:[]);
  },[code,picked,sources.loading,sources.error,only]);
  function edited(){setAttempt(false);setConfirmed(false);}
  function toggle(supplier,name,source){
    edited();
    setPicked(old=>{
      const list=old||[];
      if(list.some(r=>r.supplier===supplier))return list.filter(r=>r.supplier!==supplier);
      return list.length>=limit?list:[...list,fresh(supplier,name,source)];
    });
  }
  function change(supplier,patch){
    edited();
    setPicked(list=>list.map(r=>r.supplier===supplier?{...r,...patch}:r));
  }
  const needsConfirm=selected.length>1||selected.some(r=>r.preview&&!r.preview.linked);
  const hint=!code?'请输入完整物料编码，或从候选中选择。':
    !selected.length?sources.loading?'正在核对物料和供货关系…':
      missing&&!item&&!all.total&&!items.error&&!items.loading&&!all.loading?'未找到该物料，请核对完整料号。':
      '请选择供货来源，或点「其他」查找厂商。':
    selected.some(r=>!r.preview&&!r.error)?'正在核对所选厂商…':
    !selected.every(ready)?'请核对厂家型号，移除不可下发的厂商后再提交。':
    !reason.trim()?'请填写补发原因。':needsConfirm&&!confirmed?'请先确认所选厂商。':'';
  let check='';
  if(missing&&!all.error&&!all.loading&&!items.loading&&!selected.length){
    const hold=all.rows.find(r=>r.supply_hold)?.supply_hold;
    const diagnosis=all.total?all.rows.some(r=>r.active)?'存在供货关系，但供应商已停用':hold||'供货关系或对应供应商已停用':
      item?'尚未匹配到供货关系':'未查到有效供货来源';
    check='GPM 物料 '+code+' '+diagnosis+'。请核对 ERP 和 MES 的分销商代码、启用状态及制造商型号，已停用的关系需另行核实。';
  }else if(sources.rows.length&&!choices.length&&sources.rows.some(r=>!completeSource(r))){
    check='GPM 物料 '+code+' 的供货资料不全。请 ERP 核对并补齐供应商代码、品牌和厂家型号后重新同步。';
  }
  async function issue(){
    const recipients=selected.map(r=>{
      const {token,linked}=r.preview;
      const choice=model(r);
      return {supplier:r.supplier,token,linked,...(!linked&&{verified_supplier:confirmed}),
        ...(choice?{index:Number(r.index),brand:choice.brand,mpn:choice.mpn}:{brand:r.brand.trim(),mpn:r.mpn.trim()})};
    });
    const result=await api(endpoint+'/selection',{item:code,reason:reason.trim(),recipients,confirm:true});
    setReceipt(result.tasks);
    let warning='';
    try{await refresh();}catch{warning=' 列表刷新失败，请稍后刷新查看。';}
    return '已向 '+result.created+' 家厂商下发认证任务。'+warning;
  }
  const refreshButton=code&&<Btn quiet disabled={form.busy} onClick={onReset}>刷新供货关系</Btn>;
  if(receipt)return <>
    {form.feedback}
    {receipt.map(t=><div key={t.task_id} className="actions">
      <SupplierIdentity code={t.supplier} name={selected.find(r=>r.supplier===t.supplier)?.preview.name}/>
      <Btn link onClick={()=>navigate(terms.history,{task:t.task_id})}>查看流程 {t.flow_no}</Btn>
    </div>)}
    {refreshButton}
  </>;
  return <>
    {item&&<p className="hint">{item.description}</p>}
    <fieldset className="issue-picker" disabled={form.busy||!code}>
      <legend>供货来源（可多选）</legend>
      <p className="hint">只有一条可用来源时自动选中。每家厂商选择一个厂家型号，未列出的厂商可从「其他」添加。</p>
      {!!sources.rows.length&&<div className="issue-options">
        {sources.rows.map(r=>{
          const picked=selected.find(x=>x.supplier===r.supplier);
          const checked=Boolean(picked&&sameModel(model(picked)||picked.source,r));
          return <div className="issue-option" key={JSON.stringify([r.supplier,r.mpn,r.brand])}>
            <label className="check"><input type="checkbox" checked={checked}
              disabled={!available(r)||(!checked&&(!!picked||selected.length>=limit))}
              onChange={()=>toggle(r.supplier,r.supplier_name,r)}/><span>{issueLabel(r)}</span></label>
            {pendingIssue(r)&&<Btn link onClick={()=>navigate(terms.history,{task:r.task_id})}>查看流程 {r.flow_no||'#'+r.task_id}</Btn>}
          </div>;
        })}
      </div>}
      {code&&<CatalogControls catalog={sources}/>}
      {missing&&all.error&&<CatalogControls catalog={all}/>}
      <Btn quiet aria-expanded={other} onClick={()=>{setOther(v=>!v);setPicked(v=>v||[]);}}>其他</Btn>
      {other&&<OtherSuppliers selected={selected} onToggle={toggle}/>}
      {selected.length>0&&<>
        <div className="issue-heading"><strong>已选厂商（{selected.length} 家）</strong>
          <Btn link onClick={()=>{setPicked([]);edited();}}>清空选择</Btn></div>
        {selected.length===limit&&<p className="hint">一次最多选择 {limit} 家。</p>}
        <ul className="issue-recipients">{selected.map(row=><Recipient key={row.supplier} code={code} row={row}
          onChange={patch=>change(row.supplier,patch)} onRemove={()=>toggle(row.supplier)}/>)}</ul>
      </>}
    </fieldset>
    {check&&<ErpCheckMessage key={check} text={check}/>}
    <form onSubmit={event=>{
      if(form.busy||hint)return event.preventDefault();
      setAttempt(true);form.submit(event,issue);
    }}>
      <div className="admin-inline-fields">
        <Field label="补发原因" required value={reason} maxLength={1000} disabled={form.busy||!selected.length}
          placeholder="填写核实依据与补发原因" onChange={value=>{setReason(value);edited();}}/>
        {needsConfirm&&<label className="check"><input type="checkbox" checked={confirmed} disabled={form.busy||!selected.every(ready)||!reason.trim()}
          onChange={e=>setConfirmed(e.target.checked)}/>我已核实以上 {selected.length} 家厂商为 {code} 的实际供货厂商，并确认向所选厂商下发。</label>}
        <button type="submit" disabled={form.busy||!!hint} aria-describedby={hintId}>{form.busy?'正在下发…':'下发任务'}</button>
        {refreshButton}
        <span id={hintId} role="status" className="hint">{hint}</span>
      </div>
    </form>
    {attempt&&form.feedback}
  </>;
}

export default function ManualVendorIssue({form}){
  const [item,setItem]=useState('');
  const [revision,setRevision]=useState(0);
  const itemId=useId();
  const code=item.trim();
  const items=useCatalog('items',{q:code},!!code);
  return <Panel title="补发物料环保认证">
    <div className="admin-inline-fields">
      <Field label="物料编码" value={item} disabled={form.busy} onChange={value=>{
        if(value.trim()!==code)items.setPage(1);
        setItem(value);
      }} list={itemId} required/>
      <datalist id={itemId}>{items.rows.map(i=><option key={i.code} value={i.code}>{i.description}</option>)}</datalist>
    </div>
    {(items.error||items.total>items.limit)&&<div aria-label="候选物料"><CatalogControls catalog={items}/></div>}
    <Selection key={JSON.stringify([code,revision])} code={code} items={items} form={form}
      onReset={()=>{setRevision(v=>v+1);items.retry();}}/>
  </Panel>;
}
