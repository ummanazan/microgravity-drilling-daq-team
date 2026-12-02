'use strict';
/* Drill tab (motor builds only). Reads /api/motor/state (4 times a second while visible) and sends the motor
   actions through /api/motor/command, /api/motor/params and /api/motor/stop. The server only passes them to
   the Teensy, which checks everything and answers ok or error; this page shows that answer as it is.
   STOP: the app's top bar has the STOP button on every tab (shell.js). Opened on its own (no shell), this page
   shows its own STOP button and handles Space and Esc itself, and starts the page heartbeat the server
   needs before it sends heartbeats to the Teensy. */
(() => {
  const q = id => document.getElementById(id);
  const embed = window.orbitalEmbed || {embedded: false, active: true};
  // Run parameters: name on the Teensy, label, unit shown, factor from shown unit to the integer sent.
  const PARAMS = [
    ['home', 'Home to the top switch first', 'flag', 1],
    ['start_um', 'Start depth (feed begins here)', 'mm', 1000],
    ['depth_um', 'Target depth', 'mm', 1000],
    ['approach_ums', 'Approach speed', 'mm/s', 1000],
    ['feed_ums', 'Drilling feed rate', 'mm/s', 1000],
    ['retract_ums', 'Retract speed', 'mm/s', 1000],
    ['spinup_ms', 'Spin-up wait', 's', 1000],
    ['dwell_ms', 'Dwell at depth', 's', 1000],
    ['time_ms', 'Drill time limit', 's', 1000],
    ['force_limit', 'Axial force limit (raw counts from the tare)', 'counts', 1],
    ['drill', 'Drill on during the run', 'flag', 1],
    ['drill_dir', 'Drill reverse', 'flag', 1],
  ];
  const state = {motor: null, formFilled: false, busy: false};

  function showError(text) {
    q('drillError').hidden = !text;
    q('drillError').textContent = text || '';
  }
  async function post(path, body) {
    const response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                        body: JSON.stringify(body || {})});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || path + ' failed (' + response.status + ')');
    return result;
  }
  function replyText(reply) {
    if (!reply) return '';
    if (reply.status === 'ok') return 'ok, state ' + reply.state;
    return `refused: ${reply.error}${reply.arg ? ' (' + reply.arg + ')' : ''}: ${reply.detail || ''}`;
  }
  async function command(action, params) {
    try {
      const reply = await post('/api/motor/command', {action, params: params || {}});
      showError(reply.status === 'ok' ? '' : `${action}: ${replyText(reply)}`);
      refresh();
      return reply;
    } catch (error) {
      showError(`${action}: ${error.message || error}`);
      return null;
    }
  }
  async function stop() {
    try { await post('/api/motor/stop'); } catch (error) { showError('STOP: ' + (error.message || error)); }
    refresh();
  }

  // ---- Parameters form
  function buildForm(params) {
    const form = q('paramForm');
    form.textContent = '';
    for (const [name, label, unit, factor] of PARAMS) {
      const id = 'p_' + name;
      const wrap = document.createElement('div');
      wrap.className = 'param';
      const lab = document.createElement('label');
      lab.htmlFor = id;
      lab.textContent = unit === 'flag' ? label : `${label} (${unit})`;
      let input;
      if (unit === 'flag') {
        input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = Boolean(params[name]);
      } else {
        input = document.createElement('input');
        input.type = 'number';
        input.min = '0';
        input.step = factor === 1 ? '1' : '0.001';
        input.value = String((params[name] ?? 0) / factor);
      }
      input.id = id;
      input.dataset.name = name;
      wrap.append(lab, input);
      form.append(wrap);
    }
    state.formFilled = true;
  }
  function formValues() {
    const values = {};
    for (const [name, , unit, factor] of PARAMS) {
      const input = q('p_' + name);
      if (unit === 'flag') { values[name] = input.checked ? 1 : 0; continue; }
      const number = Number(input.value);
      if (!Number.isFinite(number) || number < 0) throw new Error(`${name}: enter a number of 0 or more`);
      values[name] = Math.round(number * factor);
    }
    return values;
  }
  async function sendParams() {
    try {
      const result = await post('/api/motor/params', {values: formValues()});
      const refused = result.replies.find(r => r.status !== 'ok');
      showError(refused ? `${refused.name}: ${replyText(refused)}` : '');
      q('paramNote').textContent = refused ? `Stopped at ${refused.name}; the values before it were accepted.` :
        `All ${result.replies.length} values accepted by the Teensy.`;
      await command('status');
      return !refused;
    } catch (error) {
      showError(error.message || String(error));
      return false;
    }
  }

  // ---- Rendering
  const mm = um => (um / 1000).toFixed(3) + ' mm';
  function render(s) {
    state.motor = s;
    const ok = s && s.available && s.telemetry;
    q('drillUnavailable').hidden = Boolean(ok);
    q('drillWorkspace').hidden = !ok;
    if (!ok) { q('drillReason').textContent = s ? s.reason : 'The local server is not answering.'; return; }
    const t = s.telemetry;
    q('mState').textContent = t.state;
    q('mState').dataset.state = t.state;
    q('mReason').textContent = t.reason !== 'none' ? t.reason.replaceAll('_', ' ') : '';
    q('mSynthetic').hidden = !s.synthetic;
    q('mPos').textContent = `${mm(t.pos_um)} (${t.pos} steps)${t.homed ? ', homed' : ', not homed'}`;
    q('mDepth').textContent = mm(t.depth_um) + (t.run_ms ? `, run ${(t.run_ms / 1000).toFixed(1)} s` : '');
    q('mRate').textContent = `${(t.rate / 1000).toFixed(3)} mm/s ${t.rate > 0 ? 'down' : t.rate < 0 ? 'up' : ''}`;
    const enaWired = s.status && s.status.config && s.status.config.ena === 'wired';
    q('mFeed').textContent = enaWired ? (t.feed_en ? 'enabled (holding)' : 'disabled')
      : `ENA not wired: driver holds whenever powered (${t.feed_en ? 'armed' : 'not armed'})`;
    q('mDrill').textContent = t.drill ? (t.drill_rev ? 'on, reverse' : 'on, forward') : 'off';
    q('mForce').textContent = t.force.check ? `${t.force.delta} counts from tare (limit ${t.force.limit})`
                                            : 'check off (no axial ADC at arm, or not armed)';
    q('mLimits').textContent = `top ${t.in.top}, bottom ${t.in.bottom}`;
    q('mAlarm').textContent = `alarm ${t.in.alarm}, E-stop ${t.in.estop}`;
    const hb = s.heartbeat;
    q('mHeartbeat').textContent = (hb.error ? hb.error : `sent every ${hb.interval_s} s`) +
      `; Teensy last heard ${t.hb_ms < 0 ? 'never' : t.hb_ms + ' ms ago'} (stops after ${hb.teensy_timeout_ms} ms, policy ${t.pc_loss})`;
    q('mLast').textContent = `${t.last_reason.replaceAll('_', ' ')}, ${t.end.replaceAll('_', ' ')}`;
    const st = t.state, armedLike = st === 'ARMED' || st === 'DONE';
    q('armButton').disabled = st !== 'IDLE';
    q('resetButton').disabled = !(st === 'STOPPED' || st === 'FAULT');
    q('disarmButton').disabled = !(armedLike || st === 'STOPPED' || st === 'FAULT');
    for (const id of ['jogUp', 'jogDown', 'drillFwd', 'drillRev', 'startRun']) q(id).disabled = !armedLike;
    q('startRun').disabled = !armedLike || t.drill;
    if (s.status && !state.formFilled) buildForm(s.status.params);
    if (s.status) renderCeilings(s.status);
    renderLog(s.log);
  }
  function renderCeilings(status) {
    const rows = [];
    for (const [key, value] of Object.entries(status.ceilings || {})) rows.push([key.replaceAll('_', ' '), value]);
    const c = status.config || {};
    for (const key of ['firmware', 'pulses_per_rev', 'lead_um', 'limits', 'alarm', 'estop', 'pc_loss', 'hb_timeout_ms', 'tick_us', 'accel_ums2']) {
      if (key in c) rows.push([key.replaceAll('_', ' '), c[key]]);
    }
    if (c.pins) rows.push(['pins', Object.entries(c.pins).map(([k, v]) => `${k} ${v}`).join(', ')]);
    const body = q('ceilingRows');
    body.textContent = '';
    for (const [k, v] of rows) {
      const tr = document.createElement('tr');
      const a = document.createElement('td'), b = document.createElement('td');
      a.textContent = k; b.textContent = String(v);
      tr.append(a, b); body.append(tr);
    }
  }
  function renderLog(log) {
    const list = q('commandLog');
    list.textContent = '';
    if (!log || !log.length) { const li = document.createElement('li'); li.textContent = 'No commands yet.'; list.append(li); return; }
    for (const entry of log.slice().reverse()) {
      const li = document.createElement('li');
      const args = Object.entries(entry.args || {}).map(([k, v]) => `${k}=${v}`).join(' ');
      li.textContent = `${entry.action}${args ? ' ' + args : ''}: ${entry.status === 'ok' ? 'ok, ' + entry.state : `refused ${entry.error}: ${entry.detail || ''}`}`;
      if (entry.status !== 'ok') li.className = 'refused';
      list.append(li);
    }
  }

  let polling = false;
  async function refresh() {
    if (polling) return;
    polling = true;
    try {
      const response = await fetch('/api/motor/state');
      render(await response.json());
    } catch (error) {
      render(null);
    } finally {
      polling = false;
    }
  }

  // ---- Buttons
  q('armButton').onclick = () => command('arm');
  q('resetButton').onclick = () => command('reset');
  q('disarmButton').onclick = () => command('disarm');
  const jog = dir => command('jog', {dir, um: Number(q('jogDistance').value), ums: Number(q('jogSpeed').value)});
  q('jogUp').onclick = () => jog('up');
  q('jogDown').onclick = () => jog('down');
  q('drillFwd').onclick = () => command('drill', {on: 1, dir: 'fwd'});
  q('drillRev').onclick = () => command('drill', {on: 1, dir: 'rev'});
  q('drillOff').onclick = () => command('drill', {on: 0});
  q('sendParams').onclick = sendParams;
  q('startRun').onclick = async () => { if (await sendParams()) await command('start'); };
  q('paramForm').addEventListener('submit', event => event.preventDefault());

  // ---- Opened on its own (not inside the app shell): own STOP button, keys and page heartbeat
  if (!embed.embedded) {
    q('pageStop').hidden = false;
    q('pageStop').onclick = stop;
    document.addEventListener('keydown', event => {
      const typing = event.target.closest && event.target.closest('input[type=number], input[type=text], textarea, select');
      if (event.key === 'Escape' || (event.key === ' ' && !typing)) {
        if (!state.motor || !state.motor.available) return;
        event.preventDefault();
        stop();
      }
    }, true);
    try { new Worker('/motor-heartbeat-worker.js'); } catch (error) { showError('Heartbeat worker unavailable: ' + error); }
  }

  refresh();
  setInterval(() => { if (embed.active || !embed.embedded) refresh(); }, 250);
})();
