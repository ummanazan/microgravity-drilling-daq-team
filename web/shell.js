'use strict';
/* App shell: one window, one top bar, four tabs.

   How it works
   - Each tab shows an existing page in an <iframe> from the same local server. A tab's iframe is
     created the first time the tab is opened and then kept (only hidden) when you switch away, so a
     running replay, a half-filled form or a scroll position survives tab changes.
   - The URL hash (#connect, #checks, #live, #review) names the open tab, so a reload keeps it.
   - "?embed=1" tells a page it is inside the shell (see embed.js): it hides its own header and the
     parts that belong to another tab. The Live and Review tabs are the same Mission Control page
     with "&view=live" or "&view=review".
   - Pages talk to the shell with window.postMessage (switch tab, report SYNTHETIC sources); the shell
     tells each page whether it is the visible tab so hidden tabs stop polling the server.
   - Settings (skin, effects) are stored in localStorage; pages pick up changes through "storage" events.
   - A Web Worker (heartbeat-worker.js) pings the server every 2 s. With --app-mode the server stops
     itself when the pings stop, which happens when this window is closed. A desktop app window adds
     its window id ("?window=" in the page URL) to every ping. */
(() => {
  const q = id => document.getElementById(id);
  const TABS = {
    connect: {src: '/connections?embed=1', title: 'Connect: choose and connect a data source'},
    checks: {src: '/bringup?embed=1', title: 'Checks: hardware bring-up checks'},
    // allow: the Live tab may ask for the camera (its Enable camera button); the browser or window
    // still asks the user for permission the first time.
    live: {src: '/mission?embed=1&view=live', title: 'Live: the current stream', allow: 'camera'},
    review: {src: '/mission?embed=1&view=review', title: 'Review: recorded runs'},
    // Motor builds only: the tab link is shown while the connected Teensy reports a motor build.
    drill: {src: '/drill?embed=1', title: 'Drill: feed and drill motors (motor build)'},
  };
  const DEFAULT_TAB = 'connect';
  const frames = {};            // tab name -> <iframe>, filled lazily
  const frameSources = {};      // tab name -> SYNTHETIC sources reported by that page ('selected run', ...)
  const shell = {tab: null, serial: null, controller: null, online: true, errors: []};
  window.orbitalShell = shell;  // handy for browser checks and debugging

  // ---- Settings (skin and background effects), shared with the pages through localStorage
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  function readSetting(key, allowed, fallback) {
    let value = null;
    try { value = localStorage.getItem(key); } catch {}
    return allowed.includes(value) ? value : fallback;
  }
  function writeSetting(key, value) { try { localStorage.setItem(key, value); } catch {} }
  const SKINS = ['orbital', 'space', 'nebula', 'cinema', 'lab'];
  const EFFECTS = ['off', 'static', 'animated'];
  // "Animated" falls back to "still" when Windows asks for reduced motion.
  const effectiveEffects = () => reducedMotion.matches && q('effects').value === 'animated' ? 'static' : q('effects').value;
  function applySettings() {
    document.body.dataset.skin = q('skin').value;
    document.body.dataset.effects = effectiveEffects();
    background.schedule();
  }
  q('skin').value = readSetting('orbital.skin', SKINS, 'orbital');
  q('effects').value = readSetting('orbital.effects', EFFECTS, 'static');
  q('skin').onchange = () => { writeSetting('orbital.skin', q('skin').value); applySettings(); };
  q('effects').onchange = () => { writeSetting('orbital.effects', q('effects').value); applySettings(); };
  reducedMotion.addEventListener('change', applySettings);
  document.addEventListener('pointerdown', event => {
    if (q('settingsMenu').open && !q('settingsMenu').contains(event.target)) q('settingsMenu').open = false;
  });

  // ---- Space background (background.js). The planet follows the gravity condition chosen on Live.
  const background = window.OrbitalBackground({
    canvas: q('bgCanvas'), video: q('bgVideo'),
    getSkin: () => q('skin').value,
    getEffects: effectiveEffects,
    getCondition: () => readSetting('orbital.condition', ['0.16', '0.38', '0', '1'], '0.16'),
    isActive: () => shell.controller?.state === 'RUNNING' || Boolean(shell.serial?.recording),
  });
  window.addEventListener('storage', event => {
    if (event.key === 'orbital.condition') background.draw();
  });

  // ---- Tabs
  function frameFor(tab) {
    if (!frames[tab]) {
      const frame = document.createElement('iframe');
      frame.src = TABS[tab].src;
      frame.title = TABS[tab].title;
      if (TABS[tab].allow) frame.allow = TABS[tab].allow;
      frame.dataset.tab = tab;
      // When the page finishes loading, tell it whether it is the visible tab.
      frame.addEventListener('load', () => postTo(tab, {type: 'orbital:active', active: shell.tab === tab}));
      q('frames').append(frame);
      frames[tab] = frame;
    }
    return frames[tab];
  }
  function postTo(tab, message) {
    frames[tab]?.contentWindow?.postMessage(message, location.origin);
  }
  function showTab(tab) {
    if (!TABS[tab]) tab = DEFAULT_TAB;
    shell.tab = tab;
    frameFor(tab);
    for (const [name, frame] of Object.entries(frames)) {
      frame.hidden = name !== tab;
      postTo(name, {type: 'orbital:active', active: name === tab});
    }
    for (const link of document.querySelectorAll('.tab')) {
      link.setAttribute('aria-selected', String(link.dataset.tab === tab));
    }
    renderProvenance();
  }
  function tabFromHash() { return location.hash.replace('#', ''); }
  window.addEventListener('hashchange', () => showTab(tabFromHash()));

  // Messages from the pages inside the frames. Only our own frames on this origin are trusted.
  window.addEventListener('message', event => {
    if (event.origin !== location.origin) return;
    const tab = Object.keys(frames).find(name => frames[name].contentWindow === event.source);
    if (!tab) return;
    const message = event.data || {};
    if (message.type === 'orbital:navigate' && TABS[message.tab]) {
      if (message.run && /^[a-f0-9]{32}$/.test(message.run)) openRun(message.run);
      else location.hash = message.tab;
    } else if (message.type === 'orbital:motor-key' && ['Escape', ' '].includes(message.key)) {
      motorKey(message.key, message.typing === true);
    } else if (message.type === 'orbital:provenance' && Array.isArray(message.sources)) {
      frameSources[tab] = message.sources.map(String);
      renderProvenance();
    }
  });
  // Open a recorded run on the Review tab. A new Review frame gets the run in its URL; an existing
  // one is asked to select it.
  function openRun(runId) {
    if (frames.review) postTo('review', {type: 'orbital:select-run', run: runId});
    else TABS.review.src = '/mission?embed=1&view=review&run=' + runId;
    location.hash = 'review';
  }

  // ---- Top bar status: which source is connected, and whether anything shown is SYNTHETIC
  async function getJSON(path) {
    const response = await fetch(path);
    if (!response.ok) throw new Error(path + ' failed (' + response.status + ')');
    return response.json();
  }
  function renderStatus() {
    const dot = q('liveDot'), text = q('linkStatus');
    const c = shell.controller, s = shell.serial;
    dot.className = 'dot';
    if (!shell.online) {
      dot.classList.add('offline'); text.textContent = 'LOCAL SERVER OFFLINE';
    } else if (c && c.state !== 'DISCONNECTED') {
      text.textContent = `VIRTUAL RIG / ${c.state.replaceAll('_', ' ')}`;
      if (c.healthy) dot.classList.add('ok');
    } else if (s && s.state !== 'DISCONNECTED') {
      const name = (s.manifest?.device_id || 'USB DEVICE').toUpperCase();
      const degraded = (s.channels || []).some(ch => ch.state !== 'valid');
      text.textContent = `${name} / ${s.state.replaceAll('_', ' ')}${s.recording ? ' / RECORDING' : ''}${degraded && s.state === 'STREAMING' ? ' / CHANNEL WARNING' : ''}`;
      if (s.state === 'STREAMING' && !degraded) dot.classList.add('ok');
    } else {
      text.textContent = 'NO DEVICE';
    }
    q('shellNotice').hidden = shell.online;
    q('shellNotice').textContent = 'The local DAQ server is not responding. If it was stopped, close this window and start Orbital DAQ again.';
  }
  // Same rule as Mission Control: the label follows the data, never the UI. The live stream and the
  // virtual rig are checked here; "selected run" comes from the visible Live or Review page.
  function renderProvenance() {
    const sources = [];
    const s = shell.serial, c = shell.controller;
    if (s && !['DISCONNECTED', 'ERROR'].includes(s.state) &&
        (s.provenance === 'SYNTHETIC' || (s.channels || []).some(ch => ch.provenance === 'SYNTHETIC'))) sources.push('live stream');
    if (c && c.state !== 'DISCONNECTED') sources.push('virtual rig');
    if ((frameSources[shell.tab] || []).includes('selected run')) sources.push('selected run');
    q('provenanceBadge').hidden = !sources.length;
    q('provenanceBadge').textContent = 'SYNTHETIC: ' + sources.join(' + ');
  }
  // ---- Motor package (motor builds only). The STOP bar shows on every tab while the connected Teensy reports a
  // motor build. Click, Space or Esc sends STOP at once. While the bar is shown, Space never presses a focused
  // button (it means STOP); inside a number or text field only Esc stops. Pages inside the frames forward the
  // same keys (embed.js), because key presses in a frame do not reach this document.
  shell.motor = null;
  function motorActive() { return Boolean(shell.motor && shell.motor.available); }
  async function motorStop() {
    try {
      const response = await fetch('/api/motor/stop', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || 'failed (' + response.status + ')');
      shell.lastStop = result;
    } catch (error) {
      shell.errors.push('STOP: ' + (error.message || error));
      shell.stopError = {text: 'STOP NOT SENT: ' + (error.message || error) + '. Use the lab supply switch.', at: Date.now()};
    }
    pollMotor();
  }
  function isTyping(target) {
    return Boolean(target && target.closest && target.closest('input[type=number], input[type=text], textarea, select'));
  }
  function motorKey(key, typing) {
    if (!motorActive()) return false;
    if (key === 'Escape' || (key === ' ' && !typing)) { motorStop(); return true; }
    return false;
  }
  document.addEventListener('keydown', event => {
    if ((event.key === 'Escape' || event.key === ' ') && motorKey(event.key, isTyping(event.target))) event.preventDefault();
  }, true);
  q('motorStop').onclick = motorStop;
  function renderMotor() {
    const active = motorActive();
    q('motorBar').hidden = !active;
    document.body.classList.toggle('motor-active', active);
    q('tab-drill').hidden = !active;
    for (const tab of Object.keys(frames)) postTo(tab, {type: 'orbital:motor', active});
    if (!active) return;
    if (shell.stopError && Date.now() - shell.stopError.at < 10000) {   // a failed STOP stays on screen for 10 s
      q('motorBarState').textContent = shell.stopError.text;
      q('motorBarState').classList.add('latched');
      return;
    }
    const t = shell.motor.telemetry;
    if (!t) return;
    const latched = t.state === 'STOPPED' || t.state === 'FAULT';
    q('motorBarState').classList.toggle('latched', latched);
    q('motorBarState').textContent = `MOTOR ${t.state}${t.reason !== 'none' ? ' (' + t.reason.replaceAll('_', ' ') + ')' : ''}` +
      ` / ${(t.pos_um / 1000).toFixed(3)} mm / drill ${t.drill ? 'ON' : 'off'}${shell.motor.synthetic ? ' / SYNTHETIC' : ''}`;
  }
  let motorPolling = false;
  async function pollMotor() {
    if (motorPolling) return;
    motorPolling = true;
    try { shell.motor = await getJSON('/api/motor/state'); } catch { shell.motor = null; }
    finally { motorPolling = false; renderMotor(); }
  }

  let polling = false;
  async function poll() {
    if (polling) return;
    polling = true;
    try {
      shell.serial = await getJSON('/api/connections/state');
      shell.controller = await getJSON('/api/controller');
      shell.online = true;
    } catch (error) {
      shell.online = false;
      shell.errors.push(String(error.message || error));
    } finally {
      polling = false;
      renderStatus(); renderProvenance();
    }
  }

  // Settings menu: where recorded runs are saved and why that folder, a button that shows the folder
  // in Explorer, a button to pick another folder, and whether USB devices can be used. The server
  // only ever opens its own data folder, and only the desktop window can show a folder dialog.
  const DATA_DIR_SOURCES = {
    default: 'Default folder for your user on this computer.',
    saved: 'Chosen with Change data folder; remembered on this computer.',
    environment: 'Set by DAQ_DATA_DIR (environment or .env), which always wins. Remove it to use Change data folder.',
    'command line': 'Given when the server was started (--data-dir or a test fixture); fixed for this session.',
  };
  async function showAppInfo() {
    try {
      const info = await getJSON('/api/app/info');
      q('appInfo').textContent = `Data folder: ${info.data_dir}`;
      q('dataDirNote').textContent = info.data_dir_notice || DATA_DIR_SOURCES[info.data_dir_source] || '';
      q('usbInfo').textContent = info.usb_available ? 'USB support: available.' : 'USB support: unavailable (' + info.usb_note + ')';
      q('openDataFolder').hidden = !info.can_open_data_dir;
      q('openDataFolder').onclick = () => openDataFolder(info.data_dir);
      // Hidden without the desktop window (plain portable_server.py in a browser has no folder dialog).
      q('changeDataFolder').hidden = !info.can_change_data_dir;
      q('changeDataFolder').disabled = ['environment', 'command line'].includes(info.data_dir_source);
      q('changeDataFolder').onclick = changeDataFolder;
    } catch {}
  }
  // The server refuses while a device, the virtual rig or a recording is active and says why. After a
  // switch the whole window reloads so every tab lists the runs of the new folder.
  async function changeDataFolder() {
    const button = q('changeDataFolder');
    button.disabled = true;
    q('dataDirNote').textContent = 'Choose a folder in the dialog...';
    try {
      const response = await fetch('/api/app/change-data-folder', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: '{}'});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'failed (' + response.status + ')');
      if (!result.changed) { await showAppInfo(); return; }
      q('appInfo').textContent = `Data folder: ${result.data_dir}`;
      q('dataDirNote').textContent = 'Data folder changed. Earlier runs stay in the old folder. Reloading...';
      setTimeout(() => location.reload(), 1200);
    } catch (error) {
      shell.errors.push('Change data folder: ' + (error.message || error));
      q('dataDirNote').textContent = 'Data folder not changed: ' + (error.message || error);
      button.disabled = false;
    }
  }
  async function openDataFolder(path) {
    try {
      const response = await fetch('/api/app/open-data-folder', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({path})});
      if (!response.ok) throw new Error((await response.json()).error || 'failed (' + response.status + ')');
    } catch (error) {
      shell.errors.push('Open data folder: ' + (error.message || error));
      q('usbInfo').textContent = 'Could not open the data folder: ' + (error.message || error);
    }
  }

  // ---- Start
  applySettings();
  showTab(tabFromHash() || DEFAULT_TAB);
  poll(); setInterval(poll, 1000);
  pollMotor(); setInterval(pollMotor, 500);
  // Page heartbeat for the motor package: the server only sends the Teensy its heartbeat while a window with
  // the STOP bar is open (motor-heartbeat-worker.js; a Worker keeps its timer in a minimized window).
  try { new Worker('/motor-heartbeat-worker.js'); } catch (error) { shell.errors.push('Motor heartbeat worker unavailable: ' + error); }
  showAppInfo();
  // The desktop app opens this page as /?window=<32 hex>, a per-launch window id. The worker repeats it in
  // every heartbeat so the app can ignore this window's beats once it has closed it (on a Mac the page
  // keeps running after the window closes). A browser tab has no id and beats without one.
  const windowId = new URLSearchParams(location.search).get('window') || '';
  const heartbeat = /^[0-9a-f]{32}$/.test(windowId) ? '/heartbeat-worker.js?window=' + windowId : '/heartbeat-worker.js';
  try { new Worker(heartbeat); } catch (error) { shell.errors.push('Heartbeat worker unavailable: ' + error); }
})();
