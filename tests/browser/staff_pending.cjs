// Offline employee inbox, dashboard, badge, CSV and flow search share a review snapshot.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {Navigation,employeeSections} from './WorkspaceNavigation';
  import AdminPortal from './AdminPortal';
  import TaskCenter from './TaskCenter';
  const root=createRoot(document.getElementById('root'));
  let serial=0;
  const base={state:'REVIEW',supplier:'QA-SUP',supplier_name:'QA Supplier',due:'2026-12-24',reviewer_name:'同名员工'};
  const owner=['iam:ME','iam:OTHER',null,'iam:DEPARTED'];
  const rows=owner.map((current_reviewer,i)=>({...base,current_reviewer,can_reassign:i===3}));
  const tasks=rows.flatMap((r,i)=>[
    {...r,id:101+i,kind:'首次认证',item:'PART'+i,flow_no:'PN-'+(101+i)},
    {...r,id:201+i,kind:'环保调查',survey_title:'SURVEY'+i}]);
  tasks[0].brand='旧 ERP 厂家编码 · 方向电子';
  tasks[0].mpn='AC0805FR-0725K5L · 旧 ERP 型号 ID · 10226650';
  tasks[2].brand='旧 ERP 厂家编码 · CAPXON';
  tasks[2].mpn='旧 ERP 型号 ID · 162133';
  tasks[4].mpn='0000719';
  tasks.push({...base,id:105,state:'CLOSED',kind:'首次认证',item:'CLOSED',flow_no:'PN-105',brand:'ACME · Electronics'});
  const materials=rows.map((r,i)=>({...r,id:'MAT-'+i,name:'Material '+i,revision:1}));
  window.show=(page,name='iam:ME',initialTask=null)=>{
    const data={user:{role:'reviewer',name},tasks,materials,today:'2026-12-20',mineral_review_count:2};
    const value={data,initialTask,clearInitialTask:()=>{},navigate:()=>{}};
    root.render(<Context.Provider key={++serial} value={value}>
      <Navigation sections={employeeSections} allowed={['待办任务','流程查询']} current={page}/>
      {page==='工作台'?<AdminPortal page={page}/>:<TaskCenter history={page==='流程查询'}
        renderTask={row=><p id="selected">{row.id}</p>}/>}
    </Context.Provider>);
  };
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage(),errors=[],requests=[];
    page.setDefaultTimeout(5000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const url=new URL(route.request().url()),p=url.pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/admin/workspace')return route.fulfill({json:{announcements:[]}});
      if(p==='/api/tasks/certification-reviews'){
        requests.push(url.searchParams.get('ids'));
        return route.fulfill({json:{reviews:{}}});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const show=(...args)=>page.evaluate(args=>window.show(...args),args);
    const rows=async()=>(await page.locator('.flow-list tbody td:first-child').allTextContents())
      .map(text=>text.replace(/^(流程编号|均质材料编码)/,''));
    const exportList=async()=>{
      const [file]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'导出流程清单'}).click()]);
      const parts=[];
      for await(const buf of await file.createReadStream())parts.push(buf);
      return Buffer.concat(parts).toString('utf8');
    };
    await show('工作台');
    await page.locator('.admin-metric strong').first().waitFor();
    assert.equal(await page.locator('.admin-metric strong').first().innerText(),'11');
    assert.equal(await page.locator('.task-nav-count').innerText(),'11');
    const priority=await page.locator('.priority-list').innerText();
    assert.match(priority,/PART0/);
    assert.doesNotMatch(priority,/PART1|SURVEY1|CLOSED/);
    await show('待办任务','iam:ME',102);
    await page.getByText('PN-101',{exact:true}).waitFor();
    assert.equal(await page.locator('#selected').count(),0);
    assert.deepEqual(await rows(),['PN-101','PN-103','PN-104']);
    assert.deepEqual(await page.locator('.workbench-tabs button span').allInnerTexts(),['3','3','3','2']);
    assert.doesNotMatch(await exportList(),/PN-102|PN-105/);
    assert.deepEqual(requests,['101,103,104']);
    await page.locator('.workbench-tabs button').nth(1).click();
    assert.deepEqual(await rows(),['MAT-0','MAT-2','MAT-3']);
    await page.locator('.workbench-tabs button').nth(2).click();
    assert.deepEqual(await rows(),['201','203','204']);
    assert.doesNotMatch(await exportList(),/SURVEY1/);
    await show('流程查询');
    await page.getByText('PN-102',{exact:true}).waitFor();
    const history=await exportList();
    for(const text of [history,await page.locator('.flow-list tbody').innerText()]){
      assert.match(text,/同名员工/);
      assert.doesNotMatch(text,/iam:|\((ME|OTHER|DEPARTED)\)/);
    }
    for(const ref of ['PN-101','PN-102','PN-105','MAT-1','SURVEY1'])assert.ok(history.includes(ref));
    for(const brand of ['方向电子','CAPXON','ACME · Electronics']){
      await page.locator('.flow-list tbody').getByText(brand,{exact:true}).waitFor();
      assert.ok(history.includes('"'+brand+'"'));
    }
    for(const model of ['AC0805FR-0725K5L','0000719']){
      await page.locator('.flow-list tbody').getByText(model,{exact:true}).waitFor();
      assert.ok(history.includes('"'+model+'"'));
    }
    for(const text of [history,await page.locator('.flow-list tbody').innerText()])
      assert.doesNotMatch(text,/旧\s*ERP|10226650|162133/);
    await show('待办任务','iam:OTHER');
    await page.locator('.workbench-tabs').waitFor();
    assert.deepEqual(await rows(),['PN-102','PN-103','PN-104']);
    await show('待办任务','review');
    await page.locator('.task-nav-count',{hasText:'8'}).waitFor();
    assert.deepEqual(await rows(),['PN-103','PN-104']);
    assert.deepEqual(errors,[]);
    console.log('Employee ownership, shared and reclaimable reviews, badge, exports and unrestricted search passed.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
