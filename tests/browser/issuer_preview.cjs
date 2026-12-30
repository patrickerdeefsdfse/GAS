// Exercise the actual label matching in Chromium. No network.
const {chromium}=require('playwright');
const {inspect}=require('../../deploy/issuer_viewer.cjs');
const assert=require('node:assert/strict');

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.GPM_BROWSER_EXECUTABLE});
  try{
    const context=await browser.newContext({serviceWorkers:'block',acceptDownloads:false});
    await context.route('**/*',r=>r.abort());
    const page=await context.newPage();
    const number='DEMO123456';
    const controls='<a id="download">报告下载/Download</a> <a id="preview">报告预览/Preview</a>';
    const html='<div>报告编号<br>Report No.</div><div>： '+number+'</div><div>报告状态<br>Report Status</div><div>：已完成<br>Done</div>'+controls;
    let clicks=[],state;
    await page.exposeFunction('selectButton',id=>{clicks.push(id);state.ready=true});
    async function read(content,expected){
      state={};
      clicks=[];
      await page.setContent(content);
      await page.evaluate(()=>document.onclick=e=>window.selectButton(e.target.id));
      assert.equal(await inspect(page,true,number,state),expected);
      assert.deepEqual(clicks,expected==='pdf'?['preview']:[]);
    }
    await read(html,'pdf');
    await read(html.replace('/Preview',' / Preview'),'pdf');
    await read(html.replace(number,'WRONG12345'),'number');
    await read(html.replace('已完成','签发中').replace('Done','Pending'),'pending');
    await read(html+controls,'no_preview');
    await read(html+'<div>验证码</div>','gate');
    await read(html.replace('id="preview"','download id="preview"'),'no_preview');
    console.log('CTI preview selection: 7 offline cases passed');
  }finally{await browser.close()}
})().catch(()=>{console.error('CTI preview regression failed');process.exitCode=1});
