import assert from 'node:assert/strict';
import test from 'node:test';
import {localMinute,tableDateValue} from '../frontend/src/domain.js';

test('calendar dates retain their business date and never gain a time',()=>{
  assert.equal(localMinute('2024-02-29'),'24-02-29');
  assert.equal(localMinute('2027-01-01'),'27-01-01');
  assert.equal(localMinute('2025-02-29'),'2025-02-29');
});

test('UTC, offset and database timestamps agree at Beijing midnight across the year boundary',()=>{
  for(const value of [
    '2026-12-31T16:00:59.987654Z','2026-12-31 16:00:59','2026-12-31 16:00',
    '2027-01-01T00:00+08','2027-01-01T00:00:59+0800','2027-01-01T00:00:59+08:00',
    '2026-12-31T11:00:59-05:00',new Date('2026-12-31T16:00:59Z')
  ]) assert.equal(localMinute(value),'27-01-01 00:00');
});

test('local timestamps and previously formatted values do not get converted twice',()=>{
  assert.equal(localMinute('2026-11-30 09:03',{alreadyLocal:true}),'26-11-30 09:03');
  assert.equal(localMinute('2026-11-30 09:03Z',{alreadyLocal:true}),'26-11-30 17:03');
  assert.equal(localMinute('26-11-30 09:03'),'26-11-30 09:03');
  assert.equal(localMinute('26-11-30'),'26-11-30');
});

test('empty, invalid and unknown historical values have safe display fallbacks',()=>{
  for(const value of [null,undefined,'  ',new Date(NaN)]) assert.equal(localMinute(value),'');
  for(const value of ['时间待核实','2026-12-20T25:30Z','2026-02-30 01:00','2026-12-30-extra'])
    assert.equal(localMinute(value),value);
});

test('table dates display uniformly while identifiers and input values keep their original contents',()=>{
  const source='2026-11-30';
  for(const key of ['issued','received','due_display','rohs_expires','day','deadline','生效日期']) assert.equal(tableDateValue(key,source),'26-11-30');
  for(const key of ['item','code','version','number','id','filename']) assert.equal(tableDateValue(key,source),source);
  assert.equal(tableDateValue('reviewed_at','2026-11-30 15:30:40'),'26-11-30 23:30');
  assert.equal(tableDateValue('submitted_at_local','2026-11-30 15:30'),'26-11-30 15:30');
  assert.equal(tableDateValue('retry_at',null),null);
  assert.equal(tableDateValue('report_due','已过期'),'已过期');
});
