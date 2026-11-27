import React,{useEffect,useRef,useState} from 'react';
import {api} from './domain';
import {ErrorText,Panel,useApp} from './ui';
import './mcp-platform.css';

const platformUrl='/api/mcp/platform';
const placeholder='YOUR_MCP_TOKEN';
const types={string:'文本',integer:'整数',number:'数值',boolean:'布尔值',array:'列表',object:'对象'};
const toolLabels={env_workflow_tasks:'按料号或订单查任务',env_task_status:'查询任务办理状态',
  env_certification_status:'查询认证结论',env_material_status:'查询均质材料状态'};
const dateTime=value=>new Intl.DateTimeFormat('zh-CN',{
  timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false
}).format(new Date(value));

function ToolCatalog({tools}) {
  return <Panel title={'可用流程工具（'+tools.length+'）'}>
    <div className="mcp-catalog">{tools.map(tool=>{
      const fields=Object.entries(tool.inputSchema?.properties||{});
      return <details key={tool.name}><summary>
        <span><strong>{tool.title||tool.annotations?.title||toolLabels[tool.name]||tool.name}</strong>
          <span className="mcp-description">{tool.description}</span></span>
      </summary>
        <div className="mcp-tool-body">
          <p>DSH 工具名 <code>{'mcp__gas__'+tool.name}</code></p>
          {fields.length?<dl className="mcp-parameters">{fields.map(([name,field])=><React.Fragment key={name}>
            <dt><code>{name}</code></dt><dd>{[tool.inputSchema.required?.includes(name)?'必填':'选填',
              types[field.type]||field.type,field.description].filter(Boolean).join(' · ')}
              {field.enum&&<span>（{field.enum.join('、')}）</span>}</dd>
          </React.Fragment>)}</dl>:<p className="hint">调用时无需填写参数。</p>}
        </div>
      </details>;
    })}</div>
    {!tools.length&&<p className="hint">当前账号暂无可用工具。</p>}
  </Panel>;
}

export default function McpPlatform() {
  const {data}=useApp();
  const [platform,setPlatform]=useState(null),[version,setVersion]=useState(0),[loadError,setLoadError]=useState('');
  const [pending,setPending]=useState(''),[confirm,setConfirm]=useState(''),[secret,setSecret]=useState(''),[shown,show]=useState(false);
  const [notice,setNotice]=useState(''),[actionError,setActionError]=useState(''),[feedbackArea,setFeedbackArea]=useState('credential');
  const requestInFlight=useRef(false);
  useEffect(()=>{
    function restore(event){
      if(event.persisted){
        setSecret('');show(false);setConfirm('');setNotice('');setActionError('');
        setPlatform(null);setVersion(n=>n+1);
      }
    }
    window.addEventListener('pageshow',restore);
    return ()=>window.removeEventListener('pageshow',restore);
  },[]);
  useEffect(()=>{
    const controller=new AbortController();
    setLoadError('');
    api(platformUrl,undefined,controller.signal).then(response=>{
      if(!controller.signal.aborted)setPlatform(response);
    }).catch(error=>{if(!controller.signal.aborted)setLoadError(error.message);});
    return ()=>controller.abort();
  },[version]);

  async function update(operation) {
    if(requestInFlight.current)return;
    requestInFlight.current=true;setPending(operation);setConfirm('');
    setFeedbackArea('credential');setActionError('');setNotice('');setSecret('');show(false);
    try {
      const response=await api('/api/mcp/credential',{operation});
      setPlatform(current=>({...current,credential:response.credential}));
      if(operation==='issue'){
        setSecret(response.token);
        setNotice('新凭据已生成，请在离开本页前复制到个人 DSH 配置。');
      } else setNotice('已撤销。使用这份凭据的 DSH 配置已失效。');
    }catch(error){
      setActionError(error.message+' 请核对刷新后的凭据状态再操作。');
      setVersion(n=>n+1);
    }finally{requestInFlight.current=false;setPending('');}
  }
  async function copy(text,success,area='config') {
    setFeedbackArea(area);setNotice('');setActionError('');
    try {
      await navigator.clipboard.writeText(text);
      setNotice(success);
    }catch{
      setActionError('浏览器未允许复制。请手动复制模板，需要凭据时点击“显示凭据”。');
    }
  }
  function downloadTemplate(){
    const url=URL.createObjectURL(new Blob([platform.dsh_config],{type:'text/yaml;charset=utf-8'}));
    const link=document.createElement('a');
    link.href=url;link.download='gas-mcp.patch.yml';document.body.append(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  if(loadError)return <><ErrorText error={loadError}/><button type="button" className="quiet" onClick={()=>setVersion(n=>n+1)}>重新读取插件平台</button></>;
  if(!platform)return <p role="status">正在读取工具和个人接入状态…</p>;
  const {credential,dsh_config:template}=platform;
  const expired=credential&&Date.parse(credential.expires_at)<=Date.now();
  const feedback=<div className="mcp-feedback"><span role="status">{notice}</span><ErrorText error={actionError}/></div>;
  return <div className="mcp-platform">
    <div className="mcp-setup">
      <Panel title="个人接入凭据">
        <div className="mcp-account"><strong>{data.user.name}</strong>
          <span className={'mcp-state'+(credential&&!expired?' mcp-state-active':'')}>{credential?(expired?'已过期':'已启用'):'未开通'}</span>
        </div>
        {credential?<p className="hint">签发于 {dateTime(credential.issued_at)}，有效至 {dateTime(credential.expires_at)}（北京时间）。</p>:
          <p className="hint">生成一份有效期为 30 天的个人凭据，供公司 DSH 查询环保流程。</p>}
        {secret&&<div className="mcp-secret">
          <strong>本次生成的凭据</strong>
          <p>离开本页后仅可查看有效期。</p>
          {shown&&<input aria-label="本次生成的个人凭据" value={secret} readOnly spellCheck={false} autoComplete="off" onFocus={e=>e.target.select()}/>}
          <div className="actions">
            <button type="button" className="quiet" onClick={()=>copy(secret,'个人凭据已复制。','credential')}>复制凭据</button>
            <button type="button" className="link" onClick={()=>show(!shown)}>{shown?'隐藏凭据':'显示凭据'}</button>
            <button type="button" className="link" onClick={()=>{setSecret('');show(false);setFeedbackArea('credential');setActionError('');setNotice('已收起，本次凭据已从页面清除。');}}>已保存，收起</button>
          </div>
        </div>}
        {feedbackArea==='credential'&&feedback}
        {confirm?<div className="mcp-confirm">
          <p>{confirm==='issue'?'更换后，原凭据立即失效，需要更新 DSH 中的配置。':'撤销后，当前凭据立即失效，DSH 将停止使用它查询。'}</p>
          <div className="actions"><button type="button" onClick={()=>update(confirm)}>{confirm==='issue'?'确认更换':'确认撤销'}</button>
            <button type="button" className="quiet" onClick={()=>setConfirm('')}>取消</button></div>
        </div>:<div className="actions"><button type="button" disabled={!!pending} className={secret?'quiet':''}
          onClick={()=>credential?setConfirm('issue'):update('issue')}>
          {pending==='issue'?'正在生成…':credential?'更换个人凭据':'生成个人凭据'}</button>
          {credential&&<button type="button" className="link" disabled={!!pending} onClick={()=>setConfirm('revoke')}>{pending==='revoke'?'正在撤销…':'撤销凭据'}</button>}
        </div>}
      </Panel>
      <Panel title="接入公司 DSH">
        <p className="mcp-endpoint"><span>MCP 服务地址</span><code>{platform.endpoint}</code></p>
        <ol className="mcp-steps">
          <li>将下方插件配置合并到当前 DSH 配置文件 <code>cordis.patch.yml</code>，保留其他已安装的插件。</li>
          <li>在个人 DSH 配置中将 <code>{placeholder}</code> 替换为自己的凭据。刚生成凭据时，也可直接复制完整配置。</li>
          <li>在 DSH 加载配置后查看工具列表。选一笔已有订单，试问“用环保工具查询订单〈完整订单号〉的认证任务”。</li>
        </ol>
        <div className="actions">
          {secret&&template.includes(placeholder)&&<button type="button"
            onClick={()=>copy(template.replaceAll(placeholder,secret),'已复制含个人凭据的配置，请粘贴到自己的公司 DSH。')}>复制含个人凭据的配置</button>}
          <button type="button" className="quiet" onClick={()=>copy(template,'已复制配置模板。')}>复制配置模板</button>
          <button type="button" className="link" onClick={downloadTemplate}>下载模板</button>
        </div>
        <details className="mcp-template"><summary>查看 YAML 配置模板</summary><pre tabIndex={0}>{template}</pre></details>
        {feedbackArea==='config'&&feedback}
      </Panel>
    </div>
    <ToolCatalog tools={platform.tools}/>
  </div>;
}
