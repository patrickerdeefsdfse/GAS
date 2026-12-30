// Offline only. No live task, message or clipboard side effects.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {ManualIssue} from './AdminPortal';
  import './style.css';
  const root=createRoot(document.getElementById('root'));
  window.renderIssue=role=>root.render(
    <Context.Provider value={{data:{user:{role},catalog_available:{relations:false}},
      refresh:async()=>({tasks:[{id:33,flow_no:'PN-0033'}]}),navigate:(page,opts)=>window.opened=[page,opts.task]}}>
      <ManualIssue/>
    </Context.Provider>);
  window.renderIssue('reviewer');
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1366,height:768}});
    page.setDefaultTimeout(6000);
    const errors=[],posts=[];
    let stale=false;
    const a={supplier:'051001',supplier_name:'示例一',brand:'旧 ERP 厂家编码 · 原厂编码',
      mpn:'显示型号 · 旧 ERP 型号 ID · 123456',model_name:'显示型号',active:1};
    const b={...a,supplier:'051002',supplier_name:'示例二'};
    const pending={...a,task_status:'REVIEW',task_id:22,flow_no:'PN-0022'};
    const a2={...a,brand:'不同原厂',mpn:'型号二',model_name:'型号二'};
    const vendors=[{code:a.supplier,name:a.supplier_name},{code:b.supplier,name:b.supplier_name},
      {code:'051003',name:'手动核实三'},{code:'051004',name:'未激活四'}];
    const rows={ONE:[a],TWO:[a,b],MULTI:[a,a2],REVIEW:[pending],MIX:[pending,b],BAD:[{...a,mpn:''}],
      OLD:[{...a,task_id:9,task_status:'CLOSED'}],NONE:[],OFF:[],VENDOR:[]};
    page.on('pageerror',err=>errors.push(err.message));
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname,q=Object.fromEntries(url.searchParams);
      const send=json=>route.fulfill({json}),catalog=rows=>send({rows,total:rows.length});
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/catalog/items')return catalog(rows[q.q]?[{code:q.q,description:q.q+'物料'}]:[]);
      if(p==='/api/catalog/relations'){
        if(q.eligible==='1'&&q.profile==='1')return catalog(rows[q.item]||[]);
        return catalog(q.item==='OFF'?[{...a,active:0}]:q.item==='VENDOR'?[a]:[]);
      }
      if(p==='/api/certifications/vendor/selection'&&req.method()==='POST'){
        const data=req.postDataJSON();
        posts.push(data);
        if(stale)return route.fulfill({status:400,json:{error:'收件人已变化，本次未下发。'}});
        const tasks=data.recipients.map((r,i)=>({supplier:r.supplier,task_id:33+i,flow_no:'PN-00'+(33+i)}));
        return send({created:tasks.length,tasks});
      }
      if(p==='/api/certifications/vendor'){
        if(q.q)return catalog(vendors.filter(v=>v.code.includes(q.q)||v.name.includes(q.q)));
        const vendor=vendors.find(v=>v.code===q.supplier);
        const choices=(rows[q.item]||[]).filter(r=>r.supplier===q.supplier)
          .map(r=>({brand:r.brand,mpn:r.mpn,label:r.model_name}));
        const disabled=q.supplier==='051004'?'供应商账号未启用或未激活，请先核实账号。':'';
        return send({item:q.item,supplier:q.supplier,description:'目标物料',name:vendor.name,disabled,
          choices,linked:!!choices.length,token:disabled?'':q.item+q.supplier+'token'});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copied=text}}));
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const btn=name=>page.getByRole('button',{name,exact:true}),wait=text=>page.getByText(text).first().waitFor();
    const item=page.getByLabel('物料编码',{exact:true});
    const source=code=>page.locator('.issue-option').getByRole('checkbox',{name:new RegExp(code)});
    const extra=code=>page.locator('.issue-lookup').getByRole('checkbox',{name:new RegExp(code)});
    const query=page.getByLabel('厂商号码或名称'),confirm=page.getByRole('checkbox',{name:/我已核实/});
    const selected=page.locator('.issue-recipients li');
    const reason=page.getByLabel('补发原因',{exact:true}),submit=btn('下发任务');
    await item.fill('ONE');await wait('请填写补发原因');
    assert.ok(await source(a.supplier).isChecked());
    assert.match(await page.locator('.issue-option').textContent(),/原厂编码.*显示型号/);
    assert.doesNotMatch(await page.locator('.issue-option').textContent(),/旧 ERP|123456/);
    await reason.fill('   ');assert.ok(await submit.isDisabled());
    await reason.fill('旧原因');assert.ok(await submit.isEnabled());
    await item.fill('TWO');await wait('请选择供货来源');
    assert.equal(await reason.inputValue(),'');assert.equal(await selected.count(),0);
    await source(b.supplier).check();await reason.fill('切换');
    await item.fill('MIX');await wait('请填写补发原因');
    assert.ok(await source(b.supplier).isChecked());
    await item.fill('REVIEW');await btn('查看流程 PN-0022').click();
    assert.deepEqual(await page.evaluate(()=>window.opened),['流程查询',22]);
    for(const [code,message] of [['OFF','供货关系或对应供应商已停用'],['VENDOR','供应商已停用'],['BAD','供货资料不全'],
      ['NONE','尚未匹配到供货关系'],['UNKNOWN','未找到该物料']]){
      await item.fill(code);await wait(message);assert.ok(await submit.isDisabled());
      await btn('复制 ERP 核对说明').click();
      assert.ok((await page.evaluate(()=>window.copied)).includes(code));
    }
    await item.fill(' OLD ');await wait('请填写补发原因');
    await reason.fill('  手动补发  ');assert.deepEqual(posts,[]);
    await submit.click();await wait('已向 1 家厂商下发认证任务。');
    const linked=(item,r,index=0)=>({supplier:r.supplier,brand:r.brand,mpn:r.mpn,index,linked:true,token:item+r.supplier+'token'});
    assert.deepEqual(posts,[{item:'OLD',recipients:[linked('OLD',a)],reason:'手动补发',confirm:true}]);
    assert.equal(await submit.count(),0);
    await item.fill('NONE');await wait('尚未匹配到供货关系');
    await btn('其他').click();
    await query.fill('0510');
    await extra(b.supplier).check();
    await wait('未登记该料号与厂商的供货关系');
    await reason.fill('核实');assert.ok(await submit.isDisabled());
    await confirm.check();assert.ok(await submit.isEnabled());
    await item.fill('TWO');await wait('请选择供货来源');
    assert.equal(await confirm.count(),0);assert.equal(await reason.inputValue(),'');
    assert.equal(await selected.count(),0);assert.equal(await query.count(),0);
    await source(a.supplier).check();await source(b.supplier).check();
    await btn('其他').click();await query.fill('0510');
    assert.ok(await extra(a.supplier).isChecked());assert.equal(await selected.count(),2);
    await extra('051004').check();await wait('供应商账号未启用');
    await reason.fill('核实');assert.ok(await confirm.isDisabled());assert.ok(await submit.isDisabled());
    await btn('移除 051004').click();await confirm.check();
    await query.fill('手动核实三');await extra('051003').check();
    await wait('未登记该料号与厂商的供货关系');
    assert.equal(await selected.count(),3);assert.ok(!(await confirm.isChecked()));
    await page.getByLabel('厂家型号（选填）').fill('X3');
    assert.ok(await confirm.isDisabled());
    await page.getByLabel('厂家名称（选填）').fill('已核实厂家');
    await reason.fill('已核实供货');await confirm.check();
    await btn('其他').click();assert.equal(await selected.count(),3);
    stale=true;await submit.click();await wait('收件人已变化，本次未下发。');
    assert.equal(await selected.count(),3);
    stale=false;await reason.fill('再次核实');assert.ok(!(await confirm.isChecked()));await confirm.check();
    await submit.click();await btn('查看流程 PN-0034').click();
    assert.deepEqual(posts.at(-1),{item:'TWO',reason:'再次核实',confirm:true,recipients:[
      linked('TWO',a),linked('TWO',b),{supplier:'051003',token:'TWO051003token',linked:false,
      verified_supplier:true,brand:'已核实厂家',mpn:'X3'}]});
    assert.deepEqual(await page.evaluate(()=>window.opened),['流程查询',34]);
    await item.fill('MULTI');await wait('请选择供货来源');
    await btn('其他').click();await query.fill(a.supplier);await extra(a.supplier).check();
    await reason.fill('指定型号');assert.ok(await submit.isDisabled());
    await page.getByLabel('厂家及型号 '+a.supplier).selectOption('1');
    assert.ok(await source('型号二').isChecked());assert.ok(await source('原厂编码').isDisabled());
    await submit.click();await wait('已向 1 家厂商下发认证任务。');
    assert.deepEqual(posts.at(-1).recipients,[linked('MULTI',a2,1)]);
    assert.equal(posts.length,4);
    await page.evaluate(()=>window.renderIssue('reader'));
    await item.waitFor({state:'hidden'});
    assert.deepEqual(errors,[]);
    console.log('Manual issue, mixed multi-vendor selection, blocked recipients, model selection, reset and receipts passed');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
