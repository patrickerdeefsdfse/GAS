export const testItems=[
  ['Pb','铅'],['Cd','镉'],['Hg','汞'],['Cr6+','六价铬'],['PBB','多溴联苯'],['PBDE','多溴二苯醚'],
  ['BBP','邻苯二甲酸丁苄酯'],['DBP','邻苯二甲酸二丁酯'],['DEHP','邻苯二甲酸二(2-乙基己)酯'],['DIBP','邻苯二甲酸二异丁酯'],
];
export const classes=['金属','玻璃','陶瓷','塑胶','橡胶','油漆油墨','纸类','木材','表面金属镀层','胶水','胶粘剂','其他'];
export function displayLimit(rule) {return rule?(rule.op==='<'?'< ':'≤ ')+rule.ppm+' ppm':'待核实';}
export function overLimit(value,rule) {
  const v=String(value??'').trim();
  return !!rule&&v!==''&&Number.isFinite(Number(v))&&(Number(v)>rule.ppm||Number(v)===rule.ppm&&rule.op==='<');
}
