// Catalog-authored documentation. Text is rendered through DOM APIs, never HTML.
const el = (tag, attributes = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (value != null && value !== false) node.setAttribute(key, value === true ? '' : String(value));
  }
  children.flat().forEach(child => { if (child != null) node.append(child instanceof Node ? child : document.createTextNode(String(child))); });
  return node;
};
const list = items => el('ul', {class: 'guide-list'}, (items || []).map(item => el('li', {}, item)));
const paragraph = text => el('p', {}, text);
const action = (text, onclick, className = 'button secondary') => el('button', {type: 'button', class: className, onclick}, text);
const table = (headers, rows) => el('div', {class: 'table-wrap guide-table-wrap', tabindex: '0', role: 'region', 'aria-label': headers.join(', ') + ' table'},
  el('table', {class: 'guide-table'}, el('thead', {}, el('tr', {}, headers.map(h => el('th', {scope: 'col'}, h)))),
    el('tbody', {}, rows.map(row => el('tr', {}, row.map(value => el('td', {}, value)))))));
const section = (id, title, intro, ...children) => el('section', {id: `lab-${id}`, class: 'guide-section', 'aria-labelledby': `heading-${id}`},
  el('div', {class: 'guide-section-head'}, el('h2', {id: `heading-${id}`}, title), intro ? paragraph(intro) : null), ...children);
const noteCards = items => el('div', {class: 'guide-note-grid'}, (items || []).map(item => el('article', {class: 'guide-note'}, el('h3', {}, item.title), paragraph(item.text))));

function queryBlock(query) {
  const feedback = el('span', {class: 'query-feedback', role: 'status'});
  const copy = action('Copy query', async () => {
    try { await navigator.clipboard.writeText(query); feedback.textContent = 'Copied'; }
    catch { feedback.textContent = 'Select and copy the query below.'; }
  });
  return el('div', {class: 'guide-query'}, el('div', {class: 'guide-query-head'}, el('span', {}, 'KIBANA KQL'), feedback, copy), el('pre', {}, el('code', {}, query)));
}

const SVG_NS = 'http://www.w3.org/2000/svg';
const svgElement = (tag, attributes = {}, text) => {
  const node = document.createElementNS(SVG_NS, tag);
  Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, String(value)));
  if (text != null) node.textContent = text;
  return node;
};
const palette = {
  management: {line: '#6851d9', pale: '#f2efff'},
  telemetry: {line: '#087c72', pale: '#e9f7f3'},
  bootstrap: {line: '#a36016', pale: '#fff6e8'},
  neutral: {line: '#667085', pale: '#f3f5f8'}
};

function architecture(lab, data) {
  const container = el('div', {class: 'architecture'});
  const tablist = el('div', {class: 'architecture-tabs', role: 'tablist', 'aria-label': 'Architecture views'});
  const description = el('p', {class: 'architecture-description'});
  const scroll = el('div', {class: 'diagram-scroll', tabindex: '0', role: 'region', 'aria-label': 'Architecture diagram; scroll horizontally on small screens'});
  const inspector = el('div', {class: 'diagram-inspector', 'aria-live': 'polite', 'aria-atomic': 'true'});
  const selector = el('select', {id: 'architecture-component'});
  const downloadStatus = el('span', {class: 'muted', role: 'status'});
  const componentControls = el('div', {class: 'diagram-controls'}, el('div', {class: 'field'}, el('label', {for: 'architecture-component'}, 'Inspect a component'), selector));
  const content = el('div', {id: 'architecture-panel', role: 'tabpanel'}, description, scroll, componentControls, inspector);
  let currentView, currentSvg, selectNode;
  const tabs = [];
  const download = action('Download SVG', () => {
    const copy = currentSvg.cloneNode(true);
    copy.setAttribute('width', currentView.width);
    copy.setAttribute('height', currentView.height);
    const blob = new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n', new XMLSerializer().serializeToString(copy)], {type: 'image/svg+xml'});
    const url = URL.createObjectURL(blob);
    const link = el('a', {href: url, download: `${lab.id}-${currentView.id}.svg`});
    document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    downloadStatus.textContent = 'Diagram exported';
  });
  const legend = el('div', {class: 'diagram-legend'},
    [['management', 'Management'], ['telemetry', 'Event delivery'], ['bootstrap', 'Bootstrap / state'], ['neutral', 'Internet access']].map(([tone, text]) => el('span', {class: `legend-${tone}`}, el('i', {'aria-hidden': 'true'}), text)));
  container.append(el('div', {class: 'architecture-toolbar'}, tablist, download), content, legend, downloadStatus, el('p', {class: 'diagram-caption'}, data.caption));

  function showView(index, focusTab = false) {
    const view = data.views[index]; currentView = view;
    description.textContent = view.summary;
    downloadStatus.textContent = '';
    tabs.forEach((tab, i) => { tab.setAttribute('aria-selected', String(i === index)); tab.tabIndex = i === index ? 0 : -1; });
    content.setAttribute('aria-labelledby', `architecture-tab-${index}`);
    if (focusTab) tabs[index].focus();
    const svg = svgElement('svg', {viewBox: `0 0 ${view.width} ${view.height}`, role: 'group', 'aria-labelledby': `diagram-title-${index}`, 'font-family': 'system-ui, sans-serif'});
    svg.append(svgElement('title', {id: `diagram-title-${index}`}, `${lab.name} — ${view.title}`));
    svg.append(svgElement('desc', {}, view.summary + ' Select a component for a detailed explanation.'));
    svg.append(svgElement('rect', {width: view.width, height: view.height, fill: '#ffffff'}));
    const defs = svgElement('defs');
    Object.entries(palette).forEach(([tone, colors]) => {
      const marker = svgElement('marker', {id: `arrow-${view.id}-${tone}`, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse'});
      marker.append(svgElement('path', {d: 'M 0 0 L 10 5 L 0 10 z', fill: colors.line})); defs.append(marker);
    });
    svg.append(defs);
    (view.groups || []).forEach(group => {
      svg.append(svgElement('rect', {x: group.x, y: group.y, width: group.width, height: group.height, rx: 14, fill: '#f8f9fc', stroke: '#d7dce8', 'stroke-dasharray': '6 5'}));
      svg.append(svgElement('text', {x: group.x + 17, y: group.y + 27, fill: '#5c6576', 'font-size': 12, 'font-weight': 650, 'letter-spacing': '.6'}, group.title));
      if (group.subtitle) svg.append(svgElement('text', {x: group.x + 17, y: group.y + 48, fill: '#737c8e', 'font-size': 12}, group.subtitle));
    });
    (view.edges || []).forEach(edge => {
      const tone = palette[edge.tone] ? edge.tone : 'neutral';
      svg.append(svgElement('path', {d: edge.path, fill: 'none', stroke: palette[tone].line, 'stroke-width': 2, 'stroke-dasharray': edge.dashed ? '6 5' : 'none', 'stroke-linejoin': 'round', 'marker-end': `url(#arrow-${view.id}-${tone})`}));
      const width = edge.label.length * 6.7 + 16;
      svg.append(svgElement('rect', {x: edge.label_x - width / 2, y: edge.label_y - 15, width, height: 23, rx: 5, fill: '#ffffff'}));
      svg.append(svgElement('text', {x: edge.label_x, y: edge.label_y + 1, 'text-anchor': 'middle', fill: palette[tone].line, 'font-size': 12, 'font-weight': 550}, edge.label));
    });
    const rendered = new Map();
    view.nodes.forEach(node => {
      const colors = palette[node.tone] || palette.neutral;
      const g = svgElement('g', {role: 'button', tabindex: '0', 'aria-label': node.title, 'aria-pressed': 'false', class: 'architecture-node'});
      const rect = svgElement('rect', {x: node.x, y: node.y, width: node.width, height: node.height, rx: 12, fill: '#ffffff', stroke: '#d5dbe7', 'stroke-width': 1.5});
      g.append(rect, svgElement('rect', {x: node.x, y: node.y + 14, width: 4, height: node.height - 28, rx: 2, fill: colors.line}));
      g.append(svgElement('text', {x: node.x + 18, y: node.y + 24, fill: colors.line, 'font-size': 10, 'font-weight': 700, 'letter-spacing': '.7'}, node.subtitle));
      g.append(svgElement('text', {x: node.x + 18, y: node.y + 49, fill: '#222938', 'font-size': 18, 'font-weight': 650}, node.title));
      (node.lines || []).forEach((line, i) => g.append(svgElement('text', {x: node.x + 18, y: node.y + 75 + i * 21, fill: '#636d7e', 'font-size': 13}, line)));
      g.addEventListener('click', () => selectNode(node.id));
      g.addEventListener('keydown', event => { if (['Enter', ' '].includes(event.key)) { event.preventDefault(); selectNode(node.id); } });
      rendered.set(node.id, {g, rect, colors}); svg.append(g);
    });
    selectNode = id => {
      const node = view.nodes.find(item => item.id === id); if (!node) return;
      rendered.forEach((item, key) => {
        item.g.setAttribute('aria-pressed', String(key === id));
        item.rect.setAttribute('stroke', key === id ? item.colors.line : '#d5dbe7');
        item.rect.setAttribute('stroke-width', key === id ? '2.5' : '1.5');
        item.rect.setAttribute('fill', key === id ? item.colors.pale : '#ffffff');
      });
      selector.value = id;
      inspector.replaceChildren(el('div', {}, el('p', {class: 'eyebrow'}, 'COMPONENT DETAIL'), el('h3', {}, node.title), paragraph(node.description)), list(node.bullets));
    };
    selector.replaceChildren(...view.nodes.map(node => el('option', {value: node.id}, node.title)));
    selector.onchange = () => selectNode(selector.value);
    currentSvg = svg; scroll.replaceChildren(svg); scroll.scrollLeft = 0;
    selectNode(view.nodes[0].id);
  }
  data.views.forEach((view, i) => {
    const tab = action(view.title, () => showView(i), 'architecture-tab');
    tab.id = `architecture-tab-${i}`; tab.setAttribute('role', 'tab'); tab.setAttribute('aria-controls', 'architecture-panel');
    tab.addEventListener('keydown', event => {
      let next;
      if (event.key === 'ArrowRight') next = (i + 1) % data.views.length;
      if (event.key === 'ArrowLeft') next = (i - 1 + data.views.length) % data.views.length;
      if (event.key === 'Home') next = 0;
      if (event.key === 'End') next = data.views.length - 1;
      if (next != null) { event.preventDefault(); showView(next, true); }
    });
    tabs.push(tab); tablist.append(tab);
  });
  showView(0);
  return container;
}

export function renderLabGuide(lab) {
  const root = el('article', {class: 'lab-guide'});
  const guide = lab.guide || {};
  root.append(el('a', {class: 'guide-back', href: '#catalog'}, '← All configurations'));
  root.append(el('header', {class: 'guide-hero'},
    el('div', {}, el('p', {class: 'eyebrow'}, `LAB GUIDE / ${lab.provider.toUpperCase()}`), el('h1', {}, lab.name), paragraph(guide.summary || lab.description),
      el('div', {class: 'guide-badges'}, el('span', {class: 'badge aws'}, lab.provider), el('span', {class: 'tag'}, `Version ${lab.version}`), el('span', {class: 'tag'}, lab.identity))),
    el('a', {class: 'button', href: `#new/${lab.id}`}, 'Configure this lab →')));
  if (guide.facts) root.append(el('div', {class: 'guide-facts'}, guide.facts.map(fact => el('div', {class: 'guide-fact'}, el('span', {}, fact.label), el('strong', {}, fact.value), el('small', {}, fact.detail)))));

  const sections = [];
  const add = (id, title, intro, ...content) => { const node = section(id, title, intro, ...content); sections.push({id, title, node}); };
  add('overview', 'Purpose & scope', '', ...(guide.overview || [lab.description]).map(paragraph), guide.use_cases ? noteCards(guide.use_cases) : null);
  if (guide.architecture?.views?.length) add('architecture', 'Architecture', 'Explore the topology, event path and local deployment services.', architecture(lab, guide.architecture));
  if (guide.components) add('components', 'What is deployed', 'Cloud resources and their responsibilities.', table(['Component', 'Role & configuration', 'Ownership / lifecycle'], guide.components.map(c => [el('strong', {}, c.name), el('div', {}, el('strong', {}, c.role), paragraph(c.details)), c.ownership])));

  const variables = new Map(lab.variables.map(v => [v.name, v]));
  const displayDefault = v => v?.sensitive ? 'Sensitive — supplied by you' : v && 'default' in v ? typeof v.default === 'object' ? JSON.stringify(v.default) : String(v.default) : 'Required input';
  if (guide.sizing) {
    const rows = guide.sizing.map(item => [item.label, el('code', {}, `${displayDefault(variables.get(item.variable))}${item.unit ? ' ' + item.unit : ''}`), item.note]);
    const fullInputs = el('details', {class: 'guide-disclosure'}, el('summary', {}, `Full Terraform input reference · ${lab.variables.length} inputs`),
      table(['Input', 'Default / requirement', 'Description'], lab.variables.map(v => [el('div', {}, el('strong', {}, v.ui?.label || v.name), el('code', {class: 'input-reference-name'}, `${v.name} · ${v.type}`)), el('code', {}, displayDefault(v)), v.description])));
    add('sizing', 'Sizing & deployment inputs', 'Defaults below are read from the Terraform declarations. Review and change them in the configuration form.', table(['Setting', 'Current default', 'Considerations'], rows), fullInputs);
  }
  if (guide.network) add('network', 'Network & access', 'Only the listed management and ingestion paths are allowed inbound by the lab security groups. Default addresses in the diagram change if you choose another VPC CIDR.', table(['Source', 'Destination', 'Protocol / port', 'Purpose & restriction'], guide.network));
  if (guide.telemetry) add('telemetry', 'Telemetry coverage', 'Expand a source to see what is enabled, what reaches Elasticsearch, and the coverage limits.',
    el('div', {class: 'telemetry-coverage'}, guide.telemetry.map((source, i) => el('details', {class: 'guide-disclosure', open: i === 0},
      el('summary', {}, el('span', {class: 'source-number'}, String(i + 1).padStart(2, '0')), source.source),
      el('div', {class: 'coverage-body'}, el('h3', {}, 'Configuration'), paragraph(source.configuration), el('h3', {}, 'Investigation evidence'), paragraph(source.evidence), el('div', {class: 'coverage-limit'}, el('strong', {}, 'Coverage boundary'), paragraph(source.boundary)), queryBlock(source.query))))));
  add('prerequisites', 'Before you deploy', 'Prepare the image and AWS placement before entering the deployment form.', list(lab.prerequisites));
  if (guide.lifecycle) add('lifecycle', 'Deployment & investigation workflow', 'Infrastructure creation, operating-system initialization and verified telemetry are separate stages.',
    el('ol', {class: 'guide-timeline'}, guide.lifecycle.map((step, i) => el('li', {}, el('span', {class: 'timeline-step', 'aria-hidden': 'true'}, String(i + 1).padStart(2, '0')), el('div', {}, el('h3', {}, step.title), paragraph(step.text))))));
  if (guide.readiness) add('readiness', 'Readiness & validation', lab.validation_status,
    el('div', {class: 'readiness-checks'}, el('h3', {}, 'What “ready” requires'), list(guide.readiness.checks)),
    el('div', {class: 'guide-note-grid'}, el('article', {class: 'guide-note'}, el('p', {class: 'eyebrow'}, 'LOCAL EVIDENCE'), el('h3', {}, 'Verified during implementation'), list(guide.readiness.local_validation)),
      el('article', {class: 'guide-note'}, el('p', {class: 'eyebrow'}, 'DEPLOYMENT EVIDENCE'), el('h3', {}, 'Still requires your AWS lab'), list(guide.readiness.not_verified))));
  if (guide.exercises) add('investigation', 'First investigation', 'Start with benign actions and verify the evidence path before testing more complex scenarios.', el('div', {class: 'guide-exercises'}, guide.exercises.map(exercise => el('article', {class: 'guide-note'}, el('h3', {}, exercise.title), paragraph(exercise.text), queryBlock(exercise.query)))));
  if (guide.storage) add('data', 'Data, secrets & retention', '', noteCards(guide.storage));
  if (guide.limits) add('limits', 'Limits & future extensions', 'Use these boundaries when choosing this lab or planning a larger topology.', list(guide.limits));
  const nav = el('nav', {class: 'guide-toc', 'aria-label': 'Lab guide sections'}, sections.map(s => action(s.title, () => document.getElementById(`lab-${s.id}`).scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'start'}), 'guide-toc-link')));
  root.append(nav, ...sections.map(s => s.node), el('div', {class: 'guide-bottom'}, el('div', {}, el('h2', {}, 'Ready to configure this lab?'), paragraph('Supply your image, host and access details, then review the generated Terraform plan.')), el('a', {class: 'button', href: `#new/${lab.id}`}, 'Configure this lab →')));
  return root;
}
