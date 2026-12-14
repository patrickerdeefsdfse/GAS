import React,{useEffect,useRef,useState} from 'react';
import {api,EMPTY_DISPLAY,fmt,forms,isBlankValue,labels,localMinute,tableDateValue} from './domain';
import {Btn,ErrorText,Field,Panel,Table,useApp} from './ui';
import AIUsage from './AIUsage';

const detailLabels={...labels,display_time:'发生时间（北京时间）',method:'请求方式',path:'访问位置',
  role:'角色',peer:'来源 IP',duration_ms:'耗时（ms）',request_id:'问题编号 / request_id',outcome:'处理结果',
  status_display:'HTTP 状态',detail:'业务内容',occurred_at:'记录时间',enabled:'启用状态',
  credential_version:'登录凭据版本',supplier_context:'当前供应商',count:'数量',saved:'已保存',
  submit:'提交审核',revision:'材料修订',source_version:'来源版本',event_kind:'事件类型',
  attempts:'尝试次数',error:'错误说明',before:'变更前',after:'变更后',changed:'变更项',
  tool:'MCP 工具',success:'调用成功'};

export function formatTime(value) {
  if(!value) return '—';
  return /^\d{4}-\d{2}-\d{2}/.test(value)?localMinute(value):'时间记录待核实';
}

export function formatBytes(value) {
  if(isBlankValue(value))return EMPTY_DISPLAY;
  if(!Number.isFinite(Number(value))||Number(value)<0) return '待核实';
  let size=Number(value),unit=0;
  const units=['B','KB','MB','GB','TB'];
  while(size>=1024&&unit<units.length-1) {size/=1024;unit++}
  return size.toLocaleString('zh-CN',{maximumFractionDigits:unit?1:0})+' '+units[unit];
}

function actionName(action) {return forms[action]?.[0]||action||'—'}
function sensitiveKey(key) {
  return /password|passwd|secret|token|authorization|cookie|credential(?!_version)|ticket|oauth_state|auth_code/i.test(key)
    ||key.toLowerCase()==='session';
}
function DetailValue({value,level=0}) {
  if(isBlankValue(value)) return <span>{EMPTY_DISPLAY}</span>;
  if(typeof value!=='object') return <span>{fmt(value)}</span>;
  if(level>=5) return <span className="hint">更多层级已省略</span>;
  if(Array.isArray(value)) return value.length?<ol>{value.slice(0,100).map((part,index)=><li key={index}>
    <DetailValue value={part} level={level+1}/></li>)}{value.length>100&&<li>仅显示前 100 项</li>}</ol>:<span>{EMPTY_DISPLAY}</span>;
  const fields=Object.entries(value);
  return fields.length?<dl className="monitor-fields">{fields.slice(0,100).map(([key,part])=><React.Fragment key={key}>
    <dt>{detailLabels[key]||key}</dt><dd>{sensitiveKey(key)?'已隐藏':<DetailValue value={tableDateValue(key,part)} level={level+1}/>}</dd>
  </React.Fragment>)}{fields.length>100&&<><dt>其余字段</dt><dd>仅显示前 100 项</dd></>}</dl>:<span>{EMPTY_DISPLAY}</span>;
}

export function LogDetails({record,kind,onClose}) {
  const content=kind==='requests'?{
    occurred_at:formatTime(record.occurred_at),actor:record.actor_label||record.actor||'未登录',role:record.role,
    supplier:record.supplier,peer:record.peer,method:record.method,path:record.path,status:record.status,
    outcome:record.outcome,duration_ms:record.duration_ms,request_id:record.request_id
  }:{occurred_at:formatTime(record.occurred_at),actor:record.actor_label||record.actor||'未登录',
    action:record.action_label||actionName(record.action),detail:record.detail};
  return <Panel title={kind==='requests'?'请求记录详情':'业务操作详情'}>
    <div className="actions"><Btn quiet onClick={onClose}>关闭详情</Btn></div>
    <p className="hint">详情用于定位操作与故障。凭据等敏感内容不展示，记录均按北京时间显示。</p>
    <DetailValue value={content}/>
  </Panel>;
}

const aiStatus={NOT_CONFIGURED:'未配置',UNVERIFIED:'等待首次调用',HEALTHY:'最近调用成功',DEGRADED:'最近调用异常',STALE:'近 24 小时未验证'};
const keyStatus={NOT_CONFIGURED:'未配置',INVALID_FORMAT:'配置格式异常',UNVERIFIED:'已配置，待验证',
  HEALTHY:'认证通过',AUTH_FAILED:'认证失败，请检查凭据',DEGRADED:'已配置，调用异常'};
const aiOutcomes={SUCCESS:'成功',AUTH_ERROR:'认证失败',RATE_LIMITED:'请求受限',HTTP_ERROR:'服务返回错误',
  TIMEOUT:'请求超时',NETWORK_ERROR:'网络连接失败',INVALID_RESPONSE:'模型回复格式异常'};

function AIProviderMonitor({ai}) {
  const unhealthy=['AUTH_FAILED','INVALID_FORMAT'].includes(ai.key_status)||ai.status==='DEGRADED';
  return <Panel title="AI 模型调用监控">
    <p className="hint">{ai.provider||'麦米模型网关'} · {ai.model||'模型待确认'} · 近 {ai.period_hours||24} 小时</p>
    <dl className="monitor-fields">
      <dt>网关密钥状态</dt><dd className={unhealthy?'gap-note':undefined}>{keyStatus[ai.key_status]||(ai.key_configured?'已配置':'未配置')}</dd>
      <dt>模型服务</dt><dd className={ai.status==='DEGRADED'?'gap-note':undefined}>{aiStatus[ai.status]||'状态待核实'}</dd>
      <dt>最近成功时间</dt><dd>{formatTime(ai.last_success_at)}</dd>
    </dl>
    <AIUsage time={formatTime} bytes={formatBytes} outcomes={aiOutcomes}/>
  </Panel>;
}

export function MonitorSummary({summary}) {
  const requests=summary.requests_24h||{},files=summary.attachments||{},disk=summary.disk||{},tasks=summary.tasks||{};
  const backup=summary.backup;
  const notifications=summary.notifications;
  return <>
    <div className="cards">
      {[['近 24 小时请求',requests.count],['异常或拒绝',requests.error_count],
        ['平均响应',requests.avg_duration_ms==null?'—':requests.avg_duration_ms+' ms'],
        ['已存报告原件',files.record_count]].map(([label,value])=><div className="card" key={label}>{label}<b>{value??'—'}</b></div>)}
    </div>
    <Panel title="原件存储与待办摘要">
      <p>原件永久保留，报告有效期只影响判定。已存 {files.record_count??'—'} 份报告记录，
        共 {files.available===false?'待核实':files.unique_files??'—'} 个独立文件，占用 {formatBytes(files.available===false?null:files.stored_bytes)}。</p>
      <p className="hint">{disk.available?
        (disk.label||'附件存储盘')+'：可用 '+formatBytes(disk.free_bytes)+' / 总容量 '+formatBytes(disk.total_bytes):
        '暂时无法读取附件存储盘状态。'}
        {' '}开放认证任务 {tasks.open??'—'} 项，其中逾期 {tasks.overdue??'—'} 项。</p>
      {disk.warning&&<p className="gap-note">附件存储盘可用空间偏低，请联系管理员扩容并核查备份。</p>}
      {files.available===false&&<p className="gap-note">档案目录暂时无法完整读取，请核查附件存储。</p>}
      {backup&&<p className={backup.status==='failed'?'error-msg':backup.status==='stale'?'gap-note':'hint'}>
        最近备份：{({complete:'已完成',failed:'失败',stale:'超出预期更新时间',unknown:'结果尚未确认'})[backup.status]||'结果尚未确认'}
        {backup.finished_at?' · '+formatTime(backup.finished_at):''}
        {backup.backup_id?' · 备份编号 '+backup.backup_id:''}
        {backup.message?'。'+backup.message:''}
      </p>}
      {notifications&&<p className={notifications.channel==='CONFIGURED'?'hint':'gap-note'}>
        {({CONFIGURED:'邮件通道已配置',UNCONFIGURED:'邮件通道未配置，通知保留在工作台',
          INVALID:'邮件通道配置有误，通知保留在工作台'})[notifications.channel]}。
        {['待投递','待重试','待核实','投递失败','缺联系人'].filter(key=>notifications.counts?.[key]>0)
          .map(key=>key+' '+notifications.counts[key]+' 条').join(' · ')}
      </p>}
      <p className="hint">摘要统计整个系统近 24 小时情况；下方筛选仅影响日志列表。</p>
    </Panel>
    {summary.ai&&<AIProviderMonitor ai={summary.ai}/>}
  </>;
}

export function LogTable({records,kind,onDetail}) {
  const request=kind==='requests';
  const display=records.map(record=>({...record,display_time:formatTime(record.occurred_at),
    actor:record.actor_label||record.actor||'未登录',action:record.action_label||actionName(record.action),
    supplier:record.supplier||(!request?record.detail?.supplier:''),
    status_display:request?record.status+' · '+record.outcome:undefined}));
  const columns=request?['display_time','actor','role','supplier','peer','method','path','status_display','duration_ms','request_id']:
    ['display_time','actor','supplier','action'];
  return <div className="monitor-table"><Table rows={display} cols={columns} columnLabels={detailLabels}
    mobileColumns={request?['display_time','actor','status_display','path']:['display_time','actor','supplier','action']}
    actions={row=><button type="button" className="link"
      onClick={event=>onDetail(records.find(record=>record.id===row.id),event.currentTarget)}>查看详情</button>}/></div>;
}

export default function Monitoring() {
  const {data}=useApp();
  const permitted=['reviewer','reader'].includes(data.user.role);
  const initial={kind:'requests',status:'all',search:'',limit:'50'};
  const [draft,setDraft]=useState(initial);
  const [query,setQuery]=useState({filters:initial,cursors:[null],page:0,refresh:0});
  const [result,setResult]=useState(null),[error,setError]=useState(null),[busy,setBusy]=useState(false);
  const [summary,setSummary]=useState(null);
  const [detail,setDetail]=useState(null);
  const activeRequest=useRef(null);
  const detailPanel=useRef(null),detailTrigger=useRef(null);
  useEffect(()=>{
    if(detail&&detailPanel.current){
      detailPanel.current.focus({preventScroll:true});
      detailPanel.current.scrollIntoView({block:'start'});
    }
  },[detail]);
  function openDetail(record,trigger){
    detailTrigger.current=trigger;
    setDetail(record);
  }
  function closeDetail(){
    const trigger=detailTrigger.current;
    setDetail(null);
    requestAnimationFrame(()=>{if(trigger?.isConnected)trigger.focus();});
  }
  useEffect(()=>{
    if(!permitted) return;
    activeRequest.current?.abort();
    const controller=new AbortController();
    activeRequest.current=controller;
    const params=new URLSearchParams(query.filters);
    const cursor=query.cursors[query.page];
    if(cursor) params.set('before_id',String(cursor));
    setBusy(true);setError(null);setResult(null);setDetail(null);
    api('/api/monitoring?'+params,undefined,controller.signal).then(next=>{
      if(!controller.signal.aborted){setResult(next);if(next.summary)setSummary(next.summary);}
    }).catch(err=>{if(!controller.signal.aborted)setError(err)}).finally(()=>{
      if(!controller.signal.aborted)setBusy(false);
    });
    return ()=>controller.abort();
  },[permitted,query]);
  if(!permitted) return <p className="hint">当前账号无法查看监控日志。</p>;
  const kind=query.filters.kind;
  function search(event) {
    event.preventDefault();
    const filters={...draft,search:draft.search.trim(),status:draft.kind==='audit'?'all':draft.status};
    setQuery(previous=>({filters,cursors:[null],page:0,refresh:previous.refresh+1}));
  }
  function page(delta) {
    setQuery(previous=>previous.page!==query.page||previous.filters!==query.filters?previous:
      {...previous,page:previous.page+delta,cursors:delta>0?
        [...previous.cursors.slice(0,previous.page+1),result.next_before]:previous.cursors});
  }
  return <>
    {summary&&<MonitorSummary summary={summary}/>}
    <Panel title="请求与业务操作记录">
      <form className="toolbar monitor-filters" onSubmit={search}>
        <Field label="日志类型" value={draft.kind} options={[["requests","访问请求"],["audit","业务操作"]]}
          onChange={value=>setDraft({...draft,kind:value})}/>
        {draft.kind==='requests'&&<Field label="请求状态" value={draft.status} options={[["all","全部请求"],["error","仅异常或拒绝"]]}
          onChange={value=>setDraft({...draft,status:value})}/>}
        <Field label={draft.kind==='requests'?'人员、供应商、访问位置或问题编号':'人员或操作关键词'}
          type="search" value={draft.search} maxLength={200} placeholder="输入关键词后点查询"
          onChange={value=>setDraft({...draft,search:value})}/>
        <Field label="每页条数" value={draft.limit} options={['25','50','100']}
          onChange={value=>setDraft({...draft,limit:value})}/>
        <button type="submit">{busy?'按当前条件重新查询':'查询'}</button>
      </form>
      <p className="hint">{kind==='requests'?'访问请求记录页面与接口处理结果，可用问题编号定位异常。':'业务操作记录保存、审核及来源变更等操作，详情可核对业务内容。'}
        {' '}记录按时间倒序排列，时间显示为北京时间。</p>
      <ErrorText error={error}/>
      {busy&&<p role="status">正在读取监控日志…</p>}
      {error&&<Btn quiet onClick={()=>setQuery(previous=>({...previous,refresh:previous.refresh+1}))}>重新读取当前页</Btn>}
      {result&&<>
        {!result.records.length?<p className="hint" role="status">当前条件下没有记录，可调整关键词或日志类型后重新查询。</p>:
          <LogTable records={result.records} kind={kind} onDetail={openDetail}/>}
        <div className="actions">
          <Btn quiet disabled={busy||query.page===0} onClick={()=>page(-1)}>上一页</Btn>
          <span aria-live="polite">第 {query.page+1} 页 · 本页 {result.records.length} 条</span>
          <Btn quiet disabled={busy||!result.next_before} onClick={()=>page(1)}>下一页</Btn>
          <Btn quiet disabled={busy} onClick={()=>setQuery(previous=>({...previous,cursors:[null],page:0,refresh:previous.refresh+1}))}>刷新最新记录</Btn>
        </div>
      </>}
    </Panel>
    {detail&&<div ref={detailPanel} tabIndex={-1} role="region" aria-label="选中日志详情">
      <LogDetails kind={kind} record={detail} onClose={closeDetail}/></div>}
  </>;
}
