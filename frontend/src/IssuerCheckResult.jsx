import React from 'react';

// NO_CODE is an explicit scan result. A missing URL, an unsupported issuer
// or an unfinished job does not indicate that the report has no QR code.
export const noCode={
  label:'无二维码，需人工核验',
  note:'本次未识别到可用的二维码，无法自动下载机构原档，其余检查继续。'
};
const noCodeEn={
  label:'No QR code detected. Manual verification required.',
  note:'The original cannot be downloaded automatically from the issuer. Other checks will continue.'
};

export function noCodeResult(result,en=false){
  if(result?.reason_code==='NO_CODE'&&['UNVERIFIABLE','COMPLETE'].includes(result.status))
    return en?noCodeEn:noCode;
  return null;
}

export function issuerLabel(result){
  return noCodeResult(result)?.label||result?.label||({QUEUED:'排队中',RUNNING:'核验中'}[result?.status])||'未核验';
}

export default function IssuerCheckResult({result}){
  const note=noCodeResult(result)?.note||result?.note;
  return <span><strong>{issuerLabel(result)}</strong>{note&&<>　{note}</>}</span>;
}
