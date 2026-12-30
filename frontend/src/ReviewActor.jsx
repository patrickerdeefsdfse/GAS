import React from 'react';
import {useSupplierText} from './SupplierLanguage';
import './review-actor.css';

export function reviewerLabel(account,name) {
  if(!account?.startsWith('iam:'))return name||account;
  const label=name?.trim();
  return label&&![account,account.slice(4)].some(id=>id.toLowerCase()===label.toLowerCase())?label:'姓名待补充';
}

// Give table filters and mobile cards the same value as the visible cell.
export function actorRow(record) {
  return {...record,actor:reviewerLabel(record.actor,record.actor_name)};
}

// Only completed approvals marked by the backend. An AI suggestion is not an approval.
export default function ReviewActor({record}) {
  const t=useSupplierText();
  if (!record.automatic) return reviewerLabel(record.actor,record.actor_name) || '—';
  return <span className="gpm-automatic-review" title={t('GPM自动审核')}>
    <span>AI</span>{t('自动审核')}
  </span>;
}
