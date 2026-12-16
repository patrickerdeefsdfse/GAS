// Offline checks for shared employee and supplier pagination.
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const assets=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React,{useState} from 'react';
  import {createRoot} from 'react-dom/client';
  import Pager from './Pager';
  import {SupplierLanguage} from './SupplierLanguage';
  import {CatalogControls} from './Catalog';
  import {Context,SearchTable} from './ui';
  import './style.css';
  import './studio.css';
  import './workspace-spacing.css';
  const root=createRoot(document.getElementById('root'));
  const rows=Array.from({length:145},(_,i)=>({code:'QA-'+(1000+i)}));
  function Demo({lang}){
    const [page,setPage]=useState(1);
    return <SupplierLanguage.Provider value={lang}><Context.Provider value={{data:{user:{role:'supplier'}}}}>
      <form onSubmit={e=>{e.preventDefault();throw Error('Parent form submitted');}}>
        {lang==='zh'?<CatalogControls catalog={{page,setPage,total:18798,limit:20}}/>:
          <Pager page={page} pages={940} onChange={setPage}/>}
      </form>
      <div id="table"><SearchTable rows={rows} cols={['code']} initialPageSize={10} /></div>
    </Context.Provider></SupplierLanguage.Provider>;
  }
  window.show=lang=>root.render(<Demo key={lang} lang={lang}/>);
`},bundle:true,write:false,outfile:'pager.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  const errors=[];
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(3500);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',r=>r.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'}));
    await page.goto('http://127.0.0.1/');
    for(const asset of assets){
      if(asset.path.endsWith('.css'))await page.addStyleTag({content:asset.text});
      else await page.addScriptTag({content:asset.text});
    }
    for(const en of [false,true]){
      await page.setViewportSize({width:1400,height:780});
      await page.evaluate(lang=>window.show(lang),en?'en':'zh');
      const nav=page.locator('form nav');
      const btn=name=>nav.getByRole('button',{name,exact:true});
      const active=()=>nav.locator('[aria-current=page]').textContent();
      await btn(en?'First page':'首页').waitFor();
      assert.ok(await btn(en?'Previous':'上一页').isDisabled());
      await nav.getByText('10',{exact:true}).click();
      assert.equal(await active(),'10');
      await nav.getByText('…',{exact:true}).last().click();
      assert.ok(Number(await active())>10);
      await btn(en?'Last page':'末页').click();
      assert.equal(await active(),'940');
      assert.ok(await btn(en?'Next':'下一页').isDisabled());
      const jump=nav.locator('input');
      await jump.fill('941');await jump.press('Enter');
      assert.equal(await active(),'940');
      await jump.fill('423');await jump.press('Enter');
      assert.equal(await active(),'423');
      await btn(en?'Next':'下一页').click();
      assert.equal(await active(),'424');
      await btn(en?'First page':'首页').click();
      assert.equal(await active(),'1');
      await page.locator('#table nav').first().getByText('4',{exact:true}).click();
      await page.locator('#table tbody').getByText('QA-1030').first().waitFor();
      await page.locator('#table input[type=search]').fill('QA-1102');
      await page.locator('#table tbody').getByText('QA-1102').first().waitFor();
      assert.equal(await page.locator('#table nav').count(),0);
      await page.setViewportSize({width:360,height:700});
      await nav.getByText('10',{exact:true}).waitFor({state:'hidden'});
      await jump.fill('324');await btn(en?'Go':'跳转').click();
      assert.equal(await active(),'324');
      assert.ok(await nav.evaluate(el=>el.scrollWidth<=el.clientWidth));
      if(en)assert.doesNotMatch(await nav.innerText(),/[\u3400-\u9fff]/);
    }
    assert.deepEqual(errors,[]);
    console.log('Numbered pagination checks passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
