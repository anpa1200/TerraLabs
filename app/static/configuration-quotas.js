// Quotas belong to an account/region, so they can be resolved before saving a lab.
export function setupConfigurationQuotas({ui, getSelection, read, post, changed, toast}) {
  const {$, button, notice, field, table, badge, formatDate} = ui;
  let sequence = 0, currentKey = '', report = null, loading = false, mutating = false, timer, message = '';
  const keyOf = selection => selection ? JSON.stringify(selection) : '';
  const valid = () => !loading && !mutating && Boolean(report?.ready) && currentKey === keyOf(getSelection());
  const isDomain = () => getSelection()?.lab_id === 'windows-domain-aws';
  const heading = $('h2', {}, 'AWS capacity & service quotas');
  const status = $('p', {class:'muted', role:'status', 'aria-live':'polite'});
  const content = $('div');
  const refresh = button('Refresh quotas', () => update(true), true);
  const element = $('section', {class:'panel configuration-quotas'}, heading,
    $('p', {class:'muted'}, 'Checks run for the selected account, region and instance types before you save. An enabled region does not guarantee sufficient quota or physical capacity.'),
    status, content, refresh);
  function render() {
    content.replaceChildren();
    heading.textContent = isDomain() ? 'On-Demand quotas · DC + endpoint + ELK' : 'Dedicated Host & service quotas';
    refresh.disabled = !getSelection() || loading || mutating;
    status.className = message ? 'inline-error' : 'muted';
    status.textContent = message || (mutating ? 'Submitting your quota request to AWS…' : loading ? 'Checking applied quotas and current usage…' : !report ? 'Choose an enabled region and valid instance types to check quotas.' : report.ready ? 'Quota checks passed. You can save and generate a plan after completing the form.' : 'Quota checks block saving this lab. Request an increase below, then refresh after AWS applies it.');
    if (!report) return;
    content.append($('p', {class:'muted'}, `Account ${report.account} · ${report.region} · Checked ${formatDate(report.checked_at)}`));
    const cards = $('div', {class:'quota-cards'});
    for (const quota of report.quotas) {
      const card = $('section', {class:'quota-card'}, $('div', {class:'cleanup-heading'}, $('h3', {}, quota.name), badge(quota.status)),
        table(['Applied limit', 'Used', 'Extra for lab', 'Required total'], [[quota.limit ?? 'Unknown', quota.used ?? 'Unknown', quota.additional ?? 'Unknown', quota.required_total ?? 'Unknown']]),
        $('small', {class:'muted'}, quota.detail || ''));
      if (quota.error) card.append($('p', {class:'inline-error'}, quota.error));
      if (quota.console_url) card.append($('p', {}, $('a', {href:quota.console_url, target:'_blank', rel:'noopener noreferrer'}, 'Open this quota in AWS →')));
      if (quota.requests?.length) card.append($('details', {open:true}, $('summary', {}, 'AWS quota requests'), table(['Request', 'Status', 'Requested total'], quota.requests.slice(0,5).map(r => [$('code', {}, r.Id), r.Status, r.DesiredValue]))));
      if (quota.request_history_error) card.append($('p', {class:'inline-error'}, `Request history unavailable: ${quota.request_history_error}`));
      const pending = quota.requests?.some(r => ['PENDING','CASE_OPENED'].includes(r.Status) || (r.Status === 'APPROVED' && r.DesiredValue > quota.limit));
      if (pending) card.append(notice('Awaiting AWS', 'Use Refresh quotas to check progress. Approval must be reflected in the applied limit before you can continue.'));
      if (quota.status === 'blocked' && quota.adjustable && !pending) {
        const minimum = Math.max(Math.floor(quota.limit)+1, quota.required_total);
        const total = $('input', {id:`configure-quota-${quota.key}`, type:'number', min:minimum, max:100000, step:1, value:minimum, required:true});
        const request = button('Submit quota request to AWS', async () => {
          if (!total.reportValidity()) return;
          await submitRequest(quota.key, Number(total.value));
        }, true);
        request.setAttribute('aria-label', `Submit ${quota.key === 'dedicated_hosts' ? 'host' : 'collector'} quota request to AWS`);
        request.disabled = loading || mutating || Boolean(quota.request_history_error);
        card.append(field('Requested total limit', total, 'The new total limit, including current usage. For zero used hosts and one lab, request 1.'),
          $('p', {class:'muted'}, `This sends a quota increase request for account ${report.account} in ${report.region}. AWS may open a support case. It does not save a lab, generate a plan or allocate a host.`), request);
      }
      cards.append(card);
    }
    content.append(cards);
    if (report.quota_result) content.append(notice('Quota request result', `${report.quota_result.message} Request ${report.quota_result.request?.Id || 'unknown'} · ${report.quota_result.request?.Status || 'unknown'}`));
    content.append($('details', {}, $('summary', {}, 'Quota check scope'), $('ul', {class:'muted'}, (report.limitations || []).map(text => $('li', {}, text)))),
      $('p', {class:'muted'}, isDomain() ? 'Planning and deployment recheck all three VM sizes. Passing these reads does not reserve EC2 capacity or resolve AWS account verification.' : 'Planning and deployment recheck quotas and compatibility. Passing these reads does not reserve host capacity or resolve AWS account verification.'));
  }
  async function load(selection, requestSequence) {
    try {
      const {connection_id, ...values} = selection;
      const result = await read(`/connections/${encodeURIComponent(connection_id)}/quotas?${new URLSearchParams(values)}`);
      if (requestSequence !== sequence || !element.isConnected) return;
      report = result;
    } catch (error) {
      if (requestSequence !== sequence || !element.isConnected) return;
      message = error.message;
    } finally {
      if (requestSequence === sequence) { loading = false; render(); changed(); }
    }
  }
  function update(force = false) {
    const selection = getSelection(), key = keyOf(selection);
    if (!force && currentKey === key) return;
    clearTimeout(timer); const requestSequence = ++sequence;
    currentKey = key; report = null; message = ''; loading = Boolean(selection);
    render(); changed();
    if (selection) timer = setTimeout(() => load(selection, requestSequence), force ? 0 : 350);
  }
  async function submitRequest(quota_key, desired_value) {
    const selection = getSelection();
    if (!selection || currentKey !== keyOf(selection) || loading || mutating) return;
    const requestSequence = ++sequence;
    mutating = true; message = ''; render(); changed();
    try {
      const {connection_id, ...values} = selection;
      const result = await post(`/connections/${encodeURIComponent(connection_id)}/quota-requests`, {...values, quota_key, desired_value});
      if (requestSequence === sequence && element.isConnected) report = result;
      else toast(`Quota request for ${selection.aws_region}: ${result.quota_result.message}`);
    } catch (error) {
      if (requestSequence === sequence && element.isConnected) { message = error.message; report = null; }
      else toast(`Quota request for ${selection.aws_region}: ${error.message}`);
    } finally { mutating = false; render(); changed(); }
  }
  render();
  return {element, update, valid};
}
