// Standalone synthetic staff overview. No production data or authentication.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import TaskCenter from './TaskCenter';
  import {staffPending} from './domain';
  import './style.css';
  const root=createRoot(document.getElementById('root'));
  let epoch=0;
  window.show=(history=true,initialTask=null,role='reviewer')=>{
    const base={supplier:'QT',supplier_name:'合成厂商',state:'REVIEW',current_reviewer:'ME'};
    const data={user:{role,name:'ME'},today:'2026-12-31',task_paging:{pending:4,held:true,cancelled:true},
      tasks:[1,2,3].map(id=>({...base,id,item:'P'+id,kind:'首次认证',flow_no:'PN-'+id})).concat(
        {...base,id:2000,kind:'环保调查',survey_title:'调查A'}),
      materials:[{...base,id:'MAT-A',name:'测试材料',revision:1}],mineral_review_count:2};
    window.summary=staffPending(data);
    const key=++epoch;
    window.refreshData=()=>root.render(<Context.Provider key={key} value={{data:{...data},initialTask,clearInitialTask:()=>{},navigate:()=>{}}}>
      <TaskCenter history={history} renderTask={(r,close,locked)=><button id="selected" onClick={close}>
        {r.id+'|'+r.state+'|'+(locked?'只读':'可办')}</button>}/>
    </Context.Provider>);
    window.refreshData();
  };
`},bundle:true,write:false,outfile:'qa.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
 const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
 try{
  const page=await browser.newPage({viewport:{width:1670,height:940}});
  page.setDefaultTimeout(5500);
  const errors=[],queries=[],analyses=[];
  let fail=true,changed=false,corrupt=false;
  page.on('pageerror',e=>errors.push(e.message));
  await page.context().setOffline(true);
  await page.route('**/*',async route=>{
    const url=new URL(route.request().url()),q=url.searchParams;
    if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
    if(url.pathname==='/api/tasks/certification-reviews'){
      analyses.push(q.get('ids'));
      return route.fulfill({json:{reviews:{}}});
    }
    if(url.pathname!=='/api/staff/tasks'){errors.push(url.pathname);return route.abort();}
    const inbox=q.get('scope')==='inbox',id=Number(q.get('id')),filter=JSON.parse(q.get('filters')||'{}'),
      columns=JSON.parse(q.get('columns')||'{}'),term=q.get('q')||'',before=Number(q.get('before')),offset=Number(q.get('offset')||0),
      limit=Number(q.get('limit')||1);
    queries.push({inbox,id,term,offset,limit,before,columns,filter});
    if(columns.item==='FAIL')return route.fulfill({status:503,json:{error:'临时读取失败'}});
    if(term==='ERROR'&&fail){fail=false;return route.fulfill({status:503,json:{error:'临时读取失败'}});}
    if(term==='SLOW')await new Promise(resolve=>setTimeout(resolve,650));
    let tasks=Array.from({length:1008},(_,i)=>1008-i)
      .filter(n=>(!id||n===id)&&(!before||n<before)&&(!inbox||n<=4))
      .map(n=>({id:n,kind:'首次认证',flow_no:'PN-'+n,supplier:'QT',supplier_name:'合成厂商',
        brand:'旧 ERP 厂家编码 · 方向电子',mpn:'M'+n,item:'P'+n,item_name:n===7?'=危险值':'原料',
        state:n<=4?'REVIEW':n===51?'REVIEW':changed&&n===55?'CLOSED':'OPEN',
        current_reviewer:n===51?'OTHER':'ME',reviewer_name:'审核员'}))
      .filter(r=>(!term||term==='ERROR'||term==='SLOW'||term===r.item)&&(!columns.item||columns.item===r.item)&&
        (!filter.status_name||filter.status_name==='待审核'&&r.state==='REVIEW'));
    if(corrupt&&before)tasks[0].id=before;
    return route.fulfill({json:{total:tasks.length,tasks:tasks.slice(offset,offset+limit)}});
  });
  await page.goto('http://127.0.0.1/');
  for(const file of files){
    if(file.path.endsWith('.js'))await page.addScriptTag({content:file.text});
    else await page.addStyleTag({content:file.text});
  }
  const show=(...args)=>page.evaluate(args=>window.show(...args),args);
  const row=name=>page.locator('.flow-list tbody tr').filter({has:page.getByText(name,{exact:true})});
  const button=name=>page.getByRole('button',{name,exact:true});
  const field=page.locator('.search-toolbar input[type=search]');
  const picked=page.locator('#selected');
  const exportButton=button('导出流程清单');
  await show();
  await row('PN-1008').waitFor();
  const summary=await page.evaluate(()=>window.summary);
  assert.equal(summary.total,8);
  assert.equal(summary.tasks.length,4);
  assert.equal(queries[0].limit,20);
  assert.match(await page.locator('.table-count').innerText(),/共 1010 条/);
  assert.equal(await page.locator('tbody tr').count(),20);
  const status=page.getByRole('combobox',{name:'流程状态'});
  assert.match(await status.innerText(),/暂存.*已终止/s);
  await button('末页').first().click();
  await row('MAT-A').waitFor();
  assert.equal(queries.at(-1).offset,1000);
  assert.equal(await page.locator('tbody tr').count(),10);
  await row('PN-7').getByRole('button',{name:'查看流程'}).click();
  await picked.waitFor();
  assert.equal(queries.at(-1).id,7);
  await picked.click();
  await row('PN-7').waitFor();
  assert.equal(queries.at(-1).offset,1000);
  const [download]=await Promise.all([page.waitForEvent('download'),exportButton.click()]);
  const pieces=[];
  for await(const buf of await download.createReadStream())pieces.push(buf);
  const csv=Buffer.concat(pieces).toString('utf8');
  assert.equal(csv.split('\r\n').length,1011);
  assert.equal((csv.match(/"PN-1"/g)||[]).length,1);
  assert.match(csv,/方向电子/);
  assert.doesNotMatch(csv,/旧 ERP/);
  assert.match(csv,/"'=危险值"/);
  assert.ok(csv.indexOf('"PN-1"')<csv.indexOf('"2000"')&&csv.indexOf('"2000"')<csv.indexOf('"MAT-A"'));
  assert.deepEqual(queries.slice(-2).map(r=>[r.offset,r.limit,r.before]),[[0,1000,0],[0,1000,9]]);
  corrupt=true;await exportButton.click();
  await page.getByRole('alert').filter({hasText:'流程顺序有变化'}).waitFor();
  corrupt=false;
  const type=page.getByRole('combobox',{name:'流程类型'});
  const marker=queries.length;
  await type.selectOption('环保调查流程');
  await row('2000').waitFor();
  await type.selectOption('均质材料认证流程');
  await row('MAT-A').waitFor();
  assert.equal(queries.length,marker);
  assert.doesNotMatch(await status.innerText(),/暂存/);
  await type.selectOption('物料环保认证流程');
  await row('PN-1008').waitFor();
  assert.equal(queries.at(-1).filter.flow_type,'物料环保认证流程');
  await status.selectOption('待审核');
  await row('PN-51').waitFor();
  assert.equal(queries.at(-1).filter.status_name,'待审核');
  await row('PN-51').getByRole('button',{name:'查看流程'}).click();
  await picked.waitFor();
  assert.equal(await picked.innerText(),'51|REVIEW|只读');
  await picked.click();
  await row('PN-51').waitFor();
  await button('清除筛选').click();
  await row('PN-1008').waitFor();
  await button('筛选物料编码').click();
  await page.getByLabel('筛选关键词 · 物料编码').fill('P777');
  await page.locator('dialog').getByRole('button',{name:'筛选',exact:true}).click();
  await row('PN-777').waitFor();
  assert.equal(queries.at(-1).columns.item,'P777');
  await button('清空列筛选').click();
  await row('PN-1008').waitFor();
  await button('筛选物料编码').click();
  await page.getByLabel('筛选关键词 · 物料编码').fill('FAIL');
  await page.locator('dialog').getByRole('button',{name:'筛选',exact:true}).click();
  await button('重新读取流程列表').waitFor();
  await button('清除筛选').click();
  await row('PN-1008').waitFor();
  await field.fill('ERROR');
  await button('重新读取流程列表').waitFor();
  assert.equal(await page.locator('tbody').count(),0);
  await button('重新读取流程列表').click();
  await row('PN-1008').waitFor();
  await field.fill('SLOW');
  await page.waitForRequest(req=>new URL(req.url()).searchParams.get('q')==='SLOW');
  await field.fill('P800');
  await row('PN-800').waitFor();
  await page.waitForTimeout(700);
  assert.equal(await page.locator('tbody tr').count(),1);
  await show(true,55);await picked.waitFor();
  assert.equal(await picked.innerText(),'55|OPEN|只读');
  changed=true;await page.evaluate(()=>window.refreshData());
  await page.getByText('55|CLOSED|只读').waitFor();
  await show(false,51);
  await page.getByText(/该流程已不在你的待办中/).waitFor();
  await button('返回流程列表').click();
  await row('PN-4').waitFor();
  await page.getByText('流程状态已更新，请刷新列表').first().waitFor();
  assert.equal(analyses.at(-1),'4,3,2,1');
  assert.deepEqual(await page.locator('.workbench-tabs button span').allInnerTexts(),['4','1','1','2']);
  assert.equal(await page.locator('tbody tr').count(),4);
  const beforeLocal=queries.length;
  await page.locator('.workbench-tabs button').nth(2).click();
  await row('2000').waitFor();
  assert.equal(queries.length,beforeLocal);
  assert.deepEqual(errors,[]);
  console.log('Staff task paging, mixed page, scoped links, export cursor, refresh, search and stale requests passed');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
