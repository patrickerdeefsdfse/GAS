import React,{useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {Panel,SupplierIdentity} from './ui';
import {base,kinds,post,useOperation,useQuery,verdicts} from './mineralUi';
import {localMinute} from './domain';

export function Feedback({value}){
  return value?<p className={value.error?'error':'hint'} role={value.error?'alert':'status'}>{value.text}</p>:null;
}

function defaultDue(today){
  const dt=new Date(today+'T00:00:00Z');
  if(!Number.isFinite(+dt))return '';
  const day=dt.getUTCDate();dt.setUTCDate(1);dt.setUTCMonth(dt.getUTCMonth()+1);
  const end=new Date(+dt);end.setUTCMonth(end.getUTCMonth()+1);end.setUTCDate(0);
  dt.setUTCDate(Math.min(day,end.getUTCDate()));return dt.toISOString().slice(0,10);
}

function PagedRows({rows,children}){
  const [index,setIndex]=useState(0);
  const size=12,pages=Math.ceil(rows.length/size),page=Math.max(0,Math.min(index,pages-1));
  return <>{children(rows.slice(page*size,(page+1)*size))}
    {pages>1&&<div className="min-pager"><button type="button" className="quiet" disabled={!page} onClick={()=>setIndex(page-1)}>上一页</button>
      <span>{page+1} / {pages}</span><button type="button" className="quiet" disabled={page+1>=pages} onClick={()=>setIndex(page+1)}>下一页</button></div>}</>;
}

function ImportPreview({preview,add,clear}){
  const {items,issues=[]}=preview;
  return <section className="min-preview" aria-label="导入预览">
    <div className="min-slot-title"><strong>导入预览 · {preview.filename}</strong>
      <button type="button" className="link" onClick={clear}>取消导入</button></div>
    <p role="status">共 {preview.total_rows} 行，匹配 {items.length} 家，重复 {preview.duplicate_count} 行，无效 {preview.invalid_count} 行。</p>
    {issues.length>0&&<details open><summary>查看未加入的行（{issues.length}）</summary>
      <PagedRows rows={issues}>{rows=><div className="min-scroll"><FlexibleTable tableId="mineral-import-issues">
        <thead><tr><th>Excel 行号</th><th>供应商编码</th><th>原因</th></tr></thead>
        <tbody>{rows.map((row,i)=><tr key={i}><td>{row.row}</td><td>{row.code||'—'}</td><td>{row.reason}</td></tr>)}</tbody>
      </FlexibleTable></div>}</PagedRows></details>}
    {items.length>0&&<><PagedRows rows={items}>{rows=><div className="min-scroll"><FlexibleTable tableId="mineral-import-matches">
      <thead><tr><th>供应商编码</th><th>供应商名称</th><th>近一年原厂</th></tr></thead>
      <tbody>{rows.map(s=><tr key={s.code}><td>{s.code}</td><td>{s.name}</td><td><FactoryNames supplier={s}/></td></tr>)}</tbody>
    </FlexibleTable></div>}</PagedRows>
      <div className="min-filters"><button type="button" onClick={()=>{add(items);clear();}}>加入匹配的供应商</button>
        <small>仅加入下方待发名单，不会立即下发。</small></div></>}
  </section>;
}

function FactoryNames({supplier}){
  const names=supplier.factories||[],erp=(supplier.erp_factories||[]).filter(v=>!names.includes(v));
  function show(values){
    return values.length<=3?values.join('、'):
      <details><summary>{values.slice(0,2).join('、')} 等 {values.length} 家</summary>{values.slice(2).join('、')}</details>;
  }
  if(!names.length&&!erp.length)return <span className="hint">未匹配，需手工填写</span>;
  return <div className="min-factory-labels" title={[...names,...erp].join('、')}>
    {!!names.length&&<div>近一年调查 · {show(names)}</div>}{!!names.length&&!!erp.length&&' · '}
    {!!erp.length&&<div>ERP 候选 · {show(erp)}</div>}</div>;
}

function targets(s){
  const distinct=new Map();
  for(const raw of [...s.checked,...s.manual.split(/[\n；;]+/)]){
    const name=raw.trim(),key=name.toLowerCase();
    if(name&&!distinct.has(key))distinct.set(key,name);
  }
  return [...distinct.values()];
}

function FactorySelect({supplier:s,update}){
  const recent=s.factories||[],erp=(s.erp_factories||[]).filter(name=>!recent.includes(name));
  const n=targets(s).length;
  function options(names){
    return <div className="min-checks">{names.map(name=><label key={name} className="min-checkbox">
      <input type="checkbox" checked={s.checked.includes(name)} onChange={e=>update({checked:e.target.checked?
        [...s.checked,name]:s.checked.filter(a=>a!==name)})}/>{name}</label>)}</div>;
  }
  const choices=<>{recent.length>0&&<><div className="min-slot-title"><small>近一年调查记录</small>
      <button type="button" className="link" onClick={()=>update({checked:[...new Set([...s.checked,...recent])]})}>全选近一年原厂</button>
      <button type="button" className="link" onClick={()=>update({checked:[]})}>取消勾选</button></div>{options(recent)}</>}
    {erp.length>0&&<><small>ERP 候选，请核对后勾选</small>{options(erp)}</>}</>;
  return <><div className="min-slot-title"><strong className={!n?'min-warning':''}>{n?'已选 '+n+' 家原厂':'请选择或补充原厂'}</strong></div>
    {recent.length+erp.length>4?<details><summary>查看或调整原厂名单（{recent.length+erp.length} 家）</summary>{choices}</details>:choices}
    {!recent.length&&<small className="hint">近一年没有可用的调查记录。</small>}
    <details open={(!recent.length&&!erp.length)||!!s.manual||undefined}><summary>手工补充原厂</summary>
      <textarea aria-label={s.code+' 的其他原厂'} rows="2" placeholder="每行一家，请填写实际原厂全称" value={s.manual}
        onChange={e=>update({manual:e.target.value})}/></details>
  </>;
}

function NewSurvey({today,onIssued}){
  const [suppliers,setSuppliers]=useState([]),[search,setSearch]=useState(''),[issued,setIssued]=useState(false);
  const [byFactory,setByFactory]=useState(false),[preview,setPreview]=useState(null),[focus,setFocus]=useState('');
  const term=search.trim();
  const lookup=useQuery(term?'/suppliers?q='+encodeURIComponent(term)+(byFactory?'&by=factory':''):'');
  const {busy,feedback,run}=useOperation();
  function add(items,filter=''){
    setFocus('');
    setSuppliers(previous=>{
      const selected=new Map(previous.map(s=>[s.code,s]));
      for(const row of items){
        const old=selected.get(row.code);
        if(old&&!filter)continue;
        const matches=(row.factories||[]).filter(name=>!filter||name.toLowerCase().includes(filter.toLowerCase()));
        const checked=[...new Set([...(old?.checked||[]),...matches])];
        selected.set(row.code,{...row,checked,manual:old?.manual||''});
      }
      return [...selected.values()];
    });
  }
  function importList(e){
    const file=e.target.files[0];e.target.value='';if(!file)return;
    const body=new FormData();body.set('file',file);
    setPreview(null);
    run(()=>post('/suppliers/preview',body),result=>{setPreview({...result,filename:file.name});});
  }
  const groups=suppliers.map(s=>({code:s.code,factories:targets(s)}));
  const missing=groups.filter(s=>!s.factories.length||s.factories.some(v=>v.length>180));
  const count=groups.reduce((n,s)=>n+s.factories.length,0);
  const blocked=!!(preview||!count||missing.length||count>2000);
  function submit(e){
    e.preventDefault();
    if(blocked||busy||!window.confirm('确认向 '+suppliers.length+' 家供应商下发 '+count+' 条原厂调查？每个原厂独立填报。'))return;
    const body=Object.fromEntries(new FormData(e.currentTarget));
    body.year=Number(body.year);body.suppliers=groups;
    run(()=>post('/tasks',body),result=>{setIssued(true);return '已向 '+suppliers.length+' 家供应商下发 '+result.count+' 条调查，邮件发送情况可在调查详情查看。';});
  }
  const matches=lookup.data?.items||[];
  const visible=focus?suppliers.filter(s=>s.code.includes(focus.trim())||s.name.includes(focus.trim())):suppliers;
  return <Panel title="发起供应商矿产调查">
    {issued?<><Feedback value={feedback}/><button type="button" onClick={onIssued}>查看调查台账</button></>:
    <form onSubmit={submit} className="min-form"><fieldset disabled={busy}>
      <div className="min-filters"><label>调查主题<input name="title" required maxLength={200}/></label>
        <label>调查年度<input name="year" type="number" min="2000" max="2100" defaultValue={String(today||'').slice(0,4)} required/></label>
        <label>完成时限<input name="due" type="date" min={today} defaultValue={defaultDue(today)} required/></label></div>
      <label>填报要求<textarea name="requirements" rows="3" maxLength={4000}/></label>
      <h3>选择调查对象</h3>
      <div className="min-target-tools">
        <div><div className="min-choice-buttons">{['按供应商查找','按原厂查找'].map((label,i)=>
          <button type="button" key={label} className="quiet" aria-pressed={byFactory===!!i}
            onClick={()=>{setByFactory(!!i);setSearch('');}}>{label}</button>)}</div>
          <input type="search" value={search} onChange={e=>setSearch(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault()}}
            placeholder={byFactory?'输入原厂名称，查找相关供应商':'输入供应商编码或名称'} aria-label={byFactory?'搜索原厂':'搜索供应商'}/></div>
        <div><strong>Excel 批量导入</strong>
          <a className="min-template-link" href={base+'/supplier-template.xlsx'} download>下载供应商编码模板</a>
          <label>上传名单，预览匹配结果<input type="file" accept=".xlsx" onChange={importList}/></label></div>
      </div>
      {term&&<div className="min-search-results">{lookup.error?<p role="alert">{lookup.error}</p>:!lookup.data?'正在查询…':!matches.length?'没有匹配的供应商。':
        <>{byFactory&&<div className="min-slot-title"><span>找到 {matches.length} 家供应商，仅预选名称匹配的调查原厂。</span>
          <button type="button" onClick={()=>add(matches,term)}>加入本次查询结果</button></div>}
          {matches.length===50&&<small>仅显示前 50 条，请输入更完整的名称或编码缩小范围。</small>}
          {matches.map(s=><div key={s.code} className="min-search-option">
            <SupplierIdentity code={s.code} name={s.name}/><div><FactoryNames supplier={s}/></div>
            <button type="button" className="quiet" disabled={!byFactory&&suppliers.some(a=>a.code===s.code)}
              onClick={()=>add([s],byFactory?term:'')}>{!byFactory&&suppliers.some(a=>a.code===s.code)?'已加入':'加入'}</button>
          </div>)}</>}</div>}
      {preview&&<ImportPreview preview={preview} add={add} clear={()=>setPreview(null)}/>}
      {suppliers.length>0&&<><div className="min-slot-title"><h3>待发名单 · {suppliers.length} 家供应商，{count} 条原厂调查</h3>
        {suppliers.length>12&&<input type="search" aria-label="查找已选供应商" placeholder="查找已选供应商" value={focus}
          onKeyDown={e=>{if(e.key==='Enter')e.preventDefault()}} onChange={e=>setFocus(e.target.value)}/>}</div>
        <p className="hint">按近一年调查记录带出原厂，请核对勾选范围。每家供应商每个原厂单独下发一条调查。</p>
        <PagedRows key={focus} rows={visible}>{rows=><div className="min-scroll"><FlexibleTable tableId="mineral-selected-suppliers" className="min-selected"><thead><tr><th>供应商</th><th>联系邮箱</th><th data-keep="true">本次调查的原厂</th><th data-keep="true">操作</th></tr></thead>
          <tbody>{rows.map(s=><tr key={s.code}><td><SupplierIdentity code={s.code} name={s.name}/></td>
            <td>{s.emails?.length?s.emails.join('、'):'未登记'}</td>
            <td data-keep="true"><FactorySelect supplier={s} update={patch=>setSuppliers(old=>old.map(r=>r.code===s.code?{...r,...patch}:r))}/></td>
            <td data-keep="true"><button type="button" className="link" onClick={()=>setSuppliers(all=>all.filter(a=>a.code!==s.code))}>移除</button></td></tr>)}</tbody>
        </FlexibleTable>{!visible.length&&<p>当前关键词未匹配待发名单。</p>}</div>}</PagedRows></>}
      {missing.length>0&&<p className="min-warning">有 {missing.length} 家供应商需核对原厂。每家至少选 1 个原厂，名称不超过 180 字。请先检查 {missing[0].code}。</p>}
      {count>2000&&<p className="min-warning">每批最多 2000 条原厂调查，请分批下发。</p>}
      <Feedback value={feedback}/>
      <button type="submit" disabled={blocked}>下发调查{count?'（'+count+' 条）':''}</button>
    </fieldset></form>}
  </Panel>;
}

function Policy({resource,onUpdate}){
  const [mapping,setMapping]=useState(resource.mapping||{}),[exception,setException]=useState(Boolean(resource.exception_enabled));
  const {run,feedback,busy}=useOperation();
  return <Panel title="CMRT 判定规则"><form className="min-form" onSubmit={e=>{
    e.preventDefault();run(()=>post('/policy',{mapping,exception_enabled:exception}),r=>{onUpdate();return impact(r);});}}>
    <div className="min-filters">{['Conformant','Active','Non-Conformant'].map(key=><label key={key}>{key}
      <select required value={mapping[key]||''} onChange={e=>setMapping(x=>({...x,[key]:e.target.value}))}>
        <option value="" disabled>请选择</option>{['compliant','pending','noncompliant','unlisted'].map(v=><option key={v} value={v}>{verdicts[v][0]}</option>)}</select></label>)}</div>
    <label className="min-checkbox"><input type="checkbox" checked={exception} onChange={e=>setException(e.target.checked)}/>允许供应商在异议复核期间临时提交</label>
    <button type="submit" disabled={busy}>保存判定规则</button><Feedback value={feedback}/></form></Panel>;
}

function impact(r){
  return r.impact?'已保存。本次涉及 '+r.impact.suppliers+' 家供应商、'+r.impact.factories+' 家原厂、'+r.impact.reports+' 份报告。':'已保存。';
}

function Resources(){
  const [rev,setRev]=useState(0),[kind,setKind]=useState('CMRT');
  const resource=useQuery('/resources',rev),{run,feedback,busy}=useOperation();
  function retire(row){
    if(busy||row.active||!window.confirm('确认删除历史版本「'+(kinds[row.kind]||row.kind)+' · '+row.version+'」？此操作将从列表移除旧版，已下发调查使用的资料仍可追溯。'))return;
    run(()=>post('/resources/'+encodeURIComponent(row.id)+'/retire',{}),()=>{
      setRev(n=>n+1);return '已删除历史版本「'+row.version+'」。';
    });
  }
  return <><Panel title="调查模板、指南与季度清单"><form className="min-form" onSubmit={e=>{
    e.preventDefault();const form=e.currentTarget,body=new FormData(form);
    run(()=>post('/resources',body),r=>{form.reset();setKind('CMRT');setRev(n=>n+1);return impact(r);});}}>
    <div className="min-filters"><label>资料类型<select name="kind" value={kind} onChange={e=>setKind(e.target.value)}>{Object.entries(kinds).map(([k,v])=><option value={k} key={k}>{v}</option>)}</select></label>
      <label>版本<input name="version" maxLength={80} placeholder={kind==='RMAP'?'例如 2026-Q4':'版本号'} required/></label>
      <label>文件<input key={kind} name="file" type="file" accept={kind==='GUIDE'?'.pdf,.xlsx':'.xlsx'} required/></label>
      <button type="submit" disabled={busy}>发布版本</button></div>
    {kind==='RMAP'&&<p className="hint">清单需含 CID 与 RMAP 状态。发布后将用新清单重新比对在库 CMRT 报告。</p>}
    <Feedback value={feedback}/></form>
    {resource.error?<p role="alert">{resource.error}</p>:!resource.data?<p>正在加载资料…</p>:
      <div className="min-scroll"><FlexibleTable tableId="mineral-resource-versions"><thead><tr><th>类型</th><th>版本</th><th>原件</th><th>发布日期</th><th>状态</th><th data-keep="true">操作</th></tr></thead>
        <tbody>{resource.data.items.map(r=><tr key={r.id}><td>{kinds[r.kind]||r.kind}</td><td>{r.version}</td><td><a href={base+'/files/'+encodeURIComponent(r.id)} download>{r.filename}</a></td>
          <td>{localMinute(r.created)||'—'}</td><td>{r.active?'已生效':'历史版本'}</td>
          <td data-keep="true">{r.active?<small>发布新版后可删除</small>:<button type="button" disabled={busy} className="link min-warning" onClick={()=>retire(r)}>删除旧版</button>}</td>
        </tr>)}</tbody></FlexibleTable>{!resource.data.items.length&&<p>暂无已发布资料。</p>}</div>}
    </Panel>{resource.data&&<Policy resource={resource.data} onUpdate={()=>setRev(n=>n+1)}/>}</>;
}

export default function MineralAdmin({tab,today,onIssued}){
  return tab==='new'?<NewSurvey today={today} onIssued={onIssued}/>:<Resources/>;
}
