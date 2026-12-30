// Real viewer entry in an offline browser, with a synthetic response for every URL.
const assert=require('node:assert/strict');
const path=require('node:path');
const {buildSync}=require('../../frontend/node_modules/esbuild');
const {chromium}=require('playwright');
const files=buildSync({entryPoints:[path.resolve(__dirname,'../../frontend/src/main.jsx')],bundle:true,
  write:false,format:'esm',outfile:'entry.js',define:{'process.env.NODE_ENV':'"production"'}}).outputFiles;
const asset=ext=>files.find(file=>file.path.endsWith(ext)).text;
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64');
const report='/api/evidence/269',sha='a'.repeat(64);
const origin='https://offline.invalid';
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.GPM_BROWSER_CHANNEL||undefined});
  try{
    const page=await browser.newPage({viewport:{width:1152,height:810}});
    await page.context().setOffline(true);
    page.setDefaultTimeout(6000);
    const errors=[],rendered=[],unexpected=[];
    let failPage=false,deny=false;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{
      const r=route.request(),url=new URL(r.url()),query=url.searchParams;
      if(url.origin===origin&&r.method()==='GET'){
        if(url.pathname==='/entry.js')return route.fulfill({contentType:'text/javascript',body:asset('.js')});
        if(url.pathname==='/entry.css')return route.fulfill({contentType:'text/css',body:asset('.css')});
        if(url.pathname===report){
          if(query.get('inline')==='1'&&r.isNavigationRequest()){
            return route.fulfill({contentType:'text/html',headers:{'Content-Security-Policy':"default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"},
              body:'<link rel="stylesheet" href="/entry.css"><div id="root"></div><script type="module" src="/entry.js"></script>'});
          }
          if(query.get('preview')==='info'){
            if(deny)return route.fulfill({status:400,json:{error:'材料不存在或无权限'}});
            return route.fulfill({json:{pages:13,sha,filename:'RoHS (test).pdf'}});
          }
          if(query.get('preview')==='page'&&query.get('sha')===sha){
            rendered.push(Number(query.get('page')));
            if(failPage)return route.fulfill({status:400,json:{error:'原件权限不允许'}});
            return route.fulfill({contentType:'image/png',body:png});
          }
        }
      }
      unexpected.push(url.pathname);
      return route.abort();
    });
    await page.goto(origin+report+'?inline=1#page=2');
    const button=name=>page.getByRole('button',{name,exact:true});
    const visible=async n=>{
      await page.getByRole('img',{name:'第 '+n+' 页，共 13 页'}).waitFor({state:'visible'});
      await page.locator('[role=status]').waitFor({state:'detached'});
      assert.equal(await page.locator('img').evaluate(img=>img.naturalWidth),1);
    };
    await visible(2);
    assert.deepEqual(rendered,[2]);
    assert.equal(await page.getByText('下载原件').getAttribute('href'),report+'?sha='+sha);
    assert.equal(await page.getByText('用浏览器打开 PDF').getAttribute('href'),report+'?inline=1&native=1&sha='+sha+'#page=2');
    await button('上一页').click();
    await visible(1);
    assert(await button('上一页').isDisabled());
    await page.getByLabel('页码').fill('13');
    await button('跳转').click();
    await visible(13);
    assert(await button('下一页').isDisabled());
    assert(page.url().endsWith('#page=13'));
    await button('放大').click();
    assert(await page.locator('.evidence-sheet').evaluate(el=>el.scrollWidth>el.clientWidth));
    failPage=true;
    await button('上一页').click();
    await page.getByRole('alert').waitFor();
    assert.equal(await page.locator('img').count(),0);
    failPage=false;
    await button('重试').click();
    await visible(12);
    assert.deepEqual(rendered,[2,1,13,12,12]);
    deny=true;
    await page.reload();
    await page.getByText('材料不存在或无权限',{exact:false}).waitFor();
    assert.equal(await page.locator('img').count(),0);
    deny=false;
    await page.evaluate(()=>localStorage.setItem('env-workbench.supplier-language','en'));
    await page.setViewportSize({width:375,height:812});
    await page.reload();
    await page.getByRole('img',{name:'Page 12 of 13'}).waitFor();
    assert(await page.getByText('Download original').isVisible());
    assert(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);
    assert.deepEqual(unexpected,[]);
    console.log('PASS evidence viewer: direct link, CSP, page controls, original links, retry, access, mobile English');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
