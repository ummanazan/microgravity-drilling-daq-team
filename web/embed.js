'use strict';
/* Shared by the Mission Control, Connect and Checks pages. Loaded in <head> (not deferred) so the page
   never flashes its own header before hiding it.

   1. Embed mode. The app shell (shell.js) shows each page in an <iframe> with "?embed=1" in the URL,
      and "&view=live" or "&view=review" for the two Mission Control tabs. This script adds the classes
      "embed" and "view-live" / "view-review" to <html>; each page's CSS uses them to hide its own header,
      cross-page links and the sections that belong to another tab.
   2. Skin. The visual skin is stored in localStorage ("orbital.skin"). It is applied to <html> here and
      re-applied when the shell's Settings menu changes it (browsers send a "storage" event to every
      other page of the same site when localStorage changes).
   3. Messages to and from the shell (window.postMessage, same origin only):
        page  -> shell  {type:'orbital:navigate', tab, run?}   switch tab (links to another page)
        page  -> shell  {type:'orbital:provenance', sources}   SYNTHETIC sources for the top-bar badge
        shell -> page   {type:'orbital:active', active}        this tab was shown or hidden
        shell -> page   {type:'orbital:select-run', run}       open a recorded run (Review tab)
        shell -> page   {type:'orbital:motor', active}         a motor build is connected (STOP bar shown)
        page  -> shell  {type:'orbital:motor-key', key, typing} Space or Esc pressed while the STOP bar is shown
      Pages read the result through window.orbitalEmbed and the "orbital:active" / "orbital:select-run"
      window events. Outside the shell all of this is inactive and the pages behave as before. */
(() => {
  const params = new URLSearchParams(location.search);
  const embedded = params.get('embed') === '1' && window.parent !== window;
  const view = embedded && ['live', 'review'].includes(params.get('view')) ? params.get('view') : '';
  const root = document.documentElement;
  if (embedded) root.classList.add('embed');
  if (view) root.classList.add('view-' + view);

  function storedSkin() {
    try { return localStorage.getItem('orbital.skin') || 'orbital'; } catch { return 'orbital'; }
  }
  root.dataset.skin = storedSkin();
  window.addEventListener('storage', event => {
    if (event.key === 'orbital.skin') root.dataset.skin = event.newValue || 'orbital';
  });

  function send(type, data) {
    if (embedded) window.parent.postMessage({type: 'orbital:' + type, ...data}, location.origin);
  }
  const embed = {embedded, view, active: true, motor: false, send};
  window.orbitalEmbed = embed;

  window.addEventListener('message', event => {
    if (event.origin !== location.origin || event.source !== window.parent) return;
    const message = event.data || {};
    if (message.type === 'orbital:active') {
      embed.active = message.active === true;
      window.dispatchEvent(new CustomEvent('orbital:active', {detail: embed.active}));
    } else if (message.type === 'orbital:motor') {
      embed.motor = message.active === true;
    } else if (message.type === 'orbital:select-run' && /^[a-f0-9]{32}$/.test(message.run || '')) {
      window.dispatchEvent(new CustomEvent('orbital:select-run', {detail: message.run}));
    }
  });

  // Motor builds: while the shell shows the STOP bar, Space and Esc in this frame mean STOP (the shell sends it).
  // Space then never presses a focused button; inside a number or text field only Esc stops.
  if (embedded) {
    document.addEventListener('keydown', event => {
      if (!embed.motor || (event.key !== 'Escape' && event.key !== ' ')) return;
      const typing = Boolean(event.target.closest && event.target.closest('input[type=number], input[type=text], textarea, select'));
      if (event.key === ' ' && typing) return;
      event.preventDefault();
      send('motor-key', {key: event.key, typing});
    }, true);
  }

  // Inside the shell, a link to another page switches the shell tab instead of loading that page
  // inside this frame. "/mission?run=<id>" opens that run on the Review tab.
  const TAB_FOR_PAGE = {'/': 'live', '/mission': 'live', '/connections': 'connect', '/bringup': 'checks', '/drill': 'drill'};
  if (embedded) {
    document.addEventListener('click', event => {
      const link = event.target.closest && event.target.closest('a[href]');
      if (!link || link.target || link.hasAttribute('download') || event.defaultPrevented) return;
      const url = new URL(link.href, location.href);
      const tab = url.origin === location.origin ? TAB_FOR_PAGE[url.pathname] : undefined;
      if (!tab) return;
      event.preventDefault();
      const run = url.searchParams.get('run');
      send('navigate', run ? {tab: 'review', run} : {tab});
    });
  }
})();
