// Synthetic API responses only. No AWS connection or worker is used.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const origin = process.env.FLOW_PREVIEW_URL || 'http://127.0.0.1:18088';
const output = path.resolve(__dirname, '../test-results');
fs.mkdirSync(output, {recursive:true});
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.BROWSER_EXECUTABLE, args:['--no-sandbox']});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1050}});
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    let phase = 'running', outage = false, reads = 0;
    const timestamp = new Date().toISOString();
    const job = {id:'flow-run', operation:'destroy', status:'running', created_at:timestamp, heartbeat:timestamp};
    const old = {id:'older-run',operation:'plan',status:'succeeded',created_at:timestamp};
    const steps = [
      {key:'account',title:'Connect to AWS',description:'Confirm the saved account.',status:'completed',started_at:timestamp,finished_at:timestamp,duration_seconds:2},
      {key:'destroy',title:'Delete lab resources and release host',description:'Apply the saved destroy plan.',status:'running',started_at:timestamp,duration_seconds:65},
      {key:'verify_cleanup',title:'Verify absence in AWS',description:'Independently check the recorded resources and owned hosts.',status:'pending'},
      {key:'purge',title:'Remove local deployment files',description:'Remove local artifacts only after verification passes.',status:'pending'},
    ];
    function report(id) {
      if (id === old.id) return {job:old,events:[{id:1,time:timestamp,level:'info',message:'Original plan event'}],flow:{title:'Generate deployment plan',status:'succeeded',recorded:false,steps:[],summary:'This older run has no step history. Its recorded events and diagnostics remain available below.'},event_count:1};
      const current = structuredClone(steps);
      const failed = phase === 'failed', done = phase === 'verified';
      if (failed) {current[1].status='failed'; current[2].status=current[3].status='not_run';}
      if (done) current.forEach(s=>s.status='completed');
      const events = [{id:1,time:timestamp,level:'progress',message:'Releasing Dedicated Host · module.dedicated_host.aws_ec2_host.lab'}, {id:2,time:timestamp,level:'progress',message:'Still releasing Dedicated Host (60s elapsed)'}, {id:3,time:timestamp,level:'info',message:'Technical provider detail'}];
      if (failed) events.push({id:4,time:timestamp,level:'error',message:'ReleaseHosts AccessDenied: missing ec2:ReleaseHosts'});
      return {job:{...job,status:failed?'failed':done?'succeeded':'running',finished_at:failed||done?timestamp:null},flow:{title:'Destroy lab and verify cleanup',recorded:true,status:failed?'failed':done?'completed':'running',started_at:timestamp,elapsed_seconds:70,heartbeat_age_seconds:phase==='stale'?180:3,steps:current,summary:failed?'Run failed. Review the recorded error and next action below.':done?'Cleanup verified for the recorded scope. Local deployment files removed.':null},events,event_count:events.length,summary:failed?'ReleaseHosts AccessDenied: missing ec2:ReleaseHosts':null,next_step:'Keep Terraform state. Correct permissions and generate a fresh destroy plan.'};
    }
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url());
      if (route.request().method() !== 'GET') throw new Error('No mutation is permitted in this browser test');
      if (outage) return route.fulfill({status:503,json:{detail:'Fixture API unavailable'}});
      if (url.pathname === '/api/catalog') return route.fulfill({json:[]});
      if (url.pathname.endsWith('/debug')) return route.fulfill({json:report(url.pathname.split('/')[3])});
      if (url.pathname === '/api/deployments/flow-lab') {
        reads++;
        return route.fulfill({json:{id:'flow-lab',name:'Flow log fixture',lab_id:'windows-standalone-aws',revision:'fixture',status:phase==='failed'?'destroy_failed':phase==='verified'?'cleanup_verified':'destroying',outputs:{},readiness:{},plan:{},cloud_activity_recorded:true,dedicated_host_ownership:'deployment',windows_profile:'windows11-byol',cleanup:{purged:false,report:{},retained:[]},workflow:{phase:'releasing_host'},jobs:[{...job,status:report(job.id).job.status},old]}});
      }
      throw new Error('Unexpected API path: '+url.pathname);
    });
    await page.addInitScript(() => sessionStorage.setItem('range-token','synthetic-browser-token'));
    await page.goto(origin+'/#deployment/flow-lab');
    const flow = page.locator('#run-flow');
    await flow.getByRole('heading',{name:'Run flow',exact:true}).waitFor();
    await flow.getByText('Now: Delete lab resources and release host',{exact:true}).waitFor();
    assert.equal(await flow.locator('[data-step="verify_cleanup"] .step-status').textContent(),'Pending');
    await flow.getByText('Still releasing Dedicated Host (60s elapsed)',{exact:true}).waitFor();
    assert.equal(await flow.getByText('Technical provider detail',{exact:true}).count(),0);
    await page.getByLabel('Show',{exact:true}).selectOption('all');
    await flow.getByText('Technical provider detail',{exact:true}).waitFor();
    await page.getByLabel('Follow latest').uncheck();
    await page.getByText('Full Terraform and worker log',{exact:true}).click();
    await flow.scrollIntoViewIfNeeded();
    const count = reads;
    await page.waitForResponse(r=>r.url().endsWith('/api/deployments/flow-lab'));
    await page.waitForFunction(()=>document.querySelector('#run-event-filter')?.value==='all');
    assert.equal(await page.getByLabel('Follow latest').isChecked(),false);
    assert.ok(await page.locator('details').filter({has:page.getByText('Full Terraform and worker log',{exact:true})}).evaluate(el=>el.open));
    assert.ok(reads > count);
    outage=true;
    await page.getByText('Live updates interrupted',{exact:true}).waitFor();
    assert.equal(await flow.getByRole('heading',{name:'Run flow',exact:true}).count(),1);
    outage=false;
    await page.locator('#refresh-warning').waitFor({state:'detached'});
    phase='stale';
    await flow.getByText('Worker heartbeat is delayed.',{exact:false}).waitFor();
    phase='failed';
    await flow.locator('[data-step="destroy"].step-failed').waitFor();
    assert.equal(await flow.locator('[data-step="verify_cleanup"] .step-status').textContent(),'Not run');
    await page.getByRole('heading',{name:'destroy failed',exact:true}).waitFor();
    await page.getByLabel('Show',{exact:true}).selectOption('issues');
    await flow.getByText('ReleaseHosts AccessDenied: missing ec2:ReleaseHosts',{exact:true}).waitFor();
    assert.equal(await flow.getByText('Still releasing Dedicated Host (60s elapsed)',{exact:true}).count(),0);
    await flow.screenshot({path:path.join(output,'run-flow-failed-desktop.png')});
    const [download] = await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'Download run diagnostics',exact:true}).click()]);
    const filename=path.join(output,'run-flow-debug-fixture.json'); await download.saveAs(filename);
    assert.equal(JSON.parse(fs.readFileSync(filename)).flow.steps[1].status,'failed');
    await page.setViewportSize({width:390,height:844});
    await flow.scrollIntoViewIfNeeded();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await flow.screenshot({path:path.join(output,'run-flow-mobile.png')});
    await page.getByRole('button',{name:/plan ·/}).click();
    await flow.getByText('This older run has no step history.',{exact:false}).waitFor();
    assert.equal(await flow.locator('.run-step').count(),0);
    await flow.getByText('Original plan event',{exact:true}).waitFor();
    phase='verified';
    await page.getByRole('button',{name:/destroy ·/}).click();
    await flow.getByText('Cleanup verified for the recorded scope. Local deployment files removed.',{exact:true}).waitFor();
    assert.equal(await flow.locator('.step-completed').count(),4);
    assert.deepEqual(errors,[]);
    console.log('PASS: run stages, live resource activity, filter/follow persistence, poll failure recovery, stale heartbeat, failed/not-run steps, diagnostic export, mobile layout, old-run honesty and verified completion.');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
