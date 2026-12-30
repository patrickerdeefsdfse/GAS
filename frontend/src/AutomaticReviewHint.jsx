import React from 'react';

const titles={
  MANUAL:'需人工复核',IN_REVIEW:'员工已开始审核',VERIFYING:'等待机构验真',PENDING:'待后台复核'
};

function Issue({item}){
  return <p><strong>{item.reason}</strong><br/>{item.next_step}</p>;
}

export default function AutomaticReviewHint({hint,revision,stage}){
  if(!hint||hint.revision!==revision)return null;
  const status=stage?.started_at!=null?'IN_REVIEW':hint.status;
  const issues=hint.issues||[];
  return <div className={issues.length?'gap-note':'hint'} aria-label="A18 自动审核条件">
    <strong>A18 自动审核 · {titles[status]||titles.PENDING}</strong>
    {issues.length>0?<Issue item={issues[0]}/>:
      <p>{status==='VERIFYING'?'机构原件还在核验，稍后刷新查看结果。':
          status==='IN_REVIEW'?'请对照原件完成本轮人工审核。':'请核对本版原件与填报信息，等待完整审核结果。'}</p>}
    {issues.length>1&&<details>
      <summary>另有 {issues.length-1} 项待核对</summary>
      {issues.slice(1).map((item,i)=><Issue item={item} key={i}/>)}
    </details>}
    <small>以上为本版资料的核对提示，审批结果以审核记录为准。</small>
  </div>;
}
