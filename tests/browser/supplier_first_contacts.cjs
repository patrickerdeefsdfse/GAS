const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const origin = process.env.GPM_TEST_ORIGIN;
const sessions = JSON.parse(process.env.GPM_TEST_SESSIONS);
const words = {
  zh: {
    account: '账户信息', library: '均质库', tasks: '待办任务', section: '材料填报',
    close: '关闭', fill: /去填写/, confirm: '确认当前联系方式', save: '保存',
    name: '姓名', email: '邮箱', phone: '电话', menu: '功能菜单',
    released: '联系方式已确认，业务功能已解锁。',
    roles: ['环保负责人', '业务负责人', '环保部门负责人'],
  },
  en: {
    account: 'Account', library: 'Material Library', tasks: 'Pending Tasks', section: 'Materials',
    close: 'Close', fill: /(?:complete|enter|fill|add|edit).*contact/i,
    confirm: /confirm.*contact/i, save: 'Save',
    name: 'Name', email: 'Email', phone: /phone/i, menu: 'Menu',
    released: 'Contact details confirmed. Your workspace is unlocked.',
    roles: ['Environmental Contact', 'Business Contact', 'Environmental Department Lead'],
  },
};

function byButton(scope, name) {
  return scope.getByRole('button', { name, exact: typeof name === 'string' });
}

async function assertPage(page, name) {
  await page.locator('#content[data-page="' + name + '"]').waitFor();
  assert.equal(new URL(page.url()).searchParams.get('page') || '工作台', name);
}

async function checkEnglish(scope) {
  assert.doesNotMatch(await scope.innerText(), /[\u3400-\u9fff]/u);
}

async function navigate(page, label, text, mobile) {
  const sidebar = mobile ? page.locator('.mobile-menu-drawer[open]') : page.locator('aside');
  const menuLabel = new RegExp('^' + label + '(?:\\s|$)');
  if (mobile) {
    await byButton(page.locator('.mobile-menu'), text.menu).click();
    if (!(await byButton(sidebar, menuLabel).isVisible())) {
      await byButton(sidebar, text.section).click();
    }
  }
  await byButton(sidebar, menuLabel).click();
}

async function fillAndSave(page, text, index) {
  const editor = page.getByRole('dialog').filter({ has: page.getByLabel(text.email, { exact: true }) });
  await editor.getByLabel(text.name, { exact: true }).fill('QA Contact ' + index);
  const phone=editor.getByLabel(text.phone),email=editor.getByLabel(text.email,{exact:true});
  await email.fill('test..team@example.invalid');
  await phone.fill('123');
  await byButton(editor,text.save).click();
  await editor.locator('#contact-phone-error').waitFor();
  await editor.locator('#contact-email-error').waitFor();
  if(text===words.en)await checkEnglish(editor);
  await editor.getByLabel(text.email, { exact: true }).fill('responsible-' + index + '@example.invalid');
  await phone.fill(['13800000001','0755-12345678 转 123','+1 (415) 555-0139 ext. 123'][index]);
  assert.equal(await editor.locator('[aria-invalid=true]').count(),0);
  const saved = page.waitForResponse(response => response.url().endsWith('/api/supplier/role-contact'));
  await byButton(editor, text.save).click();
  assert.equal((await saved).status(), 200);
  await editor.waitFor({ state: 'hidden' });
}

async function scenario(browser, key, language, mobile) {
  const text = words[language];
  const context = await browser.newContext({ viewport: mobile ? { width: 360, height: 640 } : { width: 1440, height: 900 } });
  try {
    await context.addInitScript(lang => localStorage.setItem('env-workbench.supplier-language', lang), language);
    await context.addCookies([{ name: 'session', value: sessions[key], url: origin }]);
    const page = await context.newPage();
    page.setDefaultTimeout(6500);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(origin + (key === 'home' ? '/' : '/?page=' + encodeURIComponent('待办任务')));
    const guide = page.locator('#supplier-first-contact-guide');
    const confirm = page.locator('#first-contact-confirm');
    await guide.waitFor();
    await assertPage(page, '账户信息');
    if (!mobile) assert.equal(await page.locator('aside [aria-current="page"]').innerText(), text.account);
    if (language === 'en') await checkEnglish(guide);
    if (key === 'home') {
      assert(await confirm.isEnabled());
      assert.equal(await page.locator('dialog[open]').count(), 0);
      const editor=page.locator('.contact-editor');
      const fillContact=async(name,mail) => {
        await byButton(page,'新增联系人').click();
        await editor.getByLabel('姓名',{exact:true}).fill(name);
        await editor.getByLabel('电话',{exact:true}).fill('13800000001');
        await editor.getByLabel('邮箱',{exact:true}).fill(mail);
        await editor.getByLabel('职务',{exact:true}).fill('环保业务');
        const box=await editor.locator('.contact-mail-check input').boundingBox();
        assert(box.width<50);
      };
      const saveContact=async() => {
        const save=page.waitForResponse(r=>r.url().endsWith('/api/action/contact'));
        await byButton(editor,'保存').click();
        assert.equal((await save).status(),200);
        await editor.waitFor({state:'hidden'});
      };
      await fillContact('联系人甲','team@example.invalid');
      await saveContact();
      await fillContact('联系人乙','second@example.invalid');
      await saveContact();
      await byButton(page.locator('tr').filter({hasText:'联系人乙'}),'修改').click();
      await editor.getByLabel('邮箱',{exact:true}).fill('team@example.invalid');
      await editor.getByText(/多人可共用邮箱/).waitFor();
      await saveContact();
      await fillContact('联系人甲','TEAM@example.invalid');
      assert(await byButton(editor,'保存').isDisabled());
      await byButton(editor,'修改已有联系人').click();
      assert.equal(await editor.getByLabel('邮箱',{exact:true}).inputValue(),'team@example.invalid');
      await byButton(editor,'取消').click();
      const overview = await page.request.get(origin + '/api/overview?slim=1');
      assert((await overview.json()).announcements.some(note => note.unread));
      await confirm.click();
      await assertPage(page, '工作台');
      await page.waitForLoadState('networkidle');
      assert.equal(await page.locator('dialog[open]').count(), 0);
      await byButton(page, '查看未读公告').click();
      const announcement = page.getByRole('dialog', { name: '未读公告' });
      await announcement.waitFor();
      assert((await announcement.innerText()).includes('QA notice'));
      await byButton(announcement, '关闭公告并进入系统').click();
      assert.deepEqual(errors, []);
      return;
    }

    const missing = key === 'desktop' ? [0, 1, 2] : [2];
    assert(await confirm.isDisabled());
    await navigate(page, text.library, text, mobile);
    const modal = page.getByRole('dialog').filter({ has: byButton(page, text.fill) });
    await modal.waitFor();
    if (language === 'en') await checkEnglish(modal);
    for (const index of missing) assert((await modal.innerText()).includes(text.roles[index]));
    await page.keyboard.press('Escape');
    await modal.waitFor({ state: 'hidden' });
    await assertPage(page, '账户信息');
    await page.waitForFunction(() => document.activeElement?.id === 'supplier-first-contact-guide');
    await navigate(page, text.library, text, mobile);
    await modal.getByText(text.close, { exact: true }).click();
    await modal.waitFor({ state: 'hidden' });
    await assertPage(page, '账户信息');

    await navigate(page, text.library, text, mobile);
    await byButton(modal, text.fill).click();
    for (const [order, index] of missing.entries()) {
      if (order > 0) {
        const role = new RegExp(text.roles[index], 'i');
        await byButton(guide, role).click();
      }
      await fillAndSave(page, text, index);
      if (order < missing.length - 1) assert(await confirm.isDisabled());
    }
    await page.waitForFunction(() => document.activeElement?.id === 'first-contact-confirm');
    assert(await confirm.isEnabled());
    if (mobile) await page.waitForFunction(() => {
      const box = document.getElementById('first-contact-confirm').getBoundingClientRect();
      return box.top >= 0 && box.bottom <= window.innerHeight;
    });
    await navigate(page, text.library, text, mobile);
    const ready = page.getByRole('dialog').filter({ has: byButton(page, text.confirm) });
    await ready.waitFor();
    if (language === 'en') await checkEnglish(ready);
    const confirmPath = '**/api/supplier/contact-confirmation';
    await page.route(confirmPath, route => route.fulfill({
      status: 503, contentType: 'application/json', body: JSON.stringify({ error: '连接未完成，请检查网络后重试。' }),
    }), { times: 1 });
    await byButton(ready, text.confirm).click();
    await ready.getByRole('alert').waitFor();
    if (language === 'en') await checkEnglish(ready);
    await assertPage(page, '账户信息');
    const confirmed = page.waitForResponse(response => response.url().endsWith('/api/supplier/contact-confirmation'));
    await byButton(ready, text.confirm).click();
    assert.equal((await confirmed).status(), 200);
    await assertPage(page, '均质库');
    await page.getByRole('status').filter({ hasText: text.released }).waitFor();
    await page.waitForLoadState('networkidle');
    const nextMenu = mobile ? byButton(page.locator('.mobile-menu'), text.menu)
                            : byButton(page.locator('aside'), text.tasks);
    await nextMenu.click({ trial: true, timeout: 1500 });
    assert.equal(await guide.count(), 0);
    const result = await page.request.get(origin + '/api/overview?slim=1');
    assert.equal((await result.json()).contact_confirmation.first_required, false);
    await page.reload();
    await assertPage(page, '均质库');
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({
    headless: true, executablePath: process.env.GPM_BROWSER_EXECUTABLE || undefined,
  });
  try {
    for (const args of [['desktop', 'zh', false], ['mobile', 'en', true], ['home', 'zh', false]]) {
      await scenario(browser, ...args);
      console.log('PASS', args.join(' / '));
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
