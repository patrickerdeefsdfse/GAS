import React from 'react';
import {localMinute,taskFlowNumber,terms} from './domain';
import {statusName,taskFlowType} from './TaskCenter';
import {Panel,useApp} from './ui';
import {useSupplierText} from './SupplierLanguage';

export default function PriorityTasks({tasks,today}) {
  const {navigate}=useApp();
  const t=useSupplierText();
  const upcoming=tasks.filter(task=>!task.account_hold&&['OPEN','REVIEW'].includes(task.state)&&task.due)
    .sort((a,b)=>a.due.localeCompare(b.due)||a.id-b.id).slice(0,3);
  return <Panel title="优先跟进">
    {upcoming.length?<ul className="priority-list">{upcoming.map(task=>
      <li key={task.id}><button type="button" onClick={()=>navigate(terms.taskList,{task:task.id})}>
        <span className={'deadline'+(task.due<today?' late':'')}><time dateTime={task.due}>{localMinute(task.due)}</time>
          <span>{t(task.due<today?'已逾期':task.due===today?'今日截止':'截止')}</span></span>
        <span className="priority-item"><strong>{task.survey_title||task.item||t(taskFlowType(task))}</strong>
          <small>{t(taskFlowType(task))} · {t(statusName(task))} · {taskFlowNumber(task,'#')}</small></span><span aria-hidden="true" className="row-go">›</span>
      </button></li>)}</ul>:<p className="priority-empty">{t('暂无已设办理截止日期的待办任务。')}</p>}
  </Panel>;
}
