import React,{useCallback,useEffect,useState} from 'react';
import {api} from './domain';
import {ErrorText,Field,Table} from './ui';
import Pager from './Pager';
import './bulk-jobs.css';

const number=x=>Number(x||0).toLocaleString('zh-CN');
const attention=summary=>Number(summary.attention||summary.reactivate||0);
const inviteCount=summary=>summary.invitations==null?'激活邮件':' '+number(summary.invitations)+' 封激活邮件';
const deferredNote=summary=>'预检时有 '+number(summary.deferred)+' 行需等待账号激活，已计入可执行行。激活后自动复查，符合条件才下发。办理期限默认 30 天，从实际下发日算起';
const phases={preparing:'预检中',preview:'预检完成',running:'执行中',paused:'已暂停',done:'执行结束',cancelled:'已取消',error:'预检失败'};
const labels={ready:'可执行',skipped:'已跳过',queued:'排队中',processing:'处理中',success:'成功',failed:'失败',uncertain:'结果待核实'};
const tones={success:'pass',failed:'fail',uncertain:'pending',ready:'info',processing:'info'};
const identity={line:'原表行号',supplier_code:'供应商编码',name:'供应商名称'};
const outcome={action:'操作',state:'状态',reason:'说明',result:'处理结果'};
const columns={
  onboarding:{...identity,activation_emails:'激活邮件收件地址',emails:'拟启用通知邮箱',shared_emails:'跨公司共用邮箱',reactivate_emails:'历史默认关闭的名单邮箱',...outcome},
  certification:{...identity,item:'物料编码',brand:'品牌',mpn:'厂家型号',...outcome}
};

function PreviewForm({accounts,busy,fetching,onPreview}){
  const [all,setAll]=useState(false),[codes,write]=useState('');
  const [file,pick]=useState(null),[reason,setReason]=useState('');
  const [onActivation,setOnActivation]=useState(false);
  const selected=all?[]:[...new Set(codes.split(/[\s,，;；、]+/).filter(Boolean))];
  const tooLarge=file?.size>20*1024*1024;
  const valid=accounts?all||selected.length>0:file&&!tooLarge&&reason.trim();
  function preview(){
    if(!valid||busy)return;
    if(accounts)return onPreview({codes:selected,multiple:true});
    const form=new FormData();
    form.set('file',file);form.set('reason',reason.trim());
    if(onActivation)form.set('on_activation','1');
    onPreview(form);
  }
  return <div className="bulk-new">
    {accounts?<><p className="hint">按「需通知的供应商」名单预检。有可用邮箱即可，无需提前设置业务邮箱。新账号向所有可用邮箱分别发送激活邀请，同一供应商编码下的相同邮箱只发一次。不同编码共用邮箱属正常情况，按编码分别发送。</p>
      <Field label="预检范围" options={[['codes','指定供应商编码'],['all','整份通知名单（含未显示的行）']]}
        disabled={busy} value={all?'all':'codes'} onChange={v=>setAll(v==='all')}/>
      {!all&&<label>供应商编码<textarea disabled={busy} rows={2} value={codes} onChange={e=>write(e.target.value)}
        placeholder="从 Excel 粘贴编码，也可用逗号、空格或换行分隔，保留开头的 0。"/></label>}
      <p className="hint">任一收件人完成激活后，同一供应商编码的其他激活链接立即失效。已激活账号只补充通知邮箱，待激活账号跳过。来源待核或历史默认关闭的名单邮箱需另行确认，账号激活后才启用通知。不会替换已有邮箱或恢复主动退订的地址。</p>
    </>:<>
      <p className="hint">支持 XLSX 文件，最多 10 万行、20 MB。可上传<a download href="/api/certifications/batch/template.xlsx">五列补发模板</a>，也可直接上传含「半年内交易的物料」六列表格的原文件。会读取筛选隐藏的行，跳过标黄行和不符合条件的记录。同一物料按供应商分别下发。</p>
      <div className="bulk-inputs">
        <label>物料清单<input type="file" accept=".xlsx" disabled={busy} onChange={e=>pick(e.target.files[0])}/></label>
        <Field label="统一补发原因" value={reason} maxLength={500} required disabled={busy} onChange={setReason} placeholder="五列模板中已填写的行优先使用行内原因"/>
      </div>
      <label className="check"><input type="checkbox" disabled={busy} checked={onActivation}
        onChange={e=>setOnActivation(e.target.checked)}/>未激活的名单供应商在激活后自动复查并下发</label>
      <p className="hint">默认跳过未激活的供应商。勾选后，符合条件的名单记录会等待账号激活。办理期限默认 30 天，从实际下发日算起。本批次不会开通账号或发送激活邮件。</p>
      {tooLarge&&<ErrorText error="文件超过 20 MB，请分成多个文件预检。"/>}
    </>}
    <div className="toolbar">
      <button type="button" disabled={!valid||busy||fetching} onClick={preview}>{busy?'正在提交…':'开始预检'}{accounts&&!busy&&(all?'（整份名单）':'（'+number(selected.length)+' 家）')}</button>
      <span className="hint">预检不会{accounts?'开通账号、修改业务邮箱':'创建认证任务'}或发邮件。</span>
    </div>
  </div>;
}

function Plan({job,accounts,review,busy}){
  const {counts,summary={}}=job;
  if(job.status==='preparing')return <p role="status">后台正在核对名单。可以离开本页，稍后从最近批次查看结果。</p>;
  if(job.status==='error')return <p>请根据提示修正后新建预检。</p>;
  const preview=job.status==='preview';
  const closed=['done','cancelled'].includes(job.status);
  const finished=(counts.success||0)+(counts.failed||0)+(counts.uncertain||0)+(counts.skipped||0);
  return <>
    {preview?<p className="bulk-plan">预检共 {number(job.total)} 行，可执行 <strong>{number(counts.ready)}</strong> 行，跳过 {number(counts.skipped)} 行。尚未执行。请在预检完成后 24 小时内确认。</p>:
      <div className="bulk-progress">
        <span role="status">已处理 {number(finished)} / {number(job.total)} 行（含跳过）</span>
        <progress aria-label="批次进度" value={finished} max={Math.max(job.total,1)}/>
      </div>}
    {!accounts&&summary.deferred>0&&<p className="gap-note">{deferredNote(summary)}。</p>}
    {accounts&&<p className="hint">预检计划开通 {number(summary.activate)} 家，仅补充邮箱 {number(summary.contacts)} 家。按供应商编码合计 {number(summary.addresses)} 个通知邮箱，其中 {number(summary.multiple)} 家有多个收件地址。
      {summary.shared>0&&'有 '+number(summary.shared)+' 家共用邮箱，属正常情况，不同编码分别发送。'}
      {!preview&&'各邮箱发送结果见明细中的「说明」和「处理结果」。'}
    </p>}
    {accounts&&attention(summary)>0&&<p className="gap-note">其中 {number(attention(summary))} 家涉及邮箱来源待核或历史默认关闭，需逐家核实收件授权。
      {summary.reactivate>0&&<strong>有 {number(summary.reactivate)} 家涉及历史默认关闭的名单邮箱，账号激活后将启用这些邮箱。</strong>}
      请核对各行说明及邮箱来源。收到激活信的人可设置密码并登录对应账号，启用通知邮箱后会收到业务邮件。
      {preview&&<button type="button" className="link" disabled={busy} onClick={review}>查看需核实项</button>}
    </p>}
    {!closed&&<p className="hint">{accounts?'本批计划发送'+inviteCount(summary)+'。新账号向全部可用邮箱逐一发送，同一编码下的相同邮箱只发一次。任一收件人激活后，该编码的其他激活链接失效。每名操作人每小时最多邀请 120 家供应商，达到上限时后台会等待后继续。':'下发会生成供应商待办和业务邮件通知。'}{preview?'确认时执行整批可执行行，筛选和翻页仅用于查看。':'关闭页面不影响后台任务。'} 已执行的操作无法撤销。</p>}
    {counts.uncertain>0&&<p className="gap-note">有 {number(counts.uncertain)} 行结果待核实，请先核对{accounts?'账号和邮件记录':'流程查询及邮件记录'}。重试不会重复处理这些行。</p>}
  </>;
}

function Controls({job,accounts,disabled,submit}){
  const {status,counts,summary={}}=job;
  const [checked,check]=useState(false);
  if(!job.can_manage)return null;
  const needsCheck=accounts&&attention(summary)>0&&(status==='preview'||status==='done'&&counts.failed>0);
  function action(key,title,prompt,primary=false,blocked=false){
    const acknowledge=needsCheck&&(key==='confirm'||key==='retry');
    const note=acknowledge?'\n已核实 '+number(attention(summary))+' 家供应商的邮箱归属和收件授权。'+
      (summary.reactivate>0?'\n本批涉及 '+number(summary.reactivate)+' 家历史默认关闭的名单邮箱，账号激活后将启用。':''):'';
    return <button type="button" className={primary?'':'quiet'} disabled={disabled||blocked||(acknowledge&&!checked)}
      onClick={()=>{if(!prompt||window.confirm(prompt+note))submit(key,acknowledge&&checked);}}>{title}</button>;
  }
  const target=accounts?'开通 '+number(summary.activate)+' 家并发送'+inviteCount(summary)+'，另为 '+number(summary.contacts)+' 家补充业务邮箱。\n新账号向所有可用邮箱逐一发送，同一编码下相同邮箱只发一次，不同编码分别发送。任一地址激活后，同一编码的其他激活链接失效':
    summary.deferred>0?'处理 '+number(counts.ready)+' 条物料认证记录，下发时生成供应商待办和邮件通知。\n'+deferredNote(summary):
    '下发 '+number(counts.ready)+' 条物料认证任务，生成供应商待办和邮件通知';
  const name=job.title+'（'+job.created+'）';
  return <div className="toolbar bulk-controls">
    {needsCheck&&<label className="check"><input type="checkbox" checked={checked} disabled={disabled}
      onChange={e=>check(e.target.checked)}/>我已逐家核实待确认的邮箱来源，确认收件人有权登录对应账号和接收业务邮件。
      {summary.reactivate>0&&'我同意在账号激活后启用本批历史默认关闭的名单邮箱。'}</label>}
    {status==='preview'&&action('confirm','确认执行整批（'+number(counts.ready)+' 行）',
      '确认执行 '+name+'？\n'+target+'。\n将处理所有可执行行，不受当前筛选限制。已执行的操作无法撤销。',true,!counts.ready)}
    {status==='running'&&action('pause','暂停批次')}
    {status==='paused'&&action('resume','继续执行','确认继续执行 '+name+' 的剩余任务？',true)}
    {status==='done'&&counts.failed>0&&action('retry','重试失败行（'+number(counts.failed)+'）',
      '确认重试 '+name+' 的全部 '+number(counts.failed)+' 条失败记录？\n将继续'+(accounts?'处理账号和邮件。':'下发任务及通知。')+'已成功和结果待核实的记录不会重试。',true)}
    {['preparing','preview','running','paused'].includes(status)&&action('cancel','取消批次',
      '确认取消 '+name+'？\n已执行的操作会保留，正在处理的行可能仍会完成。')}
  </div>;
}

function DetailRows({kind,response,endpoint,query,page,setPage}){
  const headings=columns[kind];
  const items=response.items.map(r=>({...r,supplier_code:r.supplier}));
  function cell(key,row){
    if(key==='state')return <span className={'status '+(tones[row.state]||'')}>{labels[row.state]||row.state}</span>;
    if(['activation_emails','emails','shared_emails','reactivate_emails'].includes(key))return <span className="bulk-emails">{row[key]?.join('\n')||'—'}</span>;
    if(kind==='onboarding'&&['reason','result'].includes(key)&&row[key])return <span className="bulk-emails">{row[key]}</span>;
  }
  return <>
    <div className="bulk-pages">
      <Pager label="批次明细翻页" page={response.page||page} pages={response.pages||1} count={'筛选结果 '+number(response.total)+' 行'} onChange={setPage}/>
      {response.total>0&&<a href={endpoint+'/export.csv?'+query} download>导出筛选明细（CSV）</a>}
    </div>
    <Table rows={items} cols={Object.keys(headings)} columnLabels={headings} headerFilters={false} renderCell={cell}
      label="批次处理明细" empty="当前筛选范围内没有记录。"/>
  </>;
}

function BatchDetail({kind,job,busy,setBusy,remember}){
  const [page,setPage]=useState(1),[state,select]=useState(''),[q,search]=useState('');
  const [data,setData]=useState(null),[error,setError]=useState(''),[warning,setWarning]=useState('');
  const [refresh,refreshNow]=useState(0);
  const endpoint='/api/bulk/'+kind+'/'+encodeURIComponent(job.id);
  const query=new URLSearchParams({state,q:q.trim()}).toString();
  const url=endpoint+'?page='+page+'&'+query;
  const accounts=kind==='onboarding';
  const current=data?.url===url&&!error;
  useEffect(()=>{
    if(busy)return;
    const abort=new AbortController();
    const {signal}=abort;
    async function read(){
      try{
        const result=await api(url,undefined,signal);
        if(signal.aborted)return;
        remember(result.job);
        setError('');
        setData({...result,url});
        const status=result.job.status;
        if(status==='preparing'||status==='running'||result.job.counts.processing>0){
          timer=setTimeout(read,status==='preparing'?2000:5000);
        }
      }catch(e){if(!signal.aborted)setError(e.message);}
    }
    let timer=setTimeout(read,q.trim()?300:0);
    return ()=>{abort.abort();clearTimeout(timer);};
  },[url,busy,refresh,remember]);
  async function submit(action,acknowledged){
    if(!current||busy)return;
    setBusy(true);setWarning('');setData(null);
    try{
      const approval={confirm:true,revision:job.revision};
      if(acknowledged){
        approval.shared=true;
        if(job.summary?.reactivate>0)approval.reactivate=true;
      }
      const result=await api(endpoint+'/'+action,approval);
      remember(result.job);
      if(['confirm','retry','cancel'].includes(action)){select('');search('');setPage(1);}
    }catch(e){setWarning(e.message+' 请核对最新批次状态。');}
    finally{setBusy(false);}
  }
  const filterStates=Object.keys(labels).filter(k=>job.counts[k]||k===state);
  return <div className="bulk-detail">
    <div className="toolbar">
      <strong>{phases[job.status]}</strong>
      <span>{job.title}</span>
      <span className="hint">更新于 {job.updated}</span>
      <button type="button" className="quiet" disabled={busy} onClick={()=>refreshNow(n=>n+1)}>刷新进度</button>
    </div>
    <ErrorText error={error||warning||job.error}/>
    {job.message&&<p className="hint">{job.message}</p>}
    <Plan job={job} accounts={accounts} busy={busy} review={()=>{select('ready');search('需核实');setPage(1);}}/>
    <Controls key={job.revision} job={job} accounts={accounts} disabled={!current||busy} submit={submit}/>
    {job.total>0&&<>
      <div className="toolbar bulk-states" role="group" aria-label="按处理状态筛选">
        {['',...filterStates].map(k=><button type="button" key={k} aria-pressed={k===state} disabled={busy}
          className={state===k?'':'quiet'} onClick={()=>{select(k);setPage(1);}}>
          {labels[k]||'全部'} {number(k?job.counts[k]:job.total)}</button>)}
        <input type="search" value={q} maxLength={120} aria-label="搜索批次明细" disabled={busy}
          placeholder={accounts?'编码、名称、邮箱或原因':'供应商、料号、型号或原因'}
          onChange={e=>{search(e.target.value);setPage(1);}}/>
        {!!(q||state)&&<button type="button" className="link" disabled={busy} onClick={()=>{search('');select('');setPage(1);}}>清除明细筛选</button>}
      </div>
      {current?<DetailRows kind={kind} response={data} endpoint={endpoint} query={query} page={page} setPage={setPage}/>:
        !error&&<p role="status">正在更新明细…</p>}
    </>}
  </div>;
}

function Workbench({kind}){
  const [jobs,setJobs]=useState([]),[id,pick]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const [fetching,setFetching]=useState(true),[refresh,refreshNow]=useState(0);
  const base='/api/bulk/'+kind;
  const remember=useCallback(job=>setJobs(prev=>[job,...prev.filter(j=>j.id!==job.id)].slice(0,20)),[]);
  useEffect(()=>{
    const controller=new AbortController();
    setFetching(true);setError('');
    api(base,undefined,controller.signal)
      .then(({jobs})=>{if(!controller.signal.aborted)setJobs(jobs);})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message);})
      .finally(()=>{if(!controller.signal.aborted)setFetching(false);});
    return ()=>controller.abort();
  },[base,refresh]);
  async function preview(body){
    if(busy||fetching)return;
    setBusy(true);setError('');
    try{
      const {job}=await api(base+'/preview',body);
      remember(job);pick(job.id);
    }catch(e){setError(e.message);}
    finally{setBusy(false);}
  }
  const job=jobs.find(j=>j.id===id);
  const options=[['','新建预检'],...jobs.map(j=>[j.id,phases[j.status]+' · '+j.created+' · '+j.title+' · '+j.id.slice(0,6)])];
  return <>
    <div className="toolbar bulk-history">
      <Field label="我的批次（最近 20 个）" options={options} value={id} disabled={busy||fetching}
        onChange={v=>{pick(v);setError('');}}/>
      {job?<button type="button" className="quiet" disabled={busy} onClick={()=>pick('')}>新建预检</button>:
        <button type="button" className="quiet" disabled={fetching||busy} onClick={()=>refreshNow(n=>n+1)}>{fetching?'读取批次中…':'刷新批次'}</button>}
    </div>
    <ErrorText error={error}/>
    {job?<BatchDetail key={id} kind={kind} job={job} remember={remember} busy={busy} setBusy={setBusy}/>:
      <PreviewForm accounts={kind==='onboarding'} busy={busy} fetching={fetching} onPreview={preview}/>}
  </>;
}

export default function BulkJobs({kind}){
  const [open,toggle]=useState(false);
  return <details className="panel bulk-jobs" onToggle={e=>{if(e.target===e.currentTarget)toggle(e.currentTarget.open);}}>
    <summary>{kind==='onboarding'?'批量开通与业务邮箱（需通知的供应商）':'后台批量补发物料环保认证（最多 10 万行）'}</summary>
    {open&&<Workbench kind={kind}/>}
  </details>;
}
