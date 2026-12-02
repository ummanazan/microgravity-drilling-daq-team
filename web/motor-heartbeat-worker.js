'use strict';
/* Page heartbeat for the motor package. The app shell (and the Drill page opened on its own) start this as a Web
   Worker, which keeps a steady timer even when the window is minimized. Every 500 ms it tells the local server
   that a page with the STOP button is open. The server sends the Teensy its own heartbeat (every 200 ms) only
   while these keep coming (tools/daqlink/motor_api.py, 3 s window), so closing every app window, or a crashed
   server, makes the Teensy see the PC as lost and stop the motors (no hardware E-stop yet). */
function beat() {
  fetch('/api/motor/heartbeat', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})
    .catch(() => {});
}
beat();
setInterval(beat, 500);
