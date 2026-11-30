'use strict';
(() => {
  // Embed mode (set by embed.js): this page is the Live or Review tab inside the app shell.
  // The shell then owns the top bar, the space background and the Connect controls.
  const embed = window.orbitalEmbed || {embedded:false, view:'', active:true, send(){}};
  const storedMode = (() => {try {return localStorage.getItem('orbital.systemMode');} catch {return null;}})();
  const mission = {controller:null, polling:false, deviceKey:'', projectKey:'', mediaKey:'', media:null,
    camera:null, recorder:null, locked:false, dragging:null, syncUntil:0, errors:[], imu:null,
    // Embedded pages derive the mode from whichever source is connected (see pollController).
    systemMode: embed.embedded ? 'hardware' : (storedMode || 'hardware'), serialState: null, serialPorts: [],
    followedRunId: null, provenanceKey: ''};
  window.orbitalMission = mission;
  const panel = id => document.querySelector(`[data-panel="${id}"]`);
  const workspace=window.orbitalWorkspace;
  const {saveLayout,restoreLayout}=workspace;
  mission.saveLayout=saveLayout;
  mission.performance={backgroundDraws:0,imuDraws:0};
  function report(error) { mission.errors.push(String(error.message || error)); showError(error); }
  function guard(fn) { return async event => {try {await fn(event);} catch(error) {report(error);}}; }
  // The full page at /mission draws its own space background; inside the shell, the shell draws it.
  const background = embed.embedded ? {draw(){}, schedule(){}} : window.OrbitalBackground({
    canvas:$('bgCanvas'), video:$('bgVideo'),
    getSkin:()=>document.body.dataset.skin||'orbital', getEffects:()=>workspace.effects,
    getCondition:()=>$('condition')?.value ?? '0.16',
    isActive:()=>mission.controller?.state==='RUNNING'||view.run?.status==='acquiring',
    counters:mission.performance});
  function setSkin(skin) {
    if (!['orbital','space','nebula','cinema','lab'].includes(skin)) skin='orbital';
    document.body.dataset.skin=skin; $('skin').value=skin;
    background.schedule();
    try {localStorage.setItem('orbital.skin',skin);} catch {}
    render(); drawIMU();
  }

  $('skin').onchange=()=>setSkin($('skin').value);
  // The gravity condition is remembered so the shell background (and a reload) shows the same planet.
  try {const saved=localStorage.getItem('orbital.condition'); if ([...$('condition').options].some(o=>o.value===saved)) $('condition').value=saved;} catch {}
  $('condition').onchange=()=>{
    try {localStorage.setItem('orbital.condition',$('condition').value);} catch {}
    background.draw();
  };
  // Settings changed in another window or in the shell's Settings menu arrive as "storage" events.
  window.addEventListener('storage',event=>{
    if (event.key==='orbital.skin' && event.newValue) setSkin(event.newValue);
  });

  async function command(action,params={}) {
    const result=await api('/api/controller',{action,...params});
    mission.controller=result; renderController(); return result;
  }
  $('connectController').onclick=guard(()=>command('connect',{project:$('project').value}));
  $('disconnectController').onclick=guard(()=>command('disconnect'));
  $('systemCheck').onclick=guard(()=>command('system_check'));
  $('armController').onclick=guard(()=>command('arm'));
  $('runProcedure').onclick=guard(async()=>{
    const result=await command('start_drilling',{duration:Number($('duration').value),speed:Number($('simSpeed').value),
      condition:Number($('condition').value),fault:$('fault').value});
    await refreshLibrary(); await selectRun(result.run_id,true); $('imuMode').value='live';
  });
  $('abortProcedure').onclick=guard(async()=>{await command('abort');await poll();await refreshLibrary();});
  $('applyDeviceFault').onclick=guard(()=>command('fault',{id:$('faultDevice').value,mode:$('deviceFault').value}));
  $('followLive').onclick=guard(async()=>{
    $('imuMode').value='live';
    const id=mission.systemMode==='hardware'?mission.serialState?.run_id:mission.controller?.run_id;
    if(id) {await refreshLibrary();await selectRun(id,true);}
    drawIMU();
  });
  function renderController() {
    const c=mission.controller;if(!c)return;
    document.body.dataset.controllerState=c.state;
    $('controllerState').textContent=c.state.replaceAll('_',' ');
    $('linkStatus').textContent=c.state==='DISCONNECTED'?'VIRTUAL CONTROLLER OFFLINE':`${c.identity.toUpperCase()} / ${c.state}`;
    $('liveDot').style.background=c.healthy?'var(--accent)':'var(--warn)';
    $('deviceIdentity').textContent=c.state==='DISCONNECTED'?'No active device connection':`${c.identity} · ${c.protocol} · ${c.project}`;
    $('connectController').disabled=c.state!=='DISCONNECTED';
    $('disconnectController').disabled=c.state==='DISCONNECTED';
    $('systemCheck').disabled=!['CONNECTED','CHECK_FAILED','READY','COMPLETE','FAULT','ABORTED'].includes(c.state);
    $('armController').disabled=c.state!=='READY';
    $('runProcedure').disabled=c.state!=='ARMED';
    $('abortProcedure').disabled=['DISCONNECTED','CONNECTING','CONNECTED','COMPLETE','ABORTED'].includes(c.state);
    const text=c.state==='DISCONNECTED'?'CONTROLLER DISCONNECTED':c.healthy?'● LIVE VIRTUAL DEVICES HEALTHY':'● REQUIRED DEVICE NOT READY';
    $('liveHealth').textContent=text; $('liveHealth').className='health-badge'+(c.healthy?'':' degraded');
    const key=c.project+'|'+c.devices.map(d=>d.id).join('|');
    if(key!==mission.deviceKey) {
      mission.deviceKey=key; $('liveDevices').replaceChildren(); $('faultDevice').replaceChildren();
      for(const d of c.devices) {
        const row=node('div',undefined,'device');row.dataset.device=d.id;
        const label=node('label');const check=node('input');check.type='checkbox';check.checked=d.enabled;check.dataset.id=d.id;
        check.setAttribute('aria-label','Enable '+d.name);
        check.onchange=guard(()=>command('configure_sensor',{id:d.id,enabled:check.checked}));
        label.append(check,node('span',d.name),node('b','UNKNOWN'));
        row.append(label,node('small',d.bus),node('small',''));$('liveDevices').append(row);
        $('faultDevice').append(option(d.id,d.name));
      }
    }
    for(const d of c.devices) {
      const row=document.querySelector(`[data-device="${d.id}"]`);const input=row.querySelector('input');
      input.checked=d.enabled; input.disabled=['RUNNING','ARMED','CHECKING','CONNECTING','DISCONNECTED'].includes(c.state);
      const badge=row.querySelector('b');badge.textContent=d.state.toUpperCase();badge.className=d.state==='valid'?'':'bad';
      row.querySelector('small:last-child').textContent=`last update ${d.age_s===null?'unknown':d.age_s.toFixed(2)+'s ago'} · ${d.fault==='none'?'simulated source':d.fault}`;
    }
    $('procedureStages').replaceChildren();
    const current=c.stages.indexOf(c.stage);
    c.stages.forEach((stage,index)=>$('procedureStages').append(node('div',stage,'stage'+(stage===c.stage?' active':index<current||c.state==='COMPLETE'?' done':''))));
    if(c.checks.length) {
      $('systemChecks').replaceChildren();
      for(const check of c.checks) {const row=node('div',undefined,'check-row');row.title=check.reason||'Pending';row.append(node('span',check.name||'Checking…'),node('b',check.status.toUpperCase(),check.status));$('systemChecks').append(row);}
    }
    $('controllerEvents').textContent=c.events.slice(-2).map(e=>`${e.time.toFixed(2)}s ${e.message}`).join(' / ');
  }
  function setSystemMode(mode) {
    if (!['hardware','simulation'].includes(mode)) mode='hardware';
    mission.systemMode=mode; document.body.dataset.systemMode=mode;
    mission.deviceKey='';
    if (!embed.embedded) {try {localStorage.setItem('orbital.systemMode',mode);} catch {}}
    $('modeHardware').classList.toggle('active',mode==='hardware');
    $('modeHardware').setAttribute('aria-checked',String(mode==='hardware'));
    $('modeSimulation').classList.toggle('active',mode==='simulation');
    $('modeSimulation').setAttribute('aria-checked',String(mode==='simulation'));
    if (mode==='hardware') {
      $('safeOpenCheckbox').checked=false;
      // Inside the shell the USB controls live on the Connect tab, so there is nothing to scan here.
      if (!embed.embedded) scanHardwarePorts();
      renderHardwareState();
    } else {
      renderController();
    }
  }
  async function scanHardwarePorts() {
    try {
      const data=await api('/api/connections');
      mission.serialPorts=data.discovery?.ports||[];
      const select=$('portSelect'); const prev=select.value;
      select.replaceChildren(option('','Select an identified device'));
      if (!mission.serialPorts.length) {
        select.append(option('','No serial devices detected'));
        $('hardwarePrompt').textContent='No active USB serial ports. Plug Teensy 4.1 USB cable into your PC and click Scan.';
      } else {
        for (const p of mission.serialPorts) {
          select.append(option(p.device,`${p.device} · ${p.description||'USB Serial'}`));
        }
        select.value=mission.serialPorts.some(p=>p.device===prev)?prev:'';
        $('hardwarePrompt').textContent='Port discovery does not identify a Teensy or verify safe wiring.';
      }
      if (data.acquisition) renderHardwareAcquisition(data.acquisition);
    } catch(e) {
      $('hardwarePrompt').textContent='Unable to scan USB serial ports: '+(e.message||e);
    }
  }
  // Provenance labels follow the data, never the UI mode (team rule, 2026-11-15: synthetic data is labelled SYNTHETIC in every mode).
  function renderProvenance() {
    const sources=[];
    if(view.run?.provenance==='SYNTHETIC') sources.push('selected run');
    const s=mission.serialState;
    if(s && !['DISCONNECTED','ERROR'].includes(s.state) && (s.provenance==='SYNTHETIC' || (s.channels||[]).some(ch=>ch.provenance==='SYNTHETIC'))) sources.push('live stream');
    const c=mission.controller;
    if(mission.systemMode==='simulation' && c && !['DISCONNECTED'].includes(c.state)) sources.push('virtual rig');
    const badge=$('provenanceBadge');
    badge.hidden=!sources.length;
    badge.textContent='SYNTHETIC: '+sources.join(' + ');
    document.body.dataset.provenance=sources.length?'synthetic':'none';
    // Inside the shell this badge is hidden with the page header; the shell top bar shows it instead.
    const key=sources.join('|');
    if (embed.embedded && key!==mission.provenanceKey) {mission.provenanceKey=key; embed.send('provenance',{sources});}
  }
  mission.renderProvenance=renderProvenance;
  function renderLinkIntegrity(s) {
    const alarms=s?.alarms||[];
    $('deviceAlarm').hidden=!alarms.length;
    $('deviceAlarm').textContent=alarms.join(' / ');
    const box=$('linkCounters');
    if(!s || (s.state==='DISCONNECTED' && !s.counters?.lines_received)) {box.textContent='LINK INTEGRITY: NO DEVICE';return;}
    const c=s.counters||{},h=s.device?.health;
    const items=[['gaps',c.packet_gaps],['crc rejects',c.crc_rejects],['undecodable',c.undecodable_lines],['set aside (pre-hello or invalid)',c.invalid_frames],
      ['usb_dropped_lines (device)',c.usb_dropped_lines===null||c.usb_dropped_lines===undefined?'n/a':c.usb_dropped_lines],['device resets',c.device_resets]];
    if(h) items.push(['ring drops',h.drops],['i2c errors',h.i2c_errors.join('/')],['sd ok',h.sd_ok?'yes':'NO'],['sd max write',h.sd_max_write_us+' us']);
    if(s.storage) items.push(['host write overflow',s.storage.overflow]);
    box.replaceChildren(node('div','LINK INTEGRITY / '+(s.protocol||'no protocol')),...items.map(([key,value])=>{
      const row=node('div');row.append(key+' ',node('b',String(value)));
      if((typeof value==='number'&&value>0)||value==='NO')row.className='bad';
      return row;
    }));
  }
  // Live tab sidebar, USB mode: what is connected, how fast it streams, what was lost, what is recorded.
  const ROLE_NAMES={frame_imu:'frame IMU',drill_imu:'drill IMU',axial_adc:'axial load cell',torque_adc:'torque load cell',power:'power sensor'};
  function renderLiveFacts(s) {
    const rows=[];
    if(!s||['DISCONNECTED'].includes(s.state)) rows.push(['Device','No USB device connected. Connect on the Connect tab.']);
    else {
      const m=s.manifest,h=s.device?.health,c=s.counters||{};
      rows.push(['Device',m?`${m.device_id} · ${m.firmware}`:'waiting for the hello'],['Port',`${s.port||'?'} · ${s.state.replaceAll('_',' ')}`]);
      const rates=(s.channels||[]).map(ch=>ch.measured_rate_hz).filter(Number.isFinite);
      if(m) rows.push(['Lines',rates.length?`${Math.max(...rates).toFixed(1)} Hz received (${m.protocol})`:`none yet (${m.protocol})`]);
      const map=m?.sensor_config?.bus_map;
      if(map){
        const found=Object.entries(map).filter(([,r])=>r.status==='FOUND'||r.status==='SYNTHETIC').map(([role,r])=>`${ROLE_NAMES[role]||role} ${r.rate_hz} Hz (${r.bus})`);
        const missing=Object.entries(map).filter(([,r])=>!['FOUND','SYNTHETIC','DISABLED'].includes(r.status)).map(([role])=>ROLE_NAMES[role]||role);
        rows.push(['Sensors',(found.join(', ')||'none found')+(missing.length?`; absent: ${missing.join(', ')}`:'')]);
      }
      const lost=[['gaps',c.packet_gaps],['CRC rejects',c.crc_rejects],['USB dropped',c.usb_dropped_lines],['ring drops',h?.drops]].filter(([,v])=>Number.isFinite(v));
      rows.push(['Losses',lost.map(([k,v])=>`${k} ${v}`).join(' · ')||'n/a',lost.some(([,v])=>v>0)]);
      const status=m?.device_status||{};
      rows.push(['Teensy SD',status.sd_ok===false||h?.sd_ok===false?'NOT WRITING':`logging${status.session?' '+status.session:''}`,status.sd_ok===false||h?.sd_ok===false]);
      rows.push(['PC recording',s.recording?`recording run ${String(s.run_id).slice(0,8)}`:'not recording (Start on the Connect tab)']);
    }
    $('liveFactsList').replaceChildren(...rows.flatMap(([k,v,bad])=>[node('dt',k),node('dd',v,bad?'bad':'')]));
  }
  function renderHardwareAcquisition(s) {
    if (!s) return;
    mission.serialState=s;
    renderLinkIntegrity(s); renderProvenance(); renderLiveFacts(s);
    if (mission.systemMode!=='hardware') return;
    const active=!['DISCONNECTED','ERROR'].includes(s.state);
    $('connectSerial').disabled=active||!$('portSelect').value||!$('safeOpenCheckbox').checked;
    $('disconnectSerial').disabled=s.state==='DISCONNECTED';
    $('startSerialCapture').disabled=s.recording||!s.manifest||!['WAITING_DATA','STREAMING'].includes(s.state);
    $('startSerialCapture').hidden=s.recording;
    $('stopSerialCapture').hidden=!s.recording;
    $('portSelect').disabled=active;
    if (s.state==='DISCONNECTED') {
      $('linkStatus').textContent='NO DEVICE';
      $('liveDot').style.background='var(--warn)';
      $('controllerState').textContent='NO DEVICE';
      $('deviceIdentity').textContent='NO DEVICE connected. Plots and readouts show the selected recorded run, not a live device.';
      $('liveHealth').textContent='NO DEVICE';
      $('liveHealth').className='health-badge degraded';
    } else if (s.state==='STREAMING') {
      const devName=s.manifest?.device_id||'TEENSY 4.1';
      $('linkStatus').textContent=`${devName.toUpperCase()} / STREAMING`;
      $('liveDot').style.background='var(--accent)';
      $('controllerState').textContent=s.recording?'HOST RECORDING':'SERIAL STREAM RECEIVED';
      $('deviceIdentity').textContent=`${devName} · ${s.manifest?.firmware||'FIRMWARE'} · Port ${s.port}`;
      const degraded=(s.channels||[]).some(ch=>ch.state!=='valid');
      $('liveHealth').textContent=degraded?'● CHANNELS REQUIRE ATTENTION':s.recording?'● HOST RECORDING':'● DECLARED CHANNELS STREAMING';
      $('liveHealth').className='health-badge'+(degraded?' degraded':'');
      if(degraded){$('liveDot').style.background='var(--warn)';$('linkStatus').textContent+=' / CHANNEL WARNING';}
    } else {
      $('linkStatus').textContent=`TEENSY / ${s.state}`;
      $('liveDot').style.background='var(--warn)';
      $('controllerState').textContent=s.state.replaceAll('_',' ');
      $('deviceIdentity').textContent=`Port ${s.port||'Open'} · ${s.state}`;
      $('liveHealth').textContent=`● HARDWARE ${s.state}`;
      $('liveHealth').className='health-badge';
    }
    $('liveDevices').replaceChildren();
    if (s.channels && s.channels.length) {
      for (const ch of s.channels) {
        const row=node('div',undefined,'device');
        const label=node('label');
        label.append(node('span',ch.name),node('b',ch.state.toUpperCase()+(ch.provenance==='SYNTHETIC'?' / SYNTHETIC':''),ch.state==='valid'?'':'bad'));
        const v=ch.display_value;
        const valStr=ch.state==='valid'&&v!==null&&v!==undefined?`${Number.isInteger(v)?v:v.toPrecision(5)} ${ch.display_unit||ch.unit} (${ch.value_kind||'as declared'})`:'n/a';
        const measured=ch.measured_rate_hz===null||ch.measured_rate_hz===undefined?'n/a':ch.measured_rate_hz.toFixed(1)+' Hz';
        row.append(label,node('small',`declared ${ch.rate_hz} Hz · measured ${measured} · ${valStr}`),node('small',`age ${ch.age_s===null?'n/a':ch.age_s.toFixed(2)+'s'}`));
        $('liveDevices').append(row);
      }
    } else if (s.state==='DISCONNECTED') {
      $('liveDevices').append(node('div','NO DEVICE','device'));
    }
  }
  function renderHardwareState() {
    if (mission.serialState) renderHardwareAcquisition(mission.serialState);
    else {
      $('linkStatus').textContent='NO DEVICE';
      $('liveDot').style.background='var(--warn)';
      $('controllerState').textContent='NO DEVICE';
      $('deviceIdentity').textContent='NO DEVICE connected. Plug in the Teensy 4.1 USB cable, scan, identify and connect.';
      $('liveHealth').textContent='NO DEVICE';
    }
  }
  $('modeHardware').onclick=()=>setSystemMode('hardware');
  $('modeSimulation').onclick=()=>setSystemMode('simulation');
  $('scanPorts').onclick=guard(scanHardwarePorts);
  $('portSelect').onchange=()=>{
    const v=$('portSelect').value;
    $('safeOpenCheckbox').checked=false;
    $('hardwarePrompt').textContent=v?`Selected ${v}; identify it and confirm motion isolation.`:'Select a port.';
    if (mission.serialState) {
      $('connectSerial').disabled=true;
    }
  };
  $('safeOpenCheckbox').onchange=()=>{if(mission.serialState)renderHardwareAcquisition(mission.serialState);};
  $('connectSerial').onclick=guard(async()=>{
    const port=$('portSelect').value;
    if(!port) throw new Error('Please select a valid USB serial port first.');
    if(!$('safeOpenCheckbox').checked) throw new Error('Confirm identified hardware and motion isolation before opening a port.');
    const result=await api('/api/connections',{
      action:'connect',port:port,project:$('project').value||'microgravity',
      confirm_safe_open:Boolean($('safeOpenCheckbox').checked)
    });
    renderHardwareAcquisition(result);
  });
  $('disconnectSerial').onclick=guard(async()=>{
    const result=await api('/api/connections',{action:'disconnect'});
    renderHardwareAcquisition(result);
  });
  $('startSerialCapture').onclick=guard(async()=>{
    // No duration: serial captures run until stopped (host cap 24 h), streaming every frame to disk.
    const result=await api('/api/connections',{action:'start_recording'});
    renderHardwareAcquisition(result);
    if(result.run_id) {await refreshLibrary();await selectRun(result.run_id,true);}
  });
  $('stopSerialCapture').onclick=guard(async()=>{
    const result=await api('/api/connections',{action:'stop_recording'});
    renderHardwareAcquisition(result);
    await refreshLibrary();
    if(result.run_id) await selectRun(result.run_id,true);
  });
  // Inside the shell: the mode follows whichever source the Connect tab connected, and the Live tab
  // automatically shows the run that the current stream is recording into.
  async function pollEmbedded() {
    const serial=await api('/api/connections/state');
    mission.controller=await api('/api/controller');
    const mode=mission.controller.state!=='DISCONNECTED'?'simulation':'hardware';
    if(mode!==mission.systemMode) setSystemMode(mode);
    renderHardwareAcquisition(serial);
    if(mode==='simulation') renderController();
    const liveRun=mode==='simulation'?mission.controller.run_id:serial.run_id;
    if(embed.view==='live' && liveRun && liveRun!==mission.followedRunId) {
      mission.followedRunId=liveRun;
      await refreshLibrary(); await selectRun(liveRun,true); $('imuMode').value='live';
    }
  }
  async function pollController() {
    if(mission.polling || !embed.active)return;mission.polling=true;
    try{
      if(embed.embedded) {await pollEmbedded(); renderProvenance(); return;}
      // The serial link is polled in both modes so alarms and SYNTHETIC labels never depend on the UI mode.
      const data=await api('/api/connections/state');
      renderHardwareAcquisition(data);
      if(mission.systemMode==='hardware') {
        if(!mission.controller) mission.controller=await api('/api/controller');
      } else {
        mission.controller=await api('/api/controller');
        renderController();
      }
      renderProvenance();
    } catch(error){
      $('liveHealth').textContent=mission.systemMode==='hardware'?'HARDWARE SERVICE OFFLINE':'CONTROLLER SERVICE UNREACHABLE';
      $('liveHealth').className='health-badge degraded';
    } finally{mission.polling=false;}
  }

  // ---- IMU orientation view ---------------------------------------------------------------------------
  // Two Adafruit ISM330DHCX boards (#4502), frame IMU left and drill IMU right, drawn in the chip's own axes
  // as printed on the board: X along the long edge (away from the left STEMMA QT port), Y toward the 5-pin
  // SCX/SDX/CS/DO/GND row, Z out of the chip face. Sources:
  //   USB device  the server's display-only estimate (imu_orientation.py, Mahony filter on the raw accel and
  //               gyro), pushed as Server-Sent Events after every sample; drawn every animation frame.
  //   simulator   the virtual rig's frame_/drill_ roll, pitch, yaw channels.
  //   replay      a run's recorded angle channels (simulated runs) or the same server estimate recomputed
  //               from the run's recorded raw IMU values (/api/run/<id>/orientation?at=).
  const IMU_NAMES={frame:'FRAME IMU',drill:'DRILL IMU'};
  const imuLive={source:null,message:null,receivedAt:0,previousUpdates:null,latency:[],zeroBusy:false};
  const imuReplay={key:'',pending:false,data:null};
  mission.imuLatency=null;
  const DEG=Math.PI/180;
  function qMul(a,b){return [a[0]*b[0]-a[1]*b[1]-a[2]*b[2]-a[3]*b[3],a[0]*b[1]+a[1]*b[0]+a[2]*b[3]-a[3]*b[2],
    a[0]*b[2]-a[1]*b[3]+a[2]*b[0]+a[3]*b[1],a[0]*b[3]+a[1]*b[2]-a[2]*b[1]+a[3]*b[0]];}
  function qNorm(q){const n=Math.hypot(...q)||1;return q.map(c=>c/n);}
  function qFromEuler(roll,pitch,yaw){
    const [cr,sr,cp,sp,cy,sy]=[Math.cos(roll*DEG/2),Math.sin(roll*DEG/2),Math.cos(pitch*DEG/2),Math.sin(pitch*DEG/2),Math.cos(yaw*DEG/2),Math.sin(yaw*DEG/2)];
    return [cr*cp*cy+sr*sp*sy,sr*cp*cy-cr*sp*sy,cr*sp*cy+sr*cp*sy,cr*cp*sy-sr*sp*cy];
  }
  function qRotate(q,v){const p=qMul(qMul(q,[0,...v]),[q[0],-q[1],-q[2],-q[3]]);return [p[1],p[2],p[3]];}
  // Advance an estimate by its measured body rate for the time since it arrived (at most one sample period
  // plus a little), so a 50 Hz estimate moves smoothly on a 60 to 144 Hz screen without waiting for the next.
  function qPredict(q,rate,seconds){
    const r=rate.map(c=>c*seconds),angle=Math.hypot(...r);
    if(angle<1e-9)return q;
    const s=Math.sin(angle/2)/angle;
    return qNorm(qMul(q,[Math.cos(angle/2),r[0]*s,r[1]*s,r[2]*s]));
  }
  function median(values){if(!values.length)return null;const v=[...values].sort((a,b)=>a-b);return v[Math.floor(v.length/2)];}
  function percentile(values,p){if(!values.length)return null;const v=[...values].sort((a,b)=>a-b);return v[Math.min(v.length-1,Math.floor(v.length*p))];}
  function liveHardwareWanted(){
    const s=mission.serialState;
    return embed.active && !document.hidden && $('imuMode').value==='live' && mission.systemMode==='hardware'
      && !panel('imu').hidden && s && !['DISCONNECTED','ERROR'].includes(s.state);
  }
  function imuStream(){
    if(!liveHardwareWanted()){
      if(imuLive.source){imuLive.source.close();imuLive.source=null;imuLive.message=null;imuLive.previousUpdates=null;}
      return;
    }
    if(imuLive.source)return;
    const source=new EventSource('/api/connections/orientation/stream');
    imuLive.source=source;
    source.onmessage=event=>{
      const now=performance.now(),wall=Date.now(),message=JSON.parse(event.data);
      const updates=Object.values(message.imus||{}).map(i=>i.updates||0).join(',');
      // Delay measurements, only for messages that carry a new sample (not the once-a-second keepalive).
      if(imuLive.previousUpdates!==null && updates!==imuLive.previousUpdates){
        const imu=Object.values(message.imus).find(i=>i.received_wall);
        if(imu)imuLive.latency.push({server_ms:(message.sent_wall-imu.received_wall)*1000,transport_ms:wall-message.sent_wall*1000,
          arrival_late_ms:imu.arrival_late_ms,received:now,drawn:null});
        if(imuLive.latency.length>500)imuLive.latency.shift();
      }
      imuLive.previousUpdates=updates;
      imuLive.message=message;imuLive.receivedAt=now;
    };
  }
  function latencySummary(){
    const done=imuLive.latency.filter(l=>l.drawn!==null);
    if(done.length<5)return null;
    const pick=key=>done.map(l=>l[key]).filter(Number.isFinite);
    const total=done.map(l=>l.server_ms+l.transport_ms+(l.drawn-l.received));
    return {samples:done.length,server_ms_median:median(pick('server_ms')),transport_ms_median:median(pick('transport_ms')),
      draw_wait_ms_median:median(done.map(l=>l.drawn-l.received)),host_total_ms_median:median(total),host_total_ms_p95:percentile(total,.95),
      arrival_late_ms_median:median(pick('arrival_late_ms')),arrival_late_ms_p95:percentile(pick('arrival_late_ms'),.95)};
  }
  $('imuZero').onclick=guard(async()=>{
    if(imuLive.zeroBusy)return;imuLive.zeroBusy=true;
    try{await api('/api/connections/orientation',{action:'zero'});}finally{imuLive.zeroBusy=false;}
  });
  // Gather what to draw: {frame:{state,q,roll,pitch,yaw}, drill:{...}} plus labels.
  function imuState(now){
    const live=$('imuMode').value==='live',c=mission.controller;
    const hardware=mission.systemMode==='hardware',serial=mission.serialState;
    const angles=['frame_roll','frame_pitch','frame_yaw','drill_roll','drill_pitch','drill_yaw'];
    const out={source:live?'live':'replay',kind:'none',imus:{},sourceTime:null,provenance:'UNKNOWN',note:'',label:'',zero:false};
    const fromAngles=(values,fresh)=>{
      for(const imu of ['frame','drill']){
        const r=values?.[imu+'_roll'],p=values?.[imu+'_pitch'],y=values?.[imu+'_yaw'];
        out.imus[imu]=[r,p,y].every(Number.isFinite)?{state:fresh?'live':'stale',q:qFromEuler(r,p,y),roll:r,pitch:p,yaw:y}:{state:'absent'};
      }
    };
    if(live && hardware){
      out.kind='estimate';out.provenance=serial?.provenance||'UNKNOWN';
      const m=imuLive.message;
      if(!serial||['DISCONNECTED','ERROR'].includes(serial.state)){out.note='NO DEVICE: no serial link is open.';return out;}
      if(!m){out.note='Waiting for the orientation stream.';return out;}
      out.label=m.label;out.zero=true;
      const ahead=Math.min(Math.max(0,(now-imuLive.receivedAt)/1000),0.04);
      for(const [imu,e] of Object.entries(m.imus)){
        if(!e.present){out.imus[imu]={state:e.state==='absent'?'absent':'no device'};continue;}
        if(!e.q){out.imus[imu]={state:'waiting'};continue;}
        const q=e.state==='live'?qPredict(e.q,e.rate,ahead):e.q;
        out.imus[imu]={state:e.state,q,roll:e.roll,pitch:e.pitch,yaw:e.yaw,learned:e.offset_learned};
        out.sourceTime=e.source_time_s;
      }
      return out;
    }
    if(live){
      if(c && !['DISCONNECTED','CONNECTING'].includes(c.state)){
        out.kind='angles';out.provenance='SYNTHETIC';out.sourceTime=c.latest.source_time_s;
        const fresh=['frame_imu','drill_imu'].every(id=>c.devices.some(d=>d.id===id && d.state==='valid'));
        fromAngles(c.latest.values,fresh);
        out.label='Virtual rig: SYNTHETIC frame and drill angles.';
      } else out.note='Connect the virtual rig for synthetic attitude.';
      return out;
    }
    const run=view.run;
    if(!run){out.note='Select a run.';return out;}
    out.provenance=run.provenance;
    const ids=new Set((run.config?.channels||[]).map(ch=>ch.id));
    if(angles.every(id=>ids.has(id))){
      let f=null;const frames=run.frames;
      for(let i=frames.length-1;i>=0;i--) if(frames[i].t<=view.cursor+1e-7){f=frames[i];break;}
      out.kind='angles';out.sourceTime=f?.t??null;
      fromAngles(f?.values,angles.every(id=>view.health?.channels.some(ch=>ch.id===id && ch.state==='valid')));
      out.label='Recorded angle channels.';
      return out;
    }
    const rawIds=['ax','ay','az','gx','gy','gz'];
    if(!['frame','drill'].some(imu=>rawIds.every(a=>ids.has(imu+'_'+a)))){out.note='This run has no recorded IMU channels.';return out;}
    out.kind='estimate';
    const key=run.id+'|'+view.cursor.toFixed(3)+'|'+run.frames.length;
    if(key!==imuReplay.key && !imuReplay.pending){
      imuReplay.pending=true;const askedKey=key;
      api(`/api/run/${run.id}/orientation?at=${encodeURIComponent(view.cursor)}`)
        .then(data=>{imuReplay.data={...data,runId:run.id};imuReplay.key=askedKey;})
        .catch(error=>{imuReplay.data={available:false,runId:run.id,reason:String(error.message||error),imus:{}};imuReplay.key=askedKey;})
        .finally(()=>{imuReplay.pending=false;});
    }
    const d=imuReplay.data;
    if(!d||d.runId!==run.id){out.note='Computing the estimate from the recorded raw values.';return out;}
    out.label=d.label||'';out.sourceTime=d.t;
    for(const [imu,e] of Object.entries(d.imus||{})) out.imus[imu]=e.q?{state:'replay',q:e.q,roll:e.roll,pitch:e.pitch,yaw:e.yaw}:{state:e.state||'absent'};
    if(!d.available)out.note=d.reason||'No estimate at this time.';
    return out;
  }
  // Camera: looking at the boards from the front (-Y side) and 35 degrees above, earth Z up on screen.
  const EL=35*DEG,VIEW=[Math.cos(EL),Math.sin(EL)];
  function drawBoard(ctx,cx,cy,size,q,style,dim){
    const project=p=>{
      const [x,y,z]=qRotate(q,p),depth=y*VIEW[0]-z*VIEW[1],up=y*VIEW[1]+z*VIEW[0],f=6/(6+depth);
      return [cx+x*size*f,cy-up*size*f];
    };
    const poly=(points,fill,stroke)=>{ctx.beginPath();points.map(project).forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));ctx.closePath();
      if(fill){ctx.fillStyle=fill;ctx.fill();}if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=1;ctx.stroke();}};
    const L=1.27,W=0.89,T=0.06;   // half extents: 25.4 x 17.8 mm board, thickness exaggerated
    const rect=(x0,y0,x1,y1,z)=>[[x0,y0,z],[x1,y0,z],[x1,y1,z],[x0,y1,z]];
    const topNormal=qRotate(q,[0,0,1]),topVisible=(-topNormal[1]*VIEW[0]+topNormal[2]*VIEW[1])>0;
    ctx.globalAlpha=dim?0.45:1;
    // Edges of the slab first, then the face that looks at the camera.
    const top=rect(-L,-W,L,W,T),bottom=rect(-L,-W,L,W,-T);
    for(let i=0;i<4;i++)poly([top[i],top[(i+1)%4],bottom[(i+1)%4],bottom[i]],'#10161f','#2b3a4a');
    if(topVisible){
      poly(top,'#1c2633',style.accent);
      poly(rect(-0.2,-0.2,0.2,0.2,T+0.02),'#05070a','#5d6b7a');                 // the ISM330DHCX chip
      poly(rect(-1.25,-0.42,-0.85,0.42,T+0.05),'#c9ccd1','#8c9199');            // STEMMA QT ports at both ends
      poly(rect(0.85,-0.42,1.25,0.42,T+0.05),'#c9ccd1','#8c9199');
      ctx.fillStyle='#d6b45a';
      for(let i=0;i<5;i++){const [x,y]=project([-0.42+i*0.21,0.74,T]);ctx.beginPath();ctx.arc(x,y,2,0,7);ctx.fill();}  // SCX..GND row
      for(let i=0;i<9;i++){const [x,y]=project([-1.0+i*0.25,-0.74,T]);ctx.beginPath();ctx.arc(x,y,2,0,7);ctx.fill();} // VIN..I2 row
    } else {
      poly(bottom,'#2a2230',style.muted);
      const [x,y]=project([0,0,-T]);ctx.fillStyle=style.muted;ctx.font='9px Consolas,monospace';ctx.fillText('UNDERSIDE',x-24,y+3);
    }
    for(const [v,color,label] of [[[1.75,0,0],'#ff9d8f','X'],[[0,1.35,0],'#71dfd0','Y'],[[0,0,1.15],'#91bfff','Z']]) {
      const A=project([0,0,T]),B=project(v);
      ctx.strokeStyle=color;ctx.lineWidth=2.5;ctx.beginPath();ctx.moveTo(...A);ctx.lineTo(...B);ctx.stroke();
      ctx.fillStyle=color;ctx.beginPath();ctx.arc(B[0],B[1],3,0,7);ctx.fill();
      ctx.font='bold 11px Consolas,monospace';ctx.fillText(label,B[0]+5,B[1]+4);
    }
    ctx.globalAlpha=1;
  }
  let imuLastKey='';
  function drawIMU(now=performance.now()) {
    imuStream();
    const canvas=$('imuCanvas');
    const s=imuState(now);
    const shown=Object.entries(s.imus).filter(([,e])=>e.q);
    const frame=s.imus.frame,first=frame?.q?frame:shown[0]?.[1];
    const available=Boolean(first && ['live','replay'].includes(first.state));
    mission.imu={source:s.source,available,sourceTime:s.sourceTime,kind:s.kind,
      roll:available?first.roll:null,pitch:available?first.pitch:null,yaw:available?first.yaw:null,
      frame:s.imus.frame||null,drill:s.imus.drill||null};
    mission.imuLatency=latencySummary();
    $('imuZero').hidden=!s.zero;
    if(document.hidden || panel('imu').hidden || panel('imu').classList.contains('minimized') || !canvas.clientWidth)return;
    const ratio=devicePixelRatio||1,w=canvas.clientWidth,h=canvas.clientHeight;
    const key=JSON.stringify([s,w,h,ratio,document.body.dataset.skin]);
    if(key===imuLastKey)return;
    imuLastKey=key;mission.performance.imuDraws++;
    if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);}
    const ctx=canvas.getContext('2d');ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
    const css=getComputedStyle(document.body),style={accent:css.getPropertyValue('--accent'),muted:css.getPropertyValue('--muted'),warn:css.getPropertyValue('--warn'),line:css.getPropertyValue('--line')};
    const size=Math.min(w/2/4.2,h/3.6);
    ['frame','drill'].forEach((imu,index)=>{
      const cx=w*(index?0.75:0.25),cy=h*0.56,e=s.imus[imu]||{state:'unknown'};
      if(index){ctx.strokeStyle=style.line;ctx.beginPath();ctx.moveTo(w/2,8);ctx.lineTo(w/2,h-8);ctx.stroke();}
      ctx.font='10px Consolas,monospace';ctx.fillStyle=style.muted;ctx.fillText(IMU_NAMES[imu],cx-w*0.23,16);
      if(e.q){
        drawBoard(ctx,cx,cy,size,e.q,style,!['live','replay'].includes(e.state));
        if(!['live','replay'].includes(e.state)){ctx.fillStyle=style.warn;ctx.font='bold 11px Consolas,monospace';ctx.fillText(e.state.toUpperCase()+': last known pose',cx-w*0.23,h-12);}
      } else {
        ctx.setLineDash([4,4]);ctx.strokeStyle=style.muted;ctx.strokeRect(cx-size*1.3,cy-size*0.6,size*2.6,size*1.2);ctx.setLineDash([]);
        const text=e.state==='absent'?'ABSENT':e.state==='waiting'?'WAITING FOR DATA':e.state==='no data'?'NO DATA HERE':'NOT AVAILABLE';
        ctx.fillStyle=e.state==='absent'?style.warn:style.muted;ctx.font='bold 12px Consolas,monospace';
        ctx.fillText(text,cx-ctx.measureText(text).width/2,cy+4);
      }
    });
    $('imuReadout').replaceChildren();
    for(const imu of ['frame','drill']){
      const e=s.imus[imu];
      const text=!e?'':e.q?`${IMU_NAMES[imu]} roll ${e.roll.toFixed(1)}° pitch ${e.pitch.toFixed(1)}° yaw ${e.yaw.toFixed(1)}°${['live','replay'].includes(e.state)?'':' '+e.state.toUpperCase()}`:`${IMU_NAMES[imu]} ${e.state.toUpperCase()}`;
      if(text)$('imuReadout').append(node('span',text,e?.q&&!['live','replay'].includes(e.state)?'stale':''));
    }
    if(!$('imuReadout').childNodes.length)$('imuReadout').textContent=s.note||'No orientation available.';
    else if(Object.values(s.imus).some(e=>e.q&&!['live','replay'].includes(e.state)))$('imuReadout').append(node('span','IMU STALE / FAULT: last known pose, not a fresh sample.','stale'));
    const lat=mission.imuLatency;
    const delay=s.source==='live'&&s.kind==='estimate'&&lat?` Host delay ${lat.host_total_ms_median.toFixed(0)} ms (median, line arrival to screen).`:'';
    $('imuProvenance').textContent=(s.label||s.note)+(s.provenance&&s.provenance!=='UNKNOWN'?' '+s.provenance+'.':'')+delay;
  }
  mission.redrawIMU=()=>{imuLastKey='';drawIMU();};
  $('imuMode').onchange=()=>mission.redrawIMU();
  // One drawing loop at the screen's refresh rate; it does nothing when the pose has not changed.
  let imuLastFrame=0;
  function imuFrame(time){
    imuLastFrame=performance.now();
    if(embed.active){
      drawIMU(time);
      const drawn=performance.now();
      for(const l of imuLive.latency) if(l.drawn===null) l.drawn=drawn;
    } else imuStream();
    requestAnimationFrame(imuFrame);
  }
  requestAnimationFrame(imuFrame);

  const video=$('videoPlayer');
  function refreshMedia() {
    if(!view.run)return;
    const key=view.run.id+'|'+(view.run.media||[]).map(m=>m.id+':'+m.offset_s).join('|');
    if(key===mission.mediaKey)return;
    mission.mediaKey=key;
    const selected=$('mediaSelect').value;
    $('mediaSelect').replaceChildren(option('','No attached video'));
    for(const m of view.run.media||[])$('mediaSelect').append(option(m.id,m.name));
    const chosen=(view.run.media||[]).find(m=>m.id===selected)||(view.run.media||[])[0];
    $('mediaSelect').value=chosen?.id||'';
    selectMedia(chosen||null);
  }
  function selectMedia(media) {
    mission.media=media;
    if(mission.camera)return;
    video.srcObject=null;video.controls=true;
    if(media) {
      const source=`/api/media/${view.run.id}/${media.id}`;
      if(video.getAttribute('src')!==source) {video.src=source;mission.syncUntil=performance.now()+500;}
      $('videoOffset').value=media.offset_s;$('videoEmpty').hidden=true;$('mediaStatus').textContent='RUN-LINKED VIDEO';
    } else {video.pause();video.removeAttribute('src');video.load();$('videoEmpty').hidden=false;$('mediaStatus').textContent='NO CLIP';}
  }
  $('mediaSelect').onchange=()=>selectMedia((view.run?.media||[]).find(m=>m.id===$('mediaSelect').value)||null);
  async function uploadVideo(blob,name,runId=view.run?.id,offset=0) {
    if(!runId)throw new Error('Select a run before attaching a clip');
    if(blob.size>250000000)throw new Error('Video attachment limit is 250 MB');
    const mime=blob.type.split(';')[0]|| (name.toLowerCase().endsWith('.mp4')?'video/mp4':'video/webm');
    $('videoSyncStatus').textContent='Saving video to the local run folder…';
    const response=await fetch('/api/media/upload?run='+runId,{method:'POST',headers:{'Content-Type':mime,'X-Media-Name':name.replace(/[^\x20-\x7e]/g,'_')},body:blob});
    const media=await response.json();if(!response.ok)throw new Error(media.error);
    if(offset)await api('/api/media/offset',{run:runId,media:media.id,offset_s:offset});
    if(view.run?.id===runId){await poll();mission.mediaKey='';refreshMedia();$('mediaSelect').value=media.id;selectMedia((view.run.media||[]).find(m=>m.id===media.id));}
    return media;
  }
  $('attachVideo').onclick=()=> $('videoFile').click();
  $('videoFile').onchange=guard(async()=>{const f=$('videoFile').files[0];if(f)await uploadVideo(f,f.name);$('videoFile').value='';});
  $('demoVideo').onclick=guard(async()=>{const response=await fetch('/demo-video.webm');if(!response.ok)throw new Error('Synthetic clip unavailable');await uploadVideo(await response.blob(),'Synthetic test pattern.webm');});
  $('saveVideoOffset').onclick=guard(async()=>{
    if(!mission.media)throw new Error('Attach or select a video first');
    const media=await api('/api/media/offset',{run:view.run.id,media:mission.media.id,offset_s:Number($('videoOffset').value)});
    mission.media=media;await poll();mission.mediaKey='';refreshMedia();
  });
  function syncVideo() {
    if(mission.camera || !mission.media || !view.run || video.readyState<1)return;
    if(document.hidden || panel('video').hidden || panel('video').classList.contains('minimized')){video.pause();return;}
    const target=view.cursor-Number(mission.media.offset_s||0),outside=target<0||target>video.duration;
    $('videoSyncStatus').textContent=outside?'Cursor outside clip coverage; video is not extrapolated.':`Run ${view.cursor.toFixed(2)}s ↔ video ${target.toFixed(2)}s · manual offset ${mission.media.offset_s.toFixed(2)}s`;
    video.style.opacity=outside?'.3':'1';
    if(outside){video.pause();return;}
    if(Math.abs(video.currentTime-target)>.25){mission.syncUntil=performance.now()+400;video.currentTime=target;}
    video.playbackRate=Number($('speed').value);
    if(view.playing){if(video.paused)video.play().catch(()=>{});}else if(!video.paused)video.pause();
  }
  video.addEventListener('seeked',()=>{
    if(mission.camera||!mission.media||performance.now()<mission.syncUntil)return;
    const t=video.currentTime+mission.media.offset_s;
    if(Math.abs(t-view.cursor)>.3)seek(t);
  });
  video.addEventListener('error',()=>{if(mission.media)$('videoSyncStatus').textContent='Browser cannot decode this clip. Try WebM VP8/VP9 or compatible MP4.';});
  // Live camera. The camera opens only when the user presses Enable camera, and it is never needed to
  // connect, record or run a procedure. Live tab: preview, and record into the run being recorded.
  // Review tab: attach clips and sync them instead (mission.css shows the right buttons on each tab).
  const liveTab=embed.view==='live';
  if(liveTab) {
    $('videoEmpty').firstChild.textContent='LIVE CAMERA FOR BENCH TESTS';
    $('videoEmpty').querySelector('span').textContent='Press Enable camera for a preview. Optional: never needed to connect or record.';
    $('videoSyncStatus').textContent='No camera is opened until you press Enable camera; the window then asks for permission. Record camera saves a clip into the run being recorded. Nothing goes to the cloud.';
  }
  // Plain-words reasons for the errors getUserMedia can give.
  function cameraError(error) {
    const reasons={
      NotAllowedError:'Camera permission was refused. Allow it when the window asks, and check Windows Settings > Privacy & security > Camera (camera access and "Let desktop apps access your camera").',
      NotFoundError:'No camera was found. Plug one in (or start a phone-as-webcam app) and press Enable camera again.',
      NotReadableError:'The camera is busy or blocked: close other apps that use it and try again.',
      SecurityError:'This page is not allowed to use the camera.'};
    return new Error(reasons[error?.name]||('Camera could not start: '+(error?.message||error)));
  }
  $('cameraPreview').onclick=guard(async()=>{
    if(mission.camera)return;
    if(!navigator.mediaDevices?.getUserMedia)throw new Error('Camera capture is unavailable in this window');
    let stream;
    try {stream=await navigator.mediaDevices.getUserMedia({video:true,audio:false});}
    catch(error) {$('videoSyncStatus').textContent='Camera not started. Recording and procedures work without it.';throw cameraError(error);}
    mission.camera=stream;video.pause();video.removeAttribute('src');video.srcObject=stream;video.controls=false;
    await video.play();$('videoEmpty').hidden=true;$('cameraRecord').disabled=false;$('cameraStop').disabled=false;
    $('cameraPreview').disabled=true;$('mediaStatus').textContent='LIVE CAMERA PREVIEW';
    $('videoSyncStatus').textContent='Local preview only; not recording and not capture-time calibrated. Audio is off.';
  });
  $('cameraRecord').onclick=guard(async()=>{
    if(mission.recorder?.state==='recording'){mission.recorder.stop();return;}
    if(!mission.camera||!view.run)throw new Error('Enable the camera and select a run first');
    // On Live a clip belongs to the recording in progress, never to an older run that happens to be shown.
    if(liveTab && view.run.status!=='acquiring')throw new Error('Start recording on the Connect tab (or run the virtual procedure) first; a camera clip is saved into the run being recorded.');
    if(!window.MediaRecorder)throw new Error('This browser does not support local camera recording');
    const mime=['video/webm;codecs=vp9','video/webm;codecs=vp8','video/webm'].find(m=>MediaRecorder.isTypeSupported(m));
    if(!mime)throw new Error('WebM recording is unsupported in this browser');
    const context={run:view.run.id,offset:view.cursor,chunks:[],size:0};
    const recorder=new MediaRecorder(mission.camera,{mimeType:mime});mission.recorder=recorder;
    recorder.ondataavailable=event=>{if(event.data.size){context.chunks.push(event.data);context.size+=event.data.size;if(context.size>240000000&&recorder.state==='recording')recorder.stop();}};
    recorder.onstop=()=>{
      $('cameraRecord').textContent='Record camera';
      uploadVideo(new Blob(context.chunks,{type:'video/webm'}),'Camera capture.webm',context.run,context.offset).catch(report);
      $('mediaStatus').textContent=mission.camera?'LIVE CAMERA PREVIEW':'CAPTURE SAVED';
    };
    recorder.start(1000);$('cameraRecord').textContent='Finish recording';$('mediaStatus').textContent='RECORDING LOCAL CAMERA';
    $('videoSyncStatus').textContent=`Recording into run ${context.run.slice(0,8)}; initial manual alignment ${context.offset.toFixed(2)}s. Capture latency is uncalibrated.`;
  });
  $('cameraStop').onclick=()=>{
    if(mission.recorder?.state==='recording')mission.recorder.stop();
    mission.camera?.getTracks().forEach(track=>track.stop());mission.camera=null;video.srcObject=null;
    $('cameraRecord').disabled=true;$('cameraStop').disabled=true;$('cameraPreview').disabled=false;selectMedia(mission.media);
  };
  window.addEventListener('orbital:effects-change',()=>background.schedule());
  document.addEventListener('visibilitychange',()=>{if(document.hidden)video.pause();drawIMU();});
  window.addEventListener('beforeunload',()=>mission.camera?.getTracks().forEach(track=>track.stop()));
  window.addEventListener('resize',()=>{render();drawIMU();});
  // The shell can ask the Review tab to open a run (for example "Open captured run" on the Connect tab).
  window.addEventListener('orbital:select-run',guard(async event=>{
    await refreshLibrary(); await selectRun(event.detail);
  }));
  // A tab that comes back into view polls straight away instead of waiting for the next tick.
  window.addEventListener('orbital:active',()=>{if(embed.active){pollController();drawIMU();}});
  if (embed.view==='review') document.querySelector('.cursor-inspector').open=true;
  let savedSkin='orbital'; try {savedSkin=localStorage.getItem('orbital.skin')||'orbital';} catch {}
  setSkin(savedSkin);
  setSystemMode(mission.systemMode);
  restoreLayout(); pollController(); background.draw();
  setInterval(()=>pollController(),250);
  setInterval(()=>{
    // A tab hidden behind another shell tab does no drawing; its video waits too.
    if(!embed.active){if(!mission.camera)video.pause();imuStream();return;}
    if(view.run){
      const key=$('project').value;
      if(mission.projectKey!==key){mission.projectKey=key;restoreLayout();}
      refreshMedia();syncVideo();
    }
    renderProvenance();
    // Animation frames stop in a window the browser considers hidden; keep the estimate state current anyway.
    if(performance.now()-imuLastFrame>250)drawIMU();
  },150);
})();
