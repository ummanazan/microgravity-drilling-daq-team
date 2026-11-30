'use strict';
/* Workspace layout is independent of acquisition: hiding a panel never stops a run. */
(() => {
  const q = id => document.getElementById(id);
  const grid = q('missionGrid');
  const names = ['imu', 'video', 'signals'];
  const sections = {procedure:q('operationPanel'), events:q('runEventsPanel'), help:q('projectHelp')};
  const panel = id => grid.querySelector(`[data-panel="${id}"]`);
  const bucket = () => innerWidth < 760 ? 'compact' : innerWidth < 1440 ? 'laptop' : 'wide';
  // Inside the app shell the Live and Review tabs are two copies of this page; each keeps its own layout.
  const embedView = window.orbitalEmbed?.view || '';
  const layoutKey = () => `orbital.workspace.v2.${embedView ? embedView + '.' : ''}${q('project').value || 'microgravity'}.${bucket()}`;
  const clamp = (value, min, max, fallback) => Number.isFinite(value) ? Math.max(min, Math.min(max,value)) : fallback;
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  let state, currentKey, resizeTimer, redrawPending=false, plotObservers=[];
  function read(key) { try { return JSON.parse(localStorage.getItem(key) || 'null'); } catch { return null; } }
  function write(key, value) {
    try { localStorage.setItem(key,JSON.stringify(value)); }
    catch { q('workspaceNotice').textContent='Layout could not be saved in this browser. Your run data is unaffected.'; }
  }
  function defaults() {
    const value={version:2, nav:innerWidth>=900, inspector:innerWidth>=1440, navWidth:232, inspectorWidth:250,
      locked:false, ratio:50, focus:false, focusRestore:null, sections:{procedure:false,events:false,help:false}, plots:{},
      order:innerWidth<1440?['signals','imu','video']:[...names],
      panels:Object.fromEntries(names.map(id=>[id,{width:null,height:null,hidden:innerWidth<1440 && id!=='signals',minimized:false}]))};
    if (embedView==='live') {
      // Live tab: signals, IMU, the camera panel (no camera opens until Enable camera is pressed) and
      // the device health inspector; the virtual procedure deck shows in simulation.
      value.inspector=innerWidth>=900; value.sections.procedure=true;
      value.panels.imu.hidden=false; value.panels.video.hidden=false;
    } else if (embedView==='review') {
      // Review tab: signals with the synchronized video panel and the run events list.
      value.sections.events=true; value.panels.video.hidden=false;
    }
    return value;
  }
  function normalize(saved) {
    const value=defaults();
    if (!saved || typeof saved!=='object') return value;
    for (const key of ['nav','inspector','locked','focus']) if (typeof saved[key]==='boolean') value[key]=saved[key];
    value.navWidth=clamp(saved.navWidth,180,380,232);
    value.inspectorWidth=clamp(saved.inspectorWidth,180,380,250);
    value.ratio=clamp(saved.ratio,10,90,50);
    for (const id of Object.keys(sections)) if (typeof saved.sections?.[id]==='boolean') value.sections[id]=saved.sections[id];
    if (Array.isArray(saved.order)) value.order=[...new Set([...saved.order.filter(id=>names.includes(id)),...names])];
    for (const id of names) {
      const p=saved.panels?.[id]; if (!p || typeof p!=='object') continue;
      value.panels[id]={width:clamp(p.width,240,5000,null),height:clamp(p.height,160,2400,null),
        hidden:p.hidden===true,minimized:p.minimized===true};
    }
    if (saved.focusRestore && typeof saved.focusRestore==='object') value.focusRestore=saved.focusRestore;
    for (const [key,p] of Object.entries(saved.plots||{})) if (/^plot-\d+$/.test(key) && p && typeof p==='object') {
      value.plots[key]={hidden:p.hidden===true,width:clamp(p.width,240,5000,null),height:clamp(p.height,180,1800,null)};
    }
    return value;
  }
  function redraw() {
    if (document.hidden || redrawPending) return;
    redrawPending=true;
    requestAnimationFrame(()=>{redrawPending=false;window.render?.();window.orbitalMission?.redrawIMU?.();});
  }
  function saveLayout() { if (state) write(layoutKey(),state); }
  function apply() {
    const root=document.documentElement;
    root.style.setProperty('--nav-width',state.navWidth+'px');
    root.style.setProperty('--inspect-width',state.inspectorWidth+'px');
    root.style.setProperty('--nav-space',state.nav?state.navWidth+'px':'0px');
    root.style.setProperty('--nav-gutter',state.nav?'7px':'0px');
    root.style.setProperty('--health-space',state.inspector?state.inspectorWidth+'px':'0px');
    root.style.setProperty('--health-gutter',state.inspector?'7px':'0px');
    document.querySelector('.sidebar').hidden=!state.nav;
    document.querySelector('.inspector').hidden=!state.inspector;
    q('navSplitter').hidden=!state.nav; q('inspectSplitter').hidden=!state.inspector;
    for (const [id,key] of [['toggleNav','nav'],['toggleInspector','inspector']]) {
      q(id).setAttribute('aria-expanded',String(state[key])); q(id).setAttribute('aria-pressed',String(state[key]));
    }
    document.body.classList.toggle('workspace-focus',state.focus);
    q('focusWorkspace').setAttribute('aria-pressed',String(state.focus));
    q('focusWorkspace').textContent=state.focus?'Exit focus':'Focus';
    for (const [id,element] of Object.entries(sections)) element.hidden=!state.sections[id];
    for (const id of state.order) grid.append(panel(id));
    for (const id of names) {
      const p=panel(id), value=state.panels[id];
      p.hidden=value.hidden; p.classList.toggle('minimized',value.minimized);
      p.style.width=value.width===null?'':value.width+'px';
      p.style.height=value.height===null?'':value.height+'px';
      const minimize=p.querySelector('[data-panel-action="minimize"]');
      minimize.textContent=value.minimized?'+':'−';
      minimize.title=(value.minimized?'Restore ':'Minimize ')+p.dataset.title;
      minimize.setAttribute('aria-label',minimize.title);
      minimize.setAttribute('aria-expanded',String(!value.minimized));
      p.querySelector('.panel-resize').disabled=state.locked || value.minimized;
      p.querySelector('.panel-handle').draggable=!state.locked;
      p.querySelectorAll('[data-panel-action="earlier"],[data-panel-action="later"]').forEach(b=>b.disabled=state.locked);
    }
    q('workspaceEmpty').hidden=names.some(id=>!state.panels[id].hidden);
    document.body.classList.toggle('layout-locked',state.locked);
    q('layoutLock').textContent=state.locked?'Unlock layout':'Lock layout';
    q('layoutLock').setAttribute('aria-pressed',String(state.locked)); q('panelRatio').disabled=state.locked;
    q('panelRatio').value=state.ratio;
    q('panelMenu').querySelectorAll('[data-panel-choice]').forEach(input=>input.checked=!state.panels[input.dataset.panelChoice].hidden);
    q('panelMenu').querySelectorAll('[data-section-choice]').forEach(input=>input.checked=state.sections[input.dataset.sectionChoice]);
    applyPlots();
    redraw();
  }
  function restoreLayout() {
    currentKey=layoutKey();
    let saved=read(currentKey);
    if (!saved) {
      const legacy=read(`orbital.layout.${q('project').value || 'microgravity'}.${innerWidth<760?'compact':'wide'}`);
      if (legacy && typeof legacy==='object') {
        saved={...defaults(),order:legacy.order,locked:legacy.locked,ratio:legacy.ratio,
          navWidth:parseFloat(legacy.nav),inspectorWidth:parseFloat(legacy.inspector),
          panels:Object.fromEntries(names.map(id=>[id,{height:legacy.heights?.[id]}]))};
      }
    }
    state=normalize(saved); apply();
  }
  function applyPlots() {
    const cards=[...q('plots').querySelectorAll('[data-plot-key]')];
    for (const card of cards) {
      const key=card.dataset.plotKey, value=state.plots[key] ||= {hidden:false,width:null,height:null};
      card.hidden=value.hidden===true;
      card.style.width=value.width?value.width+'px':''; card.style.height=value.height?value.height+'px':'';
      const choice=q('plotChoices').querySelector(`[data-plot-choice="${key}"]`);if(choice)choice.checked=!card.hidden;
      card.querySelector('.plot-resize').disabled=state.locked;
    }
    const empty=q('plotsEmpty');if(empty)empty.hidden=cards.some(card=>!card.hidden);
  }
  function restorePlots() {
    for (const value of Object.values(state.plots)) value.hidden=false;
    applyPlots();saveLayout();redraw();
  }
  function managePlots(plots) {
    plotObservers.forEach(observer=>observer.disconnect());plotObservers=[];
    if (currentKey!==layoutKey())restoreLayout();
    q('plotChoices').replaceChildren();
    for (const [index,plot] of plots.entries()) {
      const key='plot-'+index, card=plot.canvas.closest('.plot');card.dataset.plotKey=key;
      const value=()=>state.plots[key] ||= {hidden:false,width:null,height:null};
      const label=document.createElement('label'),choice=document.createElement('input');choice.type='checkbox';choice.dataset.plotChoice=key;
      choice.onchange=()=>{value().hidden=!choice.checked;applyPlots();saveLayout();redraw();};
      label.append(choice,document.createTextNode(plot.spec.name));q('plotChoices').append(label);
      const close=document.createElement('button');close.type='button';close.className='plot-close';close.textContent='×';close.ariaLabel='Close chart: '+plot.spec.name;
      close.onclick=()=>{value().hidden=true;applyPlots();saveLayout();};card.querySelector('.plot-head').append(close);
      const grip=document.createElement('button');grip.type='button';grip.className='plot-resize';grip.textContent='◢';grip.title=grip.ariaLabel='Resize chart: '+plot.spec.name+'. Drag or use arrow keys.';
      const resize=(width,height)=>{
        if(state.locked)return;
        const next=value();next.width=clamp(width,Math.min(240,q('plots').clientWidth),Math.max(240,q('plots').clientWidth),240);
        next.height=clamp(height,180,1800,275);card.style.width=next.width+'px';card.style.height=next.height+'px';redraw();
      };
      grip.onpointerdown=e=>{
        if(state.locked)return;e.preventDefault();const rect=card.getBoundingClientRect(),x=e.clientX,y=e.clientY;grip.setPointerCapture(e.pointerId);
        grip.onpointermove=move=>resize(rect.width+move.clientX-x,rect.height+move.clientY-y);
        const finish=()=>{grip.onpointermove=null;saveLayout();};grip.onpointerup=finish;grip.onpointercancel=finish;
      };
      grip.onkeydown=e=>{
        if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key))return;e.preventDefault();const rect=card.getBoundingClientRect(),step=e.shiftKey?64:16;
        resize(rect.width+(e.key==='ArrowRight'?step:e.key==='ArrowLeft'?-step:0),rect.height+(e.key==='ArrowDown'?step:e.key==='ArrowUp'?-step:0));saveLayout();
      };
      card.append(grip);
      const observer=new ResizeObserver(redraw);observer.observe(card);plotObservers.push(observer);
    }
    const empty=document.createElement('div');empty.id='plotsEmpty';empty.className='plots-empty';
    const button=document.createElement('button');button.type='button';button.textContent='Restore signal charts';button.onclick=restorePlots;
    empty.append(document.createTextNode(plots.length?'No charts open. ':'This run declares no charts. '));if(plots.length)empty.append(button);q('plots').append(empty);
    applyPlots();redraw();
  }
  q('restorePlots').onclick=restorePlots;
  q('closePanelMenu').onclick=()=>{q('panelMenu').open=false;};
  document.addEventListener('pointerdown',e=>{if(q('panelMenu').open && !q('panelMenu').contains(e.target))q('panelMenu').open=false;});
  function cameraVisible(id) {
    if (id==='video' && window.orbitalMission?.camera) {
      q('workspaceNotice').textContent='Stop the camera before hiding its panel. Data recording is independent of layout.';
      return false;
    }
    return true;
  }
  function showPanel(id, visible) {
    if (!names.includes(id) || (!visible && !cameraVisible(id))) return;
    state.panels[id].hidden=!visible;
    if (!visible) panel(id).classList.remove('maximized');
    apply(); saveLayout();
  }
  function maximize(p) {
    if (p.hidden) return;
    const active=!p.classList.contains('maximized');
    grid.querySelectorAll('.maximized').forEach(n=>n.classList.remove('maximized'));
    if (active) { state.panels[p.dataset.panel].minimized=false; apply(); p.classList.add('maximized'); }
    p.querySelector('.maximize').setAttribute('aria-pressed',String(active)); redraw();
  }
  function resizePanel(p,width,height) {
    const id=p.dataset.panel;
    if (state.locked || p.classList.contains('maximized') || state.panels[id].minimized) return;
    const value=state.panels[id];
    value.width=clamp(width,Math.min(240,grid.clientWidth),Math.max(240,grid.clientWidth),240);
    value.height=clamp(height,160,2400,320);
    p.style.width=value.width+'px'; p.style.height=value.height+'px'; redraw();
  }
  function movePanel(id,direction) {
    if (state.locked) return;
    const at=state.order.indexOf(id),to=at+direction;
    if (to<0 || to>=state.order.length) return;
    [state.order[at],state.order[to]]=[state.order[to],state.order[at]]; apply(); saveLayout();
  }
  for (const id of names) {
    const p=panel(id), header=p.querySelector('.panel-handle');
    p.dataset.title=header.querySelector('h2').textContent; header.querySelector('h2').title=p.dataset.title;
    const body=document.createElement('div'); body.className='panel-body';
    [...p.children].filter(n=>n!==header).forEach(n=>body.append(n)); p.append(body);
    const controls=header.querySelector('div');
    for (const [action,text,label] of [['earlier','←','Move earlier'],['later','→','Move later'],['minimize','−','Minimize'],['close','×','Close']]) {
      const b=document.createElement('button'); b.type='button'; b.textContent=text; b.dataset.panelAction=action;
      b.title=b.ariaLabel=`${label}: ${p.dataset.title}`;
      b.onclick=()=>{
        if (action==='close') showPanel(id,false);
        else if (action==='minimize') {
          if (!state.panels[id].minimized && !cameraVisible(id)) return;
          p.classList.remove('maximized'); state.panels[id].minimized=!state.panels[id].minimized; apply(); saveLayout();
        } else movePanel(id,action==='earlier'?-1:1);
      };
      controls.append(b);
    }
    const max=p.querySelector('.maximize'); max.ariaLabel=`Maximize or restore: ${p.dataset.title}`; max.onclick=()=>maximize(p);
    header.ondblclick=e=>{if (!e.target.closest('button,select,input')) maximize(p);};
    header.ondragstart=e=>{
      if (state.locked || e.target.closest('button,select,input')) {e.preventDefault();return;}
      e.dataTransfer.setData('text/plain',id); grid.dataset.dragging=id;
    };
    p.ondragover=e=>{if (!state.locked && grid.dataset.dragging) {e.preventDefault();p.classList.add('drag-over');}};
    p.ondragleave=()=>p.classList.remove('drag-over');
    p.ondrop=e=>{
      e.preventDefault(); p.classList.remove('drag-over');
      const dragged=grid.dataset.dragging;
      if (!state.locked && names.includes(dragged) && dragged!==id) {
        state.order=state.order.filter(n=>n!==dragged); state.order.splice(state.order.indexOf(id),0,dragged); apply(); saveLayout();
      }
      delete grid.dataset.dragging;
    };
    header.ondragend=()=>{delete grid.dataset.dragging;grid.querySelectorAll('.drag-over').forEach(n=>n.classList.remove('drag-over'));};
    const grip=document.createElement('button'); grip.type='button'; grip.className='panel-resize'; grip.textContent='◢';
    grip.title=grip.ariaLabel=`Resize ${p.dataset.title}. Drag both dimensions or use arrow keys; Shift for larger steps.`;
    grip.onpointerdown=e=>{
      if (state.locked || state.panels[id].minimized || p.classList.contains('maximized')) return;
      e.preventDefault(); e.stopPropagation();
      const rect=p.getBoundingClientRect(),startX=e.clientX,startY=e.clientY;
      grip.setPointerCapture(e.pointerId); document.body.classList.add('resizing-panel');
      grip.onpointermove=move=>resizePanel(p,rect.width+move.clientX-startX,rect.height+move.clientY-startY);
      const finish=()=>{grip.onpointermove=null;document.body.classList.remove('resizing-panel');saveLayout();};
      grip.onpointerup=finish; grip.onpointercancel=finish;
    };
    grip.onkeydown=e=>{
      if (!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)) return;
      e.preventDefault(); const r=p.getBoundingClientRect(),step=e.shiftKey?64:16;
      resizePanel(p,r.width+(e.key==='ArrowRight'?step:e.key==='ArrowLeft'?-step:0),r.height+(e.key==='ArrowDown'?step:e.key==='ArrowUp'?-step:0)); saveLayout();
    };
    p.append(grip);
    const label=document.createElement('label'), input=document.createElement('input'); input.type='checkbox'; input.dataset.panelChoice=id;
    input.onchange=()=>{showPanel(id,input.checked);input.checked=!state.panels[id].hidden;};
    label.append(input,document.createTextNode(p.dataset.title)); q('panelChoices').append(label);
    new ResizeObserver(()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(redraw,80);}).observe(p);
  }
  // The Panels menu offers only what this tab can show: mission.css hides the procedure deck on Review
  // and the run events and project notes on Live, so ticking those there would do nothing.
  const VIEW_SECTIONS={live:['procedure'], review:['events','help']};
  const offeredSections=VIEW_SECTIONS[embedView] || Object.keys(sections);
  for (const [id,element] of Object.entries(sections)) {
    if (!offeredSections.includes(id)) continue;
    const label=document.createElement('label'), input=document.createElement('input'); input.type='checkbox'; input.dataset.sectionChoice=id;
    input.onchange=()=>{state.sections[id]=input.checked;apply();saveLayout();};
    // The procedure deck exists only with the virtual rig (sim-only); in USB mode its choice is hidden too.
    if (id==='procedure') label.classList.add('sim-only');
    label.append(input,document.createTextNode({procedure:'Virtual procedure controls',events:'Run events and annotations',help:'Project notes and help'}[id])); q('sectionChoices').append(label);
  }
  for (const [id,key] of [['toggleNav','nav'],['toggleInspector','inspector']]) q(id).onclick=()=>{state[key]=!state[key];apply();saveLayout();};
  for (const [selector,key,label] of [['.sidebar','nav','Close library'],['.inspector','inspector','Close health']]) {
    const button=document.createElement('button');button.type='button';button.className='sidebar-close';button.textContent=label;
    button.onclick=()=>{state[key]=false;apply();saveLayout();};document.querySelector(selector).prepend(button);
  }
  q('focusWorkspace').onclick=()=>{
    if (!state.focus) {
      state.focusRestore={nav:state.nav,inspector:state.inspector,sections:{...state.sections}};
      state.nav=state.inspector=false; for (const id of Object.keys(sections)) state.sections[id]=false;
    } else if (state.focusRestore) {
      state.nav=state.focusRestore.nav===true; state.inspector=state.focusRestore.inspector===true;
      for (const id of Object.keys(sections)) state.sections[id]=state.focusRestore.sections?.[id]===true;
    }
    state.focus=!state.focus; apply();saveLayout();
  };
  q('restorePanels').onclick=()=>{for(const id of names)state.panels[id].hidden=false;apply();saveLayout();};
  q('layoutLock').onclick=()=>{state.locked=!state.locked;apply();saveLayout();};
  q('panelRatio').oninput=()=>applyRatio(Number(q('panelRatio').value));
  function applyRatio(ratio) {
    if (state.locked) return;
    state.ratio=clamp(ratio,10,90,50);
    const available=Math.max(240,grid.clientWidth-12);
    state.panels.imu.width=available*state.ratio/100;
    state.panels.video.width=available*(100-state.ratio)/100;
    apply(); saveLayout();
  }
  q('resetLayout').onclick=()=>{state=defaults();grid.querySelectorAll('.maximized').forEach(n=>n.classList.remove('maximized'));apply();saveLayout();};
  q('layoutPreset').onchange=()=>{
    const preset=q('layoutPreset').value;
    if (!['laptop','all'].includes(preset)) return;
    if (window.orbitalMission?.camera && preset==='laptop') {q('workspaceNotice').textContent='Stop the camera before using the laptop preset.';return;}
    state=defaults();
    if (preset==='laptop') {state.nav=state.inspector=false;state.panels.imu.hidden=state.panels.video.hidden=true;}
    else {state.nav=true;state.inspector=innerWidth>=1440;for(const id of names)state.panels[id].hidden=false;}
    grid.querySelectorAll('.maximized').forEach(n=>n.classList.remove('maximized')); apply();saveLayout(); q('layoutPreset').value='';
  };
  for (const [id,key,reverse] of [['navSplitter','navWidth',false],['inspectSplitter','inspectorWidth',true]]) {
    const separator=q(id);
    separator.onpointerdown=e=>{
      if (state.locked) return;
      const start=e.clientX,initial=state[key]; separator.setPointerCapture(e.pointerId);
      separator.onpointermove=move=>{state[key]=clamp(initial+(move.clientX-start)*(reverse?-1:1),180,380,232);apply();};
      separator.onpointerup=()=>{separator.onpointermove=null;saveLayout();};
      separator.onpointercancel=()=>{separator.onpointermove=null;saveLayout();};
    };
    separator.onkeydown=e=>{
      if (state.locked || !['ArrowLeft','ArrowRight'].includes(e.key)) return;
      e.preventDefault(); state[key]=clamp(state[key]+(e.key==='ArrowRight'?12:-12)*(reverse?-1:1),180,380,232);apply();saveLayout();
    };
  }
  const workspace={layoutKey,saveLayout,restoreLayout,applyRatio,maximize,showPanel,managePlots,
    setLock(value){state.locked=Boolean(value);apply();saveLayout();},get state(){return state;},
    get effects(){return reducedMotion.matches && q('effects').value==='animated'?'static':q('effects').value;}};
  window.orbitalWorkspace=workspace;
  let effects; try {effects=localStorage.getItem('orbital.effects');} catch {}
  q('effects').value=['off','static','animated'].includes(effects)?effects:'static';
  function applyEffects() {
    document.body.dataset.effects=workspace.effects;
    try {localStorage.setItem('orbital.effects',q('effects').value);} catch {}
    window.dispatchEvent(new Event('orbital:effects-change'));
  }
  q('effects').onchange=applyEffects; reducedMotion.addEventListener('change',applyEffects); applyEffects();
  // The shell's Settings menu (or another window) changed the effects setting.
  window.addEventListener('storage',e=>{
    if (e.key==='orbital.effects' && ['off','static','animated'].includes(e.newValue)) {q('effects').value=e.newValue;applyEffects();}
  });
  window.addEventListener('keydown',e=>{if(e.key==='Escape'){grid.querySelectorAll('.maximized').forEach(p=>p.classList.remove('maximized'));q('panelMenu').open=false;redraw();}});
  window.addEventListener('resize',()=>{if(currentKey!==layoutKey())restoreLayout();else redraw();});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)redraw();});
  restoreLayout();
})();
