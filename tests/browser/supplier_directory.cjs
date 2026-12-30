const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs');

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.GPM_BROWSER_EXECUTABLE});
  const base=process.env.TEST_URL;
  const errors=[];
  const expected={};
  try{
    for(const role of ['REVIEWER','READER']){
      const ctx=await browser.newContext({viewport:{width:1640,height:930},acceptDownloads:true});
      await ctx.addCookies([{name:'session',value:process.env[role],url:base}]);
      const page=await ctx.newPage();
      page.setDefaultTimeout(8000);
      page.on('pageerror',err=>errors.push(err.message));
      await page.goto(base+'?page='+encodeURIComponent('供应商管理'));
      const panel=page.locator('section.panel').filter({hasText:'供应商账号与主数据'}).first();
      const table=panel.locator('table.workbench-table').last();
      const button=panel.getByRole('button',{name:'导出供应商清单（Excel）'});
      await table.getByText('=2+2',{exact:true}).first().waitFor();
      if(role==='READER'){
        assert.equal(await page.locator('.onboarding-list').count(),0);
        assert.equal(await button.count(),0);
        const status=await page.evaluate(async()=>(await fetch('/api/admin/suppliers.xlsx',{
          method:'POST',body:'{}',headers:{'Content-Type':'application/json','X-Workbench':'1'}
        })).status);
        assert.equal(status,403);
        await ctx.close();
        continue;
      }
      const roster=page.locator('.onboarding-list');
      await roster.locator('summary').click();
      await roster.getByText('check@example.invalid',{exact:true}).waitFor();
      await roster.locator('td').filter({hasText:'厂商已停用'}).first().waitFor();
      await roster.locator('input[type=search]').fill('unknown');
      await roster.getByText('没有符合条件的厂商。').waitFor();
      await roster.locator('summary').click();
      const columns=async()=>table.locator('thead th:not(.sticky-actions)').evaluateAll(ths=>ths.map(th=>th.innerText.trim()));
      const rows=async()=>table.locator('tbody tr').evaluateAll(trs=>trs.map(tr=>
        [...tr.querySelectorAll('td:not(.sticky-actions) .table-value')].map(td=>td.innerText.trim())));
      const save=async(name,total)=>{
        const pending=page.waitForEvent('download');
        await button.click();
        const file=await pending;
        assert.equal(file.suggestedFilename(),'供应商清单.xlsx');
        await file.saveAs(name+'.xlsx');
        await panel.getByText('已导出 '+total+' 家供应商。',{exact:true}).waitFor();
      };
      await panel.getByText('导出全部匹配的 45 家供应商，包含其他页。').waitFor();
      expected.all=[await columns(),...await rows()];
      assert.equal(expected.all.length,21);
      for(const code of ['010021','010041']){
        await panel.getByRole('button',{name:'下一页'}).click();
        await table.getByText(code,{exact:true}).waitFor();
        expected.all.push(...await rows());
      }
      await save('all',45);
      const state=panel.getByRole('combobox',{name:'供应商状态'});
      await state.selectOption('0');
      await panel.getByText('导出全部匹配的 1 家供应商，包含其他页。').waitFor();
      await table.getByText('010008',{exact:true}).waitFor();
      assert.equal(await table.getByRole('button',{name:/开通账号|编辑账号/}).count(),0);
      expected.inactive=[await columns(),...await rows()];
      await save('inactive',1);
      await state.selectOption('');
      const search=panel.getByLabel('搜索厂商代码、账号或名称');
      await search.fill('530014');
      const gaps=panel.locator('.supplier-gaps');
      await gaps.getByText('模拟缺档厂商',{exact:true}).waitFor();
      assert.equal(await gaps.getByRole('button',{name:'开通账号'}).count(),0);
      await search.fill('模拟缺档厂商');
      await gaps.getByText('530014',{exact:true}).waitFor();
      await search.fill('');
      await panel.getByText('导出全部匹配的 45 家供应商，包含其他页。').waitFor();
      assert.ok(expected.all.some(row=>row[0]==='010001'));
      await panel.getByLabel('按联系人筛选供应商').fill('小李');
      await panel.getByLabel('搜索厂商代码、账号或名称').fill('体验电子');
      await state.selectOption('1');
      await panel.getByLabel('账号状态').selectOption('enabled');
      await panel.getByLabel('账号活跃度').selectOption('pending_activation');
      await panel.getByText('导出全部匹配的 16 家供应商，包含其他页。').waitFor();
      await table.locator('th .filter-trigger').first().click();
      const input=page.locator('.column-search-popup[open] input');
      await input.fill('01001');
      await input.press('Enter');
      await panel.getByText('导出全部匹配的 5 家供应商，包含其他页。').waitFor();
      expected.filtered=[await columns(),...await rows()];
      assert.deepEqual(expected.filtered.slice(1).map(r=>r[0]),['010010','010012','010014','010016','010018']);
      await save('filtered',5);
      await panel.getByLabel('搜索厂商代码、账号或名称').fill('不存在的供应商');
      await panel.getByText('导出全部匹配的 0 家供应商，包含其他页。').waitFor();
      assert(await button.isDisabled());
      await ctx.close();
    }
    assert.deepEqual(errors,[]);
    fs.writeFileSync('expected.json',JSON.stringify(expected));
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
