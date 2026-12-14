// Run with Node and Playwright. Set GPM_BROWSER_EXECUTABLE to select an installed browser.
const fs = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright');

const folder = path.resolve(__dirname, '..', 'help_guides');
const documents = [
  ['employee', '员工操作手册', '麦格米特绿色产品GPM管理平台'],
  ['supplier', '供应商操作手册', '麦格米特绿色产品GPM管理平台'],
  ['supplier.en', 'Supplier Operations Manual', 'Megmeet Green Product (GPM) Management Platform'],
];

function escape(text) {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function html(text, title, platform, en) {
  const blocks = text.replace(/\r/g, '').trim().split(/\n\s*\n/);
  const body = [];
  for (const block of blocks) {
    const lines = block.split('\n');
    for (const line of lines) {
      if (!line || /^# |^(关键词[：:]|Keywords:)/.test(line)) continue;
      if (line.startsWith('## ')) body.push('<h2>'+escape(line.slice(3))+'</h2>');
      else body.push('<p>'+escape(line)+'</p>');
    }
  }
  return `<!doctype html><html lang="${en?'en':'zh-CN'}"><head><meta charset="utf-8">
    <title>${escape(title)}</title><style>
    @page{size:A4} *{box-sizing:border-box} html{-webkit-print-color-adjust:exact;print-color-adjust:exact}
    body{margin:0;color:#25342d;font:10.75pt/1.65 "Microsoft YaHei","Noto Sans CJK SC","Segoe UI",Arial,sans-serif}
    html[lang=en] body{font-family:"Segoe UI",Arial,sans-serif;line-height:1.48}
    header{border-bottom:2.5pt solid #29704b;padding:0 0 13pt;margin:0 0 13pt;color:#143f2d;break-inside:avoid}
    header .platform{font-size:10.5pt;letter-spacing:.25pt;font-weight:600}
    h1{margin:4pt 0 0;font-size:25pt;line-height:1.21;font-weight:700;letter-spacing:.2pt}
    h2{font-size:15pt;line-height:1.35;color:#174a33;margin:18pt 0 5pt;padding-bottom:3pt;
       border-bottom:.65pt solid #c6d7c7;break-after:avoid;break-inside:avoid}
    p{margin:0 0 6pt;widows:2;orphans:2;overflow-wrap:anywhere}
    </style></head><body><header><div class="platform">${escape(platform)}</div><h1>${escape(title)}</h1></header>
    ${body.join('\n')}</body></html>`;
}

(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.GPM_BROWSER_EXECUTABLE || undefined});
  try {
    for (const [stem, title, platform] of documents) {
      const source = await fs.readFile(path.join(folder, stem+'.md'), 'utf8');
      const page = await browser.newPage();
      await page.setContent(html(source, title, platform, stem.endsWith('.en')));
      await page.evaluate(() => document.fonts.ready);
      await page.pdf({
        path:path.join(folder,stem+'.pdf'), format:'A4', printBackground:true, displayHeaderFooter:true,
        margin:{top:'17mm',right:'18mm',bottom:'19mm',left:'18mm'}, headerTemplate:'<span></span>',
        footerTemplate:`<div style="width:100%;margin:0 18mm;border-top:1px solid #c6d7c7;padding-top:5px;
          color:#4e6157;font:9px 'Microsoft YaHei','Segoe UI',sans-serif;display:flex;justify-content:space-between">
          <span>${escape(platform)} · ${escape(title)}</span><span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>`,
        tagged:true, outline:true,
      });
      await page.close();
    }
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error.message);process.exitCode=1;});
