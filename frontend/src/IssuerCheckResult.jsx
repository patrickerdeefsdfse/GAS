import React from 'react';

export function issuerLabel(result){
  return result?.label||({QUEUED:'排队中',RUNNING:'核验中'}[result?.status])||'未核验';
}

export default function IssuerCheckResult({result}){
  return <span><strong>{issuerLabel(result)}</strong>{result?.note&&<>　{result.note}</>}</span>;
}
