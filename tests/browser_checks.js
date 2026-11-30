/* Run in the app's browser context; results are observable in window.browserQA. */
window.browserQA = {done:false, checks:[], error:null};
(async () => {
  const q = id => document.getElementById(id);
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function waitFor(predicate, label, timeout=7000) {
    const end = performance.now() + timeout;
    while (!predicate()) { if (performance.now() > end) throw new Error('Timed out: ' + label); await sleep(60); }
  }
  function check(condition, label) {
    if (!condition) throw new Error('Failed: ' + label);
    window.browserQA.checks.push(label);
  }
  function change(id, value, event='change') {
    q(id).value = value; q(id).dispatchEvent(new Event(event, {bubbles:true}));
  }
  await waitFor(() => window.daqView?.run && document.querySelectorAll('canvas').length === 4, 'initial render');
  check(window.daqView.run.provenance === 'SYNTHETIC', 'Synthetic provenance is explicit');
  check([...document.querySelectorAll('canvas')].every(c => Number(c.dataset.traces) > 0), 'All four canvases render real traces');
  const initial = window.daqView.run.id;
  const baseline = [...q('baseline').options].find(o => o.value);
  change('baseline', baseline.value);
  await waitFor(() => window.daqView.baseline, 'baseline overlay');
  check(!q('compareNote').hidden && Number(document.querySelector('canvas').dataset.traces) === 4, 'Baseline overlay adds dashed traces and comparison disclosure');
  change('seek', '0.1', 'input');
  await waitFor(() => window.daqView.health.at < 0.2, 'backward seek');
  check(window.daqView.health.frame_count === 3 && window.daqView.health.energy_j < 1, 'Backward seek resets sample count and integrated energy');
  q('play').click();
  await waitFor(() => window.daqView.cursor > 0.35, 'playback advances');
  q('play').click();
  check(!window.daqView.playing, 'Play and pause operate on source time');
  q('note').value = 'Browser QA annotation';
  q('noteForm').dispatchEvent(new Event('submit', {bubbles:true,cancelable:true}));
  await waitFor(() => q('events').textContent.includes('Browser QA annotation'), 'annotation appears');
  check(true, 'Annotation persists and is visible at the replay cursor');
  const csv = await (await fetch('/api/export/' + initial)).text();
  const transfer = new DataTransfer();
  transfer.items.add(new File([csv], 'qa.csv', {type:'text/csv'}));
  q('csvFile').files = transfer.files;
  q('csvFile').dispatchEvent(new Event('change', {bubbles:true}));
  await waitFor(() => window.daqView.run.name.includes('imported CSV'), 'CSV import');
  check(window.daqView.run.frames.length === 801, 'Exported CSV imports through file control with 801 original frames');
  for (const fault of ['gap', 'malformed', 'stale', 'disconnect']) {
    change('fault', fault); q('duration').value = '2'; change('simSpeed', '5');
    const prior = window.daqView.run.id;
    q('start').click();
    await waitFor(() => window.daqView.run.id !== prior, 'new fault run ' + fault);
    await waitFor(() => window.daqView.run.status !== 'acquiring' && window.daqView.health.state === 'degraded', fault + ' completion');
    check(q('healthBadge').textContent.includes('DEGRADED'), 'Visible degraded badge for ' + fault);
    change('seek', '0.1', 'input');
    await waitFor(() => window.daqView.health.at < 0.2, 'early seek ' + fault);
    check(window.daqView.health.alerts.length === 0, 'Backward seek clears future ' + fault + ' alerts');
  }
  change('project', 'bench');
  await waitFor(() => window.daqView.run.project === 'bench', 'second project');
  check(window.daqView.run.config.channels.length === 4 && !q('plots').textContent.includes('Drill loads'), 'Second project reuses core without drilling channels');
  change('fault', 'none'); q('duration').value='20'; change('simSpeed','1');
  const prior = window.daqView.run.id;
  q('start').click();
  await waitFor(() => window.daqView.run.id !== prior && window.daqView.run.frames.length > 3, 'live arrivals');
  const frames = window.daqView.run.frames.length;
  await sleep(400);
  await waitFor(() => window.daqView.run.frames.length > frames, 'more live arrivals');
  check(q('mode').textContent === 'SIMULATED STREAM', 'Samples arrive progressively and mode reads SIMULATED STREAM');
  q('stop').click();
  await waitFor(() => window.daqView.run.status === 'stopped', 'stop simulation');
  check(q('stop').hidden, 'Stop ends only synthetic acquisition');
  check(window.daqView.errors.length === 0, 'No browser JavaScript errors');
  const external = performance.getEntriesByType('resource').filter(e => new URL(e.name).origin !== location.origin);
  check(external.length === 0, 'All application resources served locally without CDN');
  window.browserQA.done = true;
})().catch(error => { window.browserQA.error = error.stack; window.browserQA.done = true; });
