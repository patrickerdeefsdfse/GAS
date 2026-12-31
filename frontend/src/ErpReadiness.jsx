import React,{useState} from 'react';
import {api} from './domain';
import {erpLabel} from './erpDisplay';
import {ErrorText,Table,useApp} from './ui';
import BulkJobs from './BulkJobs';

const path='/api/erp-console/readiness';
const base='/api/certifications/batch/';
const fmt=x=>(x||0).toLocaleString('zh-CN');
const cols={day:'接收日期',syncpart:'物料',syncsupplier:'供应商',syncpartmpnrel:'制造商型号',
  syncpartsupplierrel:'供货关系',syncbom:'BOM',syncflow:'认证申请',pending:'申请待处理',failed:'申请失败',rate:'申请处理率'};

export function ErpReadiness(){
  const [busy,setBusy]=useState(false),[result,setResult]=useState(null),[error,setError]=useState('');
  async function check(){
    setBusy(true);setError('');setResult(null);
    try{setResult(await api(path));}catch(e){setError(e.message);}finally{setBusy(false);}
  }
  const stats=result?.stats||{};
  const days=(result?.days||[]).map(d=>Object.fromEntries(Object.keys(cols).map(k=>[k,k==='day'?d.day:
    k==='rate'?(d.syncflow?((d.applied||0)*100/d.syncflow).toFixed(1)+'%':'—'):fmt(d[k])])));
  return <details className="panel">
    <summary>ERP 接收趋势与供应商办理情况</summary>
    <div className="toolbar"><button disabled={busy} onClick={check}>{busy?'正在核对…':'核对最近 7 天'}</button>
      <a href={path+'.xlsx'} download>下载暂存、跨分销商复核及启用供应商清单</a></div>
    <ErrorText error={error}/>
    {result&&<>
      <p>ERP 已启用的正式供应商 {fmt(stats.total)} 家，已激活 {fmt(stats.active)} 家，待激活 {fmt(stats.inactive)} 家，无启用账号 {fmt(stats.missing)} 家。缺业务邮箱 {fmt(stats.no_contact)} 家，关闭推送 {fmt(stats.muted)} 家。</p>
      <p>ERP 认证暂存 {fmt(stats.held)} 条，涉及 {fmt(stats.vendors)} 家供应商。同料号、品牌、型号对应多家分销商的在办申请共 {fmt(stats.shared)} 组，按分销商独立办理。</p>
      <Table rows={days} cols={Object.keys(cols)} columnLabels={cols} headerFilters={false}/>
      <p className="hint">按北京时间统计接口各接收批次的报文行数，含重传。处理率为当前回执已处理行数占当天认证申请行数的比例，含复用和跳过。具体缺口见「待匹配复核」。</p>
    </>}
  </details>;
}

export function ManualBatch(){
  const {data,refresh}=useApp();
  const [file,pick]=useState(null),[preview,set]=useState(null),[busy,wait]=useState(false);
  const [message,note]=useState(''),[error,fail]=useState('');
  if(data.user.role!=='reviewer')return null;
  const ready=preview?.items.filter(r=>!r.error)||[];
  const vendors=new Set(ready.map(x=>x.supplier)).size;
  async function run(issue,choices=null){
    if(busy)return;
    if(issue&&!window.confirm('确认向 '+vendors+' 家供应商下发 '+ready.length+' 条物料认证任务？将按业务联系人配置生成邮件通知。'))return;
    wait(true);fail('');note('');
    try{
      if(issue){
        const result=await api(base+'confirm',{token:preview.token,confirm:true});
        set(null);note('已下发 '+result.created+' 条认证任务，可在流程查询中核对。');
        refresh().catch(()=>fail('任务已创建，页面刷新失败，请在流程查询中核对。'));
      }else{
        const form=new FormData();
        form.set('file',file);
        if(choices){
          for(const [line,key] of Object.entries(choices))if(key)form.set('source-'+line,key);
          // A previous confirmation must never survive a failed recheck.
          set(current=>({...current,token:''}));
        }else set(null);
        set(await api(base+'preview',form));
      }
    }catch(e){fail(e.message);set(null);}finally{wait(false);}
  }
  function changeSource(row,key){
    const selections=Object.fromEntries(preview.items.filter(r=>r.choice).map(r=>[r.line,r.choice]));
    selections[row.line]=key;
    run(false,selections);
  }
  function cell(field,row){
    if(field==='brand'||field==='mpn')return erpLabel(row[field])||'—';
    if(field==='result'&&row.options?.length)return <div>
      <select disabled={busy} aria-label={'第 '+row.line+' 行供货来源'} value={row.choice||''}
        onChange={event=>changeSource(row,event.target.value)}>
        <option value="">请选择供货来源</option>
        {row.options.map(option=><option value={option.key} key={option.key}>{option.label}</option>)}
      </select>
      <div>{row.result}</div>
    </div>;
  }
  return <>
    <BulkJobs kind="certification"/>
    <details className="panel">
    <summary>批量补发物料环保认证</summary>
    <p className="hint">每次最多 100 行。必填物料编码、供应商编码（分销商 CODE）和补发原因。同一料号按供应商编码分别下发。唯一来源与原表品牌型号不一致时，以原表填写的品牌和型号为准。留空或填“/”时按供货关系匹配。有多个来源时可在预览中选择。原型号停用或飞玥将自己填为品牌时只跳过该行。编码和型号请按文本填写，保留开头的 0。确认前请核对供应商名称。</p>
    <div className="toolbar"><a download href={base+'template.xlsx'}>下载补发模板</a>
      <label>补发名单<input type="file" accept=".xlsx" disabled={busy} onChange={e=>{pick(e.target.files[0]);set(null);fail('');note('');}}/></label>
      <button type="button" disabled={!file||busy} onClick={()=>run(false)}>预览并核对</button></div>
    {busy&&<p role="status">处理中，请稍候…</p>}
    {message&&<p role="status">{message}</p>}<ErrorText error={error}/>
    {preview&&<>
      <p>共 {preview.items.length} 行，可下发 {ready.length} 条，涉及 {vendors} 家供应商。其余行不会下发。预览 15 分钟内有效。</p>
      <div style={{maxHeight:'22rem',overflow:'auto'}}>
        <Table rows={preview.items.map(r=>({...r,result:[r.source_note,r.error||'可下发'].filter(Boolean).join('。')}))}
          cols={['line','item','supplier','name','brand','mpn','reason','result']} headerFilters={false} renderCell={cell}
          columnLabels={{line:'行号',item:'物料编码',supplier:'供应商编码',name:'供应商名称',brand:'品牌',mpn:'厂家型号',reason:'补发原因',result:'核对结果'}}/>
      </div>
      <button type="button" disabled={busy||!preview.token||!ready.length} onClick={()=>run(true)}>确认下发全部可发项（{ready.length}）</button>
    </>}
    </details>
  </>;
}
