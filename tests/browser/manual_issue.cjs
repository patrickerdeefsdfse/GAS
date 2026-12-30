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
    const a={supplier:'051001',supplier_name:'示例一',brand:'旧 ERP 厂家编码 · 原厂编码',
      mpn:'显示型号 · 旧 ERP 型号 ID · 123456',model_name:'显示型号',active:1};
    const b={...a,supplier:'051002',supplier_name:'示例二'};
    const pending={...a,task_status:'REVIEW',task_id:22,flow_no:'PN-0022'};
    const rows={ONE:[a],TWO:[a,b],REVIEW:[pending],MIX:[pending,b],BAD:[{...a,mpn:''}],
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
      if(p==='/api/admin/manual_issue'&&req.method()==='POST'){
        posts.push(req.postDataJSON());return send({task_id:33,existing:posts.length>1});
      }
      if(p==='/api/certifications/vendor'){
        if(req.method()==='POST'){
          posts.push(req.postDataJSON());return send({task_id:34,flow_no:'PN-0034'});
        }
        if(q.q)return catalog([{code:'051002',name:'示例二'}]);
        return send({item:q.item,supplier:q.supplier,description:'目标物料',name:'示例二',
          choices:q.item==='TWO'?[{label:'当前厂商 · A'}]:[],linked:q.item==='TWO',token:q.item+'token'});
      }
      errors.push(p);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copied=text}}));
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const btn=name=>page.getByRole('button',{name,exact:true}),wait=text=>page.getByText(text).first().waitFor();
    const item=page.getByLabel('物料编码',{exact:true}),source=page.getByRole('combobox',{name:'供货来源'});
    const reason=page.getByLabel('补发原因',{exact:true}),submit=btn('下发任务');
    await item.fill('ONE');await wait('请填写补发原因');
    assert.equal(JSON.parse(await source.inputValue())[0],a.supplier);
    assert.match(await source.textContent(),/原厂编码.*显示型号/);
    assert.doesNotMatch(await source.textContent(),/旧 ERP|123456/);
    await reason.fill('   ');assert.ok(await submit.isDisabled());
    await reason.fill('旧原因');assert.ok(await submit.isEnabled());
    await item.fill('TWO');await wait('请选择供货来源');
    assert.equal(await reason.inputValue(),'');assert.equal(await source.inputValue(),'');
    await source.selectOption({index:2});await reason.fill('切换');
    await item.fill('MIX');await wait('请填写补发原因');
    assert.equal(JSON.parse(await source.inputValue())[0],b.supplier);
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
    await submit.click();await wait('任务 PN-0033 已下发。');
    assert.deepEqual(posts,[{item:'OLD',supplier:a.supplier,brand:a.brand,mpn:a.mpn,reason:'手动补发'}]);
    assert.ok(await submit.isDisabled());
    await item.fill('ONE');await wait('请填写补发原因');
    await reason.fill('补发');await submit.click();await wait('已有待办任务 PN-0033。');
    await item.fill('NONE');await wait('尚未匹配到供货关系');
    await btn('按厂商号码查找').click();
    await page.getByLabel('厂商号码或名称').fill('0510');
    await page.getByLabel('接收厂商').selectOption('051002');
    await wait('未登记该料号与厂商的供货关系');
    const confirm=page.getByRole('checkbox',{name:/我已核实/});
    await reason.fill('核实');assert.ok(await submit.isDisabled());
    await confirm.check();assert.ok(await submit.isEnabled());
    await item.fill('TWO');await wait('已匹配该料号的供货关系');
    assert.ok(!(await confirm.isChecked()));assert.equal(await reason.inputValue(),'');
    assert.match(await page.getByLabel('厂家及型号').textContent(),/当前厂商/);
    await item.fill('NONE');await wait('未登记该料号与厂商的供货关系');
    await page.getByLabel('厂家名称（选填）').fill('已核实厂家');
    await reason.fill('已核实供货');await confirm.check();
    await submit.click();await btn('查看流程 PN-0034').click();
    assert.deepEqual(posts.at(-1),{item:'NONE',supplier:'051002',reason:'已核实供货',
      token:'NONEtoken',confirm:true,brand:'已核实厂家',mpn:''});
    assert.deepEqual(await page.evaluate(()=>window.opened),['流程查询',34]);
    await page.evaluate(()=>window.renderIssue('reader'));
    await item.waitFor({state:'hidden'});
    assert.deepEqual(errors,[]);
    console.log('Manual issue eligibility, pending flows, ERP copy, item changes and explicit submission passed');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
