// Offline regression. The browser never leaves the synthetic API in this file.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');

const assets=buildSync({stdin:{loader:'jsx',resolveDir:path.resolve(__dirname,'../../frontend/src'),contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import './style.css';
  import './role-readability.css';
  import {Context} from './ui';
  import {SupplierLanguage} from './SupplierLanguage';
  import AdminPortal from './AdminPortal';
  import TaskMaterials from './TaskMaterials';
  import {LinkForm} from './Association';
  const root=createRoot(document.getElementById('root'));
  const taskLinks=[9.29,.42,.21].map((grams,i)=>({id:i+1,material:'OLD'+i,path:'[]',grams}));
  const existing={id:4,item:'P-1',material:'MAT1',path:'[]',grams:.88,quantity:1,weight:.88,unit:'g'};
  window.singleWeight=(lang,edit=false)=>root.render(<Context.Provider key={'link'+lang+edit} value={{data:{user:{role:'supplier'}}}}>
    <SupplierLanguage.Provider value={lang}><LinkForm item="P-1" task={{id:101}} taskLinks={edit?[...taskLinks,existing]:taskLinks}
      detail={{material:{id:'MAT1',state:edit?'PUBLISHED':'REVIEW'},links:edit?[existing]:[]}}/></SupplierLanguage.Provider>
  </Context.Provider>);
  const tasks=Array.from({length:5},(_,i)=>({id:101+i,supplier:'S1',received:true,state:'OPEN',
    mpn:'M'+i,item:'P-'+(i+1),item_name:'Part '+(i+1),kind:'物料认证'}));
  window.show=(lang='zh',staff=false)=>{
    const data={user:{name:'TEST',role:staff?'reviewer':'supplier'},catalog_available:{active_suppliers:true},
      tasks:staff?[]:tasks,today:'2026-12-14',materials:[{supplier:'S1',id:'MAT1',name:'Test',state:'PUBLISHED',
        report_status:'有效',rohs_expires:'2027-12-31',msds_expires:'2027-12-31'}]};
    const value={data,refresh:async()=>{},alert:e=>{throw e;}};
    root.render(<Context.Provider value={value} key={lang+staff}><SupplierLanguage.Provider value={lang}>
      {staff?<AdminPortal page="环保调查"/>:<TaskMaterials task={tasks[0]} taskLinks={taskLinks}/>}
    </SupplierLanguage.Provider></Context.Provider>);
  };
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
const suppliers=Array.from({length:42},(_,i)=>({code:'QA-'+(i+100),name:(i<21?'Alpha':'Beta')+' '+i}));
const btn=(root,name)=>root.getByRole('button',{name,exact:typeof name==='string'});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function verifyWeight(page,lang) {
  const weight=page.locator('.material-weight-field input');
  const hint=page.locator('.material-weight-field small');
  await hint.waitFor({state:'visible'});
  assert.match(await hint.innerText(),lang==='en'?/within 5% of the actual item weight/:/重量之和.*不得超过 5%/);
  assert.equal(await weight.getAttribute('aria-describedby'),await hint.getAttribute('id'));
  const note=await hint.boundingBox(),input=await weight.boundingBox();
  assert.ok(note.y>=input.y+input.height-1&&note.x+note.width<=page.viewportSize().width+1);
  assert.equal(await hint.evaluate(el=>getComputedStyle(el).color),'rgb(180, 35, 24)');
}

async function run(){
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1200,height:960}});
    page.setDefaultTimeout(4000);
    const errors=[],issued=[],links=[],prompts=[];
    let accept=false,stale=false;
    page.on('pageerror',e=>errors.push(e.message));
    page.on('dialog',dialog=>{prompts.push(dialog.message());return accept?dialog.accept():dialog.dismiss();});
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url()),pathname=url.pathname;
      if(pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><div id="root"></div>'});
      const reply=json=>route.fulfill({json});
      if(pathname==='/api/admin/workspace')return reply({can_manage:true,survey_batches:[]});
      const q=url.searchParams.get('target_q');
      const rows=suppliers.filter(s=>!q||s.name.includes(q)||s.code.includes(q));
      if(pathname==='/api/catalog/suppliers'){
        const offset=(Number(url.searchParams.get('page'))-1)*20;
        return reply({rows:rows.slice(offset,offset+20),total:rows.length});
      }
      if(pathname==='/api/catalog/active-supplier-codes'){
        await delay(150);
        return reply({codes:rows.map(s=>s.code),target_q:stale?'wrong':q,total:rows.length});
      }
      if(pathname==='/api/catalog/supplier-names'){
        const {codes}=req.postDataJSON();
        assert.ok(codes.length<=8);
        return reply({names:Object.fromEntries(suppliers.filter(s=>codes.includes(s.code)).map(s=>[s.code,s.name]))});
      }
      if(pathname==='/api/admin/survey'){
        issued.push(req.postDataJSON());await delay(100);return reply({});
      }
      if(pathname==='/api/action/batch_link'){
        links.push(req.postDataJSON());await delay(100);return reply({positions:2});
      }
      errors.push(pathname);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:assets.find(a=>a.path.endsWith('.css')).text});
    await page.addScriptTag({content:assets.find(a=>a.path.endsWith('.js')).text});
    await page.evaluate(()=>window.show('zh',true));
    const picker=page.locator('.admin-supplier-disclosure'),search=picker.getByRole('searchbox');
    const preview=page.locator('.bulk-targets'),submit=btn(page,/^下发调查/);
    await page.locator('.survey-fields label input').first().fill('Review');
    await page.locator('textarea').fill('Survey request');
    await picker.locator('summary').click();
    await picker.getByRole('checkbox').first().check();
    await search.fill('QA-125');
    await picker.getByRole('checkbox',{name:/QA-125/}).waitFor();
    assert.match(await preview.innerText(),/1 家不在当前列表页/);
    await submit.click();
    assert.match(prompts.at(-1),/不在当前列表页[\s\S]*QA-100/);
    assert.equal(issued.length,0);
    await search.fill('Beta');
    const match=btn(page,/仅选搜索结果.*21/);
    stale=true;
    await match.click();
    assert.ok(await search.isDisabled());
    assert.ok(await submit.isDisabled());
    await page.getByText(/名单已变化/).waitFor();
    assert.match(await preview.innerText(),/QA-100/);
    stale=false;
    await match.click();
    await preview.getByText(/21 家供应商/).waitFor();
    assert.doesNotMatch(await preview.innerText(),/QA-100/);
    await btn(preview,'下一组').click();
    await btn(preview,'下一组').click();
    await preview.getByText(/Beta 41/).waitFor();
    await btn(picker,'全选所有启用供应商').click();
    await page.waitForFunction(()=>!document.querySelector('.survey-fields').disabled);
    assert.match(prompts.at(-1),/42 家启用供应商/);
    assert.match(await preview.innerText(),/21 家供应商/);
    accept=true;
    await submit.evaluate(el=>{el.click();el.click();});
    await page.getByText(/已向 21 家供应商/).waitFor();
    assert.deepEqual(issued.map(s=>s.suppliers),[suppliers.slice(21).map(s=>s.code)]);
    await picker.locator('summary').click();
    await search.fill('QA-125');
    await picker.getByRole('checkbox',{name:/QA-125/}).waitFor();
    await btn(picker,'全选所有启用供应商').click();
    await preview.getByText(/已选择全部启用供应商/).waitFor();
    await btn(preview,'移除 QA-100').click();
    assert.match(await preview.innerText(),/41 家供应商/);
    await btn(preview,'清空已选').click();
    assert.ok(await submit.isDisabled());
    for(const lang of ['zh','en']){
      await page.setViewportSize({width:lang==='en'?390:1280,height:860});
      await page.evaluate(lang=>window.singleWeight(lang),lang);
      await verifyWeight(page,lang);
      await page.locator('.material-weight-field input').fill('0.89');
      const total=page.locator('p[role=status] strong');
      await total.getByText('10.81 g',{exact:true}).waitFor();
      await page.locator('.grid select').selectOption('mg');
      await page.locator('.material-weight-field input').fill('890');
      await total.getByText('10.81 g',{exact:true}).waitFor();
      await page.evaluate(lang=>window.singleWeight(lang,true),lang);
      await total.getByText('10.8 g',{exact:true}).waitFor();
      await page.locator('.material-weight-field input').fill('0.89');
      await total.getByText('10.81 g',{exact:true}).waitFor();
      await page.evaluate(lang=>window.show(lang),lang);
      await page.locator('summary').filter({hasText:/批量关联|Link multiple/}).click();
      await page.getByRole('checkbox',{name:/MAT1/}).check();
      await verifyWeight(page,lang);
      await page.locator('.grid input').first().fill('Shell');
      await page.locator('.grid input[type=number]').fill('1');
      await total.getByText('10.92 g',{exact:true}).waitFor();
      await page.locator('summary').filter({hasText:/按物料描述|Create in bulk/}).click();
      await page.getByRole('checkbox',{name:/P-2/}).check();
      await page.locator('[aria-label="筛选其他物料"],[aria-label="Filter other items"]').fill('P-3');
      assert.match(await preview.innerText(),/P-1[\s\S]*P-2/);
      if(lang==='en')assert.doesNotMatch(await preview.innerText(),/[\u3400-\u9fff]/);
      const link=btn(page,/确认批量关联|Confirm bulk linking/);
      accept=false;
      const before=links.length;
      await link.click();
      assert.match(prompts.at(-1),/未在当前搜索结果显示|outside the current search results/);
      assert.match(prompts.at(-1),/P-1[\s\S]*P-2/);
      assert.equal(links.length,before);
      await btn(preview,/移除 P-2|Remove P-2/).click();
      await page.getByRole('checkbox',{name:/P-3/}).check();
      accept=true;
      await link.evaluate(el=>{el.click();el.click();});
      await preview.getByText(/P-3/).waitFor({state:'hidden'});
      assert.equal(links.length,before+1);
      assert.deepEqual(links.at(-1).tasks,[101,103]);
    }
    assert.deepEqual(errors,[]);
    console.log('Survey recipient scope, stale responses, hidden targets and bilingual batch linking passed.');
  }finally{await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
