// Offline MSDS date and composition handling. No network, real PDFs, profiles or credentials.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');

const contents=`
import React from 'react';
import {createRoot} from 'react-dom/client';
import {Context} from './ui';
import {SupplierLanguage} from './SupplierLanguage';
import MaterialPacket from './MaterialPacket';
const root=createRoot(document.getElementById('root'));
const data={user:{role:'supplier',supplier:'S101',name:'fixture'},today:'2026-12-17',chemicals:[],tasks:[],materials:[]};
let n=0;
window.show=(language,detail)=>root.render(
  <Context.Provider key={++n} value={{data,refresh:async()=>{},open:()=>{}}}>
    <SupplierLanguage.Provider value={language}><MaterialPacket detail={detail}/></SupplierLanguage.Provider>
  </Context.Provider>);
`;

(async()=>{
  const bundle=buildSync({stdin:{contents,resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx'},
    bundle:true,platform:'browser',write:false,outfile:'offline.js',define:{'process.env.NODE_ENV':'"production"'}});
  const browser=await chromium.launch({channel:process.env.GPM_BROWSER_CHANNEL||undefined,headless:true});
  try {
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors=[];
    page.on('pageerror',error=>{errors.push(error.message);console.error(error);});
    const issued={page:1,label:'Effective Date',value:'2024-02-29'};
    const date_candidate={page:5,label:'Revision date',value:'2024-05-10'};
    const composition=[['7440-50-8','70.000%'],['7440-22-4','0.500%'],['7440-31-5','10% - 30%']]
      .map(([cas,content])=>({cas,content,name:cas,page:2,mass_basis:false,issues:['原件含量基准待核对']}));
    const bare=[['7440-21-3','92.47'],['7440-42-8','0.07'],['7440-57-5','6.11'],['7429-90-5','0.62'],['7723-14-0','0.0049']]
      .map(([cas,content])=>({cas,content,name:cas,page:2,mass_basis:false,issues:['原件含量基准待核对']}));
    const source_sha='a'.repeat(64);
    let modelReads=0,added=false;
    await page.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(url.pathname==='/api/material-policy')return route.fulfill({json:{clauses:[]}});
      if(url.pathname==='/api/chemicals' && route.request().method()==='GET' && url.searchParams.get('resolve')==='1'){
        const cas=url.searchParams.get('q');
        if(cas==='30231-49-3')return route.fulfill({json:added?{
          chemicals:[{cas,name:'Synthetic polymer',name_en:'Synthetic polymer',name_zh:'测试共聚物'}],exact_cas:[cas]}:
          {chemicals:[],exact_cas:[],missing_cas:true}});
        const found=[...bare,...composition].filter(row=>row.cas===cas);
        if(found.length===1)return route.fulfill({json:{chemicals:found,exact_cas:[cas]}});
      }
      if(url.pathname==='/api/supplier/report-draft'){
        if(url.searchParams.get('filename')==='bare.pdf'){
          if(!route.request().postDataBuffer()?.includes('vision_auto'))
            return route.fulfill({json:{source_sha,records:[],vision:{auto_available:true,auto_approved:true,token:'fixture'}}});
          const records=bare.map(r=>({...r,name:r.name+'-read-'+(modelReads+1)}));
          modelReads++;
          return route.fulfill({json:{source_sha,records,chemicals:bare,fields:{issued},model_status:'EXTRACTED'}});
        }
        if(!url.searchParams.has('filename')&&route.request().postDataJSON()?.draft_sha===source_sha)
          return route.fulfill({json:{source_sha,records:bare,chemicals:bare,fields:{issued}}});
        if(url.searchParams.get('filename')==='components.pdf')
          return route.fulfill({json:{source_sha:'test',records:composition,chemicals:composition,fields:{issued}}});
        const revision=url.searchParams.get('filename')==='revision.pdf';
        return route.fulfill({json:{source_sha:'test',records:[],fields:revision?{date_candidate}:{issued}}});
      }
      errors.push(url.pathname);
      return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addScriptTag({content:bundle.outputFiles.find(file=>file.path.endsWith('.js')).text});
    const date=page.locator('[data-entry="MSDS-issued"]'),expiry=page.locator('[data-entry="MSDS-expires"]');
    const upload=name=>page.locator('[data-entry="MSDS-file"]').setInputFiles({name,mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n')});
    const show=async(lang,detail={})=>{
      const before=await page.locator('[data-entry="MSDS-issued"]').elementHandles();
      await page.evaluate(([lang,detail])=>window.show(lang,detail),[lang,detail]);
      if(before.length)await before[0].waitForElementState('hidden');
      await date.waitFor();
    };
    for(const lang of ['zh','en']){
      await show(lang);
      await upload('first.pdf');
      await page.getByText(/2024-02-29/).first().waitFor();
      assert.equal(await date.inputValue(),'2024-02-29');
      assert.equal(await expiry.inputValue(),'2029-02-28');
      await show(lang);
      modelReads=0;
      await upload('bare.pdf');
      const grid=page.locator('.component-grid');
      const amounts=()=>grid.locator('[data-entry^="percent-"]').evaluateAll(inputs=>inputs.map(input=>input.value));
      await grid.getByText(/7723-14-0-read-1/).waitFor();
      assert.deepEqual(await amounts(),bare.map(r=>r.content));
      assert.match(await page.locator('[data-entry="total"]').innerText(),/99\.2749%/);
      await grid.locator('[data-entry="percent-0"]').fill('92.4');
      await grid.locator('[data-entry="percent-1"]').fill('');
      await page.getByRole('button',{name:lang==='en'?'Read report again':'重新识别报告'}).click();
      await grid.getByText(/7723-14-0-read-2/).waitFor();
      assert.deepEqual(await amounts(),['92.4','','6.11','0.62','0.0049']);
      // Old drafts retained the source readings below blank inputs. Only restore automatic rows.
      await show(lang,{material:{id:'M-02',state:'DRAFT',revision:1},
        draft_fields:{components:bare.map(({cas,content},i)=>({cas,original_content:content,original_sha:source_sha,
          from_draft:i>1,percent:i===0?'92.4':''}))},draft_files:{MSDS:{sha:source_sha,filename:'bare.pdf'}}});
      await page.getByText(/2024-02-29/).first().waitFor();
      assert.deepEqual(await amounts(),['92.4','','6.11','0.62','0.0049']);
      await show(lang);
      await upload('components.pdf');
      const percent=i=>page.locator('[data-entry="percent-'+i+'"]');
      await percent(2).waitFor();
      assert.equal(await percent(0).inputValue(),'70.000');
      assert.equal(await percent(1).inputValue(),'0.500');
      assert.equal(await percent(2).inputValue(),'');
      await percent(0).fill('65.5');
      await percent(1).fill('');
      await upload('components.pdf');
      await page.locator('.component-grid').getByText(/10% - 30%/).waitFor();
      assert.equal(await percent(0).inputValue(),'65.5');
      assert.equal(await percent(1).inputValue(),'');
      assert.equal(await percent(2).inputValue(),'');
      await upload('revision.pdf');
      const confirm=page.getByRole('button',{name:lang==='en'?'Confirm as effective date':'确认用作生效日期'});
      await confirm.waitFor();
      assert.equal(await date.inputValue(),'');
      await confirm.click();
      assert.equal(await date.inputValue(),'2024-05-10');
      assert.equal(await expiry.inputValue(),'2029-05-10');
      assert.equal(await confirm.count(),0);
      await show(lang);
      await date.fill('2023-02-03');
      await expiry.fill('2027-10-01');
      await upload('manual.pdf');
      await page.getByText(/2024-02-29/).first().waitFor();
      assert.equal(await date.inputValue(),'2023-02-03');
      assert.equal(await expiry.inputValue(),'2027-10-01');
      await show(lang);
      await upload('components.pdf');
      const number=page.locator('[data-entry="cas-1"]');
      await percent(1).fill('0.35');
      added=false;
      await number.fill('30231-49-3');
      await page.getByText(lang==='en'?/not in the library/:/暂未收录该 CAS/).waitFor();
      added=true;
      await number.press('Enter');
      await page.locator('.component-grid').getByText('Synthetic polymer',{exact:true}).first().waitFor();
      assert.equal(await percent(1).inputValue(),'0.35');
      assert.equal(await number.inputValue(),'30231-49-3');
      await show(lang,{material:{id:'M-01',state:'DRAFT',revision:2},draft_fields:{reports:{MSDS:{issued:'',expires:''}}},
        draft_files:{MSDS:{sha:'test',filename:'saved.pdf'}}});
      await page.getByText(/2024-02-29/).first().waitFor();
      assert.equal(await date.inputValue(),'2024-02-29');
      assert.equal(await expiry.inputValue(),'2029-02-28');
    }
    assert.deepEqual(errors,[]);
    console.log('MSDS date and composition tests passed (Chinese and English)');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
