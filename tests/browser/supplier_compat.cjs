// Run against the actual, locally built entry point (including its lazy chunks).
// No credentials, server, real supplier data or network access are used.
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium}=require('playwright');
const assets=process.env.TEST_ASSETS?path.resolve(process.env.TEST_ASSETS):path.resolve(__dirname,'../../static');
const origin='https://supplier.invalid';
const supplier='S-SYNTHETIC';
const flow='PN-202612300001';
const overview={
  user:{name:supplier,role:'supplier',supplier},today:'2026-12-30',
  tasks:[{id:1,flow_no:flow,item:'R-EXAMPLE',kind:'首次认证',supplier,state:'OPEN',
    issued:'2026-12-30',due:'2027-01-14',description:'测试物料'}],
  materials:[],contacts:[],suppliers:[{code:supplier,name:'测试供应商'}],announcements:[],
  contact_confirmation:{first_required:false}
};

async function check(browser,legacy){
  const context=await browser.newContext({offline:true,serviceWorkers:'block'});
  try{
    const errors=[];
    if(legacy)await context.addInitScript(()=>{
      // Chromium 86 lacks these built-ins. Omit them before the first application module.
      delete Object.hasOwn;
      delete Array.prototype.at;
      delete String.prototype.at;
      delete Array.prototype.findLast;
      delete Array.prototype.findLastIndex;
      delete window.structuredClone;
      delete Crypto.prototype.randomUUID;
    });
    await context.route('**/*',route=>{
      const request=route.request(),url=new URL(request.url()),p=url.pathname;
      if(url.origin===origin&&request.method()==='GET'){
        if(p==='/')return route.fulfill({path:path.join(assets,'index.html')});
        if(/^\/assets\/(?:bundle\/)?[\w.-]+\.(?:js|css|ico|svg|png|woff2)$/.test(p))
          return route.fulfill({path:path.join(assets,p.slice('/assets/'.length))});
        if(p==='/api/auth/options')return route.fulfill({json:{mode:'iam_supplier',portal_mode:'supplier'}});
        if(p==='/api/overview')return route.fulfill({json:overview});
        if(p==='/api/supplier/guide')return route.fulfill({json:{seen:true}});
        if(p==='/api/supplier/login-devices'||p==='/api/pcn')return route.fulfill({json:{records:[]}});
      }
      errors.push('Unexpected request: '+request.method()+' '+p);
      return route.abort();
    });
    const page=await context.newPage();
    page.setDefaultTimeout(5000);
    page.on('pageerror',err=>errors.push(err.stack||err.message));
    page.on('console',msg=>{if(msg.type()==='error')errors.push(msg.text());});
    for(const name of ['待办任务','流程查询']){
      await page.goto(origin+'/?page='+encodeURIComponent(name));
      await page.waitForFunction(()=>document.querySelector('#content table, #content [role="alert"]'))
        .catch(error=>{throw new Error(name+' failed to render: '+(errors.join('\n')||error.message));});
      const content=page.locator('#content');
      assert.deepEqual(errors,[],name+' '+errors.join('\n'));
      assert.doesNotMatch(await content.innerText(),/页面加载失败|could not be loaded/);
      await content.locator('table').getByText(flow,{exact:true}).first().waitFor();
      await page.getByRole('button',{name:'English',exact:true}).click();
      await page.locator('html[lang="en"]').waitFor({state:'attached'});
      await content.locator('table').getByText(flow,{exact:true}).first().waitFor();
      await page.getByRole('button',{name:'中文',exact:true}).click();
      await page.locator('html[lang="zh-CN"]').waitFor({state:'attached'});
      assert.deepEqual(errors,[]);
    }
    await page.goto(origin+'/?page='+encodeURIComponent('账户信息'));
    await page.getByRole('button',{name:'新增联系人'}).click();
    const email=page.getByRole('dialog').getByLabel('邮箱',{exact:true});
    await email.fill('contact@example.com');
    await email.blur();
    assert.equal(await email.getAttribute('aria-invalid'),'false');
    assert.deepEqual(errors,[]);
    await page.goto(origin+'/?page='+encodeURIComponent('均质库'));
    await page.locator('#content .supplier-portal').waitFor();
    await page.getByRole('button',{name:'English',exact:true}).click();
    await page.locator('html[lang="en"]').waitFor({state:'attached'});
    await page.locator('#content .supplier-portal').waitFor();
    assert.deepEqual(errors,[]);
    console.log((legacy?'Chromium 86 API subset':'Modern Chromium')+' supplier tasks, contacts and material library passed');
  }finally{await context.close();}
}

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{await check(browser,false);await check(browser,true);}
  finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
