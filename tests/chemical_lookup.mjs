import test from 'node:test';
import assert from 'node:assert/strict';
import {autoLookup,chemicalLookup} from '../frontend/src/chemicalLookup.js';

test('only completed, checksum-valid CAS numbers search automatically on mount',()=>{
  for(const q of ['7732-18-5','30231-49-3','50-00-0'])assert.equal(autoLookup(q,false),true);
  for(const q of ['7732-18-4','50','7-','30231-49-','/','09 27-3'])assert.equal(autoLookup(q,true),false);
  assert.equal(autoLookup('铜',false),false);
  assert.equal(autoLookup('铜',true),true);
  assert.equal(autoLookup('Pb',true),true);
});

test('a burst of draft fields shares lookups and enforces the concurrency limit',async()=>{
  let active=0, max=0, calls=0;
  const lookup=chemicalLookup(async url=>{
    calls++;
    max=Math.max(max,++active);
    await new Promise(resolve=>setImmediate(resolve));
    active--;
    return new URL(url,'https://test.invalid').searchParams.get('q');
  });
  const queries=Array.from({length:150},(_,i)=>'成分 + '+(i%50));
  const results=await Promise.all(queries.map(q=>lookup(q,new AbortController().signal)));
  assert.deepEqual(results,queries);
  assert.equal(calls,50);
  assert.equal(max,3);
  await lookup(queries[0],new AbortController().signal);
  assert.equal(calls,51);
});

test('unmount removes queued work and only cancels the last active subscriber',async()=>{
  let calls=0;
  const lookup=chemicalLookup((url,_,signal)=>new Promise((resolve,reject)=>{
    calls++;
    signal.addEventListener('abort',()=>reject(signal.reason));
  }),1);
  const a=new AbortController(), b=new AbortController(), c=new AbortController();
  const results=Promise.allSettled([lookup('A',a.signal),lookup('A',b.signal),lookup('B',c.signal)]);
  a.abort();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls,1);
  c.abort();
  b.abort();
  for(const result of await results)assert.equal(result.reason.name,'AbortError');
  assert.equal(calls,1);
});

test('a timeout releases a slot and a same-number retry is allowed',async()=>{
  let calls=0;
  const lookup=chemicalLookup(async(url,_,signal)=>{
    if(++calls===1)await new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(signal.reason)));
    return 'updated';
  },1,10);
  const run=()=>lookup('30231-49-3',new AbortController().signal);
  await assert.rejects(run(),{name:'AbortError'});
  assert.equal(await run(),'updated');
});
