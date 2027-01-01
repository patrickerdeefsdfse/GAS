// Draft rows can mount together. Only a completed CAS needs a background
// lookup; a partial number is still searchable explicitly with Enter.
export function autoLookup(query,focused) {
  if(!query||query==='/')return false;
  if(/^[1-9]\d{1,6}-\d{2}-\d$/.test(query)) {
    const digits=query.replaceAll('-','');
    const sum=[...digits.slice(0,-1)].reverse().reduce((v,n,i)=>v+Number(n)*(i+1),0);
    return sum%10===Number(digits[digits.length-1]);
  }
  return focused&&!/^[0-9\s.\-–—]+$/.test(query);
}

// Share in-flight work only. A newly added CAS must be visible on the next try.
export function chemicalLookup(api,limit=3,timeout=15000) {
  const pending=new Map();
  let active=0;
  function pump() {
    for(const [query,job] of pending) {
      if(active>=limit)break;
      if(job.started)continue;
      job.started=true;
      active++;
      const timer=setTimeout(()=>job.controller.abort(),timeout);
      const url='/api/chemicals?q='+encodeURIComponent(query)+'&resolve=1';
      api(url,undefined,job.controller.signal).then(job.resolve,job.reject).finally(()=>{
        clearTimeout(timer);
        active--;
        if(pending.get(query)===job)pending.delete(query);
        pump();
      });
    }
  }
  return (query,signal)=>{
    let job=pending.get(query);
    if(!job) {
      job={controller:new AbortController(),users:0};
      job.promise=new Promise((resolve,reject)=>Object.assign(job,{resolve,reject}));
      pending.set(query,job);
    }
    job.users++;
    function release() {
      if(--job.users===0) {
        if(pending.get(query)===job)pending.delete(query);
        if(job.started)job.controller.abort();
        else job.reject(new DOMException('Cancelled','AbortError'));
      }
    }
    if(signal.aborted)release();
    else signal.addEventListener('abort',release,{once:true});
    pump();
    return job.promise.finally(()=>signal.removeEventListener('abort',release));
  };
}
