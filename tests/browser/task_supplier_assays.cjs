// Offline browser checks. No server, credentials, uploaded files or live APIs.
// Run with Playwright installed and frontend dependencies present.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {chromium} = require('playwright');
const {buildSync} = require('../../frontend/node_modules/esbuild');
const packetOnly = process.argv.includes('--packet-only');

function bundle() {
  const contents = `
    import React from 'react';
    import {createRoot} from 'react-dom/client';
    import './style.css';
    import './role-readability.css';
    import {Context} from './ui';
    import {SupplierLanguage} from './SupplierLanguage';
    import MaterialPacket from './MaterialPacket';
    ${packetOnly ? '' : "import TaskCenter from './TaskCenter';"}
    const root = createRoot(document.getElementById('root'));
    let n=0;
    window.show = (view,language,role='supplier')=>{
      const identity={supplier:'S101',supplier_name:'Example Components'};
      const other={supplier:'S102',supplier_name:'Other Company'};
      const task={...identity,id:11,kind:'物料认证',item:'I-10',state:'REVIEW',item_name:'Example',due:'2027-01-30'};
      const material={...identity,id:'MAT-111',state:'REVIEW',revision:1,model:'A1',
        linked_items:[{code:'I-10',description:'Example'}],rohs_expires:'2027-12-09',msds_expires:'2028-03-04',report_status:'有效'};
      const data={user:{role,name:'offline',supplier:role==='supplier'?'S101':''},today:'2026-12-14',chemicals:[],
        materials:[material,{...material,id:'MAT-222',msds_expires:null,rohs_expires:'2026-09-22',report_status:'已过期'}],
        tasks:[task,{...task,id:12,kind:'环保调查',survey_title:'Sample'}]};
      if(role!=='supplier'){
        for(let i=0;i<22;i++)data.tasks.push({...task,id:20+i,item:'I-'+(20+i),supplier:'S'+(200+i),supplier_name:'Customer '+i});
        data.tasks.push({...task,...other,id:13,item:'I-50'});
      }
      const fields={supplemental_values:{HALOGEN:{Cl:0,Br:'NA'},REACH:{'SVHC-001':'19.8','SVHC-253':'NA'}},
        tests:{Pb:7},cr6_unit:'µg/cm²'};
      const value={data,refresh:async()=>{},open:()=>{},clearInitialTask:()=>{},alert:error=>{throw error;}};
      const page=view==='form'?<MaterialPacket detail={{draft_fields:fields}}/>:
        ${packetOnly ? "null" : "<TaskCenter history={view==='history'} />"};
      root.render(<Context.Provider key={++n} value={value}>
        <SupplierLanguage.Provider value={language}>{page}</SupplierLanguage.Provider>
      </Context.Provider>);
    }; `;
  return buildSync({stdin:{contents,resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx'},
    bundle:true,platform:'browser',write:false,outfile:'offline.js',
    define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
}

async function resizeAssayColumn(page,reach,lang) {
  const table=reach.locator('table.flexible-grid');
  const header=table.locator('th').nth(1),grip=header.getByRole('separator');
  assert.match(await grip.getAttribute('aria-label'),lang==='en'?/Resize column Substance name/:/调整列宽 中文物质名称/);
  assert.equal(await table.locator('th').last().getByRole('separator').count(),0);
  const cell=table.locator('tbody tr').first().locator('td').nth(1);
  const full=await cell.innerText();
  await grip.scrollIntoViewIfNeeded();
  const before=await header.boundingBox(),pos=await grip.boundingBox();
  const x=pos.x+pos.width/2,y=pos.y+pos.height/2;
  await page.mouse.move(x,y);
  await page.mouse.down();
  await page.mouse.move(x-before.width+100,y,{steps:6});
  await page.mouse.up();
  await page.waitForFunction(el=>Math.abs(el.offsetWidth-100)<=2,await header.elementHandle());
  assert.ok(await cell.evaluate(el=>getComputedStyle(el).whiteSpace==='nowrap'&&
    getComputedStyle(el).textOverflow==='ellipsis'&&el.scrollWidth>el.clientWidth));
  await cell.hover();
  assert.equal(await page.getByRole('tooltip').innerText(),full);
  await page.keyboard.press('Escape');
  await page.getByRole('tooltip').waitFor({state:'hidden'});
  await grip.press('ArrowRight');
  assert.ok(Math.abs((await header.boundingBox()).width-116)<3);
  await grip.dblclick();
  assert.ok(Math.abs((await header.boundingBox()).width-before.width)<2);
}

async function form(page,lang) {
  await page.evaluate(lang=>window.show('form',lang),lang);
  const tabs=page.locator('.material-report-tabs button');
  const nd=lang==='en'?'Fill blank results with ND':'一键 ND（仅填空项）';
  const field=(scope,key)=>scope.locator('input[aria-label^="'+key+' "]');
  const fill=scope=>scope.getByRole('button',{name:nd,exact:true});
  await tabs.nth(1).click();
  const halogen=page.locator('[id$="-report-HALOGEN"]');
  assert.equal(await field(halogen,'F').inputValue(),'');
  await fill(halogen).click();
  assert.equal(await field(halogen,'Cl').inputValue(),'0');
  assert.equal(await field(halogen,'Br').inputValue(),'NA');
  assert.equal(await field(halogen,'F').inputValue(),'ND');
  assert.ok(await fill(halogen).isDisabled());
  await tabs.nth(2).click();
  const reach=page.locator('[id$="-report-REACH"]');
  await resizeAssayColumn(page,reach,lang);
  const search=reach.locator('fieldset').last().locator('label input');
  assert.equal(await field(reach,'SVHC-002').inputValue(),'');
  await field(reach,'SVHC-002').fill('  ');
  await search.fill('SVHC-253');
  assert.equal(await field(reach,'SVHC-253').inputValue(),'NA');
  await fill(reach).click();
  assert.ok(await fill(reach).isDisabled());
  assert.equal(await field(reach,'SVHC-253').inputValue(),'NA');
  await search.fill('SVHC-251');
  assert.equal(await field(reach,'SVHC-251').inputValue(),'ND');
  await search.fill('');
  assert.equal(await field(reach,'SVHC-001').inputValue(),'19.8');
  assert.equal(await field(reach,'SVHC-002').inputValue(),'ND');
  await tabs.first().click();
  assert.equal(await page.locator('[data-entry="test-Pb"]').inputValue(),'7');
  assert.equal(await page.locator('[data-entry="test-Hg"]').inputValue(),'');
  assert.equal(await page.locator('.rohs-unit select').inputValue(),'µg/cm²');
}

async function exportCsv(page) {
  const [download]=await Promise.all([page.waitForEvent('download'),page.locator('.search-toolbar button').filter({hasText:/导出流程清单|Export/i}).click()]);
  return fs.readFile(await download.path(),'utf8');
}

async function flows(page,lang) {
  await page.evaluate(lang=>window.show('history',lang),lang);
  const button=page.getByRole('button',{name:lang==='en'?'Show details':'展开',exact:true});
  await button.waitFor();
  const cell=button.locator('..');
  assert.match(await cell.innerText(),lang==='en'?/Expired 1/:/已过期 1/);
  assert.match(await cell.innerText(),lang==='en'?/Missing Report 1/:/报告缺项 1/);
  assert.doesNotMatch(await cell.innerText(),/MAT-/);
  await button.click();
  const collapse=page.getByRole('button',{name:lang==='en'?'Collapse':'收起',exact:true});
  const detail=await collapse.locator('..').innerText();
  assert.match(detail,/MAT-111.*RoHS.*MSDS/s);
  assert.match(detail,/MAT-222.*RoHS.*MSDS/s);
  if(lang==='en')assert.doesNotMatch(detail,/[\u3400-\u9fff]/u);
  await collapse.click();
  await button.waitFor();
  const csv=await exportCsv(page);
  assert.match(csv,/MAT-111.*MAT-222/);
  assert.doesNotMatch(csv,/Example Components/);
}

async function staff(page) {
  await page.evaluate(()=>window.show('pending','zh','reviewer'));
  const table=page.locator('.workbench-table');
  await table.getByText('Example Components',{exact:true}).first().waitFor();
  const names=table.locator('.supplier-identity').first();
  assert.ok(await names.evaluate(el=>{
    const first=el.firstChild.getBoundingClientRect(),last=el.lastChild.getBoundingClientRect();
    return last.left>=first.right&&last.top<first.bottom&&last.bottom>first.top;
  }));
  await table.getByRole('button',{name:'筛选供应商',exact:true}).click();
  const term=page.getByRole('dialog').getByRole('searchbox');
  await term.fill('OTHER company');
  await term.press('Enter');
  await table.getByText('Other Company',{exact:true}).waitFor();
  assert.equal(await table.locator('tbody tr').count(),1);
  assert.match(await exportCsv(page),/"S102","Other Company"/);
  await page.getByRole('button',{name:'清除供应商筛选'}).click();
  await table.getByText('Example Components',{exact:true}).first().waitFor();
  await page.getByRole('searchbox').fill('Example Components');
  await table.getByText('Customer 0',{exact:true}).waitFor({state:'hidden'});
  assert.match(await table.innerText(),/S101\s*Example Components/);
  const csv=await exportCsv(page);
  assert.match(csv,/"供应商编码","供应商名称"/);
  assert.match(csv,/"S101","Example Components"/);
  assert.doesNotMatch(csv,/Other Company/);
  for(const i of [1,2]){
    await page.locator('.workbench-tabs button').nth(i).click();
    assert.match(await table.innerText(),/S101\s*Example Components/);
    await table.getByRole('button',{name:'筛选供应商',exact:true}).click();
    await term.fill('S101');
    await term.press('Enter');
    assert.match(await table.innerText(),/S101\s*Example Components/);
  }
  await page.evaluate(()=>window.show('history','zh','reviewer'));
  await page.getByRole('searchbox').fill('Other Company');
  await table.getByText('Example Components',{exact:true}).first().waitFor({state:'hidden'});
  assert.match(await table.innerText(),/S102\s*Other Company/);
}

(async()=>{
  const assets=bundle();
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try {
    const page=await browser.newPage({viewport:{width:1840,height:960}});
    page.setDefaultTimeout(3500);
    const errors=[];
    page.on('pageerror',err=>{errors.push(err.message);console.error(err);});
    await page.route('**/*',route=>{
      const {pathname}=new URL(route.request().url());
      if(pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(pathname==='/api/material-policy')return route.fulfill({json:{clauses:[]}});
      if(pathname==='/api/tasks/certification-reviews')return route.fulfill({json:{reviews:{}}});
      errors.push(pathname);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:assets.find(file=>file.path.endsWith('.css')).text});
    await page.addScriptTag({content:assets.find(file=>file.path.endsWith('.js')).text});
    for(const lang of ['zh','en']){
      await form(page,lang);
      if(!packetOnly)await flows(page,lang);
    }
    if(!packetOnly)await staff(page);
    assert.deepEqual(errors,[]);
    console.log(packetOnly?'Supplemental results passed':'Supplemental results and tasks passed');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
