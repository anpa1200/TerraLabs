module.exports=async function mockConfigurationQuotas(page) {
 await page.route('**/api/connections/*/quotas?*',route=>{
  const values=Object.fromEntries(new URL(route.request().url()).searchParams);
  return route.fulfill({json:{account:'123456789012',region:values.aws_region,checked_at:new Date().toISOString(),ready:true,selection:values,quotas:[{key:'dedicated_hosts',name:'Running Dedicated m6i Hosts',status:'passed',limit:1,used:0,additional:1,required_total:1,requests:[]}],limitations:['Synthetic browser fixture; no AWS calls.']}});
 });
};
