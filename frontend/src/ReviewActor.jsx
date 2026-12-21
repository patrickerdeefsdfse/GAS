import React from 'react';
import {useSupplierText} from './SupplierLanguage';
import './review-actor.css';

// Only completed approvals marked by the backend. An AI suggestion is not an approval.
export default function ReviewActor({record}) {
  const t=useSupplierText();
  if (!record.automatic) return record.actor || '—';
  return <span className="gpm-automatic-review" title={t('GPM自动审核')}>
    <span>AI</span>{t('自动审核')}
  </span>;
}
