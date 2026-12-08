// Presentation only. Step completion comes from persisted worker evidence for this run.
const preferences = new Map();
const labels = {pending:'Pending', not_run:'Not run', running:'Running', completed:'Completed', failed:'Failed', blocked:'Blocked', attention:'Needs attention', interrupted:'Interrupted', queued:'Queued', succeeded:'Completed', finishing:'Saving results'};
const duration = seconds => seconds == null ? '—' : seconds < 60 ? `${Math.floor(seconds)}s` : `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`;
const time = value => value ? new Date(value).toLocaleTimeString() : '—';

export function renderRunFlow(debug, {$, panel, badge}) {
  const flow = debug.flow || {steps:[], status:debug.job.status, summary:'Step history is unavailable for this run.'};
  const job = debug.job;
  const live = ['queued','running'].includes(job.status) || flow.finalizing;
  const prefs = preferences.get(job.id) || {filter:flow.recorded ? 'activity' : 'all', follow:true, scroll:0};
  preferences.set(job.id, prefs);
  const box = panel();
  box.classList.add('run-flow'); box.id = 'run-flow';
  box.append($('div', {class:'flow-heading'}, $('div', {}, $('p', {class:'eyebrow'}, 'SELECTED RUN'), $('h2', {}, 'Run flow')), badge(labels[flow.status] || flow.status)),
    $('p', {class:'flow-operation'}, flow.title || job.operation),
    $('p', {class:'muted flow-meta'}, `Run ${job.id} · ${flow.started_at ? 'Started' : 'Requested'} ${new Date(flow.started_at || job.created_at).toLocaleString()}${flow.elapsed_seconds != null ? ' · Elapsed ' + duration(flow.elapsed_seconds) : ''}${job.finished_at ? ' · Finished ' + time(job.finished_at) : ''}`));
  const running = flow.steps.find(step => step.status === 'running');
  const current = job.status === 'queued' ? 'Waiting for worker…' : flow.finalizing ? flow.summary : running ? `Now: ${running.title}` : flow.summary || `Run ${labels[flow.status] || flow.status}`;
  box.append($('p', {class:'flow-current', role:'status', 'aria-live':'polite'}, current));
  if (live) {
    const stale = job.status === 'running' && (flow.heartbeat_age_seconds == null || flow.heartbeat_age_seconds > 90);
    box.append($('p', {class:stale ? 'flow-stale' : 'muted'}, job.status === 'queued' ? 'The worker has not started this run. This view refreshes every 4 seconds.' : stale ? 'Worker heartbeat is delayed. Execution status is uncertain; check the worker before retrying. This does not prove Terraform has stopped.' : `Worker heartbeat ${duration(flow.heartbeat_age_seconds)} ago · Refreshing every 4 seconds. You can close this page; the worker continues.`));
  }
  const steps = $('ol', {class:'run-steps', 'aria-label':'Run steps'});
  flow.steps.forEach((step, index) => {
    const item = $('li', {class:`run-step step-${step.status}`, 'data-step':step.key, 'aria-current':step.status === 'running' ? 'step' : null},
      $('span', {class:'step-number', 'aria-hidden':'true'}, step.status === 'completed' ? '✓' : index + 1),
      $('div', {}, $('div', {class:'step-title'}, $('strong', {}, step.title), $('span', {class:'step-status'}, labels[step.status] || step.status)),
        $('p', {}, step.description),
        step.started_at ? $('small', {class:'muted'}, `${time(step.started_at)}${step.finished_at ? ' → ' + time(step.finished_at) : ''} · ${duration(step.duration_seconds)}`) : null));
    steps.append(item);
  });
  box.append(steps);
  const select = $('select', {id:'run-event-filter', onchange:() => {prefs.filter = select.value; prefs.scroll = 0; draw();}},
    $('option', {value:'activity'}, 'Activity'), $('option', {value:'issues'}, 'Warnings & errors'), $('option', {value:'all'}, 'All events'));
  select.value = prefs.filter;
  const follow = $('input', {id:'run-follow', type:'checkbox', checked:prefs.follow, onchange:() => {prefs.follow = follow.checked; if (prefs.follow) feed.scrollTop = feed.scrollHeight;}});
  const count = $('small', {class:'muted'});
  const feed = $('div', {class:'flow-feed', role:'log', 'aria-label':'Run activity', 'aria-live':'off', onscroll:() => { prefs.scroll = feed.scrollTop; }});
  function draw() {
    const events = debug.events.filter(event => prefs.filter === 'all' || ['warning','error'].includes(event.level) || (prefs.filter === 'activity' && (event.level === 'progress' || event.display_message)));
    count.textContent = `${events.length > 80 ? 'Latest 80 of ' : ''}${events.length} matching events · Full history is in the diagnostic download`;
    feed.replaceChildren(...events.slice(-80).map(event => $('div', {class:`flow-event event-${event.level}`}, $('time', {datetime:event.time}, time(event.time)), $('span', {class:'event-level'}, event.level === 'progress' || event.display_message ? 'activity' : event.level), $('span', {}, event.display_message || event.message))));
    if (!events.length) feed.append($('p', {class:'muted'}, job.status === 'queued' ? 'No activity yet.' : 'No events match this filter.'));
    requestAnimationFrame(() => {feed.scrollTop = prefs.follow ? feed.scrollHeight : prefs.scroll;});
  }
  box.append($('div', {class:'flow-tools'}, $('h3', {}, live ? 'Live activity' : 'Recorded activity'), $('label', {for:'run-event-filter'}, 'Show'), select, $('label', {class:'follow-control'}, follow, 'Follow latest')), count, feed);
  draw();
  return box;
}
