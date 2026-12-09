// Account-specific placement; stale responses never restore a previous connection/region.
export function setupAwsPlacement({connection, region, zone, defaultRegion, initialZone, status, refresh, read, changed, getTypes = () => ({}), typeControls = []}) {
  let sequence = 0, ready = false, verifiedConnection = '', verifiedRegion = '', verifiedTypes = '', lastTypes = '', zoneNames = new Set();
  let typeTimer;
  const placeholder = (select, text) => {
    select.replaceChildren(new Option(text, '')); select.disabled = true; select.required = true;
  };
  const hints = document.createElement('div'); hints.className = 'placement-hints'; status.after(hints);
  const typeKey = () => JSON.stringify(getTypes());
  let restore = initialZone ? {connection:connection.value, region:defaultRegion, zone:initialZone, types:typeKey()} : null;
  const notify = () => changed();
  const valid = () => ready && connection.value === verifiedConnection && region.value === verifiedRegion && zoneNames.has(zone.value) && verifiedTypes === typeKey();
  function resetZones(text = 'Select a region first') {
    ready = false; hints.replaceChildren(); zoneNames = new Set(); placeholder(zone, text); notify();
  }
  async function zones() {
    clearTimeout(typeTimer);
    const request = ++sequence, connectionId = connection.value, regionName = region.value, types = getTypes(), requestedTypes = typeKey();
    resetZones(regionName ? 'Loading available zones…' : 'Select a region first');
    if (!regionName) { status.textContent = 'Choose an enabled AWS region.'; refresh.disabled = false; return; }
    if (!types) { status.textContent = 'Choose valid Windows and ELK instance types before checking zones.'; refresh.disabled = false; return; }
    status.className = 'muted'; status.textContent = `Checking available zones in ${regionName}…`; refresh.disabled = true;
    try {
      const query = new URLSearchParams({region:regionName, ...types});
      const result = await read(`/connections/${encodeURIComponent(connectionId)}/placement?${query}`);
      if (request !== sequence || !region.isConnected || requestedTypes !== typeKey()) return;
      if (result.region !== regionName || !result.regions.some(r => r.name === regionName)) throw new Error('Placement response does not match the selected region. Refresh placement.');
      zoneNames = new Set(result.zones.filter(z => z.compatible !== false).map(z => z.name));
      zone.replaceChildren(new Option(zoneNames.size ? 'Choose an availability zone' : 'No compatible standard zones', ''), ...result.zones.map(z => {
        const capacity = {aws_suggested:'AWS suggested',recent_failure:'recent capacity failure',recent_success:'recent allocation succeeded',unknown:'capacity unconfirmed'}[z.capacity?.status];
        const suffix = z.compatible === false ? (z.dedicated_hosts_supported === false && !result.instance_types?.dc ? 'Dedicated Hosts not supported' : 'not offered: ' + (z.missing_instance_types || []).join(', ')) : capacity;
        const option = new Option(`${z.name} · ${z.id}${suffix ? ' · ' + suffix : ''}`, z.name);
        option.disabled = z.compatible === false; return option;
      }));
      zone.disabled = !zoneNames.size;
      const savedZone = restore && restore.connection === connectionId && restore.region === regionName && restore.types === requestedTypes ? restore.zone : null;
      if (savedZone && zoneNames.has(savedZone)) zone.value = savedZone;
      restore = null;
      verifiedConnection = connectionId; verifiedRegion = regionName; verifiedTypes = requestedTypes; ready = true;
      status.textContent = `Account ${result.account} · ${regionName} · ${result.zones.length} standard zones · Checked ${new Date(result.checked_at).toLocaleString()}. ${result.excluded_zones ? `${result.excluded_zones} unavailable or unsupported zones excluded. ` : ''}Choose a zone using the support and capacity information below.`;
      if (savedZone) status.textContent += zone.value ? ' Saved zone restored after fresh compatibility checks.' : ' The saved zone is unavailable for these instance types. Choose another zone.';
      if (result.instance_types) {
        const summary = document.createElement('p'); summary.className = 'muted';
        summary.textContent = result.instance_types.dc ? `${zoneNames.size} zones offer DC ${result.instance_types.dc}, endpoint ${result.instance_types.windows} and ELK ${result.instance_types.collector}. Regional On-Demand quotas are checked below; physical capacity is not reserved.` : `${zoneNames.size} zones support both ${result.instance_types.windows} (Windows / Dedicated Host) and ${result.instance_types.collector} (ELK). Unsupported zones are disabled. Regional quotas are checked below.`; hints.append(summary);
      }
      const history = result.capacity_history;
      if (history) {
        const note = document.createElement('p'); note.className = history.status === 'unavailable' ? 'inline-error' : 'muted';
        note.textContent = history.detail + (history.truncated ? ' Only the latest 50 allocation events were checked.' : ''); hints.append(note);
        if (history.error) { const error = document.createElement('small'); error.textContent = history.error; hints.append(error); }
        const recent = new Map();
        for (const event of history.events) { if (!recent.has(event.zone)) recent.set(event.zone,event); }
        for (const event of recent.values()) {
          if (event.status !== 'recent_failure') continue;
          const warning = document.createElement('p'); warning.className = 'notice warning';
          const suggestions = event.suggested_zones.filter(name => zoneNames.has(name));
          warning.textContent = `AWS reported insufficient ${event.instance_type} host capacity in ${event.zone} at ${new Date(event.observed_at).toLocaleString()}. ${suggestions.length ? 'AWS suggested: ' + suggestions.join(', ') + '. ' : ''}This is a historical AWS response; capacity can change.`;
          hints.append(warning);
        }
      }
    } catch (error) {
      if (request !== sequence || !region.isConnected || requestedTypes !== typeKey()) return;
      resetZones('Zone lookup failed — retry'); status.className = 'inline-error'; status.textContent = error.message;
    } finally { if (request === sequence) { refresh.disabled = false; notify(); } }
  }
  async function regions(preferred = '') {
    clearTimeout(typeTimer);
    const request = ++sequence, connectionId = connection.value;
    resetZones(); placeholder(region, 'Loading enabled regions…');
    status.className = 'muted'; status.textContent = 'Checking the selected AWS account and enabled regions…'; refresh.disabled = true;
    if (!connectionId) { status.textContent = 'Choose a cloud connection to check placement.'; refresh.disabled = false; return; }
    try {
      const result = await read(`/connections/${encodeURIComponent(connectionId)}/placement`);
      if (request !== sequence || !region.isConnected) return;
      region.replaceChildren(new Option(result.regions.length ? 'Choose an enabled region' : 'No enabled regions returned', ''), ...result.regions.map(r => new Option(`${r.name}${r.opt_in_status === 'opted-in' ? ' · opted in' : ''}`, r.name)));
      region.disabled = !result.regions.length;
      region.value = result.regions.some(r => r.name === preferred) ? preferred : '';
      status.textContent = `Account ${result.account} · ${result.regions.length} enabled regions. ${result.excluded_regions} regions not enabled or not confirmed are excluded. Choose a region to load its available zones.`;
      if (region.value) await zones();
    } catch (error) {
      if (request !== sequence || !region.isConnected) return;
      placeholder(region, 'Region lookup failed — retry'); status.className = 'inline-error'; status.textContent = error.message;
    } finally { if (request === sequence) { refresh.disabled = false; notify(); } }
  }
  connection.addEventListener('change', () => { restore = null; regions(); });
  region.addEventListener('change', () => { restore = null; zones(); });
  zone.addEventListener('change', notify);
  refresh.addEventListener('click', () => { restore = null; regions(region.value); });
  function typesChanged() {
    const key = typeKey(); if (key === lastTypes) return; lastTypes = key;
    restore = null;
    clearTimeout(typeTimer);
    if (region.value && !region.disabled) {
      ++sequence; resetZones('Checking updated instance types…'); refresh.disabled = true;
      typeTimer = setTimeout(zones, 250);
    }
  }
  typeControls.forEach(control => {control?.addEventListener('change', typesChanged); control?.addEventListener('input', typesChanged);});
  lastTypes = typeKey();
  regions(defaultRegion);
  return {valid, regionReady: () => ready && connection.value === verifiedConnection && region.value === verifiedRegion};
}
