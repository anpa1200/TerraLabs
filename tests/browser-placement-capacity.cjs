// Disposable UI only; API placement and quota responses are synthetic, with no worker.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),origin='http://127.0.0.1:18088',output=path.join(root,'test-results');
const token=fs.readFileSync(path.join(root,'.env'),'utf8').match(/^LAB_ADMIN_TOKEN=(.+)$/m)[1];
(async()=>{
 const response=await fetch(origin+'/api/connections',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({name:'Capacity placement fixture',access_key_id:'P'.repeat(20),secret_access_key:'p'.repeat(40)})});assert.ok(response.ok);
 const browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE,args:['--no-sandbox']});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1040}}),errors=[],requests=[];
  page.on('pageerror',e=>errors.push(e.message));
  await require('./configuration-quota-browser-mock.cjs')(page);
  await page.route('https://api.ipify.org/**',r=>r.fulfill({json:{ip:'203.0.113.9'}}));
  let historyDenied=false,hold=false,held;
  await page.route('**/api/connections/*/placement*',async route=>{
   const p=new URL(route.request().url()).searchParams,region=p.get('region'),windows=p.get('windows_instance_type'),collector=p.get('collector_instance_type');
   requests.push({region,windows,collector,method:route.request().method()});
   const result={account:'123456789012',checked_at:new Date().toISOString(),regions:[{name:'us-east-1',opt_in_status:'opt-in-not-required'}],region,excluded_regions:1,excluded_zones:0,zones:[]};
   if(region){
    assert.ok(windows && collector,'Zone checks must include both selected VM types');
    result.instance_types={windows,collector};
    result.zones=[{name:'us-east-1b',id:'use1-az1',compatible:true,capacity:{status:historyDenied?'unknown':'aws_suggested'}},{name:'us-east-1a',id:'use1-az4',compatible:true,capacity:{status:historyDenied?'unknown':'recent_failure'}},{name:'us-east-1c',id:'use1-az6',compatible:false,missing_instance_types:[collector],capacity:{status:'unknown'}}];
    result.capacity_history={status:historyDenied?'unavailable':'checked',detail:historyDenied?'Recent host allocation history is unavailable. Physical capacity remains unknown.':'Recent allocation results are historical hints. They do not reserve or guarantee current capacity.',events:historyDenied?[]:[{zone:'us-east-1a',instance_type:windows,status:'recent_failure',observed_at:new Date().toISOString(),suggested_zones:['us-east-1b','us-east-1c']}]};
   }
   if(hold && region && windows==='m6i.2xlarge'){held={route,result};return;}
   return route.fulfill({json:result});
  });
  await page.goto(origin+'/#new/windows-standalone-aws');
  await page.getByLabel('Administrator token').fill(token);await page.getByRole('button',{name:'Unlock workspace'}).click();
  const zone=page.getByLabel('Deployment availability zone'),region=page.getByLabel(/^AWS region/),submit=page.getByRole('button',{name:'Save & generate plan'});
  await zone.waitFor();
  await page.waitForFunction(()=>!document.querySelector('#var-availability_zone').disabled);
  assert.equal(await zone.inputValue(),'','Do not silently choose or change a zone');
  assert.deepEqual(await zone.locator('option').evaluateAll(rows=>rows.map(o=>o.value)),['','us-east-1b','us-east-1a','us-east-1c']);
  assert.ok(await zone.locator('option[value="us-east-1c"]').isDisabled());
  assert.match(await zone.locator('option[value="us-east-1a"]').textContent(),/recent capacity failure/);
  await page.getByText(/AWS reported insufficient m6i.large host capacity in us-east-1a/).waitFor();
  assert.match(await page.locator('.placement-hints .warning').textContent(),/AWS suggested: us-east-1b\./);
  await zone.selectOption('us-east-1b');await page.waitForFunction(()=>!document.querySelector('button[type=submit]').disabled);
  hold=true;await page.locator('#var-windows_instance_type').selectOption('m6i.2xlarge');
  assert.ok(await zone.isDisabled()&&await submit.isDisabled());
  await page.waitForFunction(()=>document.querySelector('#aws-placement-status').textContent.includes('Checking available zones'));
  for(let attempt=0;attempt<100&&!held;attempt++) await new Promise(resolve=>setTimeout(resolve,20));
  assert.ok(held);
  await page.locator('#var-windows_instance_type').selectOption('m6i.xlarge');
  await page.waitForFunction(()=>!document.querySelector('#var-availability_zone').disabled);
  await held.route.fulfill({json:held.result});hold=false;
  assert.equal(await zone.inputValue(),'');
  await page.getByText(/zones support both m6i.xlarge .* and m6i.xlarge/).waitFor();
  await zone.selectOption('us-east-1b');
  const panel=region.locator('xpath=ancestor::section');
  await panel.screenshot({path:path.join(output,'placement-capacity-desktop.png')});
  await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await panel.screenshot({path:path.join(output,'placement-capacity-mobile.png')});
  historyDenied=true;await page.getByRole('button',{name:'Refresh AWS placement'}).click();
  await page.getByText('Recent host allocation history is unavailable. Physical capacity remains unknown.',{exact:true}).waitFor();
  assert.equal(await page.locator('.placement-hints .warning').count(),0);
  await zone.selectOption('us-east-1b');await page.waitForFunction(()=>!document.querySelector('button[type=submit]').disabled);
  assert.deepEqual(errors,[]);assert.ok(requests.every(r=>r.method==='GET'));
  console.log('PASS: dual-type zone checks, AWS capacity history, suggested order, unsupported zone blocking, selection reset and stale type responses, history denial, desktop/mobile; no allocations.');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
