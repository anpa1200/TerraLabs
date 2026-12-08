// Disposable UI, mocked read-only AWS discovery. No worker, quota requests or allocations.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),origin='http://127.0.0.1:18088',output=path.join(root,'test-results');
const token=fs.readFileSync(path.join(root,'.env'),'utf8').match(/^LAB_ADMIN_TOKEN=(.+)$/m)[1];
const api=async(url,body)=>{
 const r=await fetch(origin+url,{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify(body)});
 assert.ok(r.ok,await r.clone().text());return r.json();
};
(async()=>{
 const second=await api('/api/connections',{name:'Placement fixture B',access_key_id:'B'.repeat(20),secret_access_key:'b'.repeat(40)});
 const first=await api('/api/connections',{name:'Placement fixture A',access_key_id:'A'.repeat(20),secret_access_key:'a'.repeat(40)});
 const browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE,args:['--no-sandbox']});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1040}}),errors=[],reads=[];
  page.setDefaultTimeout(10000);page.on('pageerror',e=>errors.push(e.message));
  await require('./configuration-quota-browser-mock.cjs')(page);
  let holdInitial=true,initial,holdEurope=false,europe,deny=false,emptyZones=false;
  await page.route('https://api.ipify.org/**',r=>r.fulfill({json:{ip:'203.0.113.17'}}));
  await page.route('**/api/connections/*/placement*',async route=>{
   const u=new URL(route.request().url()),region=u.searchParams.get('region'),isFirst=u.pathname.includes(first.id);
   reads.push({method:route.request().method(),connection:isFirst?'A':'B',region});
   const regions=(isFirst?['eu-west-1','us-east-1']:['us-west-2']).map(name=>({name,opt_in_status:name==='eu-west-1'?'opted-in':'opt-in-not-required'}));
   const result={account:isFirst?'123456789012':'987654321098',checked_at:new Date().toISOString(),regions,excluded_regions:2,region,zones:region&&!emptyZones?[{name:region+'a',id:'zone-fixture-a'},{name:region+'b',id:'zone-fixture-b'}]:[],excluded_zones:1};
   if(holdInitial){holdInitial=false;initial={route,result};return;}
   if(deny)return route.fulfill({status:502,json:{detail:'AWS placement lookup failed: UnauthorizedOperation. Check ec2:DescribeRegions permission.'}});
   if(holdEurope&&region==='eu-west-1'){europe={route,result};return;}
   return route.fulfill({json:result});
  });
  await page.goto(origin+'/#new/windows-standalone-aws');
  await page.getByLabel('Administrator token').fill(token);
  await page.getByRole('button',{name:'Unlock workspace'}).click();
  const region=page.getByLabel(/^AWS region/),zone=page.getByLabel('Deployment availability zone'),submit=page.getByRole('button',{name:'Save & generate plan'}),connection=page.getByLabel(/^AWS connection/),refresh=page.getByRole('button',{name:'Refresh AWS placement'});
  await region.waitFor();assert.ok(await region.isDisabled()&&await zone.isDisabled()&&await submit.isDisabled());
  assert.equal(await region.evaluate(e=>e.tagName),'SELECT');assert.equal(await zone.evaluate(e=>e.tagName),'SELECT');
  await page.getByLabel('Windows image option').selectOption('windows-server-2025');
  assert.ok(await region.isDisabled()&&await zone.isDisabled(),'Other field changes must not unlock placement during lookup');
  await initial.route.fulfill({json:initial.result});
  await page.waitForFunction(()=>!document.querySelector('#var-availability_zone').disabled);
  assert.equal(await region.inputValue(),'us-east-1');assert.equal(await zone.inputValue(),'');
  assert.deepEqual(await region.locator('option').evaluateAll(options=>options.map(o=>o.value)),['','eu-west-1','us-east-1']);
  assert.ok((await zone.locator('option').allTextContents()).some(t=>t.includes('zone-fixture-a')));
  assert.ok(await submit.isDisabled());await zone.selectOption('us-east-1a');await page.waitForFunction(()=>!document.querySelector('button[type=submit]').disabled);
  holdEurope=true;await region.selectOption('eu-west-1');assert.ok(await zone.isDisabled()&&await submit.isDisabled());
  await page.getByLabel('Capacity preset').selectOption('expanded');assert.ok(await zone.isDisabled());
  await page.waitForFunction(()=>document.querySelector('#aws-placement-status').textContent.includes('Checking available zones in eu-west-1'));
  await region.selectOption('us-east-1');
  await page.waitForFunction(()=>!document.querySelector('#var-availability_zone').disabled);
  assert.ok(europe);await europe.route.fulfill({json:europe.result});holdEurope=false;
  assert.equal(await region.inputValue(),'us-east-1');
  assert.deepEqual(await zone.locator('option').evaluateAll(options=>options.map(o=>o.value)),['','us-east-1a','us-east-1b']);
  await zone.selectOption('us-east-1a');
  await connection.selectOption(second.id);
  await page.waitForFunction(()=>!document.querySelector('#var-aws_region').disabled);
  assert.equal(await region.inputValue(),'');assert.equal(await zone.inputValue(),'');assert.ok(await submit.isDisabled());
  assert.deepEqual(await region.locator('option').evaluateAll(options=>options.map(o=>o.value)),['','us-west-2']);
  await region.selectOption('us-west-2');await zone.selectOption('us-west-2a');
  deny=true;await refresh.click();await page.getByText(/AWS placement lookup failed: UnauthorizedOperation/).waitFor();
  assert.ok(await region.isDisabled()&&await zone.isDisabled()&&await submit.isDisabled());
  deny=false;emptyZones=true;await refresh.click();await region.selectOption('us-west-2');
  await page.getByText(/0 standard zones/).waitFor();assert.ok(await zone.isDisabled()&&await submit.isDisabled());
  emptyZones=false;await refresh.click();await zone.selectOption('us-west-2b');
  await page.getByLabel(/^Deployment name/).fill('Placement browser fixture');
  await page.getByLabel(/^Windows administrator password/).fill('Placement-Fixture!12345');
  const placementPanel=region.locator('xpath=ancestor::section');
  await placementPanel.screenshot({path:path.join(output,'placement-desktop.png')});
  await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await placementPanel.screenshot({path:path.join(output,'placement-mobile.png')});
  const [request]=await Promise.all([page.waitForRequest(r=>r.url().endsWith('/api/deployments')&&r.method()==='POST'),submit.click()]);
  const body=request.postDataJSON();assert.equal(body.connection_id,second.id);assert.equal(body.variables.aws_region,'us-west-2');assert.equal(body.variables.availability_zone,'us-west-2b');
  await page.getByText('Waiting for worker…').waitFor();
  assert.deepEqual(errors,[]);assert.ok(reads.every(r=>r.method==='GET'));
  fs.writeFileSync(path.join(output,'browser-placement.json'),JSON.stringify({result:'passed',checks:['account-specific region and zone dropdowns','loading blocks submission','zone ID labels','region/connection changes reset dependent selections','stale response ignored','unrelated form changes preserve disabled state','permission error and retry','empty zones block submission','desktop/mobile layout','correct selected placement submitted'],aws:'mocked read APIs; no worker'},null,2));
  console.log('PASS: account-specific placement dropdowns, loading/error/retry/races, mobile layout and selected values.');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
