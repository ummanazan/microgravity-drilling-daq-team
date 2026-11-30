'use strict';
const $ = id => document.getElementById(id);
const view = {projects: [], runs: [], run: null, baseline: null, cursor: 0, playing: false,
  following: false, plots: [], health: null, loading: false, requestVersion: 0, errors: [], pollCount:0,
  lastSeq: -1, framesFetched: 0};
window.daqView = view;
const fmt = (v, places = 2) => Number.isFinite(v) ? v.toFixed(places) : 'n/a';
// Missing values are never represented as zero.
const empty = 'n/a';
// orbital-daq/2 channels carry raw counts; a firmware-declared nominal scale (never a calibration)
// converts them for display. Every readout says which one it shows.
const scaled = channel => channel && channel.scale !== null && channel.scale !== undefined && Number.isFinite(channel.scale);
const shown = (channel, value) => Number.isFinite(value) && scaled(channel) ? value * channel.scale : value;
const shownUnit = channel => scaled(channel) ? channel.scaled_unit : channel.unit;
const shownKind = channel => scaled(channel) ? 'scaled, nominal, uncalibrated' : (channel.unit === 'counts' || channel.unit === 'raw' || channel.unit === 'ticks' ? 'raw' : '');
const precision = channel => scaled(channel) ? 3 : (channel.unit === 'counts' || channel.unit === 'raw' || channel.unit === 'ticks' ? 0 : 2);
window.daqDisplay = {scaled, shown, shownUnit, shownKind};
function node(tag, text, className) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (className) n.className = className;
  return n;
}
function showError(error) {
  const message = error instanceof Error ? error.message : String(error);
  view.errors.push(message);
  $('error').textContent = message;
  $('error').hidden = false;
}
async function api(path, payload) {
  const options = payload === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)};
  const result = await fetch(path, options);
  if (!result.ok) {
    const body = await result.json();
    throw new Error(body.error || `Request failed (${result.status})`);
  }
  return result.json();
}
function action(fn) {
  return async event => { try { await fn(event); } catch (error) { showError(error); } };
}
function selectedProject() { return view.projects.find(p => p.id === $('project').value); }
function option(value, text) {
  const el = node('option', text); el.value = value; return el;
}
async function refreshLibrary() {
  const state = await api('/api/state');
  view.projects = state.projects;
  view.runs = state.runs;
  if (!$('project').options.length) {
    for (const project of state.projects) $('project').append(option(project.id, project.name));
    $('project').value = 'microgravity';
  }
  renderLibrary();
  if (state.recovery_errors.length) showError('Recovered run warning: ' + state.recovery_errors.join('; '));
  return state;
}
function renderLibrary() {
  const list = view.runs.filter(r => r.project === $('project').value).reverse();
  $('runs').replaceChildren();
  $('runCount').textContent = String(list.length);
  for (const run of list) {
    const button = node('button', undefined, 'run-item' + (view.run?.id === run.id ? ' active' : ''));
    button.dataset.runId = run.id;
    button.append(node('strong', run.name), node('small', `${run.provenance} · ${run.duration}s · ${run.fault === 'none' ? run.status : run.fault}`));
    button.onclick = action(() => selectRun(run.id));
    $('runs').append(button);
  }
  const previous = $('baseline').value;
  $('baseline').replaceChildren(option('', 'No overlay'));
  for (const run of list.filter(r => r.id !== view.run?.id && r.status !== 'acquiring')) {
    $('baseline').append(option(run.id, run.name + ' · ' + run.id.slice(0, 4)));
  }
  if ([...$('baseline').options].some(o => o.value === previous)) $('baseline').value = previous;
}
async function selectRun(id, follow = false) {
  const version = ++view.requestVersion;
  const run = await api('/api/run/' + id);
  if (version !== view.requestVersion) return;
  view.run = run;
  view.lastSeq = run.frames.at(-1)?.sequence ?? -1;
  view.framesFetched = run.frames.length;
  view.health = run.health;
  view.baseline = null;
  $('baseline').value = '';
  $('compareNote').hidden = true;
  view.following = follow || run.status === 'acquiring';
  view.playing = false;
  view.cursor = run.frames.at(-1)?.t || 0;
  if (run.status === 'disconnected') view.cursor = run.duration;
  $('project').value = run.project;
  $('condition').disabled = run.project !== 'microgravity';
  $('seek').max = run.duration;
  $('export').href = '/api/export/' + id;
  $('export').download = id + '.csv';
  $('runName').textContent = run.name;
  delete $('runName').dataset.empty;
  $('projectLabel').textContent = run.config.name.toUpperCase();
  $('projectNotes').textContent = run.config.notes;
  $('runMeta').textContent = `RUN ${id.slice(0, 8).toUpperCase()} / ${new Date(run.created).toLocaleString()} / ${run.provenance}`;
  buildPlots();
  renderLibrary();
  await poll();
  render();
}
function buildPlots() {
  $('plots').replaceChildren();
  view.plots = [];
  for (const spec of view.run.config.plots) {
    const panel = node('section', undefined, 'plot');
    const head = node('div', undefined, 'plot-head');
    head.append(node('strong', spec.name), node('span', spec.x === 'time' ? 'TIME SERIES' : 'ESTIMATED X'));
    const canvas = node('canvas');
    canvas.setAttribute('aria-label', spec.name + ' chart, ' + view.run.provenance + ' data');
    canvas.setAttribute('role', 'img');
    const legend = node('div', undefined, 'legend');
    panel.append(head, canvas, legend);
    $('plots').append(panel);
    const plot = {canvas, legend, spec, range: [0, view.run.duration]};
    canvas.onclick = event => {
      if (spec.x !== 'time') return;
      const rect = canvas.getBoundingClientRect();
      const fraction = Math.max(0, Math.min(1, (event.clientX - rect.left - 42) / (rect.width - 76)));
      seek(plot.range[0] + fraction * (plot.range[1] - plot.range[0]));
    };
    view.plots.push(plot);
  }
  window.orbitalWorkspace?.managePlots(view.plots);
}
function seek(t) {
  if (!view.run) return;
  view.following = false;
  view.playing = false;
  view.cursor = Math.max(0, Math.min(view.run.frames.at(-1)?.t || 0, t));
  poll().catch(showError);
  render();
}
function draw(plot) {
  const {canvas, spec, legend} = plot;
  if(document.hidden || canvas.closest('[data-panel]')?.hidden || canvas.closest('[data-panel]')?.classList.contains('minimized'))return;
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
    canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const left = 42, top = 12, right = width - 34, bottom = height - 25;
  const windowSize = Number($('window').value);
  // Disk-backed serial runs keep only a rolling window in memory; "Full run" means that window.
  const memoryStart = view.run.window_s ? (view.run.frames[0]?.t || 0) : 0;
  const xMin = spec.x === 'time' ? (windowSize ? Math.max(0, view.cursor - windowSize) : memoryStart) : 0;
  const xMax = spec.x === 'time' ? (windowSize ? Math.max(windowSize, view.cursor) : Math.max(0.05, view.run.duration)) : 10;
  plot.range = [xMin, xMax];
  const sx = x => left + (x - xMin) / (xMax - xMin) * (right - left);
  ctx.strokeStyle = '#293139'; ctx.lineWidth = 1;
  ctx.fillStyle = '#81919e'; ctx.font = '9px Consolas, monospace';
  for (let i = 0; i <= 4; i++) {
    const x = left + (right - left) * i / 4, y = top + (bottom - top) * i / 4;
    ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke();
    ctx.textAlign = 'center'; ctx.fillText((xMin + (xMax - xMin) * i / 4).toFixed(1), x, bottom + 15);
  }
  legend.replaceChildren();
  let tracesDrawn = 0;
  spec.channels.forEach((id, index) => {
    const channel = view.run.config.channels.find(c => c.id === id);
    const xValue = f => spec.x === 'time' ? f.t : f.values[spec.x];
    const visible = run => run.frames.filter(f => f.t <= view.cursor + 1e-7 && xValue(f) >= xMin && xValue(f) <= xMax);
    const primary = visible(view.run);
    const reference = view.baseline ? visible(view.baseline) : [];
    let min = Infinity, max = -Infinity;
    for (const f of primary.concat(reference)) {
      const v = shown(channel, f.values[id]);
      if (Number.isFinite(v)) { if (v < min) min = v; if (v > max) max = v; }
    }
    if (!Number.isFinite(min)) { min = 0; max = 1; }
    if (Math.abs(max - min) < 1e-6) { min -= 0.5; max += 0.5; }
    const pad = (max - min) * 0.1;
    min -= pad; max += pad;
    const sy = value => bottom - (value - min) / (max - min) * (bottom - top);
    ctx.fillStyle = channel.color;
    ctx.textAlign = index === 0 ? 'right' : 'left';
    const labelX = index === 0 ? left - 5 : right + 5;
    ctx.fillText(max.toFixed(Math.abs(max) > 10 ? 0 : 2), labelX, top + 3);
    ctx.fillText(min.toFixed(Math.abs(min) > 10 ? 0 : 2), labelX, bottom);
    const drawTrace = (frames, referenceLine) => {
      ctx.save(); ctx.beginPath(); ctx.rect(left, top, right-left, bottom-top); ctx.clip();
      ctx.beginPath(); ctx.strokeStyle = channel.color; ctx.lineWidth = referenceLine ? 1.2 : 1.6;
      ctx.globalAlpha = referenceLine ? 0.45 : 1; ctx.setLineDash(referenceLine ? [4, 4] : []);
      let prior = null;
      for (const frame of frames) {
        const value = shown(channel, frame.values[id]), x = xValue(frame);
        if (!Number.isFinite(value) || !Number.isFinite(x)) { prior = null; continue; }
        const px = sx(x), py = sy(value);
        if (!prior || frame.sequence !== prior.sequence + 1) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
        prior = frame;
      }
      ctx.stroke(); ctx.restore(); tracesDrawn++;
    };
    if (reference.length) drawTrace(reference, true);
    drawTrace(primary, false);
    let latest = null;
    for (let i = primary.length - 1; i >= 0; i--) if (Number.isFinite(primary[i].values[id])) { latest = primary[i]; break; }
    const kind = shownKind(channel);
    const text = `${channel.name}: ${latest ? fmt(shown(channel, latest.values[id]), precision(channel)) : empty} ${shownUnit(channel)}${kind ? ' (' + kind + ')' : ''}`;
    const label = node('span', text);
    label.style.color = channel.color;
    legend.append(label);
  });
  canvas.dataset.traces = String(tracesDrawn);
  if (spec.x === 'time') {
    const x = sx(view.cursor);
    if (x >= left && x <= right) {
      ctx.strokeStyle = '#becbd580'; ctx.setLineDash([2, 3]);
      ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke(); ctx.setLineDash([]);
    }
  }
}
function renderHealth() {
  const h = view.health, run = view.run;
  if (!h || !run) return;
  $('healthBadge').textContent = h.state === 'valid' ? '● DATA VALID AT CURSOR' : '● DEGRADED DATA';
  $('healthBadge').className = 'health-badge ' + h.state;
  $('alerts').replaceChildren(...h.alerts.slice(-6).map(a => node('p', a.message, 'alert')));
  $('channelCount').textContent = `${h.channels.length} channels`;
  $('channels').replaceChildren();
  for (const info of h.channels) {
    const channel = run.config.channels.find(c => c.id === info.id);
    const el = node('div', undefined, 'channel');
    const name = node('div', undefined, 'name');
    name.append(node('span', channel.name), node('span', info.state.toUpperCase(), 'state' + (info.state !== 'valid' ? ' bad' : '')));
    const reading = node('div', info.state === 'valid' ? fmt(shown(channel, info.value), precision(channel)) : empty, 'reading');
    reading.append(node('span', shownUnit(channel) + (shownKind(channel) ? ' ' + shownKind(channel) : '')));
    const rate = channel.rate_hz ? ` · declared ${channel.rate_hz} Hz${channel.source_rate_hz ? ' (source ' + channel.source_rate_hz + ' Hz)' : ''}` : '';
    el.append(name, reading, node('div', channel.kind + rate + (channel.provenance === 'SYNTHETIC' ? ' · SYNTHETIC' : '') + (info.state !== 'valid' && info.value !== null ? ` · last ${fmt(shown(channel, info.value), precision(channel))}, not current` : ''), 'provenance'));
    $('channels').append(el);
  }
  $('metrics').replaceChildren();
  for (const channel of run.config.channels.filter(c => c.provenance !== 'ABSENT').slice(0, 4)) {
    const info = h.channels.find(c => c.id === channel.id);
    const metric = node('div', undefined, 'metric');
    const number = node('div', info?.state === 'valid' ? fmt(shown(channel, info.value), precision(channel)) : empty, 'value');
    number.append(node('small', shownUnit(channel)));
    const kind = (channel.kind + (shownKind(channel) ? ' / ' + shownKind(channel) : '')).toUpperCase();
    const label = node('div', channel.name, 'label');
    const kindText = node('div', run.provenance === 'SYNTHETIC' && !kind.includes('SYNTHETIC') ? 'SYNTHETIC ' + kind : kind, 'kind');
    label.title = label.textContent; kindText.title = kindText.textContent;  // full text on hover if a line is cut
    metric.append(label, number, kindText);
    $('metrics').append(metric);
  }
  const serialRun = run.transport?.mode === 'serial-read-only';
  const storage = run.storage || {};
  const record = [ ['Run ID', run.id.slice(0, 16)], ['Provenance', run.provenance], ['Frames at cursor', String(h.frame_count)],
    ['Frames recorded', String(run.frame_count ?? run.frames.length) + (run.window_s ? ` (browser holds the last ${run.window_s} s; full stream on disk)` : '')],
    ['Cadence', serialRun ? 'Per channel, firmware-declared (see channel inspector)' : run.config.sample_rate_hz + ' Hz demo cadence (not hardware rate)'],
    ['Electrical energy', fmt(h.energy_j) + ' J over ' + fmt(h.covered_s) + ' valid seconds'],
    ['Calibration', run.calibration],
    ['Storage', (run.window_s ? 'Disk-backed raw JSONL (background writer, fsync on finalize)' : 'Local raw JSONL + CSV + run metadata') +
      (storage.overflow ? ` · WRITE OVERFLOW ${storage.overflow} lines` : '') + (storage.error ? ' · WRITE ERROR ' + storage.error : '')] ];
  if (run.recovered) record.push(['Recovery', 'Rebuilt from raw.jsonl because run.json was unreadable']);
  $('record').replaceChildren();
  for (const [label, value] of record) $('record').append(node('dt', label), node('dd', value));
  const events = run.events.filter(e => e.t <= view.cursor + 1e-7).slice().reverse();
  $('eventCount').textContent = `${events.length} visible`;
  $('events').replaceChildren();
  if (!events.length) $('events').append(node('p', 'No events before the current cursor. Add a note or run a fault scenario.'));
  for (const event of events) {
    const row = node('div', undefined, 'event' + (!['annotation', 'device_event', 'run_link'].includes(event.code) ? ' warn' : ''));
    row.dataset.code = event.code;
    row.append(node('time', fmt(event.t) + ' s'), node('span', event.message));
    $('events').append(row);
  }
}
function render() {
  const run = view.run;
  if (!run || document.hidden) return;
  $('seek').max = run.duration;
  $('seek').value = view.cursor;
  $('clock').textContent = `${view.cursor.toFixed(2)} / ${run.duration.toFixed(2)} s`;
  $('play').textContent = view.playing ? 'Ⅱ Pause' : '▶ Play';
  const serial=run.transport?.mode==='serial-read-only';
  $('mode').textContent = view.following && run.status === 'acquiring' ? (serial?'SERIAL STREAM':'SIMULATED STREAM') : 'REPLAY';
  const badge=$('sourceBadge');
  if(badge)badge.textContent=`${run.provenance} ${view.following && run.status==='acquiring'?'RECORDING':'REPLAY'}${serial?' / SERIAL':''}`;
  $('runStatus').textContent = run.status.replace('_', ' ');
  $('start').disabled = view.runs.some(r => r.status === 'acquiring') || run.status === 'acquiring';
  $('stop').hidden = run.status !== 'acquiring';
  for (const plot of view.plots) draw(plot);
}
async function poll() {
  if (!view.run || view.loading) return;
  view.pollCount++;
  view.loading = true;
  const id = view.run.id;
  try {
    // Incremental: only frames after the last sequence we hold. Live health is evaluated at the
    // latest acquired source time ('latest'), not the future scheduled duration.
    const at = view.following ? 'latest' : view.cursor;
    const update = await api(`/api/run/${id}?after=${view.lastSeq}&at=${at}`);
    if (view.run?.id !== id) return;
    const frames = view.run.frames;
    for (const frame of update.frames) {
      if (frame.sequence > view.lastSeq) { frames.push(frame); view.lastSeq = frame.sequence; view.framesFetched++; }
    }
    if (update.window_s && frames.length && frames[0].t < frames.at(-1).t - update.window_s * 1.1) {
      const cutoff = frames.at(-1).t - update.window_s;
      let index = 0;
      while (index < frames.length && frames[index].t < cutoff) index++;
      frames.splice(0, index);
    }
    delete update.frames;
    const run = Object.assign(update, {frames});
    view.run = run;
    if (view.following) view.cursor = run.status === 'acquiring' ? (run.frames.at(-1)?.t || 0) : run.duration;
    view.health = run.health;
    renderHealth(); render();
    if (run.status !== 'acquiring') {
      const summary = view.runs.find(r => r.id === id);
      if (summary && summary.status !== run.status) await refreshLibrary();
    }
  } finally { view.loading = false; }
}
// Empty state: the data folder has no run to show yet, so say so instead of "Loading local run".
// Selecting a run later (a new recording, an import) replaces this text.
function showNoRuns() {
  const inShell = document.documentElement.classList.contains('embed');
  $('runName').textContent = view.runs.length ? 'No recorded runs for this experiment yet' : 'No recorded runs yet';
  $('runMeta').textContent = inShell
    ? 'Connect a device or the virtual rig on the Connect tab and press Start recording.'
    : 'Connect a device or the virtual rig in the device link panel and press Start recording.';
  $('runName').dataset.empty = 'true';
}
async function initialize() {
  await refreshLibrary();
  const requested=new URLSearchParams(location.search).get('run');
  const first = view.runs.find(r=>r.id===requested) || view.runs.find(r => r.project === 'microgravity');
  // Skip the default if something already chose a run (the Live tab jumps straight to the current stream).
  if (first && view.requestVersion === 0) await selectRun(first.id);
  else if (!first && !view.run) showNoRuns();
  $('project').onchange = action(async () => {
    const run = view.runs.filter(r => r.project === $('project').value).at(-1);
    if (run) await selectRun(run.id); else { renderLibrary(); }
    $('condition').disabled = $('project').value !== 'microgravity';
  });
  $('start').onclick = action(async () => {
    $('error').hidden = true;
    const run = await api('/api/start', {project: $('project').value, duration: Number($('duration').value),
      condition: Number($('condition').value), speed: Number($('simSpeed').value), fault: $('fault').value, seed: 7});
    await refreshLibrary(); await selectRun(run.id, true);
  });
  $('stop').onclick = action(async () => { await api('/api/stop', {id:view.run.id}); await poll(); await refreshLibrary(); });
  $('play').onclick = () => {
    if (!view.run) return;
    view.following = false;
    if (view.cursor >= view.run.duration) view.cursor = 0;
    view.playing = !view.playing;
    render(); poll().catch(showError);
  };
  $('seek').oninput = event => seek(Number(event.target.value));
  $('window').onchange = render;
  $('baseline').onchange = action(async () => {
    const id = $('baseline').value;
    view.baseline = id ? await api('/api/run/' + id) : null;
    if (view.baseline) {
      const other = view.baseline;
      const compatible = other.config.channels.every(c => view.run.config.channels.some(a => a.id === c.id && a.unit === c.unit));
      if (!compatible || other.calibration !== view.run.calibration) {
        view.baseline = null; $('baseline').value = ''; throw new Error('Overlay refused: incompatible channel units or calibration');
      }
    }
    $('compareNote').hidden = !view.baseline;
    $('compareNote').textContent = 'Dashed = baseline, aligned by source time only. Both examples are synthetic; this is not an experimental comparison.';
    render();
  });
  $('noteForm').onsubmit = action(async event => {
    event.preventDefault();
    const text = $('note').value.trim(); if (!text) return;
    await api('/api/note', {id:view.run.id, t:view.cursor, text});
    $('note').value = ''; await poll();
  });
  $('import').onclick = () => $('csvFile').click();
  $('csvFile').onchange = action(async () => {
    const file = $('csvFile').files[0]; if (!file) return;
    if (file.size > 1900000) throw new Error('Demo CSV import limit is 1.9 MB');
    const run = await api('/api/import', {project:$('project').value, csv:await file.text()});
    await refreshLibrary(); await selectRun(run.id); $('csvFile').value = '';
  });
  window.addEventListener('resize', render);
document.addEventListener('visibilitychange',()=>{if(!document.hidden){renderHealth();render();}});
  let last = performance.now();
  function tick() {
    const now = performance.now();
    if (view.playing && view.run) {
      view.cursor = Math.min(view.run.frames.at(-1)?.t || 0, view.cursor + (now - last) / 1000 * Number($('speed').value));
      if (view.cursor >= (view.run.frames.at(-1)?.t || 0)) view.playing = false;
      render();
    }
    last = now;
  }
  // A hidden browser tab suspends animation frames, but replay time must still advance.
  setInterval(tick, 100);
  // A page hidden behind another app-shell tab (orbitalEmbed.active === false) stops fetching until shown again.
  setInterval(() => {if(view.run && (view.playing || view.run.status==='acquiring') && window.orbitalEmbed?.active!==false)poll().catch(showError);}, 300);
}
window.addEventListener('error', event => { view.errors.push(event.message); });
window.addEventListener('unhandledrejection', event => showError(event.reason));
initialize().catch(showError);
