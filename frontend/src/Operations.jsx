import React,{useEffect,useState} from 'react';
import {api,localMinute} from './domain';
import {Btn,ErrorText,Panel,Table,SearchTable,useApp} from './ui';
import Pager from './Pager';
import './operations.css';

const tabs={health:'系统巡检',reviews:'审核分析',suppliers:'供应商履约',expiry:'报告到期',item:'物料自查'};
const interfaces={syncflow:'认证申请',syncsupplier:'供应商',syncpart:'物料',syncpartmpnrel:'制造商',syncpartsupplierrel:'供货关系',syncbom:'BOM'};
const labels={code:'编码',company:'供应商名称',waiting:'待提交',overdue:'已逾期',reviewing:'员工待审',
  decided:'已首审',passed:'首次通过',returned:'首次驳回',late_rate:'待提交逾期率',pass_rate:'一次通过率',return_rate:'首审驳回率',
  vendor_code:'供应商编码',mid:'均质材料编码',version:'版本',report_kind:'报告类型',expires_on:'失效日期',days_left:'剩余天数',
  follow_up:'归档处理建议',owner:'负责人',materials:'均质待审',tasks:'物料待审',pending:'合计待审',started:'已接手',reason:'首项核对提示',
  category:'流程',revision:'版本',approved_at:'自动通过时间',positions:'使用位置数',issues:'核对结果',material_name:'均质名称',rohs:'RoHS 失效日',msds:'MSDS 失效日',
  day:'巡检日',alerts:'需关注',errors:'服务端错误',slow:'耗时 ≥ 2 秒',erp:'ERP 待核对行',requests:'应用请求量',
  label:'流程',automatic:'AI 通过',manual:'人工通过',rejected:'驳回',approved:'合计通过'};

function Metrics({items}){
  return <dl className="ops-metrics">{items.map(([label,value,note])=>
    <div key={label}><dt>{label}</dt><dd>{value==null?'—':value.toLocaleString('zh-CN')}</dd>{note&&<dd>{note}</dd>}</div>)}</dl>;
}

function Bars({rows,number,onSelect}){
  const max=Math.max(...rows.map(number),1);
  return <div className="ops-bars">{rows.map(row=>{
    const n=number(row),title=row.label||row.reason;
    const content=<><span>{title}</span><span className="ops-track"><i style={{width:(n/max*100)+'%'}}/></span><b>{n}</b></>;
    return onSelect?<button key={title} type="button" title={'筛选'+title} onClick={()=>onSelect(title)}>{content}</button>:
      <div key={title}>{content}</div>;
  })}</div>;
}

function VendorSync({data:d}){
  if(!d)return null;
  const count=n=>n.toLocaleString('zh-CN');
  return <Panel title="MES 分销商同步">
    {d.queried===0?<p className="hint">尚无同步记录，首次查询结束后可查看结果。</p>:<>
      <p className="ops-stamp">最近查询 {localMinute(d.last_attempt)} · 最近成功 {localMinute(d.last_success)||'暂无'}（北京时间）</p>
      <div className="ops-mini">
        <div><b>已查询 {count(d.queried)} 家</b>
          <strong className={d.failed?'ops-warn':''}>查询失败 {count(d.failed)} 家</strong></div>
        <div><b>读取 {count(d.row_count)} 行</b>
          <strong className={d.pending?'ops-warn':''}>待复核 {count(d.pending)} 条</strong></div>
        <div><b>供货关系变动</b><span>新增 {count(d.added)} · 停用 {count(d.disabled)} · 恢复 {count(d.resumed)}</span></div>
      </div>
      <p className="hint">每家供应商只统计最近一次查询。读取行数、待复核和变动数量只统计查询成功的供应商。</p>
    </>}
  </Panel>;
}

function Health({check:c,vendor}){
  const {navigate}=useApp();
  if(!c)return <><Panel title="尚无巡检结果"><p>请检查巡检定时任务是否已启用。实时请求与备份状态可在监控日志查看。</p>
    <Btn quiet onClick={()=>navigate('监控日志')}>查看监控日志</Btn></Panel><VendorSync data={vendor}/></>;
  return <>
    <div className="ops-stamp" role="status">巡检于 {localMinute(c.checked)}（北京时间） · 每 10 分钟更新
      {c.stale&&<strong className="ops-warn">巡检结果已过期，请检查定时任务</strong>}</div>
    <Metrics items={[[ '需关注',c.alerts.length,'含待补资料'],['ERP 待核对',c.erp,'按回执行数统计'],
      ['应用请求',c.http.requests,'近 24 小时'],['服务端错误',c.http.errors,'近 24 小时 · 5xx']]} />
    <div className="ops-pair"><Panel title="优先处理">
      {c.alerts.length===0&&<p>本次巡检未发现需要处理的项目。</p>}
      {c.alerts.map(({text,page})=><div className="ops-alert" key={text}><span>{text}</span><Btn link onClick={()=>navigate(page)}>{page} ↗</Btn></div>)}
      <p className="hint">{c.backup}。备份位于同一主机的不同磁盘。</p>
    </Panel><Panel title="定时任务">
      <ul className="ops-jobs">{c.services.map(s=><li key={s.label}><span>{s.label}</span><small>{s.finished||'—'}</small>
        <strong className={s.status==='成功'?'is-ok':s.status==='执行中'?'':'ops-warn'}>{s.status}</strong></li>)}</ul>
      <p className="hint">时间为上次结束时间。任务执行成功时，仍可能有业务资料待匹配。</p>
    </Panel></div>
    <VendorSync data={vendor}/>
    <Panel title="接口与数据质量">
      <div className="ops-mini">{c.receipts.map(r=><div key={r.kind}><b>{interfaces[r.kind]||r.kind}</b>
        <strong className={r.outstanding?'ops-warn':''}>{r.outstanding.toLocaleString('zh-CN')} 行待核对</strong>
        <small>最后接收 {localMinute(r.latest)}</small></div>)}</div>
      <p className="hint">近 24 小时有 {c.http.slow} 个请求耗时至少 2 秒，{c.http.limited} 个请求触发限流。模型调用 {c.ai.n} 次，异常 {c.ai.errors} 次。</p>
      <div className="actions"><Btn quiet onClick={()=>navigate('ERP 联调')}>复核 ERP 数据</Btn>
        <Btn quiet onClick={()=>navigate('冲突矿产调查')}>查看原厂匹配</Btn><Btn quiet onClick={()=>navigate('监控日志')}>查看日志</Btn></div>
    </Panel>
    <Panel title="最近 30 天巡检记录" collapsible>
      <p className="hint">每个北京时间自然日保留最后一次快照。请求、慢请求和错误均为快照前 24 小时的统计。</p>
      <Table rows={c.daily} cols={['day','alerts','erp','requests','slow','errors']} columnLabels={labels}/>
    </Panel>
  </>;
}

function Reviews({data:d}){
  const {navigate}=useApp();
  const [check,setCheck]=useState(null);
  const [gapsOnly,setGapsOnly]=useState(false);
  const visible=gapsOnly?d.archive_cases:d.cases,total=gapsOnly?d.missing_material_archives:d.pending;
  const display=r=>({...r,category:r.subject==='material'?'均质材料':'物料',vendor_code:r.supplier});
  async function inspect(row){
    if(check?.busy)return;
    setCheck({code:row.code,busy:true});
    const args=new URLSearchParams({section:'review-check',subject:row.subject,ref:row.ref,revision:row.revision??''});
    try{
      const result=await api('/api/operations?'+args);
      setCheck({code:row.code,...result});
    }catch(e){setCheck({code:row.code,error:e.message});}
  }
  return <>
    <p className="ops-stamp">通过和驳回按 {d.from_date} 至 {d.through_date} 的归档决定统计，含试点。待审数取当前状态。</p>
    <Metrics items={[[ '待审核',d.pending,'物料与均质材料'],['AI 自动通过',d.automatic,'通过总量 '+d.approved],
      ['AI 通过占比',d.auto_percent==null?null:d.auto_percent+'%','分母为全部通过记录'],
      ['平均通过用时',d.avg_hours==null?null:d.avg_hours+' 小时','本轮送审到通过 · '+d.timed+' 条']]} />
    {d.approval_paused&&<p className="gap-note" role="status">AI 自动审批已暂停。请由负责人审核物料和均质材料。系统仍可识别报告并提示需要核对的内容。</p>}
    <Panel title="审核结果"><Table rows={d.approvals_by_type} cols={['label','approved','automatic','manual','rejected']} columnLabels={labels} headerFilters={false}/></Panel>
    <Panel title="AI 自动审核通过记录">
      <p className="hint">仅统计已由系统正式通过的流程。可在「流程查询」按「审核方式」筛选，或在审核记录的「办理人」查看 AI 标记。</p>
      {!d.automatic?<p>近 30 天没有自动通过记录。下方「逐单核对」可查看每项待审流程的具体原因。</p>:
        <Table rows={(d.recent_automatic||[]).map(r=>({...display(r),approved_at:localMinute(r.approved_at)}))}
          cols={['approved_at','code','category','revision','vendor_code']} columnLabels={labels} empty="暂无可显示的明细。"/>}
      {d.automatic>50&&<p className="hint">此处展示最近 50 条。历史版本请在具体流程中查看审核归档。</p>}
    </Panel>
    <Panel title="待审原因"><p className="hint">每单只显示当前首先需要核对的一项，按原件和送审版本作最终判定。</p>
      {d.reasons.length?<Bars rows={d.reasons} number={r=>r.count}/>:<p>目前没有待审物料和均质材料。</p>}
      <div className="actions"><Btn onClick={()=>navigate('待办任务')}>办理待审任务</Btn><Btn quiet onClick={()=>navigate('流程查询')}>查阅历史流程</Btn></div>
    </Panel>
    <Panel title="负责人工作量"><Table rows={d.owners} cols={['owner','materials','tasks','pending','started']} columnLabels={labels}/></Panel>
    <Panel title="逐单核对">
      {d.missing_material_archives>0&&<div className="actions">
        <strong className="ops-warn">缺少本轮送审归档的均质材料 {d.missing_material_archives} 份</strong>
        <Btn quiet onClick={()=>{setGapsOnly(!gapsOnly);setCheck(null);}}>{gapsOnly?'显示全部待审':'只看缺归档材料'}</Btn>
      </div>}
      {gapsOnly&&<p className="hint">同一份材料可能还需要核对类别、用途或检测结果。供应商可在「均质库」点「核对送审资料」，确认后重新送审。已由员工接手或无法重提的材料请人工核对。</p>}
      {total>visible.length&&<p className="hint">展示前 {visible.length} 条。全部记录请到待办任务查看。</p>}
      {check&&<div role="status" className="gap-note"><strong>{check.code} · 自动审核条件</strong>
        {check.busy?' 正在核对…':check.error?<ErrorText error={check.error}/>:
          check.status==='ELIGIBLE'?<p>本次检查未发现需要补充的内容，审批结果以审核记录为准。检查不会签批流程。</p>:
            <ul>{check.reasons.map((reason,i)=><li key={i}>{reason}</li>)}</ul>}</div>}
      <SearchTable key={String(gapsOnly)} rows={visible.map(display)} actions={r=>r.ref&&
        <Btn link disabled={check?.busy} onClick={()=>inspect(r)}>查看自动审核条件</Btn>}
        cols={['code','category','revision','vendor_code','owner','reason',...(gapsOnly?['follow_up']:[])]} columnLabels={labels} searchPlaceholder="搜索编号、供应商编码、负责人或原因"/>
    </Panel>
  </>;
}

function Item({data:d}){
  if(!d.found)return <p role="status">未找到物料 {d.code}，请检查料号或 ERP 同步情况。</p>;
  return <Panel title={d.code+' · '+d.description}>
    <Metrics items={[[ '有效供货商',d.sources],['当前关联均质',d.rows.length],['待核对均质',d.incomplete],['缺关联供应商',d.missing.length]]}/>
    <p className="hint">按料号和供应商检查当前版本、用量、RoHS 和 MSDS 基础信息。最终合规结论请查认证流程。</p>
    {!d.sources&&<p className="ops-warn">暂无有效供货关系，需先核对 ERP 供货资料。</p>}
    {d.missing.length>0&&<p className="ops-warn">尚未关联均质材料 · {d.missing.map(r=>r.code+' '+r.company).join('、')}</p>}
    <SearchTable rows={d.rows} columnLabels={labels} cols={['mid','material_name','issues','vendor_code','company','revision','positions','rohs','msds']}
      empty="暂无关联的均质材料" searchPlaceholder="搜索均质材料、供应商或待核对项"/>
  </Panel>;
}

function Section({name}){
  const [input,setInput]=useState(''),[query,setQuery]=useState({term:'',page:1});
  const [result,setResult]=useState(null),[error,setError]=useState(null),[busy,setBusy]=useState(false);
  const searchable=['item','expiry','suppliers'].includes(name);
  const submit=(term=input)=>{setInput(term);setQuery({term:term.trim(),page:1});};
  useEffect(()=>{
    const ctrl=new AbortController(),signal=ctrl.signal;
    setResult(null);setError(null);
    if(name==='item'&&!query.term){setBusy(false);return;}
    setBusy(true);
    const args=new URLSearchParams({section:name,page:query.page,[name==='item'?'code':'q']:query.term});
    api('/api/operations?'+args,undefined,signal).then(d=>{if(!signal.aborted)setResult(d);})
      .catch(e=>{if(!signal.aborted)setError(e);}).finally(()=>{if(!signal.aborted)setBusy(false);});
    return ()=>ctrl.abort();
  },[name,query]);
  const d=result;
  const pageTable=(title,cols)=><Panel title={title}>
    <p className="hint">{query.term&&<>当前筛选「{query.term}」 · </>}共 {d.total} 条，顶部统计覆盖全部记录。</p>
    <Table rows={d.rows} cols={cols} columnLabels={labels} headerFilters={false} empty="没有匹配记录"/>
    {d.total>25&&<Pager page={d.page} pages={Math.ceil(d.total/25)} label={title} onChange={page=>setQuery({...query,page})}/>}
  </Panel>;
  const prompt=name==='item'?'输入完整物料编码':name==='expiry'?'搜索均质编码、供应商编码或报告类型':'搜索供应商编码或名称';
  return <>
    <form className="ops-controls" onSubmit={e=>{e.preventDefault();if(!busy)submit();}}>
      {searchable?<><input type="search" value={input} aria-label={prompt} placeholder={prompt} onChange={e=>setInput(e.target.value)} maxLength={name==='item'?160:120}/>
        <button type="submit" disabled={busy||(name==='item'&&!input.trim())}>{name==='item'?'检查物料':'查询'}</button>
        {(query.term||input)&&<button type="button" className="quiet" onClick={()=>submit('')}>重置</button>}</>:
        <button className="quiet" type="submit" disabled={busy}>刷新数据</button>}
      {busy&&<span role="status">正在读取…</span>}
    </form>
    <ErrorText error={error}/>
    {name==='item'&&!query.term&&<p className="hint">按料号查看供应商、均质材料及报告缺口。</p>}
    {d&&name==='health'&&<Health check={d.check} vendor={d.mes_vendor}/>}
    {d&&name==='reviews'&&<Reviews data={d}/>}
    {d&&name==='item'&&<Item data={d}/>}
    {d&&name==='suppliers'&&<>
      <Metrics items={[[ '涉及供应商',d.count],['待提交',d.waiting],['其中已逾期',d.overdue],['近 90 天首审驳回',d.returned]]}/>
      <p className="hint">仅统计物料认证，排除测试和试点。逾期率按当前待提交任务计算。首审统计自 {d.start} 起首次归档通过或驳回的流程，每单一次。无分母时显示「—」。</p>
      {pageTable('供应商履约明细',['code','company','waiting','overdue','late_rate','reviewing','decided','passed','pass_rate','returned','return_rate'])}
    </>}
    {d&&name==='expiry'&&<>
      <Panel title="已过期及未来 180 天到期报告">
        <p className="hint">按已发布版本的 RoHS 和 MSDS 分别计数。点击时间段筛选下方明细。</p>
        <Bars rows={d.buckets} number={r=>r.total} onSelect={submit}/>
        <div className="ops-split">{d.buckets.map(r=><small key={r.label}>{r.label} · RoHS {r.rohs} / MSDS {r.msds}</small>)}</div>
      </Panel>
      {pageTable('到期清单',['mid','vendor_code','version','report_kind','expires_on','days_left'])}
    </>}
  </>;
}

export default function Operations(){
  const [name,setName]=useState('health');
  return <div className="ops"><nav className="ops-tabs" aria-label="运营看板栏目">
    {Object.entries(tabs).map(([key,label])=><button key={key} type="button" aria-pressed={key===name}
      onClick={()=>setName(key)}>{label}</button>)}
  </nav><Section key={name} name={name}/></div>;
}
