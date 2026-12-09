// Disposable preview only. AWS endpoints are mocked; no worker or cloud deployments.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname,'..');
const output = path.join(root,'test-results','domain-lab');
fs.mkdirSync(output,{recursive:true});
const token = fs.readFileSync(path.join(root,'.env'),'utf8').match(/^LAB_ADMIN_TOKEN=(.+)$/m)[1];
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.BROWSER_EXECUTABLE,args:['--no-sandbox']});
  try {
    const page=await browser.newPage({viewport:{width:1440,height:1000}}), errors=[], selections=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('https://api.ipify.org/**',r=>r.fulfill({json:{ip:'203.0.113.4'}}));
    await page.route('**/api/connections/*/placement*',r=>{
      const q=new URL(r.request().url()).searchParams, region=q.get('region');
      if(region) assert(q.has('dc_instance_type'),'DC capacity must participate in zone discovery');
      return r.fulfill({json:{account:'123456789012',checked_at:new Date().toISOString(),regions:[{name:'us-east-1',opt_in_status:'opt-in-not-required'}],region,zones:region?[{name:'us-east-1a',id:'use1-az4',compatible:true}]:[],excluded_regions:0,excluded_zones:0,instance_types:region?{windows:q.get('windows_instance_type'),collector:q.get('collector_instance_type'),dc:q.get('dc_instance_type')}:undefined}});
    });
    await page.route('**/api/connections/*/quotas*',r=>{
      const q=Object.fromEntries(new URL(r.request().url()).searchParams);
      assert.equal(q.lab_id,'windows-domain-aws'); assert(q.dc_instance_type); selections.push(q);
      const sizes={'m6i.large':2,'m6i.xlarge':4,'m6i.2xlarge':8,'m6i.4xlarge':16};
      const cpus=sizes[q.dc_instance_type]+sizes[q.windows_instance_type]+sizes[q.collector_instance_type];
      return r.fulfill({json:{selection:q,account:'123456789012',region:q.aws_region,ready:true,checked_at:new Date().toISOString(),quotas:[{key:'collector_vcpus',name:'Standard On-Demand vCPUs · all three VMs',status:'passed',limit:64,used:0,additional:cpus,required_total:cpus,requests:[],detail:'DC + member + collector'}],limitations:[]}});
    });
    const seed=await page.request.post('http://127.0.0.1:18088/api/connections',{headers:{Authorization:'Bearer '+token},data:{name:'Domain browser fixture (fake)',access_key_id:'A'.repeat(20),secret_access_key:'s'.repeat(40)}});
    assert.equal(seed.status(),201);
    await page.goto('http://127.0.0.1:18088');
    await page.getByLabel('Administrator token').fill(token);
    await page.getByRole('button',{name:'Unlock workspace'}).click();
    await page.getByRole('heading',{name:'Your lab starts here.'}).waitFor();
    assert.equal(await page.locator('a[href^="#lab/"]').count(),2);
    await page.locator('a[href="#lab/windows-domain-aws"]').click();
    await page.getByRole('heading',{name:'Active Directory · DC + endpoint',level:1}).waitFor();
    assert((await page.locator('#lab-overview').innerText()).includes('44'));
    await page.getByRole('button',{name:'DC01 · AD DS + DNS',exact:true}).click();
    assert((await page.locator('.diagram-inspector').innerText()).includes('30 user01'));
    const clipping=await page.locator('.architecture-node').evaluateAll(nodes=>nodes.flatMap(n=>{
      const r=n.querySelector('rect').getBBox();return [...n.querySelectorAll('text')].filter(t=>{const b=t.getBBox();return b.x<r.x || b.x+b.width>r.x+r.width || b.y+b.height>r.y+r.height}).map(t=>t.textContent);
    }));
    assert.deepEqual(clipping,[]);
    await page.locator('.architecture').screenshot({path:path.join(output,'domain-architecture.png')});
    const download=page.waitForEvent('download');await page.getByRole('button',{name:'Download SVG',exact:true}).click();
    await (await download).saveAs(path.join(output,'domain-architecture.svg'));
    await page.screenshot({path:path.join(output,'domain-guide.png'),fullPage:true});
    await page.getByRole('link',{name:'Configure this lab',exact:false}).first().click();
    await page.getByLabel('AD DNS domain',{exact:true}).waitFor();
    assert.equal(await page.getByLabel('AD DNS domain',{exact:true}).inputValue(),'terralabs.test');
    assert.equal(await page.getByLabel('Domain controller instance type',{exact:true}).inputValue(),'m6i.large');
    await page.getByRole('heading',{name:'On-Demand quotas · DC + endpoint + ELK',exact:true}).waitFor();
    await page.getByLabel('Domain controller instance type',{exact:true}).selectOption('m6i.xlarge');
    await page.waitForFunction(()=>document.querySelector('#var-availability_zone').options.length>1);
    await page.locator('#var-availability_zone').selectOption('us-east-1a');
    await page.getByLabel(/^Deployment name/).fill('Domain fixture only');
    await page.getByLabel('Endpoint local recovery password',{exact:false}).fill('Fixture-Only-Password!123');
    await page.getByRole('button',{name:'Save & generate plan',exact:false}).waitFor();
    await page.waitForFunction(()=>!document.querySelector('button[type=submit]').disabled);
    await page.screenshot({path:path.join(output,'domain-configure.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.screenshot({path:path.join(output,'domain-mobile.png'),fullPage:true});
    const pending=page.waitForRequest(r=>r.url().endsWith('/api/deployments')&&r.method()==='POST');
    await page.getByRole('button',{name:'Save & generate plan',exact:false}).click();
    const values=(await pending).postDataJSON();
    assert.equal(values.lab_id,'windows-domain-aws'); assert.equal(values.variables.dc_instance_type,'m6i.xlarge');
    assert.equal(values.variables.windows_profile,'windows-server-2025');assert(!('windows_ami_id' in values.variables));
    await page.getByRole('heading',{name:'Domain fixture only',exact:true}).waitFor();
    await page.getByText('DC + endpoint + ELK; no Dedicated Host',{exact:true}).waitFor();
    assert.equal(await page.getByRole('heading',{name:'Dedicated Host release',exact:true}).count(),0);
    assert.deepEqual(errors,[]);assert(selections.some(s=>s.dc_instance_type==='m6i.xlarge'));
    fs.writeFileSync(path.join(output,'browser-domain.json'),JSON.stringify({result:'passed',checks:['both lab catalog entries','domain guide and SVG export','diagram text bounds','three-instance placement and quota forms','DC size change refreshes checks','mobile form','configuration save queues plan without a worker','domain lifecycle has no host allocation/release','no JavaScript errors']},null,2));
    console.log('PASS: domain catalog, guide, diagram, generated form, quotas, responsive layout and local lifecycle.');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
