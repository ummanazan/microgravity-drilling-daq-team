'use strict';
/* Heartbeat for the app window. shell.js starts this as a Web Worker, which keeps a steady 2 second
   timer even when the window is minimized (browsers slow down ordinary page timers in hidden windows).
   When the server runs with --app-mode it stops itself about 15 s after the last heartbeat, so closing
   the window leaves no server process behind. Without --app-mode the heartbeat is simply ignored.
   A window the desktop app opened starts this worker as heartbeat-worker.js?window=<32 hex> and every
   beat carries that id, so the app can ignore its own window's beats after closing it (on a Mac the
   closed window's page, and this worker, keep running). Without an id the beat body is {}. */
const windowId = new URLSearchParams(self.location.search).get('window') || '';
const body = JSON.stringify(/^[0-9a-f]{32}$/.test(windowId) ? {window: windowId} : {});
function beat() {
  fetch('/api/app/heartbeat', {method: 'POST', headers: {'Content-Type': 'application/json'}, body})
    .catch(() => {});  // the server may already have stopped; the shell shows that separately
}
beat();
setInterval(beat, 2000);
