// Browser-only simulation. All requests are intercepted, with no mailbox or server.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {outputFiles}=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {ManualBatch} from './ErpReadiness';
  import BulkJobs from './BulkJobs';
  import './style.css';
  createRoot(document.getElementById('root')).render(
    <Context.Provider value={{data:{user:{role:'reviewer',name:'demo'}}}}>
      <BulkJobs kind="onboarding"/><ManualBatch/>
    </Context.Provider>);
`},bundle:true,write:false,outfile:'qa.js',define:{'process.env.NODE_ENV':'"production"'}});

const origin='http://127.0.0.1';
const file={name:'测试清单.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  buffer:Buffer.from('synthetic batch')};
const row={line:2,supplier:'001234',name:'模拟供应商',state:'ready',action:'开通并发送激活邮件',
  activation_emails:['first@example.org','second@example.org'],emails:['first@example.org','second@example.org']};

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1380,height:850}});
    page.setDefaultTimeout(7000);
    const dialogs=[],errors=[],previews=[],actions=[];
    let reads=0,job;
    page.on('pageerror',e=>{console.error(e);errors.push(e.message);});
    page.on('dialog',d=>{dialogs.push(d.message());return dialogs.length===1?d.dismiss():d.accept();});
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      const reply=json=>route.fulfill({json});
      if(url.origin!==origin)return route.abort();
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      const [,kind,id,action]=p.match(/^\/api\/bulk\/(onboarding|certification)(?:\/([^/]+)(?:\/(\w+))?)?$/)||[];
      const accounts=kind==='onboarding';
      if(kind&&req.method()==='GET'&&!id){
        reads++;
        return reply({jobs:job&&job.kind===kind?[job]:[]});
      }
      if(kind&&req.method()==='POST'&&id==='preview'){
        if(accounts)previews.push(req.postDataJSON());
        else{
          const data=req.postDataBuffer();
          previews.push({name:url.searchParams.get('filename'),file:data.includes(file.buffer),reason:data.includes(Buffer.from('补发测试')),
            deferred:data.includes('name="on_activation"\r\n\r\n1\r\n')});
        }
        job={id:'batch-'+previews.length,kind,status:'preparing',counts:{},summary:{},total:0,
          title:accounts?'通知名单':file.name,created:'2026-12-31 11:30:00',updated:'2026-12-31 11:31:00',revision:1,can_manage:true};
        return reply({job});
      }
      if(kind&&req.method()==='GET'&&id===job.id){
        const state=url.searchParams.get('state'),page=Number(url.searchParams.get('page'));
        let items=accounts?[{...row,shared_emails:job.summary.shared?[row.emails[0]]:[],reactivate_emails:job.summary.reactivate?[row.emails[0]]:[],
          result:job.status==='done'?'first@example.org 已发送\nsecond@example.org 待核实':''},
          {...row,line:8,supplier:'005678',state:'skipped',reason:'待激活账号',activation_emails:[],emails:[],action:'跳过'}]:
          [{...row,item:'R123',mpn:'N30',brand:'TEST',action:'下发认证任务',line:page===2?52:2}];
        if(state)items=items.filter(r=>r.state===state);
        const response=reply({job,items,total:state?items.length:job.total,page,pages:!accounts&&job.total?2:1});
        if(job.status==='preparing')job={...job,status:'preview',total:accounts?3:51,revision:2,
          counts:accounts?{ready:2,skipped:1}:{ready:51},summary:accounts?{activate:1,contacts:1,multiple:1,addresses:3,invitations:2,
            shared:1,attention:previews.length===1?2:0,reactivate:previews.length===1?1:0}:{deferred:previews.at(-1).deferred?39:0}};
        return response;
      }
      if(kind&&req.method()==='POST'&&id===job.id&&action){
        const body=req.postDataJSON();
        if(!body.confirm||body.revision!==job.revision)errors.push('incorrect batch revision');
        if((job.summary.attention&&['confirm','retry'].includes(action)?true:undefined)!==body.shared)errors.push('incorrect shared address confirmation');
        if((job.summary.reactivate&&['confirm','retry'].includes(action)?true:undefined)!==body.reactivate)errors.push('incorrect default-off address confirmation');
        actions.push(action);
        const status={confirm:'running',pause:'paused',resume:'running',retry:'running',cancel:'cancelled'}[action];
        job={...job,status,revision:job.revision+1,counts:{queued:2,skipped:1}};
        return reply({job});
      }
      errors.push(req.method()+' '+p);
      return route.abort();
    });
    await page.goto(origin);
    for(const f of outputFiles){
      if(f.path.endsWith('.js'))await page.addScriptTag({content:f.text});
      else await page.addStyleTag({content:f.text});
    }
    const button=name=>page.getByRole('button',{name,exact:typeof name==='string'});
    const start=button(/^开始预检/),confirm=button(/^确认执行整批/);
    const selection=page.getByLabel(/^我的批次/);
    const section=page.getByText(/^批量开通与业务邮箱/);
    await section.waitFor();
    assert.equal(reads,0);
    await section.click();
    assert.ok(await start.isDisabled(),'an empty code selection must not submit the entire list');
    await page.getByLabel('供应商编码',{exact:true}).fill('001234，005678\n001234');
    await start.click();
    await page.getByText('预检中',{exact:true}).filter({visible:true}).waitFor();
    await confirm.waitFor();
    assert.deepEqual(previews,[{codes:['001234','005678'],multiple:true}]);
    assert.deepEqual(actions,[]);
    assert.match(await page.locator('.bulk-detail').innerText(),/预检计划开通 1 家，仅补充邮箱 1 家/);
    assert.match(await page.locator('.bulk-detail').innerText(),/24 小时内确认.*本批计划发送 2 封激活邮件.*每小时最多邀请 120 家供应商/s);
    const addresses=page.locator('.bulk-detail tbody tr').first().locator('td').nth(3);
    assert.equal(await addresses.innerText(),'first@example.org\nsecond@example.org');
    assert.ok(await confirm.isDisabled());
    const acknowledge=page.getByLabel(/^我已逐家核实待确认的邮箱来源/);
    assert.match(await page.locator('.bulk-detail').innerText(),/1 家涉及历史默认关闭的名单邮箱，账号激活后将启用/);
    assert.match(await page.locator('.bulk-controls .check').innerText(),/我同意在账号激活后启用本批历史默认关闭的名单邮箱/);
    assert.equal(await acknowledge.isChecked(),false);
    const search=page.getByLabel('搜索批次明细');
    await button('查看需核实项').click();
    assert.equal(await search.inputValue(),'需核实');
    assert.equal(await button(/^可执行/).getAttribute('aria-pressed'),'true');
    await acknowledge.check();
    await button('清除明细筛选').click();
    await addresses.waitFor();
    await button('已跳过 1').click();
    await search.fill('005678');
    const csv=new URL(await page.getByText(/^导出筛选明细/).getAttribute('href'),origin);
    assert.equal(csv.pathname,'/api/bulk/onboarding/batch-1/export.csv');
    assert.equal(csv.searchParams.get('state'),'skipped');
    assert.equal(csv.searchParams.get('q'),'005678');
    await confirm.click();
    assert.match(dialogs[0],/开通 1 家并发送 2 封激活邮件.*另为 1 家补充业务邮箱/);
    assert.match(dialogs[0],/同一编码下相同邮箱只发一次，不同编码分别发送。任一地址激活后，同一编码的其他激活链接失效/);
    assert.match(dialogs[0],/已核实 2 家供应商的邮箱归属和收件授权/);
    assert.match(dialogs[0],/本批涉及 1 家历史默认关闭的名单邮箱，账号激活后将启用/);
    assert.deepEqual(actions,[],'a dismissed dialog must not trigger actions');
    await confirm.click();
    await button('暂停批次').click();
    await button('继续执行').click();
    await button('暂停批次').waitFor();
    job={...job,status:'done',counts:{success:1,failed:1,uncertain:1},revision:12};
    await button('刷新进度').click();
    const retry=button(/^重试失败行/);
    assert.ok(await retry.isDisabled());
    assert.match(await page.locator('.bulk-detail tbody').innerText(),/first@example.org 已发送\s+second@example.org 待核实/);
    assert.equal(await acknowledge.isChecked(),false);
    await acknowledge.check();
    await retry.click();
    assert.match(dialogs.at(-1),/历史默认关闭的名单邮箱，账号激活后将启用/);
    await button('取消批次').click();
    await page.getByText('已取消',{exact:true}).filter({visible:true}).waitFor();
    assert.deepEqual(actions,['confirm','pause','resume','retry','cancel']);
    assert.ok(dialogs.some(s=>/结果待核实的记录不会重试/.test(s)));
    await button('新建预检').click();
    await page.getByLabel('预检范围').selectOption('all');
    assert.equal(await page.locator('.bulk-new input[type=checkbox]').count(),0);
    await start.click();
    await confirm.waitFor();
    assert.deepEqual(previews[1],{codes:[],multiple:true});
    assert.equal(await acknowledge.count(),0);
    assert.match(await page.locator('.bulk-detail').innerText(),/1 家共用邮箱，属正常情况/);
    assert.equal(await button('查看需核实项').count(),0);
    assert.ok(await confirm.isEnabled());
    const previous=job;
    await confirm.click();
    await button('暂停批次').waitFor();
    assert.doesNotMatch(dialogs.at(-1),/已核实/);
    job={...previous,revision:4,summary:{...previous.summary,shared:0,attention:1,reactivate:1}};
    await button('刷新进度').click();
    await acknowledge.waitFor();
    assert.ok(await confirm.isDisabled(),'historically disabled email alone requires approval');
    await section.click();
    job={...job,can_manage:false};
    await section.click();
    await selection.selectOption(job.id);
    await addresses.waitFor();
    assert.equal(await confirm.count(),0);
    await section.click();
    await page.getByText(/^后台批量补发/).click();
    const input=page.getByLabel('物料清单',{exact:true});
    const onActivation=page.getByLabel('未激活的名单供应商在激活后自动复查并下发');
    assert.equal(await onActivation.isChecked(),false);
    await input.setInputFiles(file);
    assert.ok(await start.isDisabled());
    await page.getByLabel('统一补发原因').fill('补发测试');
    await start.click();
    await confirm.waitFor();
    assert.deepEqual(previews[2],{name:file.name,file:true,reason:true,deferred:false});
    await button('下一页').click();
    await page.getByRole('cell',{name:'52',exact:true}).waitFor();
    await page.setViewportSize({width:375,height:820});
    await page.getByText('列设置',{exact:true}).waitFor();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1),'mobile overflow');
    await confirm.click();
    await button('暂停批次').waitFor();
    assert.match(dialogs.at(-1),/下发 51 条物料认证任务，生成供应商待办和邮件通知/);
    assert.deepEqual(actions,['confirm','pause','resume','retry','cancel','confirm','confirm']);
    await button('新建预检').click();
    await input.setInputFiles(file);
    await page.getByLabel('统一补发原因').fill('补发测试');
    await onActivation.check();
    await start.click();
    await confirm.waitFor();
    assert.deepEqual(previews[3],{name:file.name,file:true,reason:true,deferred:true});
    assert.match(await page.locator('.bulk-detail').innerText(),/39 行需等待账号激活，已计入可执行行.*30 天，从实际下发日算起/);
    assert.equal(actions.length,7);
    await confirm.click();
    await button('暂停批次').waitFor();
    assert.match(dialogs.at(-1),/处理 51 条物料认证记录.*39 行需等待账号激活.*30 天，从实际下发日算起/s);
    await button('新建预检').click();
    assert.equal(await onActivation.isChecked(),false);
    assert.deepEqual(errors,[]);
    console.log('Bulk account and certification browser checks passed');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
