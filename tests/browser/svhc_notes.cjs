// Offline, synthetic report data only. Exercise both portal languages and the actual packet payloads.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const source=String.raw`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import {SupplierLanguage} from './SupplierLanguage';
  import MaterialPacket from './MaterialPacket';
  import SupplementalResults,{SvhcReviewNotes} from './SupplementalResults';
  import {testItems} from './RohsForm';
  import './style.css';
  import './role-readability.css';
  const root=createRoot(document.getElementById('root'));
  const data={user:{role:'supplier',supplier:'QA',name:'test'},today:'2026-12-17',chemicals:[],tasks:[],materials:[]};
  let n=0;
  window.show=(language,saved,review)=>{
    const material={id:'QA-1',class:'塑胶',maker:'QA',name:'QA',model:'TEST',supplier:'QA',revision:1,state:'DRAFT'};
    const base={number:'QA',issued:'2026-12-11',expires:'2027-12-10',revision:1,sha:'a'.repeat(64),filename:'QA.pdf'};
    const test={...base,id:1,kind:'TEST',values_json:JSON.stringify(Object.fromEntries(testItems.map(([key])=>[key,'ND'])))};
    const msds={...base,id:2,kind:'MSDS'};
    const detail={material,reports:[test,msds],composition:[{cas:'/',other_name:'QA',remark:'QA',ppm:1000000,revision:1}],...saved};
    if(saved.reach)detail.reports.push({...base,id:3,kind:'REACH',...saved.reach});
    const view=review?<><SvhcReviewNotes report={review}/><SupplementalResults kind="REACH" values={review.values} notes={review.use_notes}/></>:
      <MaterialPacket detail={detail} initialReportKind="REACH"/>;
    root.render(<Context.Provider key={++n} value={{data,refresh:async()=>{},open:()=>{},alert:console.error}}>
      <SupplierLanguage.Provider value={language}>{view}</SupplierLanguage.Provider>
    </Context.Provider>);
  };
`;
(async()=>{
  const files=buildSync({stdin:{contents:source,resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx'},
    bundle:true,platform:'browser',write:false,outfile:'offline.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try {
    const page=await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors=[],packets=[];
    page.on('pageerror',e=>{errors.push(e.message);console.error(e);});
    const sha='b'.repeat(64);
    await page.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
      if(url.pathname==='/api/material-policy')return route.fulfill({json:{clauses:[]}});
      if(url.pathname==='/api/supplier/report-draft'){
        const records=url.searchParams.has('filename')?[{key:'SVHC-001',value:1000,page:1},{key:'SVHC-253',value:1000.1,page:2}]:[];
        return route.fulfill({json:{records,source_sha:sha,fields:{number:{value:'QA-REACH'},issued:{value:'2026-12-12'}}}});
      }
      if(url.pathname==='/api/material-intake/pdf')return route.fulfill({json:{id:'staged',sha}});
      if(url.pathname==='/api/action/material_packet'){
        packets.push(route.request().postDataJSON());
        return route.fulfill({json:{material:'QA-1'}});
      }
      errors.push(url.pathname);return route.abort();
    });
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const reach=page.locator('[id$="-report-REACH"]');
    const result=n=>reach.locator('[data-entry="REACH-result-SVHC-'+n+'"]');
    const note=n=>reach.locator('[data-entry="REACH-note-SVHC-'+n+'"]');
    const upload=()=>reach.locator('[data-entry="REACH-file"]').setInputFiles({
      name:'qa.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n')
    });
    const show=async(lang,saved={},review=null)=>{
      const old=await page.locator('.svhc-table').elementHandles();
      await page.evaluate(args=>window.show(...args),[lang,saved,review]);
      if(old.length)await old[0].waitForElementState('hidden');
      await page.locator('.svhc-table').waitFor();
    };
    const button=action=>page.locator('.packet-actions button[value="'+action+'"]');
    async function save(action){
      const sent=page.waitForResponse('**/api/action/material_packet');
      await button(action).click();
      try{await sent;}
      catch(err){throw new Error('Packet not sent: '+await page.locator('.material-checklist').innerText(),{cause:err});}
      return packets.at(-1);
    }
    const reason='Used as a plasticizer to meet the flexibility target.';
    for(const lang of ['zh','en']){
      const before=packets.length;
      await show(lang);
      assert.equal(await reach.locator('.svhc-table th').last().innerText(),lang==='en'?'Notes (use and reason)':'备注（用途及超出原因）');
      assert.equal(await page.locator('[id$="-report-HALOGEN"] .flexible-grid textarea').count(),0);
      await upload();
      const locate=reach.getByRole('button',{name:/定位待填备注|Go to missing notes/});
      await locate.waitFor();
      assert.equal(await result('001').inputValue(),'1000');
      assert.equal(await note('001').getAttribute('aria-required'),'false');
      await reach.locator('fieldset').last().locator('label input').fill('SVHC-001');
      await page.locator('.material-report-tabs button').first().click();
      await button('submit').click();
      const jump=page.locator('.material-checklist button').filter({hasText:/SVHC-253/});
      await jump.waitFor();
      assert.match(await jump.innerText(),lang==='en'?/specific use/:/具体用途/);
      assert.equal(packets.length,before);
      await jump.click();
      await note('253').waitFor();
      assert.equal(await note('253').evaluate(el=>document.activeElement===el),true);
      assert.equal(await result('253').inputValue(),'1000.1');
      assert.equal(await note('253').getAttribute('aria-required'),'true');
      await note('253').fill('N/A');
      assert.equal(await note('253').getAttribute('aria-invalid'),'true');
      const draft=await save('draft');
      assert.equal(draft.draft_fields.reports.REACH.use_notes['SVHC-253'],'N/A');
      const restored={draft_fields:draft.draft_fields,draft_files:{REACH:{filename:'qa.pdf',sha}}};
      await show(lang,restored);
      await locate.click();
      assert.equal(await note('253').inputValue(),'N/A');
      await note('253').fill(reason);
      await locate.waitFor({state:'hidden'});
      const sent=await save('submit');
      const report=sent.reports.find(r=>r.kind==='REACH');
      assert.deepEqual(report.use_notes,{'SVHC-253':reason});
      assert.equal(report.draft_source_sha,sha);
      assert.equal(report.values['SVHC-253'],'1000.1');
      await show(lang,{reach:{values_json:JSON.stringify(report.values),use_notes:report.use_notes}});
      await reach.locator('fieldset').last().locator('label input').fill('SVHC-253');
      assert.equal(await note('253').inputValue(),reason);
      await note('253').fill(reason+' Updated.');
      const corrected=await save('submit');
      assert.deepEqual(corrected.report_corrections,[{kind:'REACH',evidence_id:3,source_sha:'a'.repeat(64),use_notes:{'SVHC-253':reason+' Updated.'}}]);
      await show(lang,restored);
      await upload();
      await locate.click();
      assert.equal(await note('253').inputValue(),'');
      await note('253').fill(reason);
      const fresh=await save('submit');
      assert.deepEqual(fresh.reports.find(r=>r.kind==='REACH').use_notes,report.use_notes);
      await show(lang,{},report);
      assert.match(await page.locator('.svhc-review-notes').innerText(),/SVHC-253[\s\S]+1000\.1 ppm[\s\S]+plasticizer/);
      await page.getByRole('button',{name:'SVHC-253',exact:true}).click();
      assert.equal(await page.locator('.svhc-table [data-entry="REACH-note-SVHC-253"]').innerText(),reason);
    }
    assert.deepEqual(errors,[]);
    console.log('SVHC threshold, prefill, paging, draft, replacement, corrections, submission and read-only notes passed.');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
