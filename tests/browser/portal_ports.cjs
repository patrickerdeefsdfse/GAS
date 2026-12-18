// Exercise the bundled login screen with synthetic HTTP responses and networking disabled.
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const files=buildSync({entryPoints:[path.resolve(__dirname,'../../frontend/src/main.jsx')],bundle:true,write:false,
  outfile:'app.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;

async function checkEntry(browser,port,portal){
  const page=await browser.newPage({viewport:{width:1280,height:820},locale:'zh-CN'});
  try{
    const origin='http://127.0.0.1:'+port,errors=[],requests=[];
    page.setDefaultTimeout(5000);
    page.on('pageerror',error=>errors.push(error.message));
    await page.context().setOffline(true);
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url());
      if(req.method()==='GET'&&url.origin===origin){
        if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><div id="root"></div>'});
        requests.push(url.pathname+url.search);
        if(url.pathname==='/api/auth/options')return route.fulfill({json:{mode:'iam_supplier',portal_mode:portal,
          iam_configured:portal!=='supplier',supplier_verification_mail_configured:portal!=='employee'}});
        if(url.pathname==='/api/overview')return route.fulfill({status:401,json:{error:'请登录'}});
      }
      errors.push(req.method()+' '+url.pathname);
      return route.abort();
    });
    await page.goto(origin+'/');
    await page.addStyleTag({content:files.find(f=>f.path.endsWith('.css')).text});
    await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
    const login=page.locator('#login');
    await login.locator('.signin-options').waitFor();
    assert.deepEqual(requests,['/api/auth/options','/api/overview?slim=1']);
    const hasIAM=portal!=='supplier',hasSupplier=portal!=='employee';
    const button=name=>login.getByRole('button',{name,exact:true});
    async function checkViews(en){
      const iam=login.getByRole('link',{name:en?'Sign in with IAM':'IAM 登录',exact:true});
      assert.equal(await login.locator('.login-entry').count(),portal?1:2);
      assert.equal(await iam.count(),Number(hasIAM));
      assert.equal(await login.locator('a[href="/api/iam/login"]').count(),Number(hasIAM));
      assert.equal(await login.locator('#loginForm').count(),Number(hasSupplier));
      assert.equal(await login.locator('input[name="password"]').count(),Number(hasSupplier));
      assert.equal(await button(en?'Supplier sign-in':'供应商登录').count(),Number(hasSupplier));
      if(hasIAM)assert.equal(await iam.getAttribute('href'),'/api/iam/login');
      if(hasSupplier)assert.ok(await login.locator('input[name="name"]').isVisible());
      if(!hasSupplier){
        const supplier=login.getByRole('link',{name:en?'Supplier sign-in':'供应商登录',exact:true});
        assert.equal(await supplier.getAttribute('href'),'https://gpm.megmeet.com:7442/');
        assert.ok((await supplier.getAttribute('rel')).split(/\s+/).includes('noreferrer'));
      }
      const mark=login.locator('h1 .brand-mark');
      assert.equal(await mark.innerText(),'GPM');
      assert.equal(await mark.locator('i,svg,img').count(),0);
      const style=await mark.evaluate(el=>{
        const css=getComputedStyle(el);
        return {ink:css.color,fill:css.backgroundImage+' '+css.backgroundColor,fits:el.scrollWidth<=el.clientWidth};
      });
      assert.equal(style.ink,'rgb(255, 255, 255)');
      assert.match(style.fill,/rgb\(12, 173, 171\)|rgb\(9, 144, 142\)/);
      assert.ok(style.fits);
    }
    await checkViews(false);
    for(const name of ['首次激活','忘记密码'])assert.equal(await button(name).count(),Number(hasSupplier));
    await page.setViewportSize({width:360,height:760});
    await button('English').click();
    await button('中文').waitFor();
    await checkViews(true);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'horizontal overflow at '+port);
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
}

async function checkInvitation(browser){
  const page=await browser.newPage({offline:true});
  try{
    const origin='http://127.0.0.1:7443',supplier='https://gpm.megmeet.com:7442';
    const requests=[],errors=[],challenge='X'.repeat(32),token='Z'.repeat(43);
    const valid=new URLSearchParams({account:'QA+Vendor',purpose:'activate',challenge,link_token:token});
    page.setDefaultTimeout(5000);
    page.on('pageerror',err=>errors.push(err.message));
    await page.route('**/*',route=>{
      const req=route.request(),u=new URL(req.url());
      requests.push([req.url(),req.headers().referer||'',req.postData()]);
      if(req.method()==='GET'&&[origin,supplier].includes(u.origin)){
        if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:'<meta charset="utf-8"><div id="root"></div>'});
        if(u.pathname==='/api/auth/options')return route.fulfill({json:{mode:'iam_supplier',portal_mode:u.origin===supplier?'supplier':'employee',iam_configured:true}});
        if(u.pathname==='/api/overview')return route.fulfill({status:401,json:{error:'请登录'}});
      }
      errors.push(u.pathname);return route.abort();
    });
    async function mount(){
      await page.addScriptTag({content:files.find(f=>f.path.endsWith('.js')).text});
      await page.locator('.signin-options').waitFor();
    }
    for(const invalid of [valid+'&account=OTHER',valid+'&code=123456',String(valid).replace(challenge,'bad')]){
      await page.goto(origin+'/?replace='+requests.length+'#'+invalid);await mount();
      assert.equal(await page.getByText('转到供应商入口继续设密').count(),0);
      assert.equal(new URL(page.url()).hash,'');
    }
    await page.goto(origin+'/?page=Other#'+valid+'&next=https://example.invalid/&unknown=discard');
    await mount();
    const proceed=page.getByRole('button',{name:'转到供应商入口继续设密'});
    await proceed.waitFor();
    assert.ok(!page.url().includes(token)&&!(await page.content()).includes(token));
    assert.ok(!await page.evaluate(secret=>[localStorage,sessionStorage].some(s=>JSON.stringify(s).includes(secret)),token));
    await page.getByRole('button',{name:'English'}).click();
    await page.getByText(/This is the employee sign-in page/).waitFor();
    await page.getByRole('button',{name:'Continue to set your supplier password'}).click();
    await page.waitForURL(url=>url.origin===supplier);
    const target=new URL(page.url());
    assert.equal(target.pathname,'/');assert.equal(target.search,'');
    assert.deepEqual(Object.fromEntries(new URLSearchParams(target.hash.slice(1))),Object.fromEntries(valid));
    await mount();
    assert.equal(new URL(page.url()).hash,'');
    assert.equal(await page.locator('input[readonly]').inputValue(),'QA+Vendor');
    assert.equal(await page.locator('input[name="code"]').count(),0);
    assert.equal(await page.locator('input[name="confirmPassword"]').count(),1);
    assert.ok(!JSON.stringify(requests).includes(token));
    assert.deepEqual(errors,[]);
  }finally{await page.close();}
}

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    await checkEntry(browser,7443,'employee');
    await checkEntry(browser,7442,'supplier');
    await checkEntry(browser,8000);
    await checkInvitation(browser);
    console.log('Employee, supplier and combined sign-in screens, GPM branding and slim overview passed');
  }finally{await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
