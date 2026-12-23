// Offline supplier create page. No real material, supplier or report is accessed.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const source=String.raw`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import MaterialPacket from './MaterialPacket';
  const data={user:{role:'supplier',supplier:'QA',name:'test'},today:'2026-12-17',chemicals:[],tasks:[],materials:[]};
  window.opened=[];
  const root=createRoot(document.getElementById('root'));
  const refresh=async()=>root.render(<Context.Provider value={{data:{...data},refresh,open:(...args)=>window.opened.push(args)}}>
    <MaterialPacket/>
  </Context.Provider>);
  refresh();
`;
(async()=>{
  const files=buildSync({stdin:{contents:source,resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx'},
    bundle:true,platform:'browser',write:false,outfile:'offline.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try {
    const page=await browser.newPage(),packets=[],errors=[];
    page.setDefaultTimeout(6000);
    page.on('pageerror',e=>errors.push(e.message));
    const sha='a'.repeat(64),material='MAT-202612170001';
    let reads=0,stages=0;
    await page.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(url.pathname==='/api/material-policy')return route.fulfill({json:{clauses:[]}});
      if(url.pathname==='/api/supplier/issuer-check')return route.fulfill({json:{status:'COMPLETE'}});
      if(url.pathname==='/api/supplier/report-draft'){
        reads++;
        return route.fulfill({json:{records:[],source_sha:sha,fields:{}}});
      }
      if(url.pathname==='/api/material-intake/pdf'){
        stages++;
        return route.fulfill({json:{filename:url.searchParams.get('filename'),sha}});
      }
      if(url.pathname==='/api/action/material_packet'){
        const packet=route.request().postDataJSON();
        packets.push(packet);
        return route.fulfill({json:{material,revision:1,draft_token:'token-'+packets.length,
          draft_files:{MSDS:{sha,filename:'MSDS.pdf'},TEST:{sha,filename:'TEST.pdf'}}}});
      }
      errors.push(url.pathname);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const field=key=>page.locator('[data-entry="'+key+'"]');
    const draft=page.locator('button[value="draft"]');
    const save=async()=>{
      await draft.click();
      await page.locator('.packet-actions [role=status]').filter({hasText:material}).waitFor();
      assert.equal(await field('material').inputValue(),material);
      assert.deepEqual(await page.evaluate(()=>window.opened),[]);
      return packets.at(-1);
    };
    await field('name').fill('Material');
    for(const kind of ['MSDS','TEST']){
      const read=page.waitForResponse('**/api/supplier/report-draft**');
      await field(kind+'-file').setInputFiles({name:kind+'.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n')});
      await read;
      await field(kind+'-issued').fill('2026-12-01');
    }
    const first=await save();
    assert.equal(first.material,'');
    assert.equal(first.continue_editing,true);
    assert.equal(first.draft_uploads.length,2);
    assert.equal(stages,2);
    assert.equal(await field('name').inputValue(),'Material');
    assert.equal(await page.locator('a[href*="material-draft-file"]').count(),2);
    await field('name').fill('Updated');
    await field('model').fill('Model');
    await field('maker').fill('Maker');
    await field('class').selectOption('塑胶');
    await field('cas-0').fill('/');
    await field('remark-0').fill('Component');
    await field('percent-0').fill('100');
    await field('TEST-number').fill('TEST-1');
    await page.locator('[id$="-report-TEST"] .rohs-fill-actions button').click();
    const second=await save();
    assert.equal(second.material,material);
    assert.equal(second.draft_token,'token-1');
    assert.equal(second.draft_uploads,undefined);
    assert.notEqual(first.request_id,second.request_id);
    await page.locator('button[value="submit"]').click();
    await page.waitForFunction(()=>window.opened.length>0);
    const sent=packets[2];
    assert.equal(sent.material,material);
    assert.equal(sent.name,'Updated');
    assert.equal(sent.draft_token,'token-2');
    assert.equal(sent.submit,true);
    assert.deepEqual(sent.reports.map(r=>r.draft_source_sha),[sha,sha]);
    assert.equal(reads,2);
    assert.equal(await page.evaluate(()=>window.opened[0][0]),'material');
    assert.equal(await field('material').inputValue(),'');
    assert.deepEqual(errors,[]);
    console.log('Supplier create, edit in place, retain two reports and submit the same material passed.');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
