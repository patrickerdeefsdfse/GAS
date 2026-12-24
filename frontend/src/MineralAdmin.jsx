import Pager from './Pager';
import React,{useState} from 'react';
import {FlexibleTable} from './FlexibleTable';
import {Panel,SupplierIdentity,useApp} from './ui';
import './mineral-issuance.css';
import {base,kinds,post,useOperation,useQuery} from './mineralUi';
import {localMinute} from './domain';

const uploadHint='普通文件可直接上传。企业加密文件请在授权电脑上通过公司安全网关上传。';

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
  const names=new Map();
  if(row.source==='IQC'||iqc?.ready)for(const raw of row.iqc_factories||[]){
    const key=factoryKey(raw);
    if(key&&!names.has(key))names.set(key,raw.trim());
  }
  return {...row,iqc_factories:[...names.values()]};
}

function ImportPreview({preview,add,clear}){
  const {items,issues=[]}=preview;
  return <section className="min-preview" aria-label="导入预览">
    <div className="min-slot-title"><strong>导入预览 · {preview.filename}</strong>
      <button type="button" className="link" onClick={clear}>取消导入</button></div>
    <p role="status">共 {preview.total_rows} 行，匹配 {items.length} 家，重复 {preview.duplicate_count} 行，无效 {preview.invalid_count} 行。</p>
    {!preview.manual&&<p className="hint">按 MES 近一年 IQC 来料记录匹配。暂无原厂记录时请手工补充。收件账号未核实的供应商暂不下发。</p>}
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
  const {iqc_factories:iqc}=supplier;
  function show(values){
    return values.length<=3?values.join('、'):
      <details><summary>{values.slice(0,2).join('、')} 等 {values.length} 家</summary>{values.slice(2).join('、')}</details>;
  }
  if(supplier.conflicts)return <div className="min-warning">{supplier.pending}
    {supplier.conflicts.map(c=><div key={c.name}>{c.name} · {c.factories.length?show(c.factories):'未提供原厂'}</div>)}</div>;
  if(!supplier.pending&&!iqc.length&&supplier.source!=='IQC')return <span className="hint">暂无 MES 原厂记录，请手工补充</span>;
  return <div className="min-factory-labels">
    {supplier.pending&&<div className="min-warning">{supplier.pending}</div>}
    {supplier.source==='IQC'&&!iqc.length&&<div className="min-warning">MES 有来料记录，未提供有效原厂。{!supplier.pending&&'请核实后补充原厂。'}</div>}
    {!!iqc.length&&<div>IQC 近一年候选 · {show(iqc)}</div>}</div>;
}

function targets(s){
  const distinct=new Map();
  for(const raw of [...s.checked,...s.manual.split(/[\n；;]+/)]){
    const name=raw.trim(),key=factoryKey(name);
    if(name&&!distinct.has(key))distinct.set(key,name);
  }
  return [...distinct.values()];
}

function Editor({title,children,close}){
  const el=React.useRef();
  React.useEffect(()=>{
    const dialog=el.current;dialog.showModal();
    return ()=>dialog.close();
  },[]);
  return <dialog ref={el} className="min-issue-dialog" aria-label={title} onCancel={close}>
    <div className="min-slot-title"><h3>{title}</h3><button type="button" className="quiet" aria-label="关闭" onClick={close}>×</button></div>
    {children}
  </dialog>;
}

function FactoryEditor({supplier:s,save,close}){
  const [term,setTerm]=useState(''),[manual,setManual]=useState(s.manual),[checked,setChecked]=useState(s.checked);
  const visible=s.iqc_factories.filter(name=>factoryKey(name).includes(factoryKey(term)));
  const selected=targets({checked,manual}),invalid=selected.some(name=>name.length>180);
  function change(mode){
    const marked=new Set(checked);
    for(const name of visible){
      if(mode==='none'||(mode==='invert'&&marked.has(name)))marked.delete(name);
      else marked.add(name);
    }
    setChecked([...marked]);
  }
  return <Editor title="勾选原厂候选" close={close}>
    <div className="min-issue-meta"><SupplierIdentity code={s.code} name={s.name}/><b>已选 {checked.length} / 共 {s.iqc_factories.length} 家</b></div>
    {!!s.iqc_factories.length&&<div role="group" aria-label="IQC 近一年候选">
      <div className="min-issue-tools">
        <input type="search" placeholder="筛选原厂名称" aria-label="筛选原厂名称" value={term} onChange={e=>setTerm(e.target.value)}/>
        {[['全选','all'],['反选','invert'],['全不选','none']].map(([text,mode])=>
          <button type="button" className="link" key={mode} disabled={!visible.length} onClick={()=>change(mode)}>{text}</button>)}
      </div>
      {term&&<small>匹配 {visible.length} 家，仅操作匹配项</small>}
      <div className="min-issue-choices">{visible.map(name=>{
        const stats=s.observations?.[name];
        return <label key={name}><input type="checkbox" checked={checked.includes(name)} onChange={e=>setChecked(e.target.checked?
          [...checked,name]:checked.filter(a=>a!==name))}/><strong>{name}</strong>
          {stats&&<small>近一年 {stats.days} 天来料 · 最近 {stats.latest.slice(5)}</small>}</label>;
      })}</div>
    </div>}
    <details open={!s.iqc_factories.length||!!s.manual||undefined} className="min-manual-factories"><summary>手工补充原厂</summary>
      <textarea aria-label={s.code+' 的其他原厂'} rows="3" placeholder="每行一家，请填写实际原厂全称" value={manual}
        onChange={e=>setManual(e.target.value)}/></details>
    <p className="hint">{s.iqc_factories.length?'候选来自 MES 近一年 IQC 来料检验记录，请按实际供货情况核对。':'暂无 MES 原厂候选，请手工填写实际原厂名称。'}</p>
    {invalid&&<p role="alert">每家原厂名称不超过 180 字。</p>}
    <div className="min-issue-tools min-editor-actions"><span>本次将下发 {selected.length} 条原厂调查</span>
      <button type="button" className="quiet" onClick={close}>取消</button>
      <button type="button" disabled={invalid} onClick={()=>save({manual,checked})}>保存并返回名单</button></div>
  </Editor>;
}

function ContactEditor({supplier:s,save,close}){
  const [email,setEmail]=useState(s.contact?.email||s.emails?.[0]||Object.keys(s.mail_suggestions||{})[0]||'');
  const [confirmed,confirm]=useState(false);
  return <Editor title="核实本次调查收件邮箱" close={close}>
    <SupplierIdentity code={s.code} name={s.name}/>
    <form className="min-form" onSubmit={e=>{e.preventDefault();if(confirmed&&email.trim())save({contact:{email:email.trim(),confirmed,name:s.name.trim()}});}}>
      <p>仅用于本次调查及后续提醒，不修改供应商账号或其他业务联系人。</p>
      {!!s.emails?.length&&<p className="hint">默认收件邮箱　{s.emails.join('、')}</p>}
      {Object.entries(s.mail_suggestions||{}).map(([address,origin])=><div key={address}>{origin} · 待核实　
        <button type="button" className="link" onClick={()=>{setEmail(address);confirm(false);}}>{address}</button></div>)}
      <label>本次指定邮箱<input type="email" required maxLength="254" value={email} onChange={e=>{setEmail(e.target.value);confirm(false);}}/></label>
      <label className="min-checkbox"><input type="checkbox" required checked={confirmed} onChange={e=>confirm(e.target.checked)}/>我已核实该邮箱属于上述供应商，并确认用它替代本次默认收件人</label>
      <div className="min-issue-tools min-editor-actions">{s.contact&&<button type="button" className="link" onClick={()=>save({contact:null})}>恢复默认收件人</button>}
        <button className="quiet" type="button" onClick={close}>取消</button><button disabled={!confirmed||!email.trim()} type="submit">确认邮箱</button></div>
    </form>
  </Editor>;
}

function EmailCell({s,edit}){
  if(s.pending)return <span className="min-warning">待核实</span>;
  const suggestions=Object.keys(s.mail_suggestions||{});
  return <div className="min-recipient">
    {s.contact?<><span>{s.contact.email}</span><small>本次指定</small></>:
      s.emails?.length?<span>{s.emails.join('、')}</span>:
      suggestions.length?<><span>{suggestions[0]}</span><small className="min-warning">待核实，暂不发送邮件</small></>:
      <small>{s.mail_disabled?'已关闭邮件推送':'未登记'}</small>}
    <button type="button" className="link" onClick={edit}>{s.contact||s.emails?.length?'修改':suggestions.length?'核实':'补录'}</button>
  </div>;
}

function SurveyStep({number,title,hint,actions,children}){
  return <section className="min-issue-step">
    <header><span className="min-step-index">{number}</span><h3>{title}</h3><small>{hint}</small><div className="min-issue-tools">{actions}</div></header>
    <div className="min-issue-body">{children}</div>
  </section>;
}

function NewSurvey({today,onIssued}){
  const {data}=useApp();
  const draftKey='mineral-copy-'+data.user.name;
  const [expanded,expand]=useState(false),[editor,edit]=useState(null),[status,setStatus]=useState('all');
  const [marked,mark]=useState([]),[saved,setSaved]=useState('');
  function saveCopy(){
    try{
      sessionStorage.setItem(draftKey,JSON.stringify({title,requirements,year,due}));
      setSaved('本标签页已保存调查文案，不含供应商名单。');
    }catch{setSaved('浏览器无法保存文案，请检查存储设置。');}
  }
  React.useEffect(()=>{
    try{
      const d=JSON.parse(sessionStorage.getItem(draftKey));
      if(d&&typeof d.year==='string'&&typeof d.due==='string'&&[d.title,d.requirements].every(t=>t===null||typeof t==='string')){
        setTitle(d.title);setRequirements(d.requirements);setYear(d.year);setDue(d.due);
        linked.current={year:d.year,due:d.due};setSaved('已恢复本标签页的文案草稿，请核对日期和模板。');
      }
    }catch{/* Storage is optional. */}
  },[draftKey]);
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
    setFocus('');setStatus('all');
    setSuppliers(previous=>{
      const selected=new Map(previous.map(s=>[s.code,s]));
      for(const row of items){
        const old=selected.get(row.code);
        if(old&&row.source!=='IQC'&&(old.source==='IQC'||(!filter&&!allIqc)))continue;
        const matches=allIqc&&!row.pending?row.iqc_factories:filter?row.iqc_factories.filter(name=>factoryKey(name).includes(factoryKey(filter))):[];
        const preserve=old&&!old.pending&&old.name===row.name&&old.source===row.source;
        const chosen=new Set([...(preserve?old.checked:[]),...matches].map(factoryKey));
        const checked=row.iqc_factories.filter(name=>chosen.has(factoryKey(name)));
        selected.set(row.code,{...row,checked:row.pending?[]:checked,manual:!row.pending&&preserve?old.manual:'',
          contact:!row.pending&&preserve?old.contact:null});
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
    run(()=>post('/suppliers/preview?with_contacts=1',{codes}),result=>{showPreview(result,'手动输入的编码',true);});
  }
  function clearPreview(){
    setPreview(null);setCodes('');
  }
  const pending=suppliers.filter(s=>s.pending);
  const groups=suppliers.filter(s=>!s.pending).map(s=>({code:s.code,factories:targets(s),
    ...(s.source==='IQC'?{iqc_name:s.name}:{}),...(s.contact?{contact:s.contact}:{})}));
  const missing=groups.filter(s=>!s.factories.length||s.factories.some(v=>v.length>180));
  const count=groups.reduce((n,s)=>n+s.factories.length,0);
  const ready=s=>!s.pending&&targets(s).length>0;
  const keyword=focus.trim().toLowerCase();
  const visible=suppliers.filter(s=>(status==='all'||(status==='pending'?!!s.pending:ready(s)))&&
    (!keyword||[s.code,s.name,s.contact?.email,...(s.emails||[]),...Object.keys(s.mail_suggestions||{})].some(v=>v?.toLowerCase().includes(keyword))));
  const active=suppliers.find(s=>s.code===editor?.code);
  function update(patch){
    setSuppliers(prev=>prev.map(r=>r.code===editor.code?{...r,...patch}:r));edit(null);
  }
  function remove(codes,all=false){
    if(!codes.length)return;
    if((all||codes.length>1)&&!window.confirm('确认从当前待发名单移除'+(all?'全部 ':' ')+codes.length+' 家供应商？已下发、已提交的调查不受影响。'))return;
    const keys=new Set(codes);
    setSuppliers(prev=>prev.filter(s=>!keys.has(s.code)));
    mark(prev=>prev.filter(c=>!keys.has(c)));
    if(all||!visible.some(s=>!keys.has(s.code))){setFocus('');setStatus('all');}
  }
  const noMail=suppliers.filter(s=>!s.pending&&!s.contact&&!s.emails?.length);
  const hidden=suppliers.length-visible.length;
  const blocked=!!(!defaults||preview||codes.trim()||!count||missing.length||count>2000||!visible.length);
  function submit(e){
    e.preventDefault();
    const outside=groups.length-visible.filter(s=>!s.pending).length;
    const reminder=(outside?'查找仅用于定位，待发名单中还有 '+outside+' 家未匹配，也将收到调查。\n':'')+
      (pending.length?'收件身份待核实的 '+pending.length+' 家不会收到本次调查。\n':'')+
      (noMail.length?noMail.length+' 家暂无可用收件邮箱，仅下发站内任务。\n':'');
    if(blocked||busy||!window.confirm(reminder+'确认向待发名单'+(pending.length?'中已核实的':'全部')+' '+groups.length+' 家供应商下发 '+count+' 条原厂调查？每个原厂独立填报。'))return;
    const body=Object.fromEntries(new FormData(e.currentTarget));
    body.year=Number(body.year);body.suppliers=groups;
    body.template_ids={};
    for(const kind of ['CMRT','EMRT']){
      const ids=resources.data.items.filter(r=>r.active&&r.kind===kind).map(r=>r.id);
      if(ids.length)body.template_ids[kind]=ids.length===1?ids[0]:ids;
    }
    run(()=>post('/tasks',body),result=>{
      setIssued(true);
      try{sessionStorage.removeItem(draftKey);}catch{/* Storage is optional. */}
      return '已向 '+groups.length+' 家供应商下发 '+result.count+' 条调查，邮件发送情况可在调查详情查看。';
    });
  }
  const matches=(lookup.data?.items||[]).map(row=>factorySources(row,lookup.data.iqc));
  const defaultsTitle=title??render(defaults?.title),instructions=requirements??render(defaults?.requirements);
  const allChecked=visible.length>0&&visible.every(s=>marked.includes(s.code));
  return <div className="min-issue">
    {issued?<><Feedback value={feedback}/>{pending.length>0&&<p className="min-warning">以下供应商待核实，未下发调查。请核实后重新导入。{pending.map(s=>s.code).join('、')}</p>}
      <button type="button" onClick={onIssued}>查看调查台账</button></>:
    <form onSubmit={submit} className="min-form"><fieldset disabled={busy}>
      <div className="min-issue-tools min-issue-intro"><span>向供应商发起 CMRT / EMRT 调查，按原厂分别填报。{saved}</span>
        <button type="button" className="quiet" disabled={!defaults} onClick={saveCopy}>保存文案草稿</button>
        <button type="button" className="quiet" disabled={!defaults} onClick={()=>edit({mode:'preview'})}>预览通知</button></div>
      <SurveyStep number="01" title="调查信息" hint="将随通知一起下发给供应商" actions={
        <button type="button" className="link" onClick={()=>{setTitle(null);setRequirements(null);setRev(n=>n+1);}}>恢复最新默认文案</button>}>
        <div className="min-issue-fields"><label>调查主题<input name="title" required maxLength={200} value={defaultsTitle} onChange={e=>setTitle(e.target.value)}/></label>
          <label>调查年度<input name="year" type="number" min="2000" max="2100" value={year} onChange={e=>syncText('year',e.target.value)} required/></label>
          <label>完成时限<input name="due" type="date" min={today} value={due} onChange={e=>syncText('due',e.target.value)} required/></label></div>
        <label><span>填报要求　<small>默认文案随调查年度、完成时限及最新发布的模板版本更新，可自行修改。</small></span>
          <textarea name="requirements" rows={expanded?13:3} maxLength={4000} value={instructions} onChange={e=>setRequirements(e.target.value)}/></label>
        <div className="min-slot-title"><small>共 {instructions.length} 字</small><button type="button" className="link" onClick={()=>expand(!expanded)}>{expanded?'收起全文':'展开全文'}</button></div>
        {resources.error&&<p role="alert">{resources.error}</p>}
      </SurveyStep>
      <SurveyStep number="02" title="选择调查对象" hint="按编码、名称或原厂定位，也可批量导入名单" actions={<>
        <a href={base+'/supplier-template.xlsx'} download>下载供应商编码模板</a>
        <label className="min-upload-pick">Excel 批量导入<input type="file" accept=".xlsx" aria-label="上传名单，预览匹配结果" onChange={e=>{if(e.target.files.length){clearPreview();setManual(false);importList(e);}}}/></label>
      </>}>
        <div className="min-issue-tools">
          <div className="min-choice-buttons">{['按供应商查找','按原厂查找'].map((label,i)=>
            <button type="button" key={label} className="quiet" aria-pressed={byFactory===!!i}
              onClick={()=>{setByFactory(!!i);setSearch('');}}>{label}</button>)}</div>
          <input type="search" value={search} onChange={e=>setSearch(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}}
            placeholder={byFactory?'输入原厂名称，查找相关供应商':'输入供应商编码或名称'} aria-label={byFactory?'搜索原厂':'搜索供应商'}/>
          <button type="button" className="quiet" aria-expanded={manual} onClick={()=>setManual(!manual)}>手动输入编码</button>
        </div>
        <p className="hint">{uploadHint}也可手动输入编码。</p>
        {manual&&<><label>供应商编码（每行一个，最多 2000 行）
          <textarea rows="4" value={codes} placeholder={'000123\n000456'} spellCheck={false}
            onChange={e=>{setCodes(e.target.value);setPreview(null);}}/></label>
          <small>可直接粘贴 Excel 编码列，保留开头的 0。请勿粘贴联系人、邮箱或电话。</small>
          <div className="min-filters"><button type="button" disabled={!codes.trim()} onClick={previewCodes}>预览匹配结果</button>
            <button type="button" className="link" onClick={clearPreview}>清空输入</button></div></>}
        {term&&<div className="min-search-results">
          <div className="min-slot-title"><strong>搜索结果　{matches.length}</strong><IqcStatus iqc={lookup.data?.iqc}/></div>
          {lookup.error?<p role="alert">{lookup.error}</p>:!lookup.data?'正在查询…':!matches.length?'没有匹配的供应商。':
          <>{byFactory&&<div className="min-slot-title"><span>仅预选 MES 近一年记录中名称匹配的原厂。</span>
            <button type="button" onClick={()=>add(matches,term)}>加入本次查询结果</button></div>}
            {matches.length===50&&<small>仅显示前 50 条，请输入更完整的名称或编码缩小范围。</small>}
            {matches.map(s=><div key={s.code} className="min-search-option">
              <SupplierIdentity code={s.code} name={s.name}/><div><FactoryNames supplier={s}/></div>
              <button type="button" disabled={!byFactory&&suppliers.some(a=>a.code===s.code)}
                onClick={()=>add([s],byFactory?term:'')}>{!byFactory&&suppliers.some(a=>a.code===s.code)?'已加入':'加入待发名单'}</button>
            </div>)}</>}
        </div>}
        {preview&&<ImportPreview preview={preview} add={add} clear={clearPreview}/>}
      </SurveyStep>
      <SurveyStep number="03" title="待发名单" hint={<span className="min-issue-meta"><b>{suppliers.length} 家供应商</b><b>{count} 条原厂调查</b>
        {!!pending.length&&<b className="min-warning">{pending.length} 家待核实</b>}</span>} actions={<>
        <button type="button" className="quiet" disabled={!visible.some(s=>!s.pending&&s.iqc_factories.length>0)} onClick={()=>setSuppliers(all=>all.map(s=>
          !s.pending&&visible.includes(s)?{...s,checked:[...new Set([...s.checked,...s.iqc_factories])]}:s))}>全选匹配项</button>
        <button type="button" className="quiet min-warning" disabled={!suppliers.length} onClick={()=>remove(suppliers.map(s=>s.code),true)}>全部移除</button>
        <button type="submit" disabled={blocked}>下发调查{count?'（'+count+' 条）':''}</button>
      </>}>
        <Feedback value={feedback}/>
        {!!pending.length&&<div className="min-issue-warning" role="status"><span>{pending.length} 家供应商的收件身份待核实，本次不会下发。请核实主档、公司名称和账号后重新导入。</span>
          <button type="button" className="link" onClick={()=>{setStatus('pending');setFocus('');}}>查看待核实</button></div>}
        {!!missing.length&&<p className="min-warning">有 {missing.length} 家供应商需核对原厂。每家至少选 1 个原厂，名称不超过 180 字。请先检查 {missing[0].code}。</p>}
        {count>2000&&<p className="min-warning">每批最多 2000 条原厂调查，请分批下发。</p>}
        {!!noMail.length&&<p className="hint">{noMail.length} 家暂无可用收件邮箱，请补录或核实地址。未补录时仅下发站内任务。</p>}
        {suppliers.length>0?<><div className="min-issue-tools">
          <div className="min-choice-buttons">{[['all','全部',suppliers.length],['pending','待核实',pending.length],['ready','已就绪',suppliers.filter(ready).length]].map(([k,label,n])=>
            <button type="button" key={k} className="quiet" aria-pressed={status===k} onClick={()=>setStatus(k)}>{label} {n}</button>)}</div>
          <input type="search" aria-label="查找已选供应商" placeholder="搜索供应商或邮箱" value={focus}
            onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}} onChange={e=>setFocus(e.target.value)}/>
          <span>已选 {marked.length} 项</span>
          <button type="button" className="link" disabled={!marked.length} onClick={()=>remove(marked)}>批量移除</button></div>
          {!!hidden&&<p className="min-warning" role="status">匹配 {visible.length} 家，共 {suppliers.length} 家。查找不会改变下发范围。
            <button type="button" className="link" onClick={()=>{setFocus('');setStatus('all');}}>显示全部</button></p>}
          <PagedRows key={status+focus} rows={visible}>{rows=><div className="min-scroll">
            <table className="min-selected"><thead><tr><th><input type="checkbox" aria-label="选择当前匹配的全部供应商以批量移除" checked={allChecked}
              onChange={e=>{const ids=new Set(visible.map(s=>s.code));mark(e.target.checked?[...new Set([...marked,...ids])]:marked.filter(c=>!ids.has(c)));}}/> 供应商</th>
              <th>联系邮箱</th><th>本次调查的原厂</th><th>操作</th></tr></thead>
              <tbody>{rows.map(s=>{
                const chosen=targets(s);
                return <tr key={s.code} className={s.pending?'min-pending-row':''}>
                  <td><label className="min-checkbox"><input type="checkbox" aria-label={'选择 '+s.code+' 以批量移除'} checked={marked.includes(s.code)}
                    onChange={e=>mark(e.target.checked?[...marked,s.code]:marked.filter(c=>c!==s.code))}/>
                    <span><small>{s.code}</small><strong>{s.name}</strong></span></label></td>
                  <td><EmailCell s={s} edit={()=>edit({mode:'mail',code:s.code})}/></td>
                  <td>{s.pending?<span className="min-warning">{s.pending}</span>:<div className="min-issue-meta">
                    <span>已选 {s.checked.length} / 共 {s.iqc_factories.length} 家原厂{chosen.length>s.checked.length?'，手工补充 '+(chosen.length-s.checked.length)+' 家':''}</span>
                    {chosen.slice(0,2).map(name=><b key={name}>{name}</b>)}{chosen.length>2&&<span>等 {chosen.length} 家</span>}
                    <button type="button" className="link" onClick={()=>edit({mode:'factory',code:s.code})}>编辑</button>
                  </div>}</td>
                  <td><div className="min-row-actions">{!s.pending&&<button type="button" className="link" disabled={!chosen.length}
                    onClick={()=>setSuppliers(prev=>prev.map(r=>r.code===s.code?{...r,checked:[],manual:''}:r))}>撤销</button>}
                    <button type="button" className="link min-warning" onClick={()=>remove([s.code])}>移除</button></div></td>
                </tr>;
              })}</tbody>
            </table>{!visible.length&&<p>当前关键词未匹配待发名单。</p>}</div>}</PagedRows>
        </>:<p className="hint">暂无待发供应商，请先查找或导入名单。</p>}
        <small>每个原厂单独下发一条调查。「全选匹配项」跨页勾选当前筛选范围内已核实的 IQC 原厂。复选框仅用于批量移除。</small>
      </SurveyStep>
    </fieldset></form>}
    {editor?.mode==='preview'&&<Editor title="预览通知" close={()=>edit(null)}><strong>{defaultsTitle}</strong><p className="min-note">{instructions}</p></Editor>}
    {active&&editor.mode==='factory'&&<FactoryEditor supplier={active} save={update} close={()=>edit(null)}/>}
    {active&&editor.mode==='mail'&&<ContactEditor supplier={active} save={update} close={()=>edit(null)}/>}
  </div>;
}

function impact(r){
  return r.impact?.reports?'已保存。判定有变化的已提交报告共 '+r.impact.reports+' 份，涉及 '+r.impact.suppliers+' 家供应商、'+r.impact.factories+' 家原厂。':'已保存。';
}

function Resources(){
  const [rev,setRev]=useState(0),[kind,setKind]=useState('CMRT'),[filename,setFilename]=useState('');
  const [selected,setSelected]=useState([]);
  const likelyList=['CMRT','EMRT'].includes(kind)&&/^RMI_Data_Export.*\.xlsx$/i.test(filename);
  const wrongPdf=kind!=='GUIDE'&&/\.pdf$/i.test(filename);
  const resource=useQuery('/resources',rev),{run,feedback,busy}=useOperation();
  const docs=resource.data?.items||[],picked=docs.filter(d=>selected.includes(d.id));
  const currentList=docs.find(d=>d.kind==='RMAP'&&d.active);
  const listWarning='系统按已生效清单中发布时间最新的一份判定 CMRT。变更判定清单时仅重新比对 CMRT 报告，新增不合规项可能触发整改邮件。没有生效清单时将暂停 CMRT 判定。';
  function reload(){setSelected([]);setRev(n=>n+1);}
  function activate(active){
    const changes=picked.filter(d=>!!d.active!==active);
    if(!changes.length||busy)return;
    const confirmList=changes.some(d=>d.kind==='RMAP');
    if(!window.confirm('确认'+(active?'启用':'停用')+changes.length+' 份资料？所有调查的下载包将立即更新。'+(confirmList?'\n'+listWarning:'')))return;
    run(()=>post('/resources/activation',{active,ids:changes.map(d=>d.id),confirm_list:confirmList}),r=>{
      reload();return (active?'已启用 ':'已停用 ')+r.changed+' 份资料。'+(r.impact?.reports?impact(r):'');
    });
  }
  function retire(row){
    const active=!!row.active;
    if(busy)return;
    const withdraw=row.id===currentList?.id;
    const label=(kinds[row.kind]||row.kind)+' · '+row.version;
    if(!window.confirm('确认删除「'+label+'」？删除后不能再次启用。历史记录保留。'+(withdraw?'\n'+listWarning:'')))return;
    run(()=>post('/resources/'+encodeURIComponent(row.id)+'/retire',withdraw?{withdraw_current:true}:{}),()=>{
      reload();return (active?'已删除当前版本':'已删除历史版本')+'「'+label+'」。';
    });
  }
  return <><Panel title="调查模板、指南与季度清单"><form className="min-form" onSubmit={e=>{
    e.preventDefault();const form=e.currentTarget,body=new FormData(form);
    if(kind==='RMAP'&&!window.confirm('确认发布合规清单「'+body.get('version')+'」？'+listWarning))return;
    run(()=>post('/resources',body),r=>{form.reset();setFilename('');setKind('CMRT');reload();return impact(r);});}}>
    <div className="min-filters"><label>资料类型<select name="kind" value={kind} onChange={e=>setKind(e.target.value)}>{Object.entries(kinds).map(([k,v])=><option value={k} key={k}>{v}</option>)}</select></label>
      <label>版本<input name="version" maxLength={80} placeholder={kind==='RMAP'?'例如 2026-Q4':'版本号'} required/></label>
      <label>文件<input name="file" type="file" accept={kind==='GUIDE'?'.pdf,.xlsx':'.xlsx'} required
        onChange={e=>setFilename(e.target.files[0]?.name||'')}/></label>
      <button type="submit" disabled={busy||wrongPdf}>{busy?'处理中…':kind==='RMAP'?'更新合规清单':'发布版本'}</button></div>
    <label className="min-checkbox"><input type="checkbox" key={kind} name="keep_active" value="1"/>发布时保留同类已生效版本（默认停用同类旧版）</label>
    {likelyList&&<p className="min-warning" role="status">这个文件可能是合规冶炼厂清单。若包含 CID 和 RMAP 状态，请将资料类型改为「合规冶炼厂清单」。若确为 {kind} 模板，可继续发布。</p>}
    {wrongPdf&&<p className="min-warning" role="alert">PDF 仅适用于「填写指南」。请选择 XLSX 文件或改回「填写指南」。</p>}
    <small>{uploadHint}</small>
    {kind==='RMAP'&&<p className="min-warning">清单需含 CID 和 RMAP 状态。{listWarning}</p>}
    <Feedback value={feedback}/></form>
    <div className="min-filters"><button type="button" onClick={()=>activate(true)} disabled={busy||!picked.some(r=>!r.active)}>设为生效</button>
      <button type="button" className="quiet" onClick={()=>activate(false)} disabled={busy||!picked.some(r=>r.active)}>停用</button>
      <small>已选 {picked.length} 份，可同时启用多个版本。供应商下载包包含所有生效资料。{currentList?'当前 CMRT 判定清单为 '+currentList.version+'。':'暂无生效清单，CMRT 暂停判定。'}</small></div>
    {resource.error?<p role="alert">{resource.error}</p>:!resource.data?<p>正在加载资料…</p>:
      <div className="min-scroll"><FlexibleTable tableId="mineral-resource-versions"><thead><tr><th data-keep="true">选择</th><th>类型</th><th>版本</th><th>原件</th><th>发布日期</th><th>状态</th><th data-keep="true">操作</th></tr></thead>
        <tbody>{docs.map(r=><tr key={r.id}><td data-keep="true"><input type="checkbox" aria-label={'选择 '+r.kind+' '+r.version} checked={selected.includes(r.id)}
            disabled={busy} onChange={()=>setSelected(old=>old.includes(r.id)?old.filter(id=>id!==r.id):[...old,r.id])}/></td>
          <td>{kinds[r.kind]||r.kind}</td><td>{r.version}</td><td><a href={base+'/files/'+encodeURIComponent(r.id)} download>{r.filename}</a></td>
          <td>{localMinute(r.created)||'—'}</td><td>{r.active?r.id===currentList?.id?'已生效 · 判定用':'已生效':'已停用'}</td>
          <td data-keep="true"><button type="button" disabled={busy} className="link min-warning" onClick={()=>retire(r)}>{r.active?'删除当前版':'删除旧版'}</button></td>
        </tr>)}</tbody></FlexibleTable>{!resource.data.items.length&&<p>暂无已发布资料。</p>}</div>}
    </Panel></>;
}

export default function MineralAdmin({tab,today,onIssued}){
  return tab==='new'?<NewSurvey today={today} onIssued={onIssued}/>:<Resources/>;
}
