const {chromium}=require('playwright');
const assert=require('node:assert/strict');

(async()=>{
  const base=process.env.TEST_URL,phase=process.env.PHASE;
  assert.equal(new URL(base).hostname,'127.0.0.1');
  assert(['grant','revoke','verify'].includes(phase));
  const browser=await chromium.launch({headless:true,executablePath:process.env.GPM_BROWSER_EXECUTABLE});
  const errors=[];
  const url=name=>base+'?page='+encodeURIComponent(name);
  const button=(scope,name)=>scope.getByRole('button',{name,exact:true});
  async function open(session,admin,pageName){
    const ctx=await browser.newContext({viewport:{width:1640,height:960}});
    await ctx.addCookies([{name:'session',value:session,url:base}]);
    const page=await ctx.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/*',route=>{
      const req=route.request(),target=new URL(req.url());
      if(target.origin!==new URL(base).origin)return route.abort();
      if(['/api/admin/supplier_account','/api/admin/supplier-invite'].includes(target.pathname)){
        errors.push('Unexpected supplier write: '+target.pathname);
        return route.abort();
      }
      return route.continue();
    });
    await page.goto(url(pageName));
    await page.locator('aside footer span').getByText(admin?'管理员':'普通员工',{exact:true}).waitFor();
    const sidebar=page.locator('aside nav.workbench-nav');
    for(const name of ['系统管理','系统设置','供应商管理','产品管理','流程查询']){
      const visibleToAll=!['系统管理','系统设置'].includes(name);
      assert.equal(await sidebar.locator('button.page-link').getByText(name,{exact:true}).count(),
        Number(visibleToAll||admin),name);
    }
    return page;
  }
  try{
    const promoted=phase==='revoke';
    const employee=await open(process.env.EMPLOYEE,promoted,'供应商管理');
    const suppliers=employee.locator('section.panel').filter({hasText:'供应商账号与主数据'}).first();
    const vendor=suppliers.locator('tbody tr').filter({hasText:'测试未开通供应商'});
    await button(vendor,'活跃明细').waitFor();
    assert.equal(await button(vendor,'开通账号').count(),Number(promoted));
    assert.equal(await button(suppliers,'导出供应商清单（Excel）').count(),1);
    if(promoted){
      await button(vendor,'开通账号').click();
      await button(suppliers,'开通并发送激活链接').waitFor();
      await button(suppliers,'关闭编辑').click();
    }else{
      for(const name of ['系统设置','系统管理']){
        await employee.goto(url(name));
        await employee.locator('#workspace-title').getByText('首页',{exact:true}).waitFor();
        assert.equal(await employee.getByText('员工权限',{exact:true}).count(),0);
      }
    }
    const operator=await open(process.env.OPERATOR,true,'系统设置');
    const permissions=operator.locator('section.panel').filter({has:operator.getByRole('heading',{name:'员工权限',exact:true})});
    await permissions.locator('summary').first().click();
    const owner=permissions.locator('tbody tr').filter({hasText:'测试管理员00'});
    await owner.getByText('管理员',{exact:true}).waitFor();
    assert.equal(await button(owner,'调整权限和状态').count(),0);
    const target=permissions.locator('tbody tr').filter({hasText:'测试员工'});
    await target.getByText(promoted?'管理员':'普通员工',{exact:true}).waitFor();
    if(phase!=='verify'){
      await button(target,'调整权限和状态').click();
      const save=button(permissions,'保存权限和状态');
      assert(await save.isDisabled());
      const role=permissions.locator('form').getByRole('combobox',{name:'员工权限'});
      assert.equal(await role.inputValue(),promoted?'admin':'staff');
      await role.selectOption(promoted?'staff':'admin');
      const response=operator.waitForResponse(r=>r.url()===base+'api/admin/user_role');
      await save.click();
      assert.equal((await response).status(),200);
      await target.getByText(promoted?'普通员工':'管理员',{exact:true}).waitFor();
      const stale=await employee.request.get(base+'api/overview?slim=1');
      assert.equal(stale.status(),401,'the old session must be invalid after a role change');
    }
    assert.deepEqual(errors,[]);
  }finally{
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1});
