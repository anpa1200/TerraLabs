import { renderLabGuide } from './lab-guide.js';
import { setupAwsPlacement } from './aws-placement.js';
import { setupConfigurationQuotas } from './configuration-quotas.js';
import { renderRunFlow } from './run-flow.js';

const app = document.querySelector('#app');
let token = sessionStorage.getItem('range-token') || '';
let refreshTimer;
let activeJob;
let viewVersion = 0;
const $ = (tag, props = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'text') node.textContent = value;
    else if (key === 'checked') node.checked = value;
    else if (value !== false && value != null) node.setAttribute(key, value === true ? (key.startsWith('aria-') ? 'true' : '') : value);
  }
  children.flat().forEach(child => { if (child != null) node.append(child instanceof Node ? child : document.createTextNode(String(child))); });
  return node;
};
const button = (label, action, secondary = false) => $('button', {class: `button${secondary ? ' secondary' : ''}`, type: 'button', onclick: action}, label);
const badge = value => $('span', {class: `badge ${value.includes('failed') ? 'failed' : value}`}, value.replaceAll('_', ' '));
const panel = (...children) => $('section', {class: 'panel'}, children);
const notice = (title, text) => $('div', {class: 'notice'}, $('strong', {}, title), $('div', {}, text));
const formatDate = value => new Date(value).toLocaleString();
function toast(message) { const node = document.querySelector('#toast'); node.textContent = message; node.hidden = false; setTimeout(() => node.hidden = true, 6000); }
async function api(path, options = {}) {
  const response = await fetch('/api' + path, {...options, headers: {'Authorization': `Bearer ${token}`, 'Content-Type': 'application/json', ...options.headers}});
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) { token = ''; sessionStorage.removeItem('range-token'); login(); }
    throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
  }
  return data;
}
const post = (path, body) => api(path, {method: 'POST', body: JSON.stringify(body)});
function downloadJSON(filename, data) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'}));
  const link = $('a', {href: url, download: filename}); document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function heading(eyebrow, title, text, action) {
  app.append($('div', {class: 'page-head'}, $('div', {}, $('p', {class: 'eyebrow'}, eyebrow), $('h1', {}, title), $('p', {class: 'subtitle'}, text)), action));
}
function login() {
  clearTimeout(refreshTimer);
  app.replaceChildren();
  const input = $('input', {type: 'password', required: true, autocomplete: 'current-password', placeholder: 'Administrator token', id: 'admin-token'});
  const error = $('p', {class: 'inline-error', role: 'alert'});
  const form = $('form', {class: 'panel login', onsubmit: async e => {
    e.preventDefault(); token = input.value.trim();
    try { await api('/catalog'); sessionStorage.setItem('range-token', token); route(); } catch (e) { error.textContent = e.message; }
  }}, $('p', {class: 'eyebrow'}, 'YOUR PRIVATE LAB WORKSPACE'), $('h1', {}, 'Welcome to TerraLabs.'),
  $('p', {class: 'muted'}, 'Configure infrastructure. Collect evidence. Build repeatable simulations.'),
  $('div', {class: 'field'}, $('label', {for: 'admin-token'}, 'Administrator token'), input),
  $('button', {class: 'button', type: 'submit'}, 'Unlock workspace →'), error,
  $('small', {class: 'muted'}, 'Use LAB_ADMIN_TOKEN from the project’s local .env file.'));
  app.append(form);
}
async function catalog() {
  const [labs, deployed] = await Promise.all([api('/catalog'), api('/deployments')]);
  heading('REPEATABLE INFRASTRUCTURE', 'Your lab starts here.', 'Choose a configuration, supply its inputs, and deploy a dedicated environment with telemetry built in.');
  app.append($('div', {class: 'stats'},
    stat('AVAILABLE CONFIGURATIONS', labs.length, 'Versioned Terraform roots'),
    stat('DEPLOYED ENVIRONMENTS', deployed.filter(d => Object.keys(d.outputs || {}).length > 0 && !['destroyed', 'cleanup_verified'].includes(d.status)).length, 'Independent state and lifecycle'),
    stat('TELEMETRY SOURCES', '3 core', 'Windows events · Defender · Sysmon')));
  app.append($('div', {class: 'section-heading'}, $('h2', {}, 'Configuration catalog'), $('span', {class: 'muted'}, `${labs.length} configuration${labs.length === 1 ? '' : 's'}`)));
  const cards = $('div', {class: 'cards'});
  labs.forEach(lab => cards.append($('article', {class: 'card'},
    $('div', {class: 'card-top'}, $('div', {class: 'os-icon', 'aria-hidden': true}, [1,2,3,4].map(() => $('i'))), badge(lab.provider)),
    $('div', {class: 'card-body'}, $('h2', {}, lab.name), $('p', {}, lab.description),
      $('div', {class: 'topology'}, $('span', {}, lab.topology[0]), $('b', {}, '→'), $('span', {}, 'Fluent Bit'), $('b', {}, '→'), $('span', {}, 'ELK')),
      $('div', {class: 'tags'}, lab.telemetry.map(t => $('span', {class: 'tag'}, t))),
      $('small', {class: 'muted'}, lab.identity)),
    $('div', {class: 'card-footer'}, $('small', {}, `v${lab.version} · ${lab.topology.length} machines`),
      $('div', {class: 'card-links'}, $('a', {class: 'button secondary', href: `#lab/${lab.id}`}, 'Lab details'), $('a', {class: 'button', href: `#new/${lab.id}`}, 'Configure lab →'))))));
  app.append(cards, notice('Built to grow', 'Cloud resources, endpoint profiles and telemetry are separate modules. Additional labs appear here when registered in the configuration catalog.'));
}
function stat(label, value, note) { return $('div', {class: 'stat'}, $('div', {class: 'stat-label'}, label), $('div', {class: 'stat-value'}, value), $('div', {class: 'stat-note'}, note)); }
async function labDetails(id) {
  const labs = await api('/catalog');
  const lab = labs.find(item => item.id === id);
  if (!lab) throw new Error('Configuration not found');
  app.append(renderLabGuide(lab));
}
function field(label, input, description, required = false) {
  return $('div', {class: 'field'}, $('label', {for: input.id}, label, required ? $('span', {class: 'required', 'aria-hidden': true}, '*') : null), input, description ? $('small', {}, description) : null);
}
async function newDeployment(id, sourceId = null) {
  const version = viewVersion;
  const seed = sourceId ? await api(`/deployments/${encodeURIComponent(sourceId)}/redeploy-configuration`) : null;
  if (seed) id = seed.lab_id;
  const [labs, connections] = await Promise.all([api('/catalog'), api('/connections')]);
  if (version !== viewVersion) return;
  const lab = labs.find(l => l.id === id); if (!lab) throw new Error('Configuration not found');
  if (seed && seed.revision !== lab.revision) throw new Error('The catalog changed. Reload this form to review the current configuration.');
  heading(seed ? 'REDEPLOY ENVIRONMENT' : 'NEW ENVIRONMENT', seed ? 'Redeploy your lab.' : 'Configure your lab.', seed ? `Reuse settings from ${seed.source_name}. Review the configuration and enter new passwords before generating a new plan.` : 'Inputs come directly from the Terraform configuration. Defaults are editable; required inputs are marked.');
  if (seed) {
    app.append(notice('A new deployment with its own history', 'Non-sensitive settings are prefilled where available. Passwords, Terraform state and collected logs are not restored. Placement and quotas are checked again, and deployment starts only after you review and apply the new plan.'),
      $('a', {class:'guide-context-link', href:`#deployment/${seed.source_deployment_id}`}, 'View original deployment →'));
    seed.warnings.forEach(message => app.append(notice('Review before redeploying', message)));
  }
  app.append($('a', {class: 'guide-context-link', href: `#lab/${lab.id}`}, 'View lab description & architecture →'));
  app.append($('div', {class: 'steps'}, $('span', {}, '01  Configure'), $('span', {}, '02  Check AWS & quotas'), $('span', {}, '03  Review plan'), $('span', {}, lab.host_first ? '04  Allocate host & deploy' : '04  Deploy infrastructure'), $('span', {}, '05  Verify telemetry')));
  if (!connections.length) { app.append(notice('Connect AWS first', 'Add credentials for your lab account before configuring a deployment.'), $('a', {class: 'button', href: '#connections'}, 'Add cloud connection →')); return; }
  const form = $('form');
  const name = $('input', {id: 'deployment-name', required: true, maxlength: 100, placeholder: 'e.g. Endpoint investigation 01'});
  const connection = $('select', {id: 'cloud-connection', required: true}, connections.map(c => $('option', {value: c.id}, `${c.name}${c.account ? ' · ' + c.account : ''}`)));
  if (seed) {
    name.value = `${seed.source_name.slice(0,88)} · redeploy`;
    if (connections.some(c => c.id === seed.connection_id)) connection.value = seed.connection_id;
    else { connection.prepend(new Option('Previous connection unavailable — choose a connection', '')); connection.value = ''; }
  }
  form.append(panel($('h2', {}, 'Deployment'), $('div', {class: 'form-grid'}, field('Deployment name', name, 'A friendly name for this instance of the lab.', true), field('AWS connection', connection, 'Credentials are passed to the worker, not Terraform variables.', true))));
  const inputs = new Map();
  const groups = new Map();
  const valueOf = ({input, custom}) => custom && input.value === '__custom__' ? custom.value : input.type === 'checkbox' ? input.checked : input.value;
  const matches = condition => condition && Object.entries(condition).every(([key,value]) => inputs.has(key) && valueOf(inputs.get(key)) === value);
  const detectors = [];
  lab.variables.forEach(v => {
    const group = v.ui?.group || 'Configuration'; if (!groups.has(group)) groups.set(group, []);
    const id = 'var-' + v.name;
    let input, custom, container;
    if (['aws_regions', 'aws_availability_zones'].includes(v.ui?.source)) {
      input = $('select', {id, required:true, disabled:true}, $('option', {value:''}, 'Loading AWS placement…'));
      container = field(v.ui.label || v.name, input, v.description, true);
    } else if (v.ui?.options) {
      input = $('select', {id, required: v.required}, v.ui.options.map(o => $('option', {value: String(o.value)}, o.label)));
      if (v.ui.allow_custom) {
        input.append($('option', {value: '__custom__'}, 'Custom…'));
        custom = $('input', {id: id + '-custom', type: v.type === 'number' ? 'number' : 'text', 'aria-label': `Custom ${v.ui.label || v.name}`, hidden: true, disabled: true, autocomplete: 'off'});
      }
      if ('default' in v) {
        if (v.ui.options.some(o => String(o.value) === String(v.default))) input.value = String(v.default);
        else if (custom) { input.value = '__custom__'; custom.value = v.default; }
      }
      container = field(v.ui?.label || v.name, input, v.description, v.required);
      if (custom) container.append(custom);
    } else if (v.type === 'bool') {
      input = $('input', {id, type: 'checkbox', checked: v.default === true, required: v.ui?.must_be_true || false});
      container = $('div', {class: 'field checkbox'}, input, $('div', {}, $('label', {for: id}, v.ui?.label || v.name), $('small', {class: 'muted'}, v.description)));
    } else {
      const complex = !['string', 'number'].includes(v.type);
      input = complex ? $('textarea', {id, spellcheck: false}) : $('input', {id, type: v.sensitive ? 'password' : v.type === 'number' ? 'number' : 'text', required: v.required, autocomplete: v.sensitive ? 'new-password' : 'off', step: v.type === 'number' ? 'any' : null});
      if ('default' in v) input.value = complex ? JSON.stringify(v.default, null, 2) : v.default;
      container = field(v.ui?.label || v.name, input, v.description, v.required);
    }
    if (seed && !v.sensitive && !v.ui?.source && Object.hasOwn(seed.variables, v.name)) {
      const saved = seed.variables[v.name];
      if (input.type === 'checkbox') input.checked = saved === true;
      else if (v.ui?.options) {
        if (v.ui.options.some(o => String(o.value) === String(saved))) input.value = String(saved);
        else if (custom) { input.value = '__custom__'; custom.value = saved; }
        else { input.prepend(new Option('Saved choice unavailable — choose a value', '')); input.value = ''; v.needsChoice = true; }
      } else input.value = ['string','number'].includes(v.type) ? (saved ?? '') : JSON.stringify(saved, null, 2);
    }
    if (v.ui?.password_requirements) {
      const policy = v.ui.password_requirements;
      input.minLength = policy.min_length; input.maxLength = policy.max_length;
      const list = $('ul', {class: 'password-rules', id: id + '-rules', 'aria-label': 'Password requirements'});
      input.setAttribute('aria-describedby', list.id);
      const checks = [
        {label: `${policy.min_length}–${policy.max_length} characters`, test: value => Array.from(value).length >= policy.min_length && Array.from(value).length <= policy.max_length},
        ...policy.rules.map(rule => ({label: rule.label, test: value => new RegExp(rule.pattern).test(value)}))
      ];
      function checkPassword() {
        const failed = checks.filter(rule => !rule.test(input.value));
        input.setCustomValidity(failed.length ? 'Password requires ' + failed.map(rule => rule.label).join(', ') + '.' : '');
        list.replaceChildren(...checks.map(rule => { const met = rule.test(input.value); return $('li', {class: met ? 'met' : 'unmet'}, `${met ? '✓ Met' : '○ Needed'}: ${rule.label}`); }));
      }
      input.addEventListener('input', checkPassword);
      checkPassword(); container.append(list);
    }
    if (v.ui?.auto_detect === 'public_ipv4') {
      const status = $('small', {class: 'muted', role: 'status'}, input.value ? 'Saved address. Review it for your current network, or use “Use my public IP”.' : 'Detecting your browser’s public IPv4 address…');
      const detect = button('Use my public IP', () => detectIP(true), true);
      async function detectIP(force = false) {
        const original = input.value;
        if (!force && original) return;
        detect.disabled = true; status.textContent = 'Detecting public IPv4 via ipify…';
        try {
          // This browser request never carries the TerraLabs token or AWS credentials.
          const response = await fetch('https://api.ipify.org?format=json', {credentials: 'omit', referrerPolicy: 'no-referrer', signal: AbortSignal.timeout(6000)});
          if (!response.ok) throw new Error('IP lookup failed');
          const {ip} = await response.json();
          if (typeof ip !== 'string' || !/^\d{1,3}(\.\d{1,3}){3}$/.test(ip) || ip.split('.').some(n => Number(n) > 255)) throw new Error('No IPv4 result');
          if (input.value === original) { input.value = ip + '/32'; status.textContent = 'Detected via ipify. Check this address if you use a VPN or proxy; you can edit it.'; }
          else status.textContent = 'Your manual edit was kept. Use “Use my public IP” to detect again.';
        } catch { status.textContent = 'Automatic detection unavailable. Enter your public IPv4 followed by /32, or retry.'; }
        finally { detect.disabled = false; }
      }
      container.append($('div', {class: 'actions'}, detect), status);
      detectors.push(() => detectIP());
    }
    groups.get(group).push(container);
    inputs.set(v.name, {v, input, custom, container});
  });
  const imageNote = notice('Official AWS image', 'Windows Server 2025 Full Base is selected automatically for this region. No custom AMI preparation is needed. Windows Server licensing charges apply.');
  groups.get('Windows image')?.push(imageNote);
  const preset = lab.capacity_presets?.length ? $('select', {id: 'capacity-preset'}, lab.capacity_presets.map(p => $('option', {value: p.id}, p.label)), $('option', {value: 'custom'}, 'Custom · Choose each capacity below')) : null;
  if (preset) {
    preset.value = lab.capacity_presets.find(p => Object.entries(p.values).every(([key,value]) => String(valueOf(inputs.get(key))) === String(value)))?.id || 'custom';
    groups.get('Capacity')?.unshift(field('Capacity preset', preset, lab.host_first ? 'Presets set the VM sizes and disks below. Windows still incurs a whole Dedicated Host charge.' : 'Presets set the DC, endpoint and collector sizes. All three use standard On-Demand tenancy.', false));
    preset.addEventListener('change', () => {
      const selected = lab.capacity_presets.find(p => p.id === preset.value);
      if (!selected) return;
      for (const [key,value] of Object.entries(selected.values)) {
        const entry = inputs.get(key); if (!entry) continue;
        entry.input.value = String(value);
        if (!entry.input.value && entry.custom) { entry.input.value = '__custom__'; entry.custom.value = String(value); }
      }
      refreshFields();
    });
  }
  function refreshFields() {
    inputs.forEach(({v, input, custom, container}) => {
      const visible = !v.ui?.show_if || matches(v.ui.show_if);
      container.hidden = !visible;
      if (!v.ui?.source) input.disabled = !visible;
      input.required = visible && Boolean(v.needsChoice || v.ui?.source || v.required || matches(v.ui?.required_if) || v.ui?.must_be_true || matches(v.ui?.must_be_true_if));
      if (custom) { custom.hidden = !visible || input.value !== '__custom__'; custom.disabled = custom.hidden; custom.required = !custom.hidden; }
      const label = container.querySelector('label'), marker = label?.querySelector('.required');
      const required = input.required || custom?.required;
      if (required && !marker) label?.append($('span', {class: 'required', 'aria-hidden': true}, '*'));
      if (!required) marker?.remove();
    });
    imageNote.hidden = valueOf(inputs.get('windows_profile') || {input: {value: ''}}) !== 'windows-server-2025';
  }
  inputs.forEach(entry => {
    entry.input.addEventListener('change', () => { refreshFields(); if (preset && lab.capacity_presets.some(p => entry.v.name in p.values)) preset.value = 'custom'; });
    entry.custom?.addEventListener('input', () => { if (preset) preset.value = 'custom'; });
  });
  refreshFields();
  groups.forEach((fields, name) => form.append(panel($('h2', {}, name), $('div', {class: 'form-grid'}, fields))));
  const error = $('p', {class: 'inline-error', role: 'alert'});
  const submit = $('button', {class: 'button', type: 'submit'}, 'Save & generate plan →');
  let placement, quotaGate, submitting = false;
  const submissionState = () => { submit.disabled = submitting || Boolean(placement && !placement.valid()) || Boolean(quotaGate && !quotaGate.valid()); };
  form.append(error, $('div', {class: 'actions'}, submit, $('a', {class: 'button secondary', href: seed ? `#deployment/${seed.source_deployment_id}` : '#catalog'}, 'Cancel')));
  form.addEventListener('submit', async e => {
    e.preventDefault();
    if (submitting) return;
    if (placement && !placement.valid()) { error.textContent = 'Load AWS placement and choose an available region and zone before continuing.'; return; }
    if (quotaGate && !quotaGate.valid()) { error.textContent = 'Resolve the AWS capacity and service quota checks before saving this lab.'; return; }
    submitting = true; submissionState(); error.textContent = '';
    try {
      const variables = {};
      inputs.forEach(entry => {
        const {v, input} = entry, name = v.name, value = valueOf(entry);
        if (input.disabled) return;
        if (v.type === 'bool') variables[name] = input.checked;
        else if (v.type === 'number') { if (value !== '') variables[name] = Number(value); }
        else if (v.type === 'string') { if (value !== '' || input.required) variables[name] = value; }
        else if (input.value.trim()) variables[name] = JSON.parse(input.value);
      });
      const d = await post('/deployments', {name: name.value, lab_id: lab.id, connection_id: connection.value, variables, revision:lab.revision, ...(seed ? {source_deployment_id:seed.source_deployment_id} : {})});
      try { await post(`/deployments/${d.id}/jobs`, {operation: 'plan'}); }
      catch (e) { toast(`Deployment saved. Generate its plan from the details page. ${e.message}`); }
      location.hash = '#deployment/' + d.id;
    } catch (e) { error.textContent = e.message; } finally { submitting = false; submissionState(); }
  });
  const side = panel($('p', {class: 'eyebrow'}, 'CONFIGURATION DETAILS'), $('h2', {}, lab.name), badge(lab.provider),
    $('div', {class: 'tags'}, lab.telemetry.map(t => $('span', {class: 'tag'}, t))),
    $('h3', {}, 'Before you deploy'), $('ul', {class: 'muted'}, lab.prerequisites.map(p => $('li', {}, p))),
    lab.deployment_notice ? notice(lab.deployment_notice.title, lab.deployment_notice.text) : null,
    $('small', {class: 'muted'}, lab.validation_status));
  side.classList.add('sticky');
  app.append($('div', {class: 'form-layout'}, form, side));
  const regionEntry = [...inputs.values()].find(e => e.v.ui?.source === 'aws_regions');
  const zoneEntry = [...inputs.values()].find(e => e.v.ui?.source === 'aws_availability_zones');
  if (regionEntry && zoneEntry) {
    const status = $('p', {class:'muted', role:'status', 'aria-live':'polite', id:'aws-placement-status'});
    const refresh = button('Refresh AWS placement', () => {}, true);
    const placementPanel = regionEntry.container.closest('.panel');
    placementPanel.append(status, refresh);
    regionEntry.input.setAttribute('aria-describedby', status.id); zoneEntry.input.setAttribute('aria-describedby', status.id);
    placement = setupAwsPlacement({connection, region:regionEntry.input, zone:zoneEntry.input, defaultRegion:seed?.variables.aws_region ?? regionEntry.v.default, initialZone:seed?.variables.availability_zone, status, refresh, read:api,
      getTypes:() => {
        const windows = valueOf(inputs.get('windows_instance_type')), collector = valueOf(inputs.get('collector_instance_type'));
        const dc = inputs.has('dc_instance_type') ? valueOf(inputs.get('dc_instance_type')) : null;
        return [windows,collector,...(dc === null ? [] : [dc])].every(value => /^[a-z][a-z0-9-]{1,31}\.[a-z0-9]{1,32}$/.test(value)) ? {windows_instance_type:windows,collector_instance_type:collector,...(dc === null ? {} : {dc_instance_type:dc})} : null;
      },
      typeControls:[preset, ...['windows_instance_type','collector_instance_type','dc_instance_type'].filter(key => inputs.has(key)).flatMap(key => [inputs.get(key).input,inputs.get(key).custom])], changed:() => { quotaGate?.update(); submissionState(); }});
    submissionState();
  }
  if ((lab.aws_readiness || lab.id === 'windows-standalone-aws') && placement) {
    const getSelection = () => {
      if (!placement.regionReady()) return null;
      const windowsType = valueOf(inputs.get('windows_instance_type')), collectorType = valueOf(inputs.get('collector_instance_type'));
      if (![windowsType, collectorType].every(t => /^[a-z][a-z0-9-]{1,31}\.[a-z0-9]{1,32}$/.test(t))) return null;
      const dc = inputs.has('dc_instance_type') ? valueOf(inputs.get('dc_instance_type')) : null;
      if (dc !== null && !/^[a-z][a-z0-9-]{1,31}\.[a-z0-9]{1,32}$/.test(dc)) return null;
      return {connection_id:connection.value, lab_id:lab.id, aws_region:regionEntry.input.value, windows_instance_type:windowsType, collector_instance_type:collectorType,...(dc === null ? {} : {dc_instance_type:dc})};
    };
    quotaGate = setupConfigurationQuotas({ui:{$, button, notice, field, table, badge, formatDate}, getSelection, read:api, post, changed:submissionState, toast});
    inputs.get('collector_instance_type').container.closest('.panel').after(quotaGate.element);
    form.addEventListener('change', () => quotaGate.update());
    form.addEventListener('input', () => quotaGate.update());
    quotaGate.update(); submissionState();
  }
  detectors.forEach(detect => detect());
}
async function deployments() {
  const list = await api('/deployments');
  heading('YOUR ENVIRONMENTS', 'Deployed labs', 'Each deployment has isolated state, a configuration snapshot, and a complete run history.', $('a', {class: 'button', href: '#catalog'}, '+ New lab'));
  if (!list.length) { app.append(panel($('div', {class: 'empty'}, $('div', {class: 'empty-symbol'}, '▱'), $('h2', {}, 'Your first lab is one configuration away.'), $('p', {}, 'Start with a standalone Windows endpoint and its investigation stack.'), $('a', {class: 'button', href: '#catalog'}, 'Explore configurations →')))); return; }
  app.append(panel(table(['Deployment', 'Configuration', 'Status', 'Created', ''], list.map(d => [d.name, d.lab_id, badge(d.status), formatDate(d.created_at), $('a', {href: '#deployment/' + d.id}, 'Open →')]))));
}
function table(headers, rows) { return $('div', {class: 'table-wrap'}, $('table', {}, $('thead', {}, $('tr', {}, headers.map(h => $('th', {}, h)))), $('tbody', {}, rows.map(row => $('tr', {}, row.map(cell => $('td', {}, cell))))))); }
async function connectionPage(editId) {
  const list = await api('/connections');
  const editing = list.find(c => c.id === editId);
  heading('CLOUD ACCESS', 'Cloud connections', 'Store credentials encrypted in the application database. Temporary AWS credentials can be replaced when they expire.');
  if (list.length) app.append(panel(table(['Name', 'Provider', 'Account', ''], list.map(c => [c.name, badge(c.provider), c.account || 'Not checked', $('div', {class: 'actions'}, button('Test access', async () => { try { const result = await post(`/connections/${c.id}/test`, {}); toast('Connected to account ' + result.account); route(); } catch (e) { toast(e.message); } }, true), button('Replace credentials', () => { location.hash = '#connections/' + c.id; }, true))]))));
  const form = $('form', {class: 'panel'});
  form.append($('h2', {}, editing ? `Replace credentials · ${editing.name}` : 'Add AWS connection'));
  const data = {};
  const fields = [ ['name', 'Connection name', 'text', true], ['access_key_id', 'AWS access key ID', 'text', true], ['secret_access_key', 'AWS secret access key', 'password', true], ['session_token', 'Session token (temporary credentials)', 'password', false] ];
  const grid = $('div', {class: 'form-grid'});
  fields.forEach(([key, label, type, required]) => { const input = $('input', {id: key, type, required, autocomplete: 'off'}); if (key === 'name' && editing) input.value = editing.name; data[key] = input; grid.append(field(label, input, '', required)); });
  const error = $('p', {class: 'inline-error', role: 'alert'});
  const submit = $('button', {class: 'button', type: 'submit'}, editing ? 'Replace credentials' : 'Save connection');
  form.append(grid, error, $('div', {class: 'actions'}, submit));
  form.addEventListener('submit', async e => { e.preventDefault(); submit.disabled = true; try {
    await api('/connections' + (editing ? '/' + editing.id : ''), {method: editing ? 'PUT' : 'POST', body: JSON.stringify(Object.fromEntries(Object.entries(data).map(([k,v]) => [k,v.value])))});
    location.hash = '#connections'; await route(); toast('Connection saved');
  } catch (e) { error.textContent = e.message; } finally { submit.disabled = false; } });
  app.append(form, notice('Credential scope', 'Use a dedicated lab AWS account and scoped permissions. Creating a connection does not provision resources. The connection is bound to its account on the first successful check or run.'));
}
async function deploymentPage(id, version, refresh) {
  const d = await api('/deployments/' + id);
  const selected = d.jobs.find(j => j.id === activeJob) || d.jobs[0];
  const debug = selected ? await api(`/jobs/${selected.id}/debug`) : null;
  if (version !== viewVersion) return;
  if (refresh) app.replaceChildren();
  const busy = d.jobs.some(j => ['queued', 'running'].includes(j.status)) || debug?.flow?.finalizing;
  const closed = d.cleanup?.purged || d.cleanup?.purge_started;
  const cloudActivity = d.cloud_activity_recorded;
  const externalHost = d.dedicated_host_ownership === 'external';
  heading('ENVIRONMENT / ' + d.id.slice(0,8).toUpperCase(), d.name, `Configuration ${d.lab_id} · Snapshot ${d.revision.slice(0,12)}`, badge(d.status));
  if (d.redeploy?.source_deployment_id) app.append($('a', {class:'guide-context-link', href:`#deployment/${d.redeploy.source_deployment_id}`}, 'Redeployed from an earlier lab · View original →'));
  if (debug) app.append(renderRunFlow(debug, {$, panel, badge}));
  if (selected?.status === 'failed') {
    const failure = panel($('h2', {}, `${selected.operation} failed`), $('pre', {class: 'failure-message'}, debug.summary || 'No error details were recorded for this run.'), $('p', {}, debug.next_step),
      $('small', {class: 'muted'}, `Run ${selected.id} · ${formatDate(selected.created_at)}${debug.job.finished_at ? ' → ' + formatDate(debug.job.finished_at) : ''}`),
      $('div', {class: 'actions'}, button('Download full debug report', () => downloadJSON(`terralabs-debug-${selected.id}.json`, debug), true)));
    failure.classList.add('failure-panel'); app.append(failure);
  }
  const actions = $('div', {class: 'actions'});
  const operate = async (operation, extra = {}) => { try { await post(`/deployments/${id}/jobs`, {operation, plan_digest: d.plan.digest, ...extra}); activeJob = null; route(); } catch (e) { toast(e.message); } };
  const preparation = d.workflow?.prerequisites;
  for (const [label, operation, enabled] of [ ['Check AWS readiness', 'check-prerequisites', !closed], ['Generate plan', 'plan', !closed], ['Deploy saved plan', 'apply', !closed && d.status === 'planned' && preparation?.ready !== false], ['Check telemetry', 'verify', !closed && Object.keys(d.outputs).length > 0] ]) {
    const b = button(label, () => operate(operation), operation !== 'apply'); b.disabled = busy || !enabled;
    if (operation.includes('destroy')) b.classList.add('danger'); actions.append(b);
  }
  app.append(actions);
  if (d.redeploy?.available) {
    const redeploy = button('Redeploy lab', () => { location.hash = `#redeploy/${d.id}`; });
    redeploy.disabled = busy;
    app.append(panel($('h2', {}, 'Build this lab again'), $('p', {}, d.redeploy.configuration_saved ? 'Reuse the saved non-sensitive configuration in a new deployment. Enter new passwords, review current placement and quotas, then generate and apply a fresh plan.' : 'The original inputs were removed before reusable settings were saved. Start from the available region/image details and review the remaining defaults.'), redeploy));
  }
  if (!closed) app.append(renderPreparation(d, busy, operate));
  if (d.status === 'configuring') app.append(notice('Infrastructure exists; telemetry is being configured', 'Initialization can take several minutes. Check telemetry to read fresh Windows service status and Elasticsearch ingestion evidence.'));
  if (d.status === 'verifying_cleanup') app.append(notice('Destruction finished; verification is running', 'Checking AWS resource IDs, lab discovery scans and Terraform state before removing local deployment artifacts.'));
  if (Object.keys(d.plan).length) {
    const p = panel($('h2', {}, 'Saved Terraform plan'), $('small', {class: 'muted'}, `Terraform ${d.plan.terraform_version} · ${formatDate(d.plan.generated_at)}`),
      $('div', {class: 'plan-counts'}, Object.entries(d.plan.counts).map(([key,value]) => $('span', {}, $('strong', {}, value), key))));
    const detail = $('details', {}, $('summary', {}, `${d.plan.changes.length} resource changes`), table(['Resource', 'Action'], d.plan.changes.map(c => [$('code', {}, c.address), badge(c.action)])));
    p.append(detail); app.append(p);
  }
  const destruction = panel($('div', {class: 'cleanup-heading'}, $('div', {}, $('p', {class: 'eyebrow'}, 'DECOMMISSION ENVIRONMENT'), $('h2', {}, 'Destroy lab & verify cleanup')), badge(d.cleanup?.report?.status || 'not_checked')));
  destruction.classList.add('cleanup-panel');
  destruction.append($('p', {class: 'muted'}, cloudActivity ? `Delete the lab VMs, disks and collected logs, networking, artifact bucket and lab credentials.${externalHost || d.dedicated_host_ownership === 'none' ? '' : ' Release this deployment’s Dedicated Host after Windows is terminated, and verify its release.'} After AWS checks pass, remove this deployment’s local Terraform files and secret inputs; non-sensitive settings remain available for redeployment.` : 'Remove saved inputs and work files for a lab with no recorded cloud deployment. This does not perform or certify an AWS cleanup.'));
  if (!cloudActivity && !closed) destruction.append(notice('This lab has not been deployed', 'No apply was requested through TerraLabs and no cloud resources were recorded. Cloud cleanup verification is not applicable. Discard removes local inputs and work files only; it is blocked if the worker finds Terraform state or a backup.'));
  destruction.append($('div', {class: 'cleanup-retained'}, $('strong', {}, 'Retained outside the lab’s ownership'), $('p', {}, `${externalHost ? 'Your supplied Dedicated Host remains allocated and may continue billing. ' : ''}The source ${d.windows_profile === 'windows-server-2025' ? 'AWS' : 'BYOL'} AMI and its original snapshots; the shared AWS connection; non-sensitive settings for redeployment; redacted run history and the cleanup report. Passwords are not retained in reusable settings. External backups and exported evidence are outside verification.`)));
  if (d.cleanup?.retained?.length) destruction.append(table(['Retained resource', 'Identifier', 'Reason'], d.cleanup.retained.map(r => [r.kind, $('code', {}, r.id), r.reason])));
  const destroyActions = $('div', {class: 'actions'});
  const planDestroy = button('Destroy lab', () => operate('destroy-plan'), true);
  planDestroy.classList.add('danger'); planDestroy.disabled = busy || closed || !cloudActivity;
  destroyActions.append(planDestroy);
  if (!cloudActivity && !closed) {
    const discard = button('Discard undeployed lab', () => operate('discard'), true);
    discard.disabled = busy; destroyActions.append(discard);
  }
  if (d.status === 'destroy_planned' && cloudActivity) {
    destruction.append(notice('Review the saved destroy plan above', `${d.plan.counts?.delete || 0} Terraform resources scheduled for deletion. This removes collected investigation data. Export any evidence you need before proceeding.`));
    const confirmDestroy = button('Destroy lab & verify cleanup', () => operate('destroy'), true);
    confirmDestroy.classList.add('danger', 'destroy-confirm'); confirmDestroy.disabled = busy || closed || (d.cleanup?.capture_checks || []).some(c => c.status === 'unknown');
    destroyActions.append(confirmDestroy);
  } else if (!closed && cloudActivity) destruction.append($('small', {class: 'muted'}, 'Destroy lab first generates a plan for review. Deletion starts only when you apply that saved destroy plan.'));
  if (d.cleanup?.has_inventory && cloudActivity) {
    const verify = button('Verify cleanup', () => operate('verify-cleanup'), true); verify.disabled = busy;
    destroyActions.append(verify);
  }
  destruction.append(destroyActions);
  const captureGaps = d.cleanup?.capture_checks?.filter(c => c.status === 'unknown') || [];
  if (captureGaps.length && cloudActivity) destruction.append(notice('Inventory gaps must be resolved before deletion', 'These read checks failed. Correct the permissions or connectivity and generate a new destroy plan.'), table(['Inventory check', 'Issue'], captureGaps.map(c => [c.check, c.detail])));
  const report = d.cleanup?.report;
  if (cloudActivity && !externalHost && d.dedicated_host_ownership !== 'none') {
    const hosts = (report?.checks || []).filter(c => c.kind === 'aws_ec2_host');
    const activeCleanup = d.jobs.some(j => ['destroy','verify-cleanup'].includes(j.operation) && ['queued','running'].includes(j.status));
    const phases = {terminating_windows:'Terminating Windows before host release', releasing_host:'Releasing Dedicated Host through Terraform', verifying_host_release:'Terraform finished host deletion; waiting for AWS verification', verifying_cleanup:'Verifying host release and remaining AWS resources'};
    let state = 'included', explanation = 'Destroy includes release of the Dedicated Host created by this lab, after Windows is terminated. Cleanup stays incomplete until AWS confirms release or absence; local recovery files remain if release fails.';
    if (activeCleanup) { state = 'in_progress'; explanation = phases[d.workflow?.phase] || 'Destroy is in progress. Host release will be verified separately in AWS.'; }
    else if (hosts.length) {
      const released = hosts.every(h => h.status === 'absent');
      state = released ? 'verified' : hosts.some(h => h.status === 'remaining') ? 'blocked' : 'unverified';
      explanation = released ? 'Host release verified: AWS reports every recorded lab-owned host as released or absent.' : 'Host release is not verified. An allocated host can continue billing. Resolve the AWS error and retry Destroy lab; Verify cleanup only checks the result.';
    } else if (report?.verified) { state = 'not_recorded'; explanation = 'No deployment-owned Dedicated Host appears in the verified resource inventory.'; }
    else if (d.workflow?.phase === 'cleanup_failed') { state = 'unverified'; explanation = 'The cleanup operation failed; host release is not confirmed. Keep the recovery state and use the error details to retry destruction.'; }
    const release = $('div', {class:'host-release-status'}, $('div', {class:'cleanup-heading'}, $('h3', {}, 'Dedicated Host release'), badge(state)), $('p', {}, explanation));
    if (hosts.length) release.append(table(['Host', 'Verification', 'AWS evidence'], hosts.map(h => [$('code', {}, h.id), badge(h.status === 'absent' ? 'verified' : h.status), h.aws_states?.length ? h.aws_states.map(s => s.state).join(', ') : h.detail])));
    if (d.status === 'destroy_planned') {
      const count = (d.plan.changes || []).filter(c => c.action === 'delete' && /(^|\.)aws_ec2_host\./.test(c.address)).length;
      release.append($('small', {class:'muted'}, `${count} Dedicated Host resource(s) scheduled for release in the saved destroy plan.`));
    }
    destruction.append(release);
  }
  if (report?.status === 'not_deployed') {
    destruction.append($('h3', {}, 'Undeployed lab discarded'), $('p', {}, 'Local deployment files and secret inputs were removed. Reusable non-sensitive settings remain when available. Cloud cleanup verification was not applicable.'), $('p', {class: 'muted'}, report.evidence),
      button('Download cleanup report', () => downloadJSON(`terralabs-cleanup-${d.id}.json`, report), true));
  } else if (report && Object.keys(report).length && cloudActivity) {
    destruction.append($('h3', {}, report.verified && report.local_artifacts === 'removed' ? 'Cleanup verified for the recorded scope' : 'Cleanup not fully verified'));
    if (report.error) destruction.append($('p', {class: 'inline-error'}, report.error));
    destruction.append($('p', {class: 'muted'}, `Checked ${formatDate(report.checked_at)} · Account ${report.scope?.account || 'unknown'} · Region ${report.scope?.region || 'unknown'}`));
    destruction.append($('div', {class: 'cleanup-summary'},
      $('span', {}, $('strong', {}, report.counts?.absent || 0), ' confirmed absent'),
      $('span', {}, $('strong', {}, report.counts?.remaining || 0), ' remaining'),
      $('span', {}, $('strong', {}, (report.counts?.unknown || 0) + (report.scans || []).filter(c => c.status === 'unknown').length + (report.inventory_capture || []).filter(c => c.status === 'unknown').length), ' unknown checks')));
    destruction.append($('p', {}, `Terraform state: ${report.terraform_state?.empty ? 'empty' : 'not confirmed empty'}. Local deployment files: ${(report.local_artifacts || 'not checked').replaceAll('_', ' ')}.`));
    if (report.terraform_state?.evidence) destruction.append($('small', {class: 'muted'}, report.terraform_state.evidence));
    if (report.terraform_state?.remaining_addresses?.length) destruction.append($('pre', {class: 'code-report'}, report.terraform_state.remaining_addresses.join('\n')));
    const findings = (report.checks || []).filter(c => c.status !== 'absent');
    if (findings.length) destruction.append(table(['Resource', 'Identifier', 'Result', 'Evidence'], findings.map(c => [c.kind, $('code', {}, c.id), badge(c.status), c.detail])));
    const unknownScans = [...(report.scans || []), ...(report.inventory_capture || [])].filter(c => c.status === 'unknown');
    if (unknownScans.length) destruction.append(table(['Check requiring attention', 'Issue'], unknownScans.map(c => [c.check, c.detail])));
    if (!report.verified) destruction.append(notice('Resolve findings, then verify again', 'Allow AWS deletions to settle, correct missing read permissions, or remove/import reported leftovers using the appropriate AWS/Terraform workflow. Verification is read-only; it does not silently delete resources outside the saved plan.'));
    destruction.append($('details', {}, $('summary', {}, 'All resource checks and verification boundaries'),
      table(['Resource', 'Identifier', 'Result', 'Evidence'], (report.checks || []).map(c => [c.kind, $('code', {}, c.id), badge(c.status), c.detail])),
      table(['Discovery check', 'Result', 'Evidence'], (report.scans || []).map(c => [c.check, c.status, c.detail])),
      $('ul', {class: 'muted'}, (report.limitations || []).map(text => $('li', {}, text)))));
    destruction.append(button('Download cleanup report', () => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], {type: 'application/json'}));
      const link = $('a', {href: url, download: `terralabs-cleanup-${d.id}.json`}); document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, true));
  }
  app.append(destruction);
  const output = panel($('h2', {}, 'Connection details'));
  if (!Object.keys(d.outputs).length) output.append($('p', {class: 'muted'}, 'Connection details appear after a successful apply.'));
  else if (!d.readiness.ready) output.append(notice('Infrastructure exists; services are not verified ready', 'The Kibana address is assigned before ELK starts. Use Check telemetry to see startup failures and service readiness.'));
  Object.entries(d.outputs).forEach(([key,value]) => {
    let display = $('code', {}, typeof value === 'object' ? JSON.stringify(value) : value);
    if (key === 'kibana_url' && /^https:\/\//.test(value)) display = $('a', {href: value, target: '_blank', rel: 'noopener noreferrer'}, value + ' ↗');
    output.append($('div', {class: 'kv'}, $('span', {}, key.replaceAll('_',' ')), display));
  });
  const dashboards = d.readiness.collector?.dashboards || [];
  if (/^https:\/\//.test(d.outputs.kibana_url || '')) {
    const origin = new URL(d.outputs.kibana_url).origin;
    dashboards.filter(item => item.available && /^\/app\/dashboards#\/view\/[a-f0-9-]+$/.test(item.path)).forEach(item => {
      output.append($('div', {class: 'kv'}, $('span', {}, 'Kibana dashboard'), $('a', {href: origin + item.path, target: '_blank', rel: 'noopener noreferrer'}, item.title + ' ↗')));
    });
  }
  const ready = panel($('h2', {}, 'Telemetry readiness'), $('p', {class: 'muted'}, 'Requires fresh reports from every Windows machine, working protection and logging services, and per-host event delivery. Domain labs also verify AD, DNS, the endpoint trust and account counts. The collector checks Kibana dashboards and ingestion freshness.'));
  for (const [role, label] of [['collector', 'ELK collector'], ['windows', 'Windows endpoint'], ['dc', 'Domain controller']]) {
    const report = d.readiness[role];
    if (report?.status === 'failed') ready.append(notice(`${label} startup failed`, report.error || `Failed during ${report.stage || 'initialization'}${report.exit_code != null ? ` (exit ${report.exit_code}, line ${report.line ?? '?'})` : ''}. Repair startup before retrying the readiness check.`));
  }
  if (Object.keys(d.readiness).length) ready.append($('pre', {class: 'code-report'}, JSON.stringify(d.readiness,null,2)));
  else ready.append(badge('not_checked'));
  app.append($('div', {class: 'detail-grid'}, output, ready));
  const runs = panel($('h2', {}, 'Run history'));
  d.jobs.forEach(j => runs.append($('button', {class: 'run-link', 'aria-current': j.id === selected?.id ? 'true' : null, onclick: () => { activeJob = j.id; route(); }}, $('span', {}, `${j.operation} · ${formatDate(j.created_at)}`), badge(j.status))));
  const log = panel($('h2', {}, 'Technical diagnostics'));
  if (selected) {
    const events = debug.events;
    log.append($('p', {class: 'muted'}, `${events.length} recorded events · Run ${selected.id}`),
      button('Download run diagnostics', () => downloadJSON(`terralabs-debug-${selected.id}.json`, debug), true),
      $('details', {}, $('summary', {}, 'Debug context and error details'), $('pre', {class: 'code-report'}, JSON.stringify({...debug, events: undefined}, null, 2))));
    log.append($('details', {}, $('summary', {}, 'Full Terraform and worker log'), $('div', {class: 'terminal', role: 'log', 'aria-label': 'Terraform run events'}, events.length ? events.map(e => $('div', {class: e.level}, `${new Date(e.time).toLocaleTimeString()}  [${e.level}] ${e.message}`)) : 'No events recorded.')));
  }
  app.append($('div', {class: 'detail-grid'}, log, runs));
  if (busy) refreshTimer = setTimeout(() => route(true), 4000);
}
function renderPreparation(d, busy, operate) {
  const report = d.workflow?.prerequisites, snapshot = d.workflow?.resources;
  const host = snapshot?.resources?.find(r => r.type === 'aws_ec2_host');
  const phase = d.workflow?.phase || 'not_checked';
  const domain = d.lab_id === 'windows-domain-aws';
  const box = panel($('div', {class:'cleanup-heading'}, $('h2', {}, 'AWS readiness & deployment flow'), badge(busy ? phase : report ? report.ready ? 'checks_passed' : 'blocked' : 'not_checked')));
  box.classList.add('preparation-panel');
  box.append($('ol', {class:'workflow-steps'},
    $('li', {}, $('strong', {}, '1 · AWS readiness'), $('span', {}, report ? report.ready ? 'Read checks passed' : 'Resolve blocked or unknown checks' : 'Check account, image, placement and quotas')),
    $('li', {}, $('strong', {}, '2 · Review plan'), $('span', {}, d.status === 'planned' ? 'Saved plan ready for review' : 'Generate a saved Terraform plan')),
    $('li', {}, $('strong', {}, domain ? '3 · Start instances' : '3 · Allocate host'), $('span', {}, domain ? 'DC + endpoint + ELK; no Dedicated Host' : host?.id || d.outputs.dedicated_host_id || (phase === 'allocating_host' && busy ? 'Allocating through Terraform…' : 'Starts when you apply the plan'))),
    $('li', {}, $('strong', {}, '4 · Build lab'), $('span', {}, snapshot?.resources?.length ? `${snapshot.resources.length} AWS resources recorded in state` : 'Windows, ELK, storage and networking')),
    $('li', {}, $('strong', {}, '5 · Verify telemetry'), $('span', {}, d.status === 'ready' ? 'Telemetry verified' : 'Check live endpoint and log delivery')),
    $('li', {}, $('strong', {}, '6 · Destroy & verify'), $('span', {}, 'Remove owned resources, then verify absence'))));
  box.append($('p', {class:'muted'}, domain ? 'Read-only checks include regional On-Demand quota for all three VMs. Apply creates the infrastructure; guest tasks then promote the DC and join the endpoint across reboots.' : 'Checks are read-only. Quotas are checked again before apply. New configurations allocate the Dedicated Host before creating other AWS resources; a host allocation failure stops the rest of that deployment.'));
  if (!report) box.append(notice('Start with Check AWS readiness', domain ? 'The worker checks account, region, all three instance types and total On-Demand vCPU demand. Generate plan repeats these checks automatically.' : 'The worker checks the selected account/region, exact host-family quota, collector vCPU quota, current usage, image and instance compatibility. Generate plan also runs these checks automatically.'));
  if (report) {
    box.append($('p', {class:'muted'}, `Account ${report.account} · ${report.region} · Checked ${formatDate(report.checked_at)}`));
    if (!report.host_first && !domain) box.append(notice('Older configuration snapshot', 'This deployment retains its original Terraform dependency order. Quota checks apply, but host allocation may run alongside other resources. New deployments use the host-first configuration.'));
    if (report.compatibility) box.append($('p', {class: report.compatibility.status === 'passed' ? 'muted' : 'inline-error'}, `Compatibility: ${report.compatibility.detail}`));
    if (report.state_error) box.append($('p', {class:'inline-error'}, report.state_error));
    const quotas = $('div', {class:'quota-cards'});
    for (const quota of report.quotas) {
      const card = $('section', {class:'quota-card'}, $('div', {class:'cleanup-heading'}, $('h3', {}, quota.name), badge(quota.status)),
        table(['Applied limit', 'Used', 'Extra for lab', 'Required total'], [[quota.limit ?? 'Unknown', quota.used ?? 'Unknown', quota.additional ?? 'Unknown', quota.required_total ?? 'Unknown']]),
        $('small', {class:'muted'}, quota.detail || ''), quota.error ? $('p', {class:'inline-error'}, quota.error) : null);
      if (quota.console_url) card.append($('p', {}, $('a', {href:quota.console_url, target:'_blank', rel:'noopener noreferrer'}, 'Open this quota in AWS →')));
      if (quota.requests?.length) card.append($('details', {open:true}, $('summary', {}, 'AWS quota requests'), table(['Request', 'Status', 'Requested total'], quota.requests.slice(0,5).map(r => [$('code', {}, r.Id), r.Status, r.DesiredValue]))));
      if (quota.request_history_error) card.append($('p', {class:'inline-error'}, `Request history unavailable: ${quota.request_history_error}`));
      const pending = quota.requests?.some(r => ['PENDING','CASE_OPENED'].includes(r.Status) || (r.Status === 'APPROVED' && r.DesiredValue > quota.limit));
      if (pending) card.append(notice('Awaiting AWS', 'Refresh readiness to track the request. Approval does not unblock deployment until the applied quota is sufficient.'));
      if (quota.status === 'blocked' && quota.adjustable && !pending) {
        const desired = $('input', {id:'quota-total-' + quota.key, type:'number', min:Math.max(Math.floor(quota.limit)+1, quota.required_total), max:100000, step:1, required:true, value:Math.max(Math.floor(quota.limit)+1, quota.required_total)});
        const request = button('Submit quota request to AWS', async () => {
          if (!desired.reportValidity()) return;
          request.disabled = true;
          await operate('request-quota', {quota_key:quota.key, desired_value:Number(desired.value)});
          request.disabled = busy;
        }, true);
        request.setAttribute('aria-label', `Submit ${quota.key === 'dedicated_hosts' ? 'host' : 'collector'} quota request to AWS`);
        request.disabled = busy;
        card.append(field('Requested total limit', desired, 'The new total limit, including current usage—not an increment.'),
          $('p', {class:'muted'}, `This sends a quota increase request for account ${report.account} in ${report.region}. AWS may open a support case. It does not allocate a host or deploy the lab.`), request);
      }
      quotas.append(card);
    }
    box.append(quotas, $('details', {}, $('summary', {}, 'What readiness checks establish'), $('ul', {class:'muted'}, report.limitations.map(t => $('li', {}, t)))));
  }
  if (d.workflow?.quota_result) {
    const result = d.workflow.quota_result;
    const latest = report?.quotas.flatMap(q => q.requests || []).find(r => r.Id === result.request?.Id) || result.request;
    box.append(notice('Latest quota request', `${result.message} Request ${latest?.Id || 'unknown'} · ${latest?.Status || 'unknown'}`));
  }
  if (snapshot?.resources?.length) box.append($('details', {}, $('summary', {}, `Recorded AWS resources (${snapshot.resources.length})`), $('p', {class:'muted'}, `From Terraform state at ${formatDate(snapshot.observed_at)}. This is an inventory snapshot, not a live health or cleanup check.`), table(['Type', 'Identifier', 'Recorded state'], snapshot.resources.map(r => [r.type, $('code', {}, r.id || 'Unknown'), r.state || '—']))));
  if (d.status === 'apply_failed' && snapshot?.resources?.length) box.append(notice('Partial deployment: resources may still be billable', 'Resolve the cause and generate a fresh plan for this same deployment to continue, or use Destroy lab to remove the recorded resources and verify cleanup.'));
  return box;
}
async function route(refresh = false) {
  clearTimeout(refreshTimer);
  const version = ++viewVersion;
  if (!token) { login(); return; }
  const [page, id] = (location.hash.slice(1) || 'catalog').split('/');
  const navPage = ['new','lab','deployment','redeploy'].includes(page) ? (['deployment','redeploy'].includes(page) ? 'deployments' : 'catalog') : page;
  document.querySelectorAll('[data-nav]').forEach(a => a.classList.toggle('active', a.dataset.nav === navPage));
  document.querySelector('#breadcrumb').textContent = ({catalog:'Configurations', lab:'Lab details', deployments:'Deployed labs', connections:'Cloud connections', new:'Configure deployment', redeploy:'Redeploy lab', deployment:'Deployment details'})[page] || 'Configurations';
  const preserve = refresh && page === 'deployment';
  const scroll = window.scrollY;
  const focus = document.activeElement?.id;
  const opened = new Set([...app.querySelectorAll('details[open]')].map(node => node.querySelector('summary')?.textContent));
  if (!preserve) app.replaceChildren();
  try {
    if (page === 'lab') await labDetails(id);
    else if (page === 'new') await newDeployment(id);
    else if (page === 'redeploy') await newDeployment(null, id);
    else if (page === 'deployment') await deploymentPage(id, version, preserve);
    else if (page === 'deployments') await deployments();
    else if (page === 'connections') await connectionPage(id);
    else await catalog();
    if (preserve && version === viewVersion) {
      app.querySelectorAll('details').forEach(node => {if (opened.has(node.querySelector('summary')?.textContent)) node.open = true;});
      if (focus) document.getElementById(focus)?.focus({preventScroll:true});
      window.scrollTo(0, scroll);
    }
  } catch (e) {
    if (token && version === viewVersion) {
      if (preserve) {
        let warning = document.getElementById('refresh-warning');
        if (!warning) { warning = notice('Live updates interrupted', ''); warning.id = 'refresh-warning'; app.prepend(warning); }
        warning.lastElementChild.textContent = `Showing the last loaded state. ${e.message} Retrying in 4 seconds.`;
        refreshTimer = setTimeout(() => route(true), 4000);
      } else app.append(notice('Unable to load this view', e.message));
    }
  }
}
document.querySelector('#logout').addEventListener('click', () => { token = ''; sessionStorage.removeItem('range-token'); login(); });
window.addEventListener('hashchange', () => { activeJob = null; route(); });
route();
