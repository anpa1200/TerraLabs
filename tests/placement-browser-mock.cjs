// Synthetic account placement for no-worker browser tests; no AWS credentials are used.
module.exports = async function mockPlacement(page) {
  await require('./configuration-quota-browser-mock.cjs')(page);
  await page.route('**/api/connections/*/placement*', route => {
    const region = new URL(route.request().url()).searchParams.get('region');
    return route.fulfill({json:{account:'123456789012',checked_at:new Date().toISOString(),regions:[{name:'us-east-1',opt_in_status:'opt-in-not-required'}],excluded_regions:1,region,zones:region ? [{name:'us-east-1a',id:'use1-az4'},{name:'us-east-1b',id:'use1-az1'}] : [],excluded_zones:0}});
  });
};
