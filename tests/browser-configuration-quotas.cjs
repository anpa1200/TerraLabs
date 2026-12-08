// Disposable no-worker UI; all quota reads and writes below are synthetic.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),origin='http://127.0.0.1:18088',output=path.join(root,'test-results');
const token=fs.readFileSync(path.join(root,'.env'),'utf8').match(/^LAB_ADMIN_TOKEN=(.+)$/m)[1];
(async()=>{
 const c=await fetch(origin+'/api/connections',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify({name:'Configuration quota fixture',access_key_id:'A'.repeat(20),secret_access_key:'s'.repeat(40)})});assert.ok(c.ok);
 const browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE,args:['--no-sandbox']});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1040}}),errors=[],writes=[],reads=[];
  page.setDefaultTimeout(10000);page.on('pageerror',e=>errors.push(e.message));
  let phase='blocked',denyRequest=true,denyRead=false,delayExpanded=false,delayed,deploymentPosts=0;
  page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/deployments'))deploymentPosts++;});
  await require('./placement-browser-mock.cjs')(page);
  await page.route('https://api.ipify.org/**',r=>r.fulfill({json:{ip:'203.0.113.17'}}));
  const report=selection=>({account:'123456789012',region:selection.aws_region,checked_at:new Date().toISOString(),selection,ready:phase==='applied',limitations:['Synthetic fixture; no AWS calls.'],quotas:[
   {key:'dedicated_hosts',code:'host-quota',name:`Running Dedicated ${selection.windows_instance_type.split('.')[0]} Hosts`,status:phase==='applied'?'passed':'blocked',limit:phase==='applied'?1:0,used:0,additional:1,required_total:1,adjustable:true,requests:phase==='blocked'?[]:[{Id:'configuration-request-fixture',Status:phase==='pending'?'PENDING':'APPROVED',DesiredValue:1}]},
   {key:'collector_vcpus',code:'cpu-quota',name:'Running On-Demand Standard instances',status:'passed',limit:16,used:0,additional:selection.collector_instance_type==='m6i.2xlarge'?8:4,required_total:selection.collector_instance_type==='m6i.2xlarge'?8:4,requests:[]}
  ]});
  await page.route('**/api/connections/*/quotas?*',route=>{
   const values=Object.fromEntries(new URL(route.request().url()).searchParams);reads.push(values);
   if(denyRead)return route.fulfill({status:502,json:{detail:'Synthetic quota read denied'}});
   if(delayExpanded&&values.collector_instance_type==='m6i.2xlarge'){delayed={route,data:{...report(values),ready:false}};return;}
   return route.fulfill({json:report(values)});
  });
  await page.route('**/api/connections/*/quota-requests',route=>{
   const body=route.request().postDataJSON();writes.push(body);
   if(denyRequest)return route.fulfill({status:502,json:{detail:'AccessDeniedException: synthetic quota request denied; request ID fixture-denied. Refresh quotas before retrying.'}});
   phase='pending';const result=report(body);result.quota_result={submitted:true,message:'Request submitted to AWS.',request:result.quotas[0].requests[0]};
   return route.fulfill({json:result});
  });
  await page.goto(origin+'/#new/windows-standalone-aws');
  await page.getByLabel('Administrator token').fill(token);await page.getByRole('button',{name:'Unlock workspace'}).click();
  await page.getByLabel(/^Deployment name/).fill('Configuration quota browser fixture');
  await page.getByLabel('Windows image option').selectOption('windows-server-2025');
  await page.getByLabel('Deployment availability zone').selectOption('us-east-1a');
  const password=page.getByLabel(/^Windows administrator password/);await password.fill('Config-Quota-Fixture!12345');
  const section=page.locator('.configuration-quotas'),save=page.getByRole('button',{name:'Save & generate plan'}),refresh=page.getByRole('button',{name:'Refresh quotas',exact:true});
  const host=section.locator('.quota-card').filter({hasText:'Running Dedicated m6i Hosts'});
  await host.waitFor();assert.ok(await save.isDisabled());assert.equal(writes.length,0);assert.equal(deploymentPosts,0);
  assert.deepEqual(await host.locator('tbody tr').first().locator('td').allTextContents(),['0','0','1','1']);
  assert.equal(await host.getByLabel('Requested total limit').inputValue(),'1');
  await section.screenshot({path:path.join(output,'configuration-quotas-desktop.png')});
  await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await section.screenshot({path:path.join(output,'configuration-quotas-mobile.png')});
  await section.getByRole('button',{name:'Submit host quota request to AWS'}).click();
  await section.getByText(/AccessDeniedException: synthetic quota request denied/).waitFor();
  assert.equal(await password.inputValue(),'Config-Quota-Fixture!12345');assert.ok(await save.isDisabled());assert.equal(deploymentPosts,0);
  assert.equal(writes[0].desired_value,1);assert.equal(writes[0].quota_key,'dedicated_hosts');
  assert.deepEqual(Object.keys(writes[0]).sort(),['aws_region','collector_instance_type','desired_value','lab_id','quota_key','windows_instance_type']);
  denyRequest=false;await refresh.click();await section.getByRole('button',{name:'Submit host quota request to AWS'}).click();
  await section.getByText('Awaiting AWS',{exact:true}).waitFor();assert.ok(await save.isDisabled());assert.equal(deploymentPosts,0);
  assert.equal(await section.getByRole('button',{name:'Submit host quota request to AWS'}).count(),0);
  phase='approved';await refresh.click();await section.getByText('APPROVED',{exact:true}).waitFor();assert.ok(await save.isDisabled());
  phase='applied';await refresh.click();await page.waitForFunction(()=>!document.querySelector('button[type=submit]').disabled);
  delayExpanded=true;await page.getByLabel('Capacity preset').selectOption('expanded');assert.ok(await save.isDisabled());
  await page.waitForResponse(r=>r.url().includes('/quotas?')&&false,{timeout:500}).catch(()=>{});
  assert.ok(delayed,'Expanded preset should trigger its own quota read');
  await page.getByLabel('Capacity preset').selectOption('starter');await page.waitForFunction(()=>!document.querySelector('button[type=submit]').disabled);
  await delayed.route.fulfill({json:delayed.data});delayExpanded=false;
  assert.equal(await save.isDisabled(),false);assert.ok(reads.some(v=>v.collector_instance_type==='m6i.2xlarge'));
  denyRead=true;await refresh.click();await section.getByText('Synthetic quota read denied',{exact:true}).waitFor();assert.ok(await save.isDisabled());
  denyRead=false;await refresh.click();await page.waitForFunction(()=>!document.querySelector('button[type=submit]').disabled);
  await save.click();await page.getByText('Waiting for worker…').waitFor();assert.equal(deploymentPosts,1);assert.equal(writes.length,2);
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'browser-configuration-quotas.json'),JSON.stringify({result:'passed',checks:['zero host quota displayed before saving','request total defaults to one','read checks never submit requests','explicit request scoped to selection without passwords','request errors preserve inputs','pending and approved-unapplied quotas block saving','fresh applied quota unlocks saving','capacity changes invalidate checks','late responses ignored','read errors fail closed and retry','desktop/mobile layout'],aws:'mocked; no worker or real AWS mutation'},null,2));
  console.log('PASS: configuration quota checks, explicit requests, input preservation, status gates, capacity races and mobile layout.');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
