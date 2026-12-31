// These panels must not fetch data or issue certifications just by opening them.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {outputFiles}=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {ErpReadiness,ManualBatch} from './ErpReadiness';
  import './style.css';
  const root=createRoot(document.getElementById('root'));
  window.refreshes=0;
  window.show=role=>root.render(
    <Context.Provider key={role} value={{data:{user:{role,name:'demo'}},refresh:async()=>{window.refreshes++;}}}>
      <ErpReadiness/><ManualBatch/>
    </Context.Provider>);
  window.show('reader');
`},bundle:true,write:false,outfile:'qa.js',define:{'process.env.NODE_ENV':'"production"'}});

const erp='/api/erp-console/readiness',batch='/api/certifications/batch/';
const origin='http://127.0.0.1';
const row={line:2,item:'R-123',supplier:'004321',name:'合成供应商',brand:'Mock',mpn:'M01',reason:'年度更新'};
const blocked={...row,line:4,item:'R-125',supplier:'009876',name:'待核实厂商',error:'未匹配到有效供货来源'};
const file={name:'批量补发.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  buffer:Buffer.from('synthetic ERP batch')};

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1540,height:900}});
    page.setDefaultTimeout(5000);
    const errors=[],confirmations=[],dialogs=[];
    let reads=0,previews=0;
    page.on('pageerror',e=>errors.push(e.message));
    page.on('dialog',d=>{dialogs.push(d.message());return dialogs.length===1?d.dismiss():d.accept();});
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if(url.origin!==origin)return route.abort();
      if(p==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(req.method()==='GET'&&p===erp){
        reads++;
        return route.fulfill({json:{stats:{total:1500,active:1400,inactive:80,missing:20,no_contact:16,muted:5,held:50,vendors:6,shared:4},
          days:[{day:'2026-12-25',syncpart:15000,syncsupplier:33,syncpartmpnrel:24,syncpartsupplierrel:58,syncbom:87,
            syncflow:8,applied:6,pending:1,failed:1},{day:'2026-12-24',syncflow:0}]}});
      }
      if(req.method()==='POST'&&p==='/api/catalog/supplier-names')return route.fulfill({json:{names:{}}});
      if(req.method()==='POST'&&p===batch+'preview'){
        if(!req.headers()['content-type'].startsWith('multipart/form-data')||!req.postDataBuffer().includes(file.buffer))
          errors.push('wrong upload');
        previews++;
        if(previews>=3){
          const options=[{key:'a'.repeat(64),label:'国巨 · QA1'},{key:'b'.repeat(64),label:'TA-I · QA2'}];
          const picked=req.postDataBuffer().includes(Buffer.from(options[1].key));
          return route.fulfill({json:{token:picked?'selected':'',items:[{...row,options,choice:picked?options[1].key:'',
            error:picked?'':'有多个供货来源，请选择'}]}});
        }
        return route.fulfill({json:{token:'preview-'+previews,items:previews===1?[blocked]:[row,{...row,line:3,item:'R-124'},blocked]}});
      }
      if(req.method()==='POST'&&p===batch+'confirm'){
        confirmations.push(req.postDataJSON());
        return route.fulfill({json:{created:2}});
      }
      errors.push(req.method()+' '+req.url());
      return route.abort();
    });
    await page.goto(origin+'/');
    for(const f of outputFiles)if(f.path.endsWith('.css'))await page.addStyleTag({content:f.text});
    await page.addScriptTag({content:outputFiles.find(f=>f.path.endsWith('.js')).text});
    const button=name=>page.getByRole('button',{name,exact:typeof name==='string'});
    const panel=page.getByText('批量补发物料环保认证',{exact:true});
    await page.getByText('ERP 接收趋势与供应商办理情况',{exact:true}).click();
    assert.equal(await panel.count(),0,'reader cannot issue certifications');
    assert.equal(reads,0);
    assert.equal(await page.getByRole('link',{name:/下载暂存/}).getAttribute('href'),erp+'.xlsx');
    await button('核对最近 7 天').click();
    await page.getByText(/正式供应商 1,500 家，已激活 1,400 家，待激活 80 家，无启用账号 20 家/).waitFor();
    await page.getByText(/ERP 认证暂存 50 条，涉及 6 家供应商/).waitFor();
    assert.equal(reads,1);
    const days=page.locator('tbody tr');
    assert.equal(await days.count(),2);
    assert.match(await days.first().innerText(),/15,000.*75\.0%/s);
    assert.equal(await days.last().locator('td').last().innerText(),'—');
    await page.evaluate(()=>window.show('reviewer'));
    await panel.click();
    assert.equal(await page.getByText('下载补发模板').getAttribute('href'),batch+'template.xlsx');
    const preview=button('预览并核对'),issue=button(/^确认下发全部可发项/);
    assert.ok(await preview.isDisabled());
    assert.equal(previews,0);
    const upload=page.getByLabel('补发名单');
    await upload.setInputFiles(file);
    await preview.click();
    await page.getByText(/共 1 行，可下发 0 条，涉及 0 家供应商/).waitFor();
    await page.getByText(blocked.error,{exact:true}).waitFor();
    assert.ok(await issue.isDisabled());
    await upload.setInputFiles({...file,name:'调整.xlsx'});
    assert.equal(await issue.count(),0,'changing the file clears the previous preview');
    await preview.click();
    await page.getByText(/共 3 行，可下发 2 条，涉及 1 家供应商/).waitFor();
    assert.match(await page.locator('tbody tr').first().innerText(),/R-123.*004321.*合成供应商.*Mock.*M01.*年度更新.*可下发/s);
    await issue.click();
    assert.match(dialogs[0],/1 家供应商下发 2 条物料认证任务/);
    assert.deepEqual(confirmations,[],'dismiss must not submit');
    await issue.click();
    await page.getByRole('status').filter({hasText:'已下发 2 条认证任务'}).waitFor();
    assert.deepEqual(confirmations,[{token:'preview-2',confirm:true}]);
    assert.equal(await issue.count(),0,'no resubmission with the consumed token');
    assert.equal(await page.evaluate(()=>window.refreshes),1);
    await upload.setInputFiles(file);
    await preview.click();
    const choose=page.getByLabel('第 2 行供货来源').first();
    await choose.waitFor();
    assert.equal(await issue.isDisabled(),true);
    await choose.selectOption({label:'TA-I · QA2'});
    await page.getByText(/共 1 行，可下发 1 条/).waitFor();
    assert.equal(await choose.inputValue(),'b'.repeat(64));
    assert.equal(confirmations.length,1,'changing a variant only previews the batch');
    assert.deepEqual(errors,[]);
    console.log('ERP readiness and manual certification batch browser checks passed');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
