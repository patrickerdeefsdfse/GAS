// No external requests or real supplier data.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import './style.css';
  import './workspace-spacing.css';
  import {Context} from './ui';
  import {SupplierLanguage} from './SupplierLanguage';
  import SupplierPortal from './SupplierPortal';
  const root=createRoot(document.getElementById('root'));
  const materials=Array.from({length:25},(_,i)=>({id:'MAT-'+(202612140001+i),name:'测试材料-'+i+'-long-name'.repeat(12),
    revision:1,state:'DRAFT',supplier:'S1',can_delete:true,linked_items:[]}));
  const value={data:{user:{name:'test',supplier:'S1',role:'supplier'},materials,today:'2026-12-14',tasks:[],contacts:[]},refresh:async()=>{},alert:e=>{throw e}};
  window.show=(lang='zh')=>root.render(<Context.Provider value={value}><SupplierLanguage.Provider value={lang}>
    <SupplierPortal page="均质库" completedFirstContacts/>
  </SupplierLanguage.Provider></Context.Provider>);
  window.show();
`},bundle:true,write:false,outfile:'offline.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:920}});
    page.setDefaultTimeout(5000);
    const errors=[],requests=[],confirmations=[];
    page.on('pageerror',e=>{console.error(e);errors.push(e.message)});
    page.on('dialog',dialog=>{confirmations.push(dialog.message());return dialog.accept()});
    await page.route('**/*',route=>{
      const req=route.request(), p=new URL(req.url()).pathname;
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(p==='/api/pcn')return route.fulfill({json:{types:[],records:[]}});
      if(p==='/api/supplier/guide')return route.fulfill({json:{seen:true}});
      if(p==='/api/action/delete_material'){requests.push(req.postDataJSON());return route.fulfill({json:{}})}
      return route.abort();
    });
    await page.goto('http://test.invalid/');
    for(const file of files)await (file.path.endsWith('.css')?page.addStyleTag({content:file.text}):page.addScriptTag({content:file.text}));
    const checks=page.locator('.material-draft-checkbox'),button=page.getByRole('button',{name:/删除所选草稿/});
    const search=page.locator('.search-toolbar input[type=search]').first();
    await checks.first().waitFor();
    assert.equal(await checks.count(),20);
    const th=page.locator('th[data-field="name"]').first(),grip=th.locator('.column-grip');
    const pos=await grip.boundingBox();
    await page.mouse.move(pos.x+4,pos.y+9);
    await page.mouse.down();await page.mouse.move(pos.x+4-(await th.boundingBox()).width+123,pos.y+9,{steps:10});await page.mouse.up();
    await page.waitForFunction(()=>Math.abs(document.querySelector('th[data-field="name"]').offsetWidth-123)<3);
    const longName=page.locator('tbody tr').first().locator('td').nth(2).locator('.table-value');
    await longName.hover();
    assert.equal(await page.locator('.full-cell-preview').innerText(),await longName.innerText());
    await checks.first().check();assert.ok(await button.isEnabled());
    await page.getByRole('button',{name:'下一页记录'}).first().click();
    assert.equal(await checks.count(),5);assert.ok(await button.isDisabled());
    assert.ok(Math.abs((await th.boundingBox()).width-123)<3);
    await checks.first().check();
    await search.fill('MAT-202612140001');
    assert.equal(await checks.count(),1);assert.ok(await button.isDisabled());
    await checks.first().check();
    await page.evaluate(()=>window.show('en'));
    await page.waitForFunction(()=>document.querySelectorAll('.material-draft-checkbox').length===20);
    assert.equal(await checks.first().isChecked(),false);
    assert.equal(await search.inputValue(),'');
    await page.evaluate(()=>window.show('zh'));
    await checks.nth(2).check();
    await button.click();
    await page.waitForFunction(()=>document.querySelectorAll('.material-draft-checkbox:checked').length===0);
    assert.deepEqual(requests,[{material:'MAT-202612140003',revision:1}]);
    assert.equal(confirmations.length,1);
    assert.deepEqual(errors,[]);
    console.log('Widths, hover, cross-page draft isolation, search, language and exact delete payload passed.');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
