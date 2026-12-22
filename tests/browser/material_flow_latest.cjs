// Check the shared flow query in both portals using synthetic data only.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const files=buildSync({stdin:{resolveDir:path.resolve(__dirname,'../../frontend/src'),loader:'jsx',contents:`
  import React from 'react';
  import {createRoot} from 'react-dom/client';
  import {Context} from './ui';
  import TaskCenter from './TaskCenter';
  const root=createRoot(document.getElementById('root'));
  const vendor={supplier:'QA-1',supplier_name:'QA Supplier'};
  const previous=revision=>({revision,name:'Retired-'+revision,model:'M',items:[]});
  const entry=(id,state,revision,older)=>({...vendor,id,state,name:'Matched name',revision,published_flows:older.map(previous)});
  window.show=role=>{
    const data={user:{role,name:'QA',supplier:'QA-1'},today:'2026-12-17',
      tasks:[{...vendor,id:41,kind:'首次认证',state:'CLOSED'},{...vendor,id:42,kind:'环保调查',state:'CLOSED'}],
      materials:[{...entry('MAT-202612160004','PUBLISHED',2,[1]),approved_by:'automatic'},
        entry('MAT-REVIEW','REVIEW',11,[10,2,1]),
        {...entry('MAT-RETURN','DRAFT',3,[2,1]),returned:true,review_note:'Check sample'},
        entry('MAT-OTHER','PUBLISHED',1,[])]};
    root.render(<Context.Provider key={role} value={{data,open:(name,opt)=>window.detail=opt}}>
      <TaskCenter history/>
    </Context.Provider>);
  };
`},bundle:true,write:false,outfile:'test.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    for(const role of ['supplier','reviewer']){
      const page=await browser.newPage();
      page.setDefaultTimeout(4500);
      const errors=[];
      page.on('pageerror',error=>errors.push(error.message));
      await page.route('**/*',route=>route.request().url()==='http://127.0.0.1/'?
        route.fulfill({contentType:'text/html',body:'<div id="root"></div>'}):route.abort());
      await page.goto('http://127.0.0.1/');
      await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
      await page.evaluate(role=>window.show(role),role);
      const rows=page.locator('tbody tr');
      await rows.first().waitFor();
      const versions=async id=>rows.evaluateAll((rs,id)=>{
        const field=(row,key)=>row.cells[row.closest('table').querySelector('th[data-field="'+key+'"]').cellIndex]
          .querySelector('.table-value').textContent;
        return rs.filter(r=>field(r,'flow_id')===id).map(r=>[field(r,'status_name'),field(r,'revision')]);
      },id);
      assert.equal(await rows.count(),8);
      const channel=page.getByRole('combobox',{name:'审核方式',exact:true});
      if(role==='reviewer'){
        await channel.selectOption('AI 自动审核');
        await page.locator('.table-count').getByText('共 1 条',{exact:true}).waitFor();
        assert.equal(await rows.locator('.gpm-automatic-review').count(),1);
        await channel.selectOption('');
        await page.locator('.table-count').getByText('共 8 条',{exact:true}).waitFor();
      }else assert.equal(await channel.count(),0);
      assert.deepEqual(await versions('MAT-REVIEW'),[['待审核','11'],['通过','10']]);
      assert.deepEqual(await versions('MAT-RETURN'),[['驳回','3'],['通过','2']]);
      assert.deepEqual(await versions('MAT-OTHER'),[['通过','1']]);
      await rows.filter({hasText:'MAT-REVIEW'}).filter({hasText:'通过'}).getByText('查看流程').click();
      assert.equal(await page.evaluate(()=>window.detail.historyRevision),10);
      await page.getByRole('searchbox').fill('MAT-202612160004');
      await page.locator('.table-count').getByText('共 1 条',{exact:true}).waitFor();
      assert.deepEqual(await versions('MAT-202612160004'),[['通过','2']]);
      const downloaded=page.waitForEvent('download');
      await page.getByText('导出流程清单',{exact:true}).click();
      const stream=await (await downloaded).createReadStream();
      const csv=await require('node:stream/consumers').text(stream);
      assert.equal(csv.split('MAT-202612160004').length-1,1);
      assert.match(csv,/"2"/);
      assert.equal(csv.includes('AI 自动审核'),role==='reviewer');
      assert.deepEqual(errors,[]);
      await page.close();
    }
    console.log('Passed latest approved material flow query and export in both portals');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
