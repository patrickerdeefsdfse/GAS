import React,{useEffect,useState} from 'react';
import {api,EMPTY_DISPLAY,fmt,isBlankValue,localMinute} from './domain';
import {Btn,ErrorText,Field,Table} from './ui';

const names={report:'报告复核',delivery:'交付补件',verification:'服务验证',legacy:'历史调用（未分场景）',
  report_qr:'报告二维码识别',report_compare:'机构 PDF 比对',report_vision:'报告页面模型补读',supplier_draft:'报告文字与表格读取',help:'操作问答',
  help_screenshot:'历史截图处理',help_vision:'截图多模态识别',rectification:'整改差异复核',certification_brief:'物料认证 A18 审核摘要'};
const modes={reuse:'复用已生成建议',saved:'使用留存建议',fallback:'使用内置建议',unavailable:'服务不可用',
  local:'本地处理，未调用模型',cache:'复用同一份报告的识别结果',not_sent:'补读在发出模型请求前中止'};
const fields={day:'日期（北京时间）',display_time:'调用时间',feature:'使用环节',model:'请求模型',served_model:'服务返回模型',
  calls:'调用数',successes:'成功',total_tokens:'合计 token',input_tokens:'输入 token',output_tokens:'输出 token',
  cache_hit_tokens:'输入缓存命中',cache_miss_tokens:'输入缓存未命中',reasoning_tokens:'输出中的推理 token',
  request_bytes:'请求体',response_bytes:'响应体',result:'结果',http_status:'HTTP 状态',duration_ms:'耗时（ms）',
  request_id:'问题编号',actor:'发起账号',uses:'次数',mode:'处理方式'};
const integer=n=>isBlankValue(n)?EMPTY_DISPLAY:Number(n).toLocaleString('zh-CN');

export default function AIUsage({time,bytes,outcomes}){
  const [period,setPeriod]=useState('24h'),[pages,setPages]=useState([null]),[retry,setRetry]=useState(0);
  const [data,setData]=useState(null),[error,setError]=useState(''),[detail,setDetail]=useState(null);
  const cursor=pages.at(-1);
  useEffect(()=>{
    const abort=new AbortController();
    setData(null);setError('');setDetail(null);
    const params=new URLSearchParams({period});if(cursor)params.set('before',cursor);
    api('/api/monitoring/ai-usage?'+params,undefined,abort.signal)
      .then(result=>{if(!abort.signal.aborted)setData(result);})
      .catch(err=>{if(!abort.signal.aborted)setError(err.message);});
    return ()=>abort.abort();
  },[period,cursor,retry]);
  function readable(row){
    return {...row,feature:names[row.feature]||names.legacy,display_time:time(row.occurred_at),
      result:outcomes[row.outcome]||row.outcome,request_bytes:bytes(row.request_bytes),response_bytes:bytes(row.response_bytes),
      mode:modes[row.mode]||row.mode};
  }
  const s=data?.totals;
  return <div className="ai-usage">
    <div className="toolbar"><Field label="模型用量时段" value={period}
      options={[['24h','近 24 小时'],['7d','近 7 天'],['30d','近 30 天']]}
      onChange={p=>{setPeriod(p);setPages([null]);}}/>
      <Btn quiet onClick={()=>setRetry(n=>n+1)}>刷新用量</Btn></div>
    {error?<ErrorText error={error}/>:!s?<p role="status">正在读取模型用量…</p>:<>
      <div className="cards">{[
        ['实际调用',integer(s.calls)],['输入 token',s.calls?integer(s.input_tokens):'0'],['输出 token',s.calls?integer(s.output_tokens):'0'],
        ['合计 token',s.calls?integer(s.total_tokens):'0'],['请求体合计',s.calls?bytes(s.request_bytes):'0 B'],['响应体合计',s.calls?bytes(s.response_bytes):'0 B']
      ].map(([label,value])=><div className="card" key={label}>{label}<b>{value}</b></div>)}</div>
      <details><summary>RoHS 模型预填与首次送审值一致率</summary>
        <p className="hint">仅比较同一份报告、同一样品中可确认的模型预填项。数值和单位均一致计为一致。此统计反映填报差异，准确性须对照原件核实。</p>
        <Table rows={(data.rohs_agreement||[]).map(r=>({...r,issuer_group:r.issuer_group==='OTHER'?'其他或未知':r.issuer_group,
          different:r.compared-r.matched,agreement:(100*r.matched/r.compared).toFixed(1)+'%'}))}
          cols={['issuer_group','substance','compared','matched','different','agreement']}
          columnLabels={{issuer_group:'检测机构',substance:'RoHS 项目',compared:'可比字段数',matched:'一致',different:'有差异',agreement:'一致率'}}
          empty="此时段暂无可比的模型预填项。"/>
      </details>
      <p className="hint">成功 {s.successes} 次，失败 {s.calls-s.successes} 次。{s.with_usage}/{s.calls} 次有服务方 token 用量回执。
      请求体按组包大小统计，响应体按实际读取字节统计，仅汇总有记录的数据。</p>
      <dl className="monitor-fields">{[
        ['输入缓存命中 / 未命中',integer(s.cache_hit_tokens)+' / '+integer(s.cache_miss_tokens)],
        ['输出中的推理 token',integer(s.reasoning_tokens)],['平均 / 最长耗时',s.calls?s.avg_ms+' / '+s.max_ms+' ms':'—'],
        ['有字节记录的调用','请求 '+s.with_request_bytes+' 次，响应 '+s.with_response_bytes+' 次']
      ].map(([key,value])=><React.Fragment key={key}><dt>{key}</dt><dd>{value}</dd></React.Fragment>)}</dl>
      <details><summary>按环节、模型及日期查看</summary>
        <Table rows={data.features.map(readable)} cols={['feature','model','calls','total_tokens','request_bytes','response_bytes']} columnLabels={fields} label="各环节模型用量"/>
        <Table rows={data.daily} cols={['day','calls','successes','input_tokens','output_tokens','total_tokens']} columnLabels={fields} label="按日模型用量"
          renderCell={(key,row)=>key==='day'?fmt(localMinute(row.day)):undefined}/>
        <h4>服务器处理与回退</h4><Table rows={data.local.map(readable)} cols={['feature','mode','uses']} columnLabels={fields} empty="此时段暂无服务器处理或回退记录。"/>
      </details>
      <h3>模型调用明细</h3>
      <Table rows={data.recent.map(readable)} label="模型调用明细" cols={['display_time','feature','model','result','total_tokens','duration_ms']}
        columnLabels={fields} mobileColumns={['display_time','feature','result','total_tokens']}
        actions={row=><Btn link onClick={()=>setDetail(row.id===detail?.id?null:row)}>{row.id===detail?.id?'收起用量':'查看用量'}</Btn>}
        empty="此时段没有模型调用记录。"/>
      {detail&&<div role="region" aria-label="单次模型用量"><h4>{detail.display_time} · {detail.feature}</h4><dl className="monitor-fields">
        {['actor','served_model','input_tokens','output_tokens','total_tokens','cache_hit_tokens','cache_miss_tokens','reasoning_tokens','request_bytes','response_bytes','http_status','request_id'].map(key=>
          <React.Fragment key={key}><dt>{fields[key]}</dt><dd>{fmt(detail[key])}</dd></React.Fragment>)}
      </dl></div>}
      {(pages.length>1||data.next_before)&&<div className="actions"><Btn quiet disabled={pages.length<2} onClick={()=>setPages(p=>p.slice(0,-1))}>上一页调用</Btn>
        <Btn quiet disabled={!data.next_before} onClick={()=>setPages(p=>[...p,data.next_before])}>下一页调用</Btn></div>}
    </>}
  </div>;
}
