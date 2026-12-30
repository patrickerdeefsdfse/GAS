'use strict';
// One throwaway browser per QR. No network in the service's namespace.
// Even child frames and popups have to use the restricted parent transport.
const {chromium}=require('playwright-core');
const readline=require('node:readline');

const PREVIEW=/^\s*(?:报告预览(?:\s*[/／]\s*Preview)?|Preview)\s*$/i;
const gate=/验证码|人机验证|安全验证|防火墙|请先登录|captcha|verify you are human|access denied|sign in to continue/i;
// Viewers that paint pages without exposing an inline PDF. Compare only
// visible page contents, never consult the site's internal application data.
async function visiblePages(frame) {
  const pages=frame.locator('.page[data-page-number]');
  const count=await pages.count();
  if(!count||count>40||!await pages.first().isVisible())return null;
  const total=frame.locator('#numPages:visible');
  if(await total.count()!==1||Number((await total.innerText()).match(/\d+\D*$/)?.[0].match(/\d+/)?.[0])!==count)return null;
  const prints=[];
  for(let i=0;i<count;i++){
    const page=pages.nth(i);
    if(await page.getAttribute('data-page-number')!==String(i+1))return null;
    await page.scrollIntoViewIfNeeded({timeout:1000});
    await page.locator('.textLayer span').first().waitFor({state:'attached',timeout:1500});
    const print=await page.evaluate(async el=>{
      const canvas=el.querySelector('canvas'), text=el.querySelector('.textLayer')?.innerText?.replace(/\s/g,'');
      if(!text||!canvas||el.querySelectorAll('canvas').length!==1||canvas.width<620||
          canvas.height<620||Math.max(canvas.width,canvas.height)>2500||!canvas.getClientRects().length)return null;
      const hash=async bytes=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)))
        .map(c=>c.toString(16).padStart(2,'0')).join('');
      const data=canvas.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data;
      return [await hash(new TextEncoder().encode(text)),await hash(data),canvas.width,canvas.height];
    });
    if(!print)return null;
    prints.push(print);
  }
  return {result:'pages',prints};
}
async function inspect(page, isCTI, reportNo, state) {
  const text=await page.locator('body').innerText({timeout:2500});
  if(gate.test(text)||await page.locator('input[type=password]:visible').count())return 'gate';
  if(isCTI) {
    // The bilingual label is also present in the help paragraph. Click only
    // the exact visible control, never the adjacent Download link.
    const link=page.getByText(PREVIEW).filter({visible:true});
    try { await link.first().waitFor({state:'visible',timeout:5200}); }catch {}
    const body=await page.locator('body').innerText();
    if(gate.test(body))return 'gate';
    if(await link.count()!==1)return 'no_preview';
    const numbers=[...body.matchAll(/(?:报告编号|Report\s*No\.?)\s*(?:Report\s*No\.?)?[\s:：]*([A-Z0-9-]{8,48})\b/ig)];
    if(!numbers.length||numbers.some(m=>m[1].toUpperCase()!==reportNo.toUpperCase()))return 'number';
    if(!/已完成|\bDone\b/i.test(body))return 'pending';
    if(await link.evaluate(e=>!!e.closest('[download],form,[aria-disabled="true"]')))return 'no_preview';
    state.opening=true;
    await link.click({timeout:3000});
    state.clicked=true;
  }
  const end=Date.now()+15000;
  while(Date.now()<end) {
    if(state.denied)return 'gate';
    for(const p of page.context().pages()) {
      for(const f of p.frames()){
        try{
          if(gate.test((await f.locator('body').innerText({timeout:450})).slice(0,4000)))return 'gate';
          if(!state.ready&&(!isCTI||state.clicked)){
            const pages=await visiblePages(f);
            if(pages&&!state.denied)return pages;
          }
        } catch {}
      }
    }
    if(state.ready&&(!isCTI||state.clicked))return 'pdf';
    await new Promise(resolve=>setTimeout(resolve,220));
  }
  return 'no_pages';
}

async function run(lines,initial){
  const url=new URL(initial.url);
  const isCTI=url.hostname==='mycti.cti-cert.com';
  const browser=await chromium.launch({chromiumSandbox:true,executablePath:__dirname+'/chromium',
    args:['--disable-gpu','--disable-dev-shm-usage','--disable-background-networking'],timeout:6000});
  try{
    const context=await browser.newContext({acceptDownloads:false,serviceWorkers:'block',locale:'zh-CN',
      viewport:{width:1080,height:1320}});
    const state={clicked:false,ready:false,denied:false};
    let chain=Promise.resolve();
    await context.route('**/*',route=>{
      const request=route.request(), target=new URL(request.url());
      if(target.origin!==url.origin||target.username||target.password||
         request.method()!=='GET'||state.denied)
        return route.abort();
      const preview=!isCTI||state.opening===true;
      chain=chain.then(async()=>{
        const h=await request.allHeaders();
        process.stdout.write(JSON.stringify({url:request.url(),type:request.resourceType(),
          method:request.method(),preview,headers:
          Object.fromEntries(['content-type','cookie','accept','x-requested-with','referer','user-agent',
            'accept-language','sec-fetch-dest','sec-fetch-site','sec-fetch-mode']
            .filter(k=>h[k]).map(k=>[k,h[k]]))})+'\n');
        const line=await lines.next();
        if(line.done)throw new Error('closed');
        const msg=JSON.parse(line.value);
        if(msg.gate)state.denied=true;
        if(!msg.status)return route.abort();
        await route.fulfill({status:msg.status,headers:msg.headers,body:Buffer.from(msg.data,'base64')});
        if(msg.pdf&&preview)state.ready=true;
      }).catch(()=>route.abort().catch(()=>{}));
      return chain;
    });
    const page=await context.newPage();
    page.setDefaultTimeout(2400);
    try{
      await page.goto(initial.url,{waitUntil:'domcontentloaded',timeout:12500});
      return await inspect(page,isCTI,url.searchParams.get('reportno'),state);
    }catch{return state.denied?'gate':'incomplete'}
  }finally{await browser.close()}
}
if(require.main===module){
  (async()=>{
    const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity})[Symbol.asyncIterator]();
    const first=await lines.next();
    const result=await run(lines,JSON.parse(first.value));
    process.stdout.write(JSON.stringify(typeof result==='string'?{result}:result)+'\n',()=>process.exit(0));
  })().catch(()=>process.exit(1));
}
module.exports={inspect};
