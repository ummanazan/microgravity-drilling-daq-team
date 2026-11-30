'use strict';
/* Heartbeat for the app window. shell.js starts this as a Web Worker, which keeps a steady 2 second
   timer even when the window is minimized (browsers slow down ordinary page timers in hidden windows).
   When the server runs with --app-mode it stops itself about 15 s after the last heartbeat, so closing
   the window leaves no server process behind. Without --app-mode the heartbeat is simply ignored. */
function beat() {
  fetch('/api/app/heartbeat', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})
    .catch(() => {});  // the server may already have stopped; the shell shows that separately
}
beat();
setInterval(beat, 2000);
