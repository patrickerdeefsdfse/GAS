import Pager from './Pager';
import React,{useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {Panel,SupplierIdentity} from './ui';
import {base,kinds,post,useOperation,useQuery} from './mineralUi';
import {localMinute} from './domain';

const uploadHint='普通文件可直接上传。企业加密文件请在授权电脑上通过公司安全网关上传。'+
  (typeof window!=='undefined'&&window.location?.origin==='https://gpm.megmeet.com:7443'
    ?'若仅开通 443，请先点左侧「内网文件上传 · 443」，在新页面重新选择文件。':'');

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
    {pages>1&&<Pager page={page+1} pages={pages} onChange={n=>setIndex(n-1)}/>}</>;
}

function IqcStatus({iqc}){
  if(!iqc)return null;
  const label=iqc.message||(iqc.ready?'IQC 近一年原厂仅供参考，需手动勾选。':'IQC 数据暂不可用。');
  return <p className="hint">{label}
    {iqc.latest_receipt&&<> 最近来料日 {iqc.latest_receipt}</>}
    {iqc.ready&&iqc.updated_at&&<> · 候选更新于 {localMinute(iqc.updated_at)}</>}
    {!!iqc.suppliers_to_check&&<> · 近一年有 {iqc.suppliers_to_check} 个供应商编码的账号或原厂待核实</>}
  </p>;
}

const factoryKey=name=>name.trim().replace(/\s+/g,' ').toLowerCase();
function factorySources(row,iqc){
  // Keep the spelling used by past investigations, then prefer recent IQC over ERP.
  const seen=new Set();
  function take(values=[]){
    return values.map(v=>v.trim()).filter(name=>{
      const key=factoryKey(name);
      if(!key||seen.has(key))return false;
      seen.add(key);
      return true;
    });
  }
  return {...row,factories:take(row.factories),iqc_factories:row.source==='IQC'||iqc?.ready?take(row.iqc_factories):[],
    erp_factories:take(row.erp_factories)};
}

function ImportPreview({preview,add,clear}){
  const {items,issues=[]}=preview;
  return <section className="min-preview" aria-label="导入预览">
    <div className="min-slot-title"><strong>导入预览 · {preview.filename}</strong>
      <button type="button" className="link" onClick={clear}>取消导入</button></div>
    <p role="status">共 {preview.total_rows} 行，匹配 {items.length} 家，重复 {preview.duplicate_count} 行，无效 {preview.invalid_count} 行。</p>
    {!preview.manual&&<p className="hint">按 MES 近一年 IQC 来料记录匹配。ERP 仅供参考，收件账号未核实的供应商保留在待发名单中，暂不下发。</p>}
    <IqcStatus iqc={preview.iqc}/>
    {issues.length>0&&<details open><summary>查看未加入的行（{issues.length}）</summary>
      <PagedRows rows={issues}>{rows=><div className="min-scroll"><FlexibleTable tableId="mineral-import-issues">
        <thead><tr><th>{preview.manual?'输入行号':'Excel 行号'}</th><th>供应商编码</th><th>原因</th></tr></thead>
        <tbody>{rows.map((row,i)=><tr key={i}><td>{row.row}</td><td>{row.code||'—'}</td><td>{row.reason}</td></tr>)}</tbody>
      </FlexibleTable></div>}</PagedRows></details>}
    {items.length>0&&<><PagedRows rows={items}>{rows=><div className="min-scroll"><FlexibleTable tableId="mineral-import-matches">
      <thead><tr><th>供应商编码</th><th>供应商名称</th><th data-keep>原厂与来源</th></tr></thead>
      <tbody>{rows.map(s=><tr key={s.code}><td>{s.code}</td><td>{s.name}</td><td data-keep><FactoryNames supplier={s}/></td></tr>)}</tbody>
    </FlexibleTable></div>}</PagedRows>
      <div className="min-filters">{items.some(s=>!s.pending&&s.iqc_factories.length>0)&&
        <button type="button" onClick={()=>{add(items,'',true);clear();}}>全选匹配项</button>}
        <button type="button" className="quiet" onClick={()=>{add(items);clear();}}>加入匹配的供应商</button>
        <small>仅加入下方待发名单，不会立即下发。</small></div></>}
  </section>;
}

function FactoryNames({supplier}){
  const {factories:names,iqc_factories:iqc,erp_factories:erp}=supplier;
  function show(values){
    return values.length<=3?values.join('、'):
      <details><summary>{values.slice(0,2).join('、')} 等 {values.length} 家</summary>{values.slice(2).join('、')}</details>;
  }
  if(supplier.conflicts)return <div className="min-warning">{supplier.pending}
    {supplier.conflicts.map(c=><div key={c.name}>{c.name} · {c.factories.length?show(c.factories):'未提供原厂'}</div>)}</div>;
  if(!supplier.pending&&!names.length&&!iqc.length&&!erp.length&&supplier.source!=='IQC')return <span className="hint">未匹配，需手工填写</span>;
  return <div className="min-factory-labels">
    {supplier.pending&&<div className="min-warning">{supplier.pending}</div>}
    {supplier.source==='IQC'&&!iqc.length&&<div className="min-warning">MES 有来料记录，未提供有效原厂。{!supplier.pending&&'请核实后补充原厂。'}</div>}
    {!!names.length&&<div>近一年调查 · {show(names)}</div>}
    {!!iqc.length&&<div>IQC 近一年候选 · {show(iqc)}</div>}
    {!!erp.length&&<div>ERP 候选 · {show(erp)}</div>}</div>;
}

function targets(s){
  const distinct=new Map();
  for(const raw of [...s.checked,...s.manual.split(/[\n；;]+/)]){
    const name=raw.trim(),key=factoryKey(name);
    if(name&&!distinct.has(key))distinct.set(key,name);
  }
  return [...distinct.values()];
}

function FactoryGroup({label,names,checked,update,selectLabel='全选'}){
  const [term,setTerm]=useState('');
  const visible=names.filter(name=>factoryKey(name).includes(factoryKey(term)));
  function change(mode){
    const marked=new Set(checked);
    for(const name of visible){
      if(mode==='none'||(mode==='invert'&&marked.has(name)))marked.delete(name);
      else marked.add(name);
    }
    update({checked:[...marked]});
  }
  return <div role="group" aria-label={label}>
    <div className="min-slot-title"><strong>{label}</strong>
      <input type="search" placeholder="筛选原厂" aria-label={'筛选'+label} value={term}
        onChange={e=>setTerm(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}}/>
      {term&&<small>匹配 {visible.length} 家，仅操作匹配项</small>}
      {[[selectLabel,'all'],['反选','invert'],['全不选','none']].map(([text,mode])=>
        <button type="button" className="link" key={mode} disabled={!visible.length} onClick={()=>change(mode)}>{text}</button>)}
    </div>
    <div className="min-checks">{visible.map(name=><label key={name} className="min-checkbox">
      <input type="checkbox" checked={checked.includes(name)} onChange={e=>update({checked:e.target.checked?
        [...checked,name]:checked.filter(a=>a!==name)})}/>{name}</label>)}</div>
  </div>;
}

function FactorySelect({supplier:s,update}){
  const {factories:recent,erp_factories:erp,iqc_factories:iqc}=s;
  const available=recent.length+iqc.length+erp.length;
  const n=targets(s).length;
  if(s.pending)return <FactoryNames supplier={s}/>;
  const choices=<>{recent.length>0&&<FactoryGroup label="近一年调查记录" names={recent} checked={s.checked} update={update} selectLabel="全选近一年原厂"/>}
    {iqc.length>0&&<FactoryGroup label="IQC 近一年候选" names={iqc} checked={s.checked} update={update}/>}
    {erp.length>0&&<FactoryGroup label="ERP 候选" names={erp} checked={s.checked} update={update}/>}</>;
  return <><div className="min-slot-title"><strong className={!n?'min-warning':''}>已选 {s.checked.length} / 共 {available} 家原厂{n>s.checked.length?'，另补充 '+(n-s.checked.length)+' 家':''}</strong>
    {!!available&&<button type="button" className="link" disabled={!s.checked.length}
      onClick={()=>update({checked:[]})}>取消勾选</button>}</div>
    {available>4?<details><summary>查看或调整原厂名单（{available} 家）</summary>{choices}</details>:choices}
    {s.source==='IQC'&&!iqc.length?<small className="min-warning">MES 有来料记录，未提供有效原厂。请核实后补充原厂。</small>:
      !available&&<small className="hint">暂无原厂候选，请手工补充。</small>}
    <details open={!available||(s.source==='IQC'&&!iqc.length)||!!s.manual||undefined}><summary>手工补充原厂</summary>
      <textarea aria-label={s.code+' 的其他原厂'} rows="2" placeholder="每行一家，请填写实际原厂全称" value={s.manual}
        onChange={e=>update({manual:e.target.value})}/></details>
  </>;
}

function NewSurvey({today,onIssued}){
  const [suppliers,setSuppliers]=useState([]),[search,setSearch]=useState(''),[issued,setIssued]=useState(false);
  const [year,setYear]=useState(String(today||'').slice(0,4)),[due,setDue]=useState(defaultDue(today));
  const [title,setTitle]=useState(null),[requirements,setRequirements]=useState(null),[rev,setRev]=useState(0);
  const resources=useQuery('/resources',rev);
  const defaults=resources.refresh===rev?resources.data?.defaults:null;
  const render=text=>(text||'').replaceAll('{year}',year).replaceAll('{due}',due);
  const linked=React.useRef({year,due});
  function syncText(field,value){
    if(field==='year')setYear(value);else setDue(value);
    if(!value||(field==='year'&&value.length!==4))return;
    const suffix=field==='year'?' 年':'',old=linked.current[field];
    if(old)for(const set of [setTitle,setRequirements])
      set(previous=>previous===null?null:previous.replaceAll(old+suffix,value+suffix));
    linked.current[field]=value;
  }
  const [byFactory,setByFactory]=useState(false),[preview,setPreview]=useState(null),[focus,setFocus]=useState('');
  const [manual,setManual]=useState(false),[codes,setCodes]=useState('');
  const term=search.trim();
  const lookup=useQuery(term?'/suppliers?q='+encodeURIComponent(term)+(byFactory?'&by=factory':''):'');
  const {busy,feedback,run}=useOperation();
  function add(items,filter='',allIqc=false){
    setFocus('');
    setSuppliers(previous=>{
      const selected=new Map(previous.map(s=>[s.code,s]));
      for(const row of items){
        const old=selected.get(row.code);
        if(old&&row.source!=='IQC'&&(old.source==='IQC'||(!filter&&!allIqc)))continue;
        const matches=allIqc&&!row.pending?row.iqc_factories:(row.factories||[]).filter(name=>!filter||name.toLowerCase().includes(filter.toLowerCase()));
        const preserve=old&&!old.pending&&old.name===row.name&&old.source===row.source;
        const chosen=new Set([...(preserve?old.checked:[]),...matches].map(factoryKey));
        const checked=[...row.factories,...row.iqc_factories,...row.erp_factories].filter(name=>chosen.has(factoryKey(name)));
        selected.set(row.code,{...row,checked:row.pending?[]:checked,manual:!row.pending&&preserve?old.manual:''});
      }
      return [...selected.values()];
    });
  }
  function showPreview(result,filename,manual=false){
    setPreview({...result,items:result.items.map(row=>factorySources(row,result.iqc)),filename,manual});
  }
  function importList(e){
    const file=e.target.files[0];e.target.value='';if(!file)return;
    const body=new FormData();body.set('file',file);
    setPreview(null);
    run(()=>post('/suppliers/preview',body),result=>{showPreview(result,file.name);});
  }
  function previewCodes(){
    setPreview(null);
    run(()=>post('/suppliers/preview',{codes}),result=>{showPreview(result,'手动输入的编码',true);});
  }
  function clearPreview(){
    setPreview(null);setCodes('');
  }
  const pending=suppliers.filter(s=>s.pending);
  const groups=suppliers.filter(s=>!s.pending).map(s=>({code:s.code,factories:targets(s),
    ...(s.source==='IQC'?{iqc_name:s.name}:{})}));
  const missing=groups.filter(s=>!s.factories.length||s.factories.some(v=>v.length>180));
  const count=groups.reduce((n,s)=>n+s.factories.length,0);
  const canSearch=suppliers.length>12;
  const keyword=canSearch?focus.trim().toLowerCase():'';
  const visible=keyword?suppliers.filter(s=>s.code.toLowerCase().includes(keyword)||s.name.toLowerCase().includes(keyword)):suppliers;
  const hidden=suppliers.length-visible.length;
  const blocked=!!(!defaults||preview||codes.trim()||!count||missing.length||count>2000||!visible.length);
  function submit(e){
    e.preventDefault();
    const outside=groups.length-visible.filter(s=>!s.pending).length;
    const reminder=(outside?'查找仅用于定位，待发名单中还有 '+outside+' 家未匹配，也将收到调查。\n':'')+
      (pending.length?'收件身份待核实的 '+pending.length+' 家不会收到本次调查。\n':'');
    if(blocked||busy||!window.confirm(reminder+'确认向待发名单'+(pending.length?'中已核实的':'全部')+' '+groups.length+' 家供应商下发 '+count+' 条原厂调查？每个原厂独立填报。'))return;
    const body=Object.fromEntries(new FormData(e.currentTarget));
    body.year=Number(body.year);body.suppliers=groups;
    body.template_ids=Object.fromEntries(resources.data.items.filter(r=>r.active&&['CMRT','EMRT'].includes(r.kind)).map(r=>[r.kind,r.id]));
    run(()=>post('/tasks',body),result=>{setIssued(true);return '已向 '+groups.length+' 家供应商下发 '+result.count+' 条调查，邮件发送情况可在调查详情查看。';});
  }
  const matches=(lookup.data?.items||[]).map(row=>factorySources(row,lookup.data.iqc));
  return <Panel title="发起供应商矿产调查">
    {issued?<><Feedback value={feedback}/>{pending.length>0&&<p className="min-warning">以下供应商待核实，未下发调查。请核实后重新导入。{pending.map(s=>s.code).join('、')}</p>}
      <button type="button" onClick={onIssued}>查看调查台账</button></>:
    <form onSubmit={submit} className="min-form"><fieldset disabled={busy}>
      <div className="min-filters"><label>调查主题<input name="title" required maxLength={200} value={title??render(defaults?.title)} onChange={e=>setTitle(e.target.value)}/></label>
        <label>调查年度<input name="year" type="number" min="2000" max="2100" value={year} onChange={e=>syncText('year',e.target.value)} required/></label>
        <label>完成时限<input name="due" type="date" min={today} value={due} onChange={e=>syncText('due',e.target.value)} required/></label></div>
      <label>填报要求<textarea name="requirements" rows="7" maxLength={4000} value={requirements??render(defaults?.requirements)} onChange={e=>setRequirements(e.target.value)}/></label>
      {resources.error&&<p role="alert">{resources.error}</p>}
      <div className="min-slot-title"><small>默认文案随调查年度、完成时限及最新发布的模板版本更新，可自行修改。</small>
        <button type="button" className="link" onClick={()=>{setTitle(null);setRequirements(null);setRev(n=>n+1);}}>恢复最新默认文案</button></div>
      <h3>选择调查对象</h3>
      <div className="min-target-tools">
        <div><div className="min-choice-buttons">{['按供应商查找','按原厂查找'].map((label,i)=>
          <button type="button" key={label} className="quiet" aria-pressed={byFactory===!!i}
            onClick={()=>{setByFactory(!!i);setSearch('');}}>{label}</button>)}</div>
          <input type="search" value={search} onChange={e=>setSearch(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault()}}
            placeholder={byFactory?'输入原厂名称，查找相关供应商':'输入供应商编码或名称'} aria-label={byFactory?'搜索原厂':'搜索供应商'}/></div>
        <div><div className="min-choice-buttons">{['Excel 批量导入','手动输入编码'].map((label,i)=>
          <button type="button" key={label} className="quiet" aria-pressed={manual===!!i}
            onClick={()=>{if(manual!==!!i){clearPreview();setManual(!!i);}}}>{label}</button>)}</div>
          {manual?<><label>供应商编码（每行一个，最多 2000 行）
            <textarea rows="4" value={codes} placeholder={'000123\n000456'} spellCheck={false}
              onChange={e=>{setCodes(e.target.value);setPreview(null);}}/></label>
            <small>可直接粘贴 Excel 编码列，保留开头的 0。请勿粘贴联系人、邮箱或电话。</small>
            <div className="min-filters"><button type="button" disabled={!codes.trim()} onClick={previewCodes}>预览匹配结果</button>
              <button type="button" className="link" onClick={clearPreview}>清空输入</button></div></>:
          <><label>上传名单，预览匹配结果<input type="file" accept=".xlsx" onChange={importList}/></label>
            <a href={base+'/supplier-template.xlsx'} download>下载供应商编码模板</a>
            <p className="hint">{uploadHint}也可手动输入编码。</p></>}</div>
      </div>
      {term&&<div className="min-search-results"><IqcStatus iqc={lookup.data?.iqc}/>
        {lookup.error?<p role="alert">{lookup.error}</p>:!lookup.data?'正在查询…':!matches.length?'没有匹配的供应商。':
        <>{byFactory&&<div className="min-slot-title"><span>找到 {matches.length} 家供应商，仅预选近一年调查中名称匹配的原厂。其他候选请手动勾选。</span>
          <button type="button" onClick={()=>add(matches,term)}>加入本次查询结果</button></div>}
          {matches.length===50&&<small>仅显示前 50 条，请输入更完整的名称或编码缩小范围。</small>}
          {matches.map(s=><div key={s.code} className="min-search-option">
            <SupplierIdentity code={s.code} name={s.name}/><div><FactoryNames supplier={s}/></div>
            <button type="button" className="quiet" disabled={!byFactory&&suppliers.some(a=>a.code===s.code)}
              onClick={()=>add([s],byFactory?term:'')}>{!byFactory&&suppliers.some(a=>a.code===s.code)?'已加入':'加入'}</button>
          </div>)}</>}</div>}
      {preview&&<ImportPreview preview={preview} add={add} clear={clearPreview}/>}
      {suppliers.length>0&&<><div className="min-slot-title"><h3>待发名单 · {suppliers.length} 家供应商，{count} 条原厂调查</h3>
        {canSearch&&<input type="search" aria-label="查找已选供应商" placeholder="查找已选供应商" value={focus}
          onKeyDown={e=>{if(e.key==='Enter')e.preventDefault()}} onChange={e=>setFocus(e.target.value)}/>}</div>
        {!!hidden&&<p className="min-warning" role="status">匹配 {visible.length} 家，共 {suppliers.length} 家。查找不会改变下发范围，全部 {suppliers.length} 家均在待发名单中。
          <button type="button" className="link" onClick={()=>setFocus('')}>显示全部</button></p>}
        {pending.length>0&&<p className="min-warning" role="status">有 {pending.length} 家收件身份待核实，本次不会下发。请核对账号后重新导入。</p>}
        <div className="min-slot-title"><small>每个原厂单独下发一条调查。全选匹配项将跨页勾选当前查找范围内已核实的 IQC 原厂，ERP 仅供参考。</small>
          {visible.some(s=>!s.pending&&s.iqc_factories.length>0)&&<button type="button" className="quiet" onClick={()=>setSuppliers(all=>all.map(s=>
            !s.pending&&visible.includes(s)?{...s,checked:[...new Set([...s.checked,...s.iqc_factories])]}:s))}>全选匹配项</button>}</div>
        <PagedRows key={canSearch?focus:''} rows={visible}>{rows=><div className="min-scroll"><FlexibleTable tableId="mineral-selected-suppliers" className="min-selected"><thead><tr><th>供应商</th><th>联系邮箱</th><th data-keep="true">本次调查的原厂</th><th data-keep="true">操作</th></tr></thead>
          <tbody>{rows.map(s=><tr key={s.code}><td><SupplierIdentity code={s.code} name={s.name}/></td>
            <td>{s.pending?'待核实':!s.emails?'下发时读取':s.emails.length?s.emails.join('、'):'未登记'}</td>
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

function impact(r){
  return r.impact?.reports?'已保存。判定有变化的已提交报告共 '+r.impact.reports+' 份，涉及 '+r.impact.suppliers+' 家供应商、'+r.impact.factories+' 家原厂。':'已保存。';
}

function Resources(){
  const [rev,setRev]=useState(0),[kind,setKind]=useState('CMRT'),[filename,setFilename]=useState('');
  const likelyList=['CMRT','EMRT'].includes(kind)&&/^RMI_Data_Export.*\.xlsx$/i.test(filename);
  const wrongPdf=kind!=='GUIDE'&&/\.pdf$/i.test(filename);
  const resource=useQuery('/resources',rev),{run,feedback,busy}=useOperation();
  function retire(row){
    const active=!!row.active;
    if(busy)return;
    const withdraw=active&&row.kind==='RMAP';
    const label=(kinds[row.kind]||row.kind)+' · '+row.version;
    if(!window.confirm('确认删除「'+label+'」？已下发的调查仍可下载原资料。'+
      (withdraw?'撤回后将暂停 CMRT 判定，直至发布新清单。历史审核记录和原件将保留。':active?'发起新调查前，请用新版本号重新发布这类资料。':'')))return;
    run(()=>post('/resources/'+encodeURIComponent(row.id)+'/retire',withdraw?{withdraw_current:true}:{}),()=>{
      setRev(n=>n+1);return (active?'已删除当前版本':'已删除历史版本')+'「'+label+'」。';
    });
  }
  return <><Panel title="调查模板、指南与季度清单"><form className="min-form" onSubmit={e=>{
    e.preventDefault();const form=e.currentTarget,body=new FormData(form);
    if(kind==='RMAP'&&!window.confirm('确认发布合规清单「'+body.get('version')+'」？系统将仅重新比对已提交的 CMRT 报告，并向涉及新增不合规冶炼厂的供应商发送整改邮件。'))return;
    run(()=>post('/resources',body),r=>{form.reset();setFilename('');setKind('CMRT');setRev(n=>n+1);return impact(r);});}}>
    <div className="min-filters"><label>资料类型<select name="kind" value={kind} onChange={e=>setKind(e.target.value)}>{Object.entries(kinds).map(([k,v])=><option value={k} key={k}>{v}</option>)}</select></label>
      <label>版本<input name="version" maxLength={80} placeholder={kind==='RMAP'?'例如 2026-Q4':'版本号'} required/></label>
      <label>文件<input name="file" type="file" accept={kind==='GUIDE'?'.pdf,.xlsx':'.xlsx'} required
        onChange={e=>setFilename(e.target.files[0]?.name||'')}/></label>
      <button type="submit" disabled={busy||wrongPdf}>{busy?'处理中…':kind==='RMAP'?'更新合规清单':'发布版本'}</button></div>
    {likelyList&&<p className="min-warning" role="status">这个文件可能是合规冶炼厂清单。若包含 CID 和 RMAP 状态，请将资料类型改为「合规冶炼厂清单」。若确为 {kind} 模板，可继续发布。</p>}
    {wrongPdf&&<p className="min-warning" role="alert">PDF 仅适用于「填写指南」。请选择 XLSX 文件或改回「填写指南」。</p>}
    <small>{uploadHint}</small>
    {kind==='RMAP'&&<p className="min-warning">清单需含 CID 和 RMAP 状态。确认发布后，系统将仅重新比对已提交的 CMRT 报告。如发现新增的不合规冶炼厂，将向相关供应商发送整改邮件。</p>}
    <Feedback value={feedback}/></form>
    {resource.error?<p role="alert">{resource.error}</p>:!resource.data?<p>正在加载资料…</p>:
      <div className="min-scroll"><FlexibleTable tableId="mineral-resource-versions"><thead><tr><th>类型</th><th>版本</th><th>原件</th><th>发布日期</th><th>状态</th><th data-keep="true">操作</th></tr></thead>
        <tbody>{resource.data.items.map(r=><tr key={r.id}><td>{kinds[r.kind]||r.kind}</td><td>{r.version}</td><td><a href={base+'/files/'+encodeURIComponent(r.id)} download>{r.filename}</a></td>
          <td>{localMinute(r.created)||'—'}</td><td>{r.active?'已生效':'历史版本'}</td>
          <td data-keep="true"><button type="button" disabled={busy} className="link min-warning" onClick={()=>retire(r)}>{r.active?'删除当前版':'删除旧版'}</button></td>
        </tr>)}</tbody></FlexibleTable>{!resource.data.items.length&&<p>暂无已发布资料。</p>}</div>}
    </Panel></>;
}

export default function MineralAdmin({tab,today,onIssued}){
  return tab==='new'?<NewSurvey today={today} onIssued={onIssued}/>:<Resources/>;
}
