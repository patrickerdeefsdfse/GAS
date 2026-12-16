// Offline checks for a single native multipart upload, with no automatic replay.
const assert=require('node:assert/strict');
const path=require('node:path');
const frontend=path.resolve(__dirname,'../../frontend');
const {buildSync}=require('node:module').createRequire(path.join(frontend,'package.json'))('esbuild');

async function test(){
  const {outputFiles}=buildSync({absWorkingDir:frontend,entryPoints:['src/mineralUi.js'],
    platform:'browser',format:'esm',bundle:true,write:false,define:{'process.env.NODE_ENV':'"production"'}});
  global.window={location:new URL('https://example.invalid/')};
  const bundle='data:text/javascript;base64,'+Buffer.from(outputFiles[0].contents).toString('base64');
  const {post}=await import(bundle);
  const encrypted='文件仍处于加密状态，请联系 IT 核对网关权限。';
  const blocked=()=>Response.json({error:encrypted,code:'company_encrypted_upload',upload_format:'tsd'},{status:422});
  const xlsx=new File(['synthetic data'],'A B + 测试.xlsx');
  const pdf=new File(['synthetic guide'],'调查指南 + 1.pdf');
  const calls=[];
  function respond(result){
    calls.length=0;
    global.fetch=async (url,options)=>{
      calls.push({url:new URL(url,window.location),options});
      if(!result)throw new Error('Network error');
      return result;
    };
  }
  function verify(route,file,fields){
    assert.equal(calls.length,1);
    const [{url,options}]=calls;
    const headers=new Headers(options.headers);
    assert.equal(url.pathname,'/api/minerals'+route);
    assert.deepEqual(url.searchParams.getAll('filename'),[file.name]);
    assert.deepEqual(url.searchParams.getAll('size'),[String(file.size)]);
    assert.equal(headers.get('X-Workbench'),'1');
    for(const header of ['Content-Type','Content-Length','Mail-Upload-name','Mail-Upload-size']){
      assert.equal(headers.has(header),false);
    }
    assert.equal(options.method,'POST');
    assert.ok(options.body instanceof FormData);
    assert.equal(options.body.get('file'),file);
    assert.deepEqual([...options.body.keys()],['file']);
    for(const key of ['kind','version'])assert.deepEqual(url.searchParams.getAll(key),fields[key]?[fields[key]]:[]);
  }
  for(const [route,file,fields] of [
    ['/suppliers/preview',xlsx,{}],
    ['/resources',xlsx,{kind:'RMAP',version:'2026-合规 + 3'}],
    ['/resources',pdf,{kind:'GUIDE',version:'V2 & 3'}],
  ]){
    const form=new FormData();
    form.append('file',file);
    for(const [key,value] of Object.entries(fields))form.append(key,value);
    respond(Response.json({ok:true}));
    assert.deepEqual(await post(route,form),{ok:true});
    verify(route,file,fields);
    respond(blocked());
    await assert.rejects(post(route,form),err=>err.status===422&&err.code==='company_encrypted_upload'&&err.message.includes(encrypted));
    verify(route,file,fields);
    for(const failure of [
      null,Response.json({error:'bad version'},{status:400}),
      Response.json({error:'unknown',code:'mineral_unreadable_upload',upload_format:'unknown'},{status:400}),
      Response.json({error:'legacy',code:'mineral_unreadable_upload',upload_format:'tsd'},{status:400}),
      Response.json({error:'internal error'},{status:500}),
    ]){
      respond(failure);
      await assert.rejects(post(route,form));
      verify(route,file,fields);
    }
  }
  const report=new FormData();
  report.append('file',xlsx);
  report.append('kind','CMRT');
  report.append('factory','Synthetic');
  report.append('replace_id','id');
  respond(blocked());
  await assert.rejects(post('/tasks/synthetic/upload',report));
  assert.equal(calls.length,1);
  assert.equal(calls[0].options.body,report);
  assert.deepEqual(calls[0].url.searchParams.getAll('filename'),[xlsx.name]);
  assert.deepEqual(calls[0].url.searchParams.getAll('size'),[String(xlsx.size)]);
  assert.equal(calls[0].url.searchParams.has('factory'),false);

  respond(Response.json({items:[]}));
  await post('/suppliers/preview',{codes:'000123\nB'});
  assert.equal(calls.length,1);
  assert.equal(calls[0].url.search,'');
  assert.deepEqual(JSON.parse(calls[0].options.body),{codes:'000123\nB'});

  // Independent pages, each with a fresh readiness cache and a mocked network.
  window.location=new URL('https://gpm.megmeet.com:7443/');
  for(const ready of [true,false]){
    const {post:publish}=await import(bundle+'#probe-'+ready);
    const form=new FormData();
    form.append('file',xlsx);
    form.append('kind','RMAP');
    form.append('version','test');
    calls.length=0;
    global.fetch=async (url,options)=>{
      calls.push({url:new URL(url,window.location),options});
      if(options.method==='POST')return blocked();
      if(!ready)throw Error('Offline');
      return Response.json({upload:'gpm-multipart-v1'});
    };
    await assert.rejects(publish('/resources',form),err=>err.status===422);
    assert.equal(calls.length,2);
    const [probe,send]=calls;
    assert.equal(probe.url.href,'https://gpm.megmeet.com/api/uploads/ready');
    assert.equal(probe.options.body,undefined);
    assert.equal(probe.options.credentials,'omit');
    assert.equal(send.url.origin,ready?'https://gpm.megmeet.com':window.location.origin);
    assert.equal(send.options.method,'POST');
    assert.equal(send.options.redirect,'error');
    assert.equal(send.options.body.get('file'),xlsx);
    assert.deepEqual(send.url.searchParams.getAll('version'),['test']);
    assert.deepEqual(send.url.searchParams.getAll('filename'),[xlsx.name]);
  }
  console.log('Mineral single-upload transport checks passed.');
}
test().catch(error=>{console.error(error.message);process.exitCode=1;});
