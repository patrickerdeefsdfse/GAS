// Format only the generated labels. Never use the display text as a source,
// project or model key in a request.
export function erpLabel(value) {
  if(typeof value!=='string'||!value.includes('旧'))return value;
  return value
    .replace(/^\s*旧\s*ERP\s*厂家编码\s*·\s*/i,'')
    .replace(/^\s*旧\s*ERP\s*型号\s*ID\s*·\s*[^·]*(?:·\s*)?/i,'')
    .replace(/\s*·\s*旧\s*ERP\s*型号\s*ID\s*·\s*[^·]*$/i,'')
    .replace(/^\s*旧\s*ERP\s*(?=BOM（按母件）|接收修订\s)/i,'');
}

// A missing model name can be supplied by a real part code, never by
// the internal identifier used as a fallback key on the ERP interface.
export function modelCode({model_code,model_id}) {
  const code=erpLabel(model_code);
  return code!=null&&String(code)!==String(model_id??'')?String(code):'';
}

// A profiled relation already has its display name resolved on the server.
// Keep an explicit empty result empty, even if its raw key contains digits.
export function sourceModel(row) {
  return erpLabel(row.model_name??row.mpn);
}

// Preserve archived receipts and original payloads, including the codes
// needed for investigation. Update the names in their guidance only.
export function receiptNote(value) {
  return typeof value==='string'?value.replace(/旧(接口|厂家|人员资料|认证查询条件)/g,'$1'):value;
}

const erpFields=new Set(['brand','source_brand','mpn','model','model_name','model_code',
  'maker','manufacturer','manufacturer_name','manufacturer_code','project','version']);
export function tableValue(key,value) {
  return erpFields.has(key)?erpLabel(value):value;
}
