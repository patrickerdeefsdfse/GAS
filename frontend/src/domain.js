import {preparePost} from './upload.js';
export const terms = {
  itemCertification:'物料环保认证流程',materialCertification:'均质材料认证流程',survey:'环保调查流程',
  taskList:'待办任务',history:'流程查询',workflow:'流程详情',requestReceipt:'签收',viewFlow:'查看流程',
  flowNumber:'流程编号',flowType:'流程类型',flowStatus:'流程状态',flowIssued:'下发日期',
  accountHold:'暂存（待开通或激活账号）',clockHeld:'暂未计时',
  flowDue:'办理截止日期',flowReceived:'签收日期',flowHistory:'需求办理记录',flowNode:'流程节点',
  flowResult:'执行结果',flowNote:'处理意见',reportStatus:'报告状态',itemWeight:'均质材料合计重量',weightNote:'实称重量请以称重照片为准。',
  materialCode:'均质材料编码',materialName:'均质名称',materialModel:'均质型号',materialCategory:'材料类别',
  materialSupplier:'均质供应商名称',reportingSupplier:'填报供应商',materialLibrary:'均质库',newMaterial:'创建均质材料',
  materialArchive:'均质材料档案',itemBreakdown:'物料拆分与重量',
  materialSubmit:'提交材料审核',itemSubmit:'提交认证审核',msds:'MSDS 文件',
  linkSection:'关联均质材料及使用重量',materialPicker:'从均质库关联到当前物料',location:'使用位置',
  linkedItems:'关联物料与使用位置',usageId:'使用位置编号',reportArchive:'报告与历史版本',originalDownload:'下载原件',
  subpart:'子部件名称',materialCount:'材料数量',unitWeight:'均质材料单个重量',totalWeight:'均质材料使用总重量',weightUnit:'重量单位',surveyTheme:'环保调查主题',
};

// A PN is the business reference only. Routes and writes still take the numeric task id.
export function taskFlowNumber(task,prefix='') {
  if(task?.kind!=='环保调查'&&task?.flow_no)return task.flow_no;
  return prefix&&task?.id!=null?prefix+task.id:task?.id;
}

export function isSupplierPending(record) {
  return !record.account_hold&&(record.state==='OPEN'||record.state==='DRAFT');
}

// Mineral surveys have their own inbox and are not in the certification task list.
export function supplierPendingCount({user,tasks=[],materials=[],mineral_pending_count=0}) {
  const mine=row=>row.supplier===user.supplier&&isSupplierPending(row);
  return tasks.filter(mine).length+materials.filter(mine).length+Number(mineral_pending_count);
}

// Use the active round's assignment, including owners who have not started yet.
// can_reassign is set by the server only when that owner is no longer eligible.
export function isStaffPending(row,user) {
  return row.state==='REVIEW'&&(!row.current_reviewer||row.current_reviewer===user.name||row.can_reassign===true);
}

export function staffPending({user,tasks=[],materials=[],mineral_review_count=0,task_paging}) {
  const visible=row=>isStaffPending(row,user);
  const itemTasks=tasks.filter(visible),materialTasks=materials.filter(visible);
  // Mineral investigations have no individual reviewer and stay shared.
  // Large overviews include only the first few certification tasks for the home screen.
  const taskCount=task_paging?Number(task_paging.pending)+itemTasks.filter(row=>row.kind==='环保调查').length:itemTasks.length;
  return {tasks:itemTasks,materials:materialTasks,total:taskCount+materialTasks.length+Number(mineral_review_count)};
}

export const labels = {
  id:'编号',code:'物料编码',item:'物料编码',name:'名称',supplier:'供应商',class:terms.materialCategory,state:'状态',revision:'版本',
  material:terms.materialCode,model:terms.materialModel,maker:terms.materialSupplier,description:'物料描述',mpn:'厂家型号',brand:'品牌',
  project:'项目',bom:'BOM',quantity:'数量',weight:'单重',unit:'单位',grams:'总重（g）',percent:'占比（%）',
  path:terms.subpart,reason:'原因',order_no:'订单号',line:'订单行',event_id:'事件编号',kind:'类型',received:'签收日期',
  due:terms.flowDue,customer:'客户',version:'版本',verdict:'结论',anchor:'文件与条款',active:'生效',email:'邮箱',job:'职位',
  phone:'电话',days:'下发后天数',action:'动作',created:'记录时间',actor:'操作人',cas:'CAS No.',substance:'物质',ppm:'含量（ppm）',
  surveys:'符合性调查',issued:'生效日期',expires:'失效日期',number:'报告编号',filename:'文件名',report:'报告',
  msds:terms.msds,recipient:'收件人',status:'状态',ref:'关联记录',task:terms.flowNumber,exempt:'免触发原因',
  until:'放行至',frozen:'冻结',aliases:'同义词',rules:'判据',mapping:'列映射',before:'变更前',after:'变更后',
  field:'字段',result:'处理结果',valid_revision:'关联版本',source:'来源',limit:'限值（ppm）',measured:'含量（ppm）',
  substances:'物质',missing:'缺项',op:'比较符',evidence:'证据编号',scope:'适用材质',issue:'交付缺口',address:'地址',
  synced_at:'同步时间',supplier_code:'供应商编码',items:'受影响料号',tasks:'重开任务',total_g:'总重（g）',
  type:'变更类型',received_state:'签收情况',task_status:'任务状态',rule_path:'比对路径',
  link_state:'关联状态',link_id:terms.usageId,current_revision:'当前材料版本',history:'引用历史成分',composition:'CAS 及含量（ppm）',
  test_values:'检测物质及实测值（ppm）',material_revision:'材料版本',occurred_at:'发生时间',captured_at:'归档时间',
  title:'客户列名',field_name:'业务字段',old_ppm:'旧版本（ppm）',new_ppm:'新版本（ppm）',delta:'变化',
  issued_on:terms.flowIssued,due_display:terms.flowDue,source_revision:'成分来源版本'
};
export const words = {
  DRAFT:'草稿',REVIEW:'待审核',PUBLISHED:'已发布',OPEN:'待处理',CLOSED:'已完成',SKIPPED:'已过滤',REUSED:'认证复用',
  PENDING:'待定',DECLARE:'需申报',PASS:'符合',FAIL:'超出标准',TEST:'RoHS 测试报告',MSDS:terms.msds,
  HALOGEN:'卤素报告',REACH:'REACH 报告',
  purchase:'采购下单',promise:'交期回复',reviewer:'管理员',supplier:'供应商',reader:'只读',integration:'系统接口',
  composition:'成分比对',test:'检测值比对',material:'材料',bom:'BOM',item:'物料'
};

export const reportLibraryStatuses=['有效','已过期','即将过期'];
export function reportLibraryStatus(row,today) {
  if(reportLibraryStatuses.includes(row.report_status))return row.report_status;
  const expiries=[row.rohs_expires,row.msds_expires].filter(Boolean);
  if(!expiries.length){
    if(row.rohs_expiry_revision!=null||row.msds_expiry_revision!=null)return '失效日期待核实';
    return 'rohs_expiry_revision' in row&&'msds_expiry_revision' in row?'暂无报告记录':'尚未上传或日期待核实';
  }
  if(expiries.some(date=>date<today))return '已过期';
  const [year,month,day]=today.split('-').map(Number);
  const nextMonth=new Date(Date.UTC(year,month,1));
  const lastDay=new Date(Date.UTC(year,month+1,0)).getUTCDate();
  nextMonth.setUTCDate(Math.min(day,lastDay));
  return expiries.some(date=>date<=nextMonth.toISOString().slice(0,10))?'即将过期':'有效';
}
const shanghaiClock=new Intl.DateTimeFormat('en-GB',{
  timeZone:'Asia/Shanghai',calendar:'gregory',numberingSystem:'latn',hourCycle:'h23',
  year:'2-digit',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'
});
const isoDisplayValue=/^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}(?::?\d{2})?)?)?$/i;

// Database timestamps without an offset are UTC. Legacy *_local properties already contain Beijing wall time.
export function localMinute(value,{alreadyLocal=false}={}) {
  if (isBlankValue(value)) return '';
  let instant=value;
  if (!(value instanceof Date)) {
    if (typeof value!=='string') return value;
    const match=isoDisplayValue.exec(value);
    if (!match) return value;
    const [,day,clock,offset]=match;
    const midnight=new Date(day+'T00:00:00Z');
    if (!Number.isFinite(midnight.getTime())||midnight.toISOString().slice(0,10)!==day) return value;
    if (!clock) return day.slice(2);
    const zone=offset?offset.replace(/^([+-]\d{2})$/, '$1:00'):(alreadyLocal?'+08:00':'Z');
    instant=new Date(day+'T'+clock+zone);
    if (!Number.isFinite(instant.getTime())) return value;
  }
  if (!Number.isFinite(instant.getTime())) return '';
  const parts=Object.fromEntries(shanghaiClock.formatToParts(instant).map(part=>[part.type,part.value]));
  return parts.year+'-'+parts.month+'-'+parts.day+' '+parts.hour+':'+parts.minute;
}

// Use field semantics so a date-like material code, reference number or version always remains verbatim.
export function tableDateValue(key,value) {
  if (typeof value!=='string') return value;
  const isDate=/(?:^|_)(?:time|date|day|deadline|at|on|issued|due|received|created|expires|expiry|until|updated)(?:_local|_display)?$/.test(key)
    || /(?:时间|日期|有效期至|下次重试)$/.test(key) || key==='contact_confirmed';
  return isDate?localMinute(value,{alreadyLocal:key.endsWith('_local')}):value;
}

export const EMPTY_DISPLAY = '—';
export function isBlankValue(value) {
  return value == null || (typeof value === 'string' && !value.trim());
}
export function percentFromPpm(ppm) {
  if (isBlankValue(ppm)) return '';
  const value=Number(ppm);
  return Number.isFinite(value)?Number((value/10000).toPrecision(15)):'';
}
export function fmt(value) {
  if (isBlankValue(value)) return EMPTY_DISPLAY;
  if (Array.isArray(value)) return value.map(fmt).join('、') || EMPTY_DISPLAY;
  if (typeof value === 'object') return Object.entries(value).map(([k,v])=>(labels[k]||k)+' '+fmt(v)).join(' / ') || EMPTY_DISPLAY;
  if (typeof value === 'boolean') return value ? '是' : '否';
  return words[value] || String(value);
}

export const forms = {
  item:['维护物料','item description'],bom:['加入 BOM','project bom item'],
  relation:['维护交易关系','item supplier mpn brand active exempt?'],
  order:['接收订单事件','event_id order_no line item supplier mpn brand'],gate_check:['检查采购动作','supplier action'],
  receive:[terms.requestReceipt,'task'],close:['认证结案','task customer'],sla:['配置下发后期限','kind days'],
  freeze:['冻结 / 解冻','supplier frozen reason'],exception:['限期放行','supplier action until reason'],
  chemical:['新增 CAS 条目','cas name source_ref?'],link:[terms.linkSection,'item material path? quantity weight unit'],
  approve:['审核发布','material'],a17_review:['物料认证第一阶段特殊条款复核','material'],reject:['驳回','material reason'],revise:['发起变更重认','material reason'],
  change:['接收物料变更','event_id item reason before after'],bom_change:['接收 BOM 变更','event_id project bom reason old_items new_items'],
  evaluate:['逐料判定','item customer'],contact:['保存联系人','supplier name job email phone id?'],remove_contact:['移除联系人','supplier id'],
  standard:['发布受控标准','customer version anchor rules'],template:['发布客户模板','customer version mapping surveys'],
  survey_type:['新增调查项','name'],remind:['生成到期提醒',''],supplier_sync:['登记来源系统供应商','code name address source?']
};

export const exportFields={item:'物料编码',description:'物料描述',project:'项目',bom:'BOM',customer:'客户',version:'客户模板版本',verdict:'环保结论',
  material:'材料编码',name:'材料名称',supplier:'填报供应商',model:'材料型号',maker:'材料自身供应商',material_revision:'材料修订',
  grams:'总重（g）',quantity:'材料数量',weight:'材料单重',unit:'重量单位',cas:'CAS 号',composition:'物质成分及含量（ppm）',
  test_values:'实测物质及数值（ppm）',report:'测试报告编号',msds:'成分报告编号',surveys:'符合性调查',pfas_survey:'PFAS 调查登记状态'};


export const pages=['工作台','待办任务','流程查询','均质库','产品管理','历史报告','供应商管理','供应商建议','麦米环保标准','物质库','环保调查','冲突矿产调查','变更','ERP 联调','MCP 插件平台','系统管理','研发配置表','系统设置','运营看板','监控日志','培训与知识库'];
export function pageTitle(page) {
  if(page==='创建均质') return terms.newMaterial;
  if(page==='工作台') return '首页';
  return page;
}
export function navigationPages(role,mcpPlatform=false) {
  if(role==='integration') return ['产品管理','物质库'];
  const employee=['reader','reviewer'].includes(role);
  return pages.filter(page=>(!['研发配置表','供应商建议'].includes(page)||role==='reviewer')&&(!['历史报告','运营看板'].includes(page)||employee)&&(page!=='ERP 联调'||employee)&&(page!=='MCP 插件平台'||employee&&mcpPlatform===true));
}
export function can(data,action) {
  if(action==='chemical') return data.can_add_chemical===true;
  if(data.user.can_manage_accounts===false&&['sla','survey_type','freeze','exception','remind','template'].includes(action))return false;
  return data.user.role==='reviewer' || (data.user.role==='supplier' && ['material','link','contact','remove_contact','receive','revise'].includes(action)) ||
    (data.user.role==='integration' && ['item','bom','bom_source','relation','order','change','gate_check','supplier_sync','bom_change'].includes(action));
}
export function decode(value,fallback) {
  if(typeof value!=='string')return value??fallback;
  try{return JSON.parse(value)??fallback;}catch{return fallback;}
}
export function pathLabel(path) { return decode(path,[]).map(s=>s.name+' × '+s.qty).join(' / ') || '直接关联'; }
// Match the precision used for the editable material weights, including sub-milligram values.
export function formatGrams(grams) {
  return Number.isFinite(grams)?Number(grams.toPrecision(15))+' g':'—';
}
export function associationUsage(row,directLabel='直接关联') {
  const gramsPerUnit={mg:0.001,g:1,kg:1000}[row.unit];
  const totalWeight=isBlankValue(row.grams)||!gramsPerUnit?null:Number((row.grams/gramsPerUnit).toPrecision(15));
  return {totalWeight,subpart:decode(row.path,[]).map(step=>step.name).join(' / ')||directLabel};
}
export async function api(url,body,signal,{downloadInfo=false,backgroundExport=false}={}) {
  const options={signal};
  if(backgroundExport)options.headers={Prefer:'respond-async'};
  if(body!==undefined)url=await preparePost(url,body,options);
  let response;
  try {response=await fetch(url,options)}
  catch(error) {
    if(signal?.aborted||error.name==='AbortError') throw error;
    throw Error('连接未完成，请检查网络后重试。');
  }
  const mime=response.headers.get('Content-Type')||'';
  if(response.ok && mime.includes('application/zip')) {
    const blob=await response.blob();
    return downloadInfo?{blob,warnings:Number(response.headers.get('X-Item-Export-Warnings'))||0}:blob;
  }
  function failure(message,requestId) {
    const reference=String(requestId||response.headers.get('X-Request-ID')||'');
    const safeId=/^[A-Za-z0-9_-]{8,80}$/.test(reference)?reference:'';
    const error=Error(message+(safeId&&response.status!==401?'；问题编号：'+safeId:''));
    error.status=response.status;
    error.requestId=safeId;
    return error;
  }
  if(!mime.includes('application/json')) throw failure(response.status===413?'上传资料过大。':'服务暂时无法处理请求（'+response.status+'）');
  let result;
  try {result=await response.json()}
  catch {throw failure('服务返回的资料暂时无法读取，请稍后重试。')}
  if(!response.ok && !(response.status===409 && url==='/api/delivery')) {
    if(response.status===401) window.dispatchEvent(new Event('workbench-unauthorized'));
    const error=failure(result.error || '请求失败（'+response.status+'）',result.request_id);
    if(response.status===422&&result.code==='company_encrypted_upload'){
      error.code=result.code;
      error.uploadFormat='tsd';
    }
    if(response.status===400&&result.code==='mineral_unreadable_upload'){
      error.code=result.code;
      error.uploadFormat=result.upload_format==='tsd'?'tsd':'unknown';
    }
    if(Number.isInteger(result.model_call_count))error.modelCallCount=result.model_call_count;
    if(downloadInfo&&response.status===409&&Array.isArray(result.suppliers))error.suppliers=result.suppliers;
    throw error;
  }
  return result;
}
export function linkState(l,m) {
  if(l.valid_revision===0 && m.state==='PUBLISHED') return '关联变更待复核';
  if(l.valid_revision<0 || l.valid_revision!==m.revision) return '待重认证';
  return m.state==='PUBLISHED'?'已确认':'随材料待审';
}
