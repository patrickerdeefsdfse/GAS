import React,{useState,useEffect} from 'react';
import {api,terms} from './domain';
import {Btn,ErrorText,Field,SupplierIdentity,useApp} from './ui';

const endpoint='/api/certifications/vendor';

function useLookup(query,revision){
  const [result,setResult]=useState(null);
  useEffect(()=>{
    if(!query)return;
    const controller=new AbortController();
    const timer=setTimeout(async()=>{
      try{
        const data=await api(endpoint+'?'+query,undefined,controller.signal);
        if(!controller.signal.aborted)setResult({query,revision,data});
      }catch(error){
        if(!controller.signal.aborted)setResult({query,revision,error});
      }
    },180);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[query,revision]);
  if(!query)return {};
  return result?.query===query&&result.revision===revision?result:{loading:true};
}

export default function ManualVendorIssue({code,itemInput,form}){
  const [q,setQuery]=useState('');
  const [supplier,setSupplier]=useState('');
  const [revision,setRevision]=useState(0);
  const list=useLookup(q.trim()&&new URLSearchParams({q:q.trim()}).toString(),revision);
  const preview=useLookup(code&&supplier&&new URLSearchParams({item:code,supplier}).toString(),revision);
  const records=list.data?.rows||[];
  return <>
    <p className="hint">输入厂商号码或名称，从全部启用的正式厂商中查找。选定厂商后，系统会核对当前料号的供货关系。</p>
    <div className="admin-inline-fields">
      {itemInput}
      <Field label="厂商号码或名称" placeholder="输入号码或名称" autoComplete="off" maxLength={100}
        value={q} disabled={form.busy} onChange={v=>{setQuery(v);setSupplier('');setRevision(n=>n+1);}}/>
      <Field label="接收厂商" value={supplier} disabled={form.busy||!records.length} onChange={v=>setSupplier(v)}
        options={[['',list.loading?'正在查找…':list.data&&!records.length?'没有匹配的正式厂商':'请选择厂商'],
          ...records.map(r=>[r.code,r.code+' · '+r.name])]}/>
      {q.trim()&&<Btn quiet disabled={form.busy} onClick={()=>setRevision(n=>n+1)}>重新核对</Btn>}
    </div>
    <ErrorText error={list.error||preview.error}/>
    <div className="hint" role="status">
      {list.data?.total>records.length&&'仅显示前 30 家，请输入更完整的号码或名称。'}
      {supplier&&!code&&'请输入完整的物料编码。'}
      {preview.loading&&'正在核对当前料号与所选厂商…'}
    </div>
    {preview.data&&<VendorConfirmation key={revision+'-'+preview.data.token} data={preview.data} form={form}/>}
  </>;
}

function VendorConfirmation({data,form}){
  const {refresh,navigate}=useApp();
  const {item,description,supplier,name,choices,linked,disabled,token}=data;
  const [choice,setChoice]=useState(choices.length===1?'0':'');
  const [brand,setBrand]=useState('');
  const [mpn,setMpn]=useState('');
  const [reason,setReason]=useState('');
  const [confirmed,setConfirmed]=useState(false);
  const [attempt,setAttempt]=useState(false);
  const [receipt,setReceipt]=useState(null);
  const selected=choices[choice];
  const blocked=disabled||selected?.blocked;
  const ready=token&&!blocked&&(!choices.length||selected)&&(!mpn.trim()||brand.trim())&&reason.trim()&&confirmed&&!receipt&&!form.busy;
  function edit(set){return v=>{set(v);setConfirmed(false);setAttempt(false);};}
  function submit(event){
    if(!ready)return event.preventDefault();
    setAttempt(true);
    form.submit(event,async()=>{
      const result=await api(endpoint,{item,supplier,token,confirm:true,reason:reason.trim(),
        ...(selected?{index:Number(choice)}:{brand:brand.trim(),mpn:mpn.trim()})});
      setReceipt(result);
      let message='任务 '+result.flow_no+' 已下发。';
      try{await refresh();}catch{message+=' 列表刷新失败，请稍后刷新查看。';}
      return message;
    });
  }
  return <form onSubmit={submit}>
    <p><strong>{item}</strong>　{description}　→　<SupplierIdentity code={supplier} name={name}/></p>
    {!receipt&&<>
      <p className="hint">{data.bom_only&&'使用产品 BOM 的料号和名称。'}
        {linked?'已匹配该料号的供货关系。':'未登记该料号与厂商的供货关系。请确认实际供货情况，本次补发不会新增长期供货关系。'}</p>
      {!disabled&&<div className="admin-inline-fields">
        {choices.length?<Field label="厂家及型号" required value={choice} disabled={form.busy} onChange={edit(setChoice)}
          options={[[ '', '请选择厂家及型号'],...choices.map((row,i)=>[String(i),row.label])]}/>:<>
          <Field label="厂家名称（选填）" value={brand} maxLength={200} disabled={form.busy} onChange={edit(setBrand)}/>
          <Field label="厂家型号（选填）" value={mpn} maxLength={200} disabled={form.busy} onChange={edit(setMpn)}/>
        </>}
        <Field label="补发原因" placeholder="填写核实依据与原因" required maxLength={1000}
          value={reason} disabled={form.busy} onChange={edit(setReason)}/>
      </div>}
      {blocked?<p role="status">{blocked}</p>:<>
        {mpn.trim()&&!brand.trim()&&<p className="hint">填写厂家型号时请同时填写厂家名称。</p>}
        <div className="admin-inline-fields">
          <label className="check"><input type="checkbox" checked={confirmed} required disabled={form.busy}
            onChange={e=>setConfirmed(e.target.checked)}/>我已核实 {supplier} {name} 为 {item} 的实际供货厂商，并确认向该厂商下发。</label>
          <button disabled={!ready}>{form.busy?'正在下发…':'下发任务'}</button>
        </div>
      </>}
    </>}
    {attempt&&form.feedback}
    {receipt&&<Btn link onClick={()=>navigate(terms.history,{task:receipt.task_id})}>查看流程 {receipt.flow_no}</Btn>}
  </form>;
}
