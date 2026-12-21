// Exercise the dashboard and library together with synthetic reports. No real supplier or server.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({entryPoints:[path.resolve(__dirname,'../../frontend/src/main.jsx')],bundle:true,write:false,
  outfile:'app.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
const supplier='QA-S1',today='2026-01-31';
const materials=[
  {id:'MAT-EXPIRED',rohs_expires:'2026-01-30'},
  {id:'MAT-SOON',msds_expires:'2026-02-28'},
  {id:'MAT-DRAFT',state:'DRAFT',revision:2,library_status:'PENDING_UPDATE'},
  {id:'MAT-REVISION',state:'REVIEW',revision:2,rohs_expires:today,rohs_expiry_revision:1},
  {id:'MAT-REMINDER',report_updates_due:['RoHS','MSDS'],report_status:'有效'},
  {id:'MAT-VALID',rohs_expires:'2026-03-01'},
  {id:'MAT-FIRST',state:'DRAFT',rohs_expires:'2026-01-15'},
  {id:'MAT-OTHER',supplier:'QA-S2',library_status:'EXPIRED'},
].map(m=>({supplier,state:'PUBLISHED',revision:1,linked_items:[],...m,name:m.id}));

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:900}}),errors=[];
    page.setDefaultTimeout(5000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const request=route.request(),url=new URL(request.url());
      if(request.method()==='GET'&&url.origin==='http://test.invalid'){
        if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
        if(url.pathname==='/api/auth/options')return route.fulfill({json:{mode:'iam_supplier',portal_mode:'supplier'}});
        if(url.pathname==='/api/overview')return route.fulfill({json:{
          user:{role:'supplier',supplier,name:supplier},today,materials,tasks:[],contacts:[],announcements:[]
        }});
        if(url.pathname==='/api/supplier/guide')return route.fulfill({json:{seen:true}});
        if(url.pathname==='/api/pcn')return route.fulfill({json:{types:[],records:[]}});
      }
      errors.push(url.pathname);return route.abort();
    });
    async function load(url){
      await page.goto(url);
      await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
      await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    }
    const metric=page.locator('.supplier-metric').filter({hasText:/均质库报告待更新|Material Library Reports to Update/});
    const toolbar=page.locator('.supplier-portal .search-toolbar').first();
    const dropdown=toolbar.locator('select').first();
    const params=()=>new URL(page.url()).searchParams;
    async function checkRows(indices){
      const ids=page.locator('.supplier-portal table').first().locator('tbody tr td:nth-child(2) .table-value');
      await ids.first().waitFor();
      assert.deepEqual((await ids.allTextContents()).map(v=>v.trim()),indices.map(i=>materials[i].id));
    }
    async function checkDue(){
      assert.equal(await dropdown.inputValue(),'待更新');
      assert.equal(params().get('reportUpdates'),'1');
      await checkRows([0,1,2,3,4]);
    }
    await load('http://test.invalid/');
    assert.equal(await metric.locator('strong').innerText(),'5');
    await metric.click();
    await checkDue();
    await page.goBack();await metric.waitFor();
    assert.equal(params().has('reportUpdates'),false);
    await page.goForward();await checkDue();
    await load(page.url());await checkDue();
    await page.locator('.workspace-header .supplier-language-switch').click();
    await page.getByRole('combobox',{name:'Report Status',exact:true}).waitFor();
    assert.equal(await dropdown.locator('option:checked').innerText(),'Update Needed');
    await checkDue();
    await toolbar.locator('select').nth(1).selectOption('草稿');
    await checkRows([2]);
    await toolbar.getByRole('button',{name:'Clear Filters'}).click();
    assert.equal(params().has('reportUpdates'),false);
    await checkRows([0,1,2,3,4,5,6]);
    await dropdown.selectOption('已过期');await checkRows([0,6]);
    await dropdown.selectOption('即将过期');await checkRows([1,3]);
    await dropdown.selectOption('待更新');await checkDue();
    await page.locator('aside .home-link').click();await metric.waitFor();
    assert.equal(params().has('reportUpdates'),false);
    await page.locator('aside').getByRole('button',{name:'Material Library',exact:true}).click();
    assert.equal(await dropdown.inputValue(),'');
    await checkRows([0,1,2,3,4,5,6]);
    assert.deepEqual(errors,[]);
    console.log('Passed supplier report-update scope, navigation, reset and language checks');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
