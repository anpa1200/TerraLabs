// Readiness display regression; all API responses are synthetic and read-only.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.BROWSER_EXECUTABLE, args:['--no-sandbox']});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000}});
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    let healthy=false;
    await page.addInitScript(()=>sessionStorage.setItem('range-token','fixture'));
    await page.route('**/api/**',route=>{
      assert.equal(route.request().method(),'GET');
      return route.fulfill({json:{id:'fixture',name:'Bootstrap fixture',lab_id:'windows-standalone-aws',revision:'fixture',status:healthy?'ready':'configuring',jobs:[],plan:{},workflow:{},cleanup:{},outputs:{kibana_url:'https://192.0.2.10'},readiness:healthy?{ready:true}:{ready:false,collector:{status:'failed',stage:'install-docker-compose',exit_code:1,line:51},windows:{status:'failed',error:'auditpol.exe /set exited with code 87'}}}});
    });
    await page.goto('http://127.0.0.1:8088/#deployment/fixture');
    await page.getByText('ELK collector startup failed',{exact:true}).waitFor();
    await page.getByText('Windows endpoint startup failed',{exact:true}).waitFor();
    await page.getByText('Infrastructure exists; services are not verified ready',{exact:true}).waitFor();
    await page.getByText('Failed during install-docker-compose (exit 1, line 51). Repair startup before retrying the readiness check.',{exact:true}).waitFor();
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),true);
    healthy=true;
    await page.reload();
    await page.getByRole('heading',{name:'Bootstrap fixture',exact:true}).waitFor();
    assert.equal(await page.getByText('ELK collector startup failed',{exact:true}).count(),0);
    assert.equal(await page.getByText('Infrastructure exists; services are not verified ready',{exact:true}).count(),0);
    assert.deepEqual(errors,[]);
    console.log('Bootstrap readiness UI passed: failures, ready state, desktop and mobile.');
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exit(1)});
