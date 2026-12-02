'use strict';
(()=>{
 const q=id=>document.getElementById(id),state={snapshot:null,ports:[],userPort:null,pending:false,errors:[],controller:null,source:null};window.connectionView=state;
 function el(tag,text){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;}
 function error(e){const message=String(e.message||e);state.errors.push(message);q('error').textContent=message;q('error').hidden=false;}
 async function request(path,payload){const response=await fetch(path,payload===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const data=await response.json();if(!response.ok)throw new Error(data.error||'Request failed');return data;}
 function action(fn){return async()=>{try{q('error').hidden=true;await fn();}catch(e){error(e);}};}
 // Only one data source at a time: the USB link and the virtual rig never run together from this page.
 const usbActive=()=>Boolean(state.snapshot&&!['DISCONNECTED','ERROR'].includes(state.snapshot.state));
 const virtualActive=()=>Boolean(state.controller&&state.controller.state!=='DISCONNECTED');
 function gates(){const s=state.snapshot;if(!s)return;const active=!['DISCONNECTED','ERROR'].includes(s.state);q('connectPort').disabled=active||virtualActive()||!q('safeOpen').checked||!q('portSelect').value;q('disconnectPort').disabled=s.state==='DISCONNECTED';q('projectSelect').disabled=active;q('portSelect').disabled=active;q('startCapture').disabled=s.recording||!s.manifest||!['WAITING_DATA','STREAMING'].includes(s.state);q('stopCapture').disabled=!s.recording;renderSource();}

 // ---- Data source picker (USB device or virtual rig) and the virtual rig panel
 function chooseSource(source){
  state.source=source==='virtual'?'virtual':'usb';
  try{localStorage.setItem('orbital.source',state.source);}catch(e){}
  document.body.classList.toggle('source-usb',state.source==='usb');
  document.body.classList.toggle('source-virtual',state.source==='virtual');
  q('sourceUsb').checked=state.source==='usb';q('sourceVirtual').checked=state.source==='virtual';
  renderSource();
 }
 function renderSource(){
  let note='';
  if(state.source==='virtual'&&usbActive())note='The USB link is open. Disconnect it on USB device before connecting the virtual rig.';
  if(state.source==='usb'&&virtualActive())note='The virtual rig is connected. Disconnect it on Virtual rig before opening a USB port.';
  q('sourceNote').textContent=note;
  const c=state.controller;if(!c)return;
  q('connectVirtual').disabled=virtualActive()||usbActive();
  q('disconnectVirtual').disabled=!virtualActive();
  q('virtualProject').disabled=virtualActive();
  const rows=c.state==='DISCONNECTED'?[['State','DISCONNECTED'],['Provenance','SYNTHETIC when connected']]:
   [['State',c.state.replaceAll('_',' ')],['Identity',`${c.identity} / ${c.protocol}`],['Experiment',c.project],['Provenance','SYNTHETIC'],
    ['Devices healthy',c.healthy?'yes':'NO']];
  q('virtualMeta').replaceChildren(...rows.flatMap(([key,value])=>[el('dt',key),el('dd',value)]));
 }
 async function virtualCommand(action,extra={}){state.controller=await request('/api/controller',{action,...extra});renderSource();gates();}
 q('sourceUsb').onchange=()=>chooseSource('usb');q('sourceVirtual').onchange=()=>chooseSource('virtual');
 q('connectVirtual').onclick=action(()=>virtualCommand('connect',{project:q('virtualProject').value}));
 q('disconnectVirtual').onclick=action(()=>virtualCommand('disconnect'));
 const shownCount=value=>value===null||value===undefined?'n/a':String(value);
 function integrityRows(s){
  const c=s.counters||{},device=s.device,h=device?.health,status=device?.status||{};
  const rows=[['Protocol',s.protocol||'none'],['Lines received',shownCount(c.lines_received)],['Samples accepted',shownCount(c.samples_received)],
   ['Sequence gaps (missing samples)',`${shownCount(c.packet_gaps)} in ${shownCount(c.gap_events)} gap(s)`],['CRC rejects',shownCount(c.crc_rejects)],
   ['Undecodable lines',shownCount(c.undecodable_lines)],['Lines set aside (before first hello, or invalid)',shownCount(c.invalid_frames)],
   ['Device usb_dropped_lines',c.usb_dropped_lines===null||c.usb_dropped_lines===undefined?'n/a (no device health yet)':String(c.usb_dropped_lines)],
   ['Device resets seen',shownCount(c.device_resets)]];
  if(h)rows.push(['Ring high water / drops',`${h.ring_high_water} / ${h.drops}`],['I2C errors (bus 0 / 1 / 2)',h.i2c_errors.join(' / ')],
   ['SD ok (health)',h.sd_ok?'yes':'NO'],['SD max write',h.sd_max_write_us+' us'],['SD block / segment',`${h.block_seq} / ${h.segment}`],
   ['Health age',device.health_age_s===null?'n/a':device.health_age_s.toFixed(1)+' s']);
  if(status.session)rows.push(['SD session',status.session],['SD ok (hello)',status.sd_ok?'yes':'NO'],['Golden vector self-test',status.golden_ok?'PASS':'FAIL']);
  if(s.storage)rows.push(['Host file writer',`${s.storage.written} lines written, ${s.storage.queued} queued, overflow ${s.storage.overflow}`+(s.storage.error?', ERROR '+s.storage.error:'')]);
  return rows;
 }
 function renderIntegrity(s){
  q('linkCounters').replaceChildren();
  for(const [key,value] of integrityRows(s))q('linkCounters').append(el('dt',key),el('dd',value));
  const alarms=s.alarms||[];q('deviceAlarm').hidden=!alarms.length;q('deviceAlarm').textContent=alarms.join(' / ');
  const events=s.device?.events||[];
  q('deviceEvents').replaceChildren(...(events.length?events.slice().reverse().map(e=>el('li',`${(e.timestamp_us/1e6).toFixed(3)} s device time: ${e.name} (arg ${e.arg})`)):[el('li','No device events.')]));
 }
 window.connectionIntegrityRows=integrityRows;
 // Step 2 note: what the connected device says it is (from its own hello line), or a neutral hint.
 // Returns [text, isWarning]. The caveat stays: a hello is firmware-declared, not proof of wiring.
 function firmwareNote(s){
  const open=!['DISCONNECTED','ERROR'].includes(s.state),m=s.manifest;
  if(open&&m){
   const status=s.device?.status||{};
   const session=status.session?`, SD session ${status.session}`:'';
   return [`Connected firmware: ${m.firmware} on ${m.device_id} (${m.protocol}, boot ${m.boot_id}${session}). Data provenance: ${s.provenance}, as declared by the firmware. This identity comes from the device's own hello line; physical wiring and calibration are not verified.`,false];
  }
  if(open)return ['Port open, waiting for a valid hello. The Orbital logger firmware sends one every 5 s; lines that arrive before it are set aside and counted, never used as data.',true];
  if(s.state==='ERROR')return ['The connection stopped (see Connection / protocol diagnostics below). Raw serial text is diagnostic, not telemetry, until a valid hello arrives.',true];
  return ['No device connected. When a device connects, the firmware it reports about itself is shown here. Raw serial text is diagnostic, not telemetry, until a valid hello arrives.',true];
 }
 window.connectionFirmwareNote=firmwareNote;
 // ---- Sensor map (logger firmware 0.3.0: hello fields config, bus_map, detected; docs/SENSOR_CONFIG.md)
 // sensorMapModel() turns the connection state into plain rows and sentences (no DOM), so it can be
 // tested on its own; renderSensorMap() puts them on the page.
 const ROLE_LABELS={frame_imu:'Frame IMU',drill_imu:'Drill IMU',axial_adc:'Axial load cell ADC',torque_adc:'Torque load cell ADC',power:'Power sensor'};
 const BUS_PINS={wire0:'wire0 (Wire, SDA 18 / SCL 19)',wire1:'wire1 (Wire1, SDA 17 / SCL 16)',wire2:'wire2 (Wire2, SDA 25 / SCL 24)',spi:'spi (CS 10, after soldering)',none:'none (switched off)'};
 const STATUS_OK=['FOUND','SYNTHETIC'];
 function sensorMapModel(s){
  const open=s&&!['DISCONNECTED','ERROR'].includes(s.state),m=s&&s.manifest;
  if(!open||!m)return {source:open?'Waiting for the logger\'s hello, which carries the sensor map.':'No device connected. When the logger connects, this shows which sensor it expects on which bus, what it found at power-up and whether it used DAQCONFIG.TXT from its microSD card.',warn:false,problems:[],rows:[],detected:['No device connected.']};
  const c=m.sensor_config;
  if(!c)return {source:`${m.firmware} does not report a sensor map (logger firmware before 0.3.0, or not the Orbital logger).`,warn:true,problems:[],rows:[],detected:['Not reported by this firmware.']};
  const load=c.bus_load_pct.map((v,i)=>`wire${i} ${v}%`).join(', ');
  let source=c.source==='file'?'Layout from DAQCONFIG.TXT on the microSD card.':`Built-in default layout: ${c.reason}.`;
  source+=` Estimated bus load ${load} (limit 70%). Config parser self-test: ${c.selftest.checks-c.selftest.failed} of ${c.selftest.checks} checks passed.`;
  const problems=c.problems.slice();
  if(c.problem_count>problems.length)problems.push(`... and ${c.problem_count-problems.length} more (the SD log header lists up to 8).`);
  const rows=Object.entries(c.bus_map).map(([role,e])=>({role,label:`${ROLE_LABELS[role]||role} (${role})`,bus:BUS_PINS[e.bus]||e.bus,
   address:e.address||(e.bus==='none'||e.bus==='spi'?'n/a':'not found'),rate:e.bus==='none'?'off':`${e.rate_hz} Hz`,status:e.status,note:e.note,
   ok:STATUS_OK.includes(e.status),off:e.status==='DISABLED'}));
  const synthetic=rows.length&&rows.every(r=>r.status==='SYNTHETIC');
  const detected=c.detected.map(d=>`${d.bus} ${d.address||''} ${d.part}`.replace(/\s+/g,' ').trim());
  if(c.detected_total>c.detected.length)detected.push(`... and ${c.detected_total-c.detected.length} more (all are in the SD log header).`);
  if(!detected.length)detected.push(synthetic?'No scan: the SYNTH build generates its data and touches no bus.':'Nothing answered on any I2C bus.');
  return {source,warn:c.source!=='file'&&c.problem_count>0||c.selftest.failed>0,problems,rows,detected};
 }
 window.connectionSensorMapModel=sensorMapModel;
 function renderSensorMap(s){
  const model=sensorMapModel(s);
  q('sensorConfigSource').textContent=model.source;q('sensorConfigSource').className=model.warn?'warning':'muted';
  q('sensorProblems').hidden=!model.problems.length;
  q('sensorProblems').replaceChildren(...model.problems.map(text=>el('li',text)));
  q('sensorRows').replaceChildren(...model.rows.map(r=>{const row=el('tr');for(const text of [r.label,r.bus,r.address,r.rate,r.status,r.note])row.append(el('td',text));row.className=r.ok?'valid':(r.off?'off':'bad');return row;}));
  if(!model.rows.length){const row=el('tr'),cell=el('td','No sensor map yet.');cell.colSpan=6;row.append(cell);q('sensorRows').append(row);}
  q('sensorDetected').replaceChildren(...model.detected.map(text=>el('li',text)));
 }
 // Save SD config file: only in the desktop window (the server needs its native Save dialog).
 async function saveSdConfig(){
  const button=q('saveSdConfig');button.disabled=true;
  try{
   const result=await request('/api/app/save-sd-config',{project:q('projectSelect').value});
   q('sdConfigNote').textContent=result.saved?result.message:'Not saved (cancelled).';
  }catch(e){q('sdConfigNote').textContent='Not saved: '+(e.message||e);}
  finally{button.disabled=false;}
 }
 // ---- Card on the Teensy (logger firmware 0.4.0: list sessions, download one, send DAQCONFIG.TXT).
 // cardModel() turns /api/card/state into plain rows and sentences (no DOM) so it can be tested on its own.
 // ctx: boot = the connected logger's boot id (null when not connected), listedBoot = the boot the list was last
 // asked for, autoError = why the automatic list failed. Each new connection (a new boot) lists the sessions once
 // by itself (autoList), so the Download buttons are there without a click: the bench found nobody looks for
 // them behind List sessions (2026-12-02). Listing is an allowlisted, read-only card command.
 const megabytes=n=>(n/1e6).toFixed(1)+' MB';
 const CARD_LIST_HINT='Click List sessions to see the sessions on the card and their Download buttons.';
 function cardModel(c,ctx={}){
  if(!c)return {note:'Card state unavailable.',canList:false,canSend:false,rows:[],progress:null,result:'',problems:[],autoList:false,hint:'',emptyText:'No list yet.'};
  const running=Boolean(c.job&&c.job.status==='running')||Boolean(c.busy);
  const note=c.available?`Logger ${c.commands.protocol}: ${c.commands.ops.join(', ')}. Downloads are saved in ${c.sessions_dir} and checked chunk by chunk and file by file (CRC-32). The session being written now cannot be downloaded.`:c.reason;
  const rows=(c.sessions?.sessions||[]).map(s=>({name:s.name,files:String(s.files),size:megabytes(s.bytes),
   state:s.current?'being written now':'closed',local:s.downloaded?'downloaded':'',canDownload:c.available&&!running&&!s.current}));
  let progress=null,result='',problems=[];
  if(c.job){
   const p=c.job.progress||{},done=p.done||0,total=p.total||0,rate=p.rate||0;
   const eta=rate>0&&total>done?` about ${Math.ceil((total-done)/rate)} s left`:'';
   if(c.job.status==='running')progress={value:total?done/total:0,text:`${c.job.session}: ${megabytes(done)} of ${megabytes(total)}${p.file?' ('+p.file+')':''}, ${(rate/1e6).toFixed(2)} MB/s.${eta}`};
   else if(c.job.status==='done'){const r=c.job.result;result=`Downloaded ${r.session} to ${r.folder}: ${megabytes(r.bytes)}, ${r.verified}${r.rate_bytes_per_s?`, ${(r.rate_bytes_per_s/1e6).toFixed(2)} MB/s`:''}.`;}
   else if(c.job.status==='cancelled')result=`Download of ${c.job.session} cancelled; the partial files are kept and Download continues where it stopped.`;
   else if(c.job.status==='failed')result=`Download of ${c.job.session} failed: ${c.job.error}. Download again to continue.`;
  }
  if(c.config&&!(c.job&&c.job.status==='running')){
   const t=c.config.teensy;
   const verdict=t.status==='ok'?(t.used_at_next_boot?'The Teensy checked it, wrote it and will use it at the next power-up.':`The Teensy checked it and wrote it, but will not use it: ${t.reason}.`):`The Teensy refused it and kept its old file: ${t.reason||'the file has problems'}.`;
   result=(result?result+' ':'')+`Sensor config (${c.config.project}, ${c.config.bytes} bytes): ${verdict}`+(t.old_file?` The previous file is kept on the card as ${t.old_file}.`:'')+(t.status==='ok'?' Power-cycle the Teensy to apply it.':'');
   problems=t.problems||[];
  }
  const autoList=Boolean(c.available&&!running&&ctx.boot&&ctx.boot!==ctx.listedBoot);
  const listing=c.busy==='listing sessions'||autoList;
  let hint='';
  if(c.available){
   if(listing)hint='Listing the sessions on the card...';
   else if(ctx.autoError)hint=`The sessions could not be listed by themselves (${ctx.autoError}). ${CARD_LIST_HINT}`;
   else if(!rows.length)hint=CARD_LIST_HINT;
   else hint='Press Download on a row marked closed (usually the one just below "being written now"). The session being written now is the one recording at this moment: unplug USB to end it, plug back in and connect, and it is listed as closed.';
  }
  const emptyText=listing&&c.available?'Listing the sessions on the card...':c.sessions?'No sessions on the card.':c.available?'No list yet. '+CARD_LIST_HINT:'No list yet.';
  return {note,canList:c.available&&!running,canSend:c.available&&!running,rows,progress,result,problems,autoList,hint,emptyText};
 }
 window.connectionCardModel=cardModel;
 // The boot id of the connected logger (an older hello without one: port and firmware), or null.
 function cardBoot(){const s=state.snapshot,m=s&&s.manifest;return m?(m.boot_id||`${s.port}|${m.firmware}`):null;}
 async function listSessions(auto){
  state.cardListedBoot=cardBoot();if(!auto)state.cardAutoError=null;
  try{renderCard(await request('/api/card/sessions',{}));}
  catch(e){if(!auto)throw e;state.cardAutoError=e.message||String(e);}
 }
 function renderCard(c){
  const m=cardModel(c,{boot:cardBoot(),listedBoot:state.cardListedBoot,autoError:state.cardAutoError});state.card=c;
  if(m.autoList)listSessions(true);   // once per connection; the reply renders the rows
  q('cardNote').textContent=m.note;q('cardList').disabled=!m.canList;q('cardSendConfig').disabled=!m.canSend;
  q('cardHint').textContent=m.hint;q('cardHint').hidden=!m.hint;
  q('cardRows').replaceChildren(...m.rows.map(r=>{const row=el('tr');for(const text of [r.name,r.files,r.size,r.state,r.local])row.append(el('td',text));
   const cell=el('td'),button=el('button','Download');button.type='button';button.disabled=!r.canDownload;button.onclick=action(()=>cardDownload(r.name));cell.append(button);row.append(cell);row.className=r.state==='closed'?'':'off';return row;}));
  if(!m.rows.length){const row=el('tr'),cell=el('td',m.emptyText);cell.colSpan=6;row.append(cell);q('cardRows').append(row);}
  q('cardProgress').hidden=!m.progress;if(m.progress){q('cardBar').value=m.progress.value;q('cardProgressText').textContent=m.progress.text;}
  q('cardResult').textContent=m.result;
  q('cardProblems').hidden=!m.problems.length;q('cardProblems').replaceChildren(...m.problems.map(text=>el('li',text)));
 }
 async function cardDownload(session){renderCard(await request('/api/card/download',{session}));}
 q('cardList').onclick=action(async()=>{q('cardList').disabled=true;await listSessions(false);});
 q('cardSendConfig').onclick=action(async()=>{q('cardSendConfig').disabled=true;renderCard(await request('/api/card/send-config',{project:q('projectSelect').value}));});
 q('cardCancel').onclick=action(async()=>renderCard(await request('/api/card/cancel',{})));
 function render(s){
  state.snapshot=s;q('connectionState').textContent=s.state;q('provenance').textContent=s.provenance==='UNKNOWN'?'UNKNOWN':s.provenance+' / FIRMWARE-DECLARED';q('recordingState').textContent=s.recording?'RECORDING':'NOT RECORDING';
  q('transportLines').textContent=`Configured control lines: DTR ${s.control_lines.dtr?'asserted':'deasserted'}, RTS ${s.control_lines.rts?'asserted':'deasserted'}. The live view writes nothing; the only commands sent are the card commands under Card on the Teensy (after each connect it lists the sessions once by itself; everything else needs a click).`;
  const m=s.manifest;q('deviceMeta').replaceChildren();
  const fields=m?[['Device id',m.device_id],['Firmware',m.firmware],['Protocol',m.protocol],['Boot id',m.boot_id],['Port',s.port],['Identity evidence',m.identity_evidence]]:[['Identification','No validated firmware manifest'],['Port',s.port||'Closed']];
  for(const [key,value] of fields)q('deviceMeta').append(el('dt',key),el('dd',value));
  q('channelRows').replaceChildren();
  for(const channel of s.channels){
   const row=el('tr'),valid=channel.state==='valid',v=channel.display_value;
   const value=valid&&v!==null&&v!==undefined?(Number.isInteger(v)?String(v):v.toPrecision(5)):'n/a';
   const unit=`${channel.display_unit||channel.unit} / ${channel.value_kind||'as declared'}`;
   const declared=channel.rate_hz+' Hz'+(channel.source_rate_hz?` (source ${channel.source_rate_hz} Hz)`:'');
   const measured=channel.measured_rate_hz===null||channel.measured_rate_hz===undefined?'n/a':channel.measured_rate_hz.toFixed(1)+' Hz';
   const health=channel.state.toUpperCase()+(channel.provenance==='SYNTHETIC'?' / SYNTHETIC':'');
   for(const text of [channel.name,value,unit,channel.age_s===null?'unknown':channel.age_s.toFixed(2)+'s',declared,measured,health,channel.calibration_id])row.append(el('td',text));
   row.className=valid?'valid':'bad';q('channelRows').append(row);
  }
  if(!s.channels.length){const row=el('tr'),cell=el('td',s.state==='DISCONNECTED'?'No device connected.':'No validated channels yet. Waiting for a valid hello from the firmware.');cell.colSpan=8;row.append(cell);q('channelRows').append(row);}
  const [note,warn]=firmwareNote(s);q('firmwareNote').textContent=note;q('firmwareNote').className=warn?'warning':'firmware-note';
  renderSensorMap(s);
  const c=s.counters||{};
  // invalid_frames counts every line that was read but not used as data and was neither a CRC reject
  // nor undecodable (serial_acquisition.py _line): mostly samples that arrive before the first hello,
  // which the logger sends only every 5 s, so up to about 250 lines (5 s at 50 lines/s) right after
  // connecting. Also malformed or out-of-order lines and oversized lines.
  q('streamCounts').textContent=`Lines set aside, not used as data: ${s.invalid_frames} (usually lines that arrived before the first hello, which comes every 5 s; up to about 250 after connecting is expected) · CRC rejects: ${c.crc_rejects??0} · Undecodable lines: ${c.undecodable_lines??0} · Missing packet sequences: ${s.packet_gaps}. Sample age is host receive age, not calibrated sensor latency.`;
  renderIntegrity(s);
  q('diagnostics').replaceChildren(...s.errors.map(message=>el('li',message)));q('rawPreview').textContent=s.raw_preview.length?s.raw_preview.join('\n'):'No bytes received. A port is never opened automatically.';
  q('openRun').hidden=q('exportCapture').hidden=!s.run_id;
  // /mission?run=<id> opens the full Mission Control page; inside the app shell it opens the Review tab.
  if(s.run_id){q('openRun').href='/mission?run='+s.run_id;q('exportCapture').href='/api/export/'+s.run_id;q('exportCapture').download=s.run_id+'.csv';}
  gates();
 }
 // Which port the list selects after a refresh. An automatic default never sticks: the port the user picked
 // (a change event on portSelect) stays selected while it is still listed; otherwise the first port in the
 // server's order, which puts a Teensy (VID 16C0) first. While a port is open (openPort) the list keeps
 // showing that one. Selecting a port never opens it.
 function choosePort(ports,userPort,openPort){if(!ports.length)return '';for(const keep of [openPort,userPort])if(keep&&ports.some(p=>p.device===keep))return keep;return ports[0].device;}
 window.connectionChoosePort=choosePort;
 async function discover(){const data=await request('/api/connections');state.ports=data.discovery.ports;if(!state.ports.some(p=>p.device===state.userPort))state.userPort=null;const a=data.acquisition,openPort=a&&!['DISCONNECTED','ERROR'].includes(a.state)?a.port:null;q('portSelect').replaceChildren();for(const port of state.ports){const option=el('option',port.device+' / '+port.description);option.value=port.device;q('portSelect').append(option);}if(!state.ports.length)q('portSelect').append(el('option','No serial devices detected'));q('portSelect').value=choosePort(state.ports,state.userPort,openPort);if(!data.discovery.available)error(data.discovery.error);render(data.acquisition);portInfo();}
 function portInfo(){const p=state.ports.find(p=>p.device===q('portSelect').value);q('portInfo').textContent=p?`VID ${p.vid===null||p.vid===undefined?'unknown':p.vid.toString(16).padStart(4,'0')} / PID ${p.pid===null||p.pid===undefined?'unknown':p.pid.toString(16).padStart(4,'0')}. This enumeration does not identify it as the experiment controller.`:'No port selected';gates();}
 async function command(action,extra={}){render(await request('/api/connections',{action,...extra}));}
 q('refreshPorts').onclick=action(discover);q('safeOpen').onchange=gates;q('portSelect').onchange=()=>{state.userPort=q('portSelect').value||null;portInfo();};
 q('connectPort').onclick=action(()=>command('connect',{port:q('portSelect').value,project:q('projectSelect').value,confirm_safe_open:q('safeOpen').checked}));
 q('disconnectPort').onclick=action(()=>command('disconnect'));q('startCapture').onclick=action(()=>command('start_recording',{duration:Number(q('captureDuration').value)}));q('stopCapture').onclick=action(()=>command('stop_recording'));
 (async()=>{
  // Without the project's .venv the server has no pyserial, so USB devices cannot be listed or opened.
  const info=await request('/api/app/info');
  if(!info.usb_available){q('usbUnavailable').textContent=info.usb_note;q('usbUnavailable').hidden=false;}
  q('saveSdConfig').hidden=!info.can_save_sd_config;
  q('saveSdConfig').onclick=saveSdConfig;
  if(!info.can_save_sd_config)q('sdConfigNote').textContent='The sensor layout comes from DAQCONFIG.TXT at the root of the Teensy microSD card, read once at power-up. The desktop app has a Save SD config file button here; in a browser, make the file with: .venv\\Scripts\\python.exe -m tools.daqconfig generate microgravity --out DAQCONFIG.TXT (on a Mac: .venv/bin/python instead of .venv\\Scripts\\python.exe), then copy it to the card root.';
  const data=await request('/api/state');for(const project of data.projects){for(const select of ['projectSelect','virtualProject']){const option=el('option',project.name);option.value=project.id;q(select).append(option);}}q('projectSelect').value='microgravity';q('virtualProject').value='microgravity';
  // Start on whichever source is already connected, else the one chosen last time (default USB).
  state.controller=await request('/api/controller');
  let saved=null;try{saved=localStorage.getItem('orbital.source');}catch(e){}
  chooseSource(virtualActive()?'virtual':saved==='virtual'?'virtual':'usb');
  await discover();
  const profile=await request('/api/hardware/teensy41');
  for(const sensor of profile.sensors){
   const row=el('tr'),bus=profile.buses[sensor.bus];
   for(const value of [sensor.name,bus?`${sensor.bus}: SDA ${bus.sda} / SCL ${bus.scl}`:sensor.bus,sensor.address||'UNVERIFIED',sensor.note])row.append(el('td',value));
   q('wiringRows').append(row);
  }
  q('wiringBlockers').replaceChildren(...profile.blockers.map(text=>el('li',text)));
 })().catch(error);
 setInterval(async()=>{
  if(state.pending)return;state.pending=true;
  try{state.controller=await request('/api/controller');render(await request('/api/connections/state'));renderCard(await request('/api/card/state'));}
  catch(e){
   state.snapshot=null;
   q('connectionState').textContent='HOST SERVICE UNREACHABLE';q('recordingState').textContent='UNKNOWN';
   for(const id of ['connectPort','disconnectPort','startCapture','stopCapture'])q(id).disabled=true;
   for(const row of q('channelRows').rows){
    if(row.cells.length===8){row.className='bad';row.cells[1].textContent='n/a';row.cells[3].textContent='unknown';row.cells[5].textContent='n/a';row.cells[6].textContent='UNKNOWN';}
   }
   q('deviceAlarm').hidden=false;q('deviceAlarm').textContent='HOST SERVICE UNREACHABLE: counters and device health below are not current';
  }finally{state.pending=false;}
 },500);
})();
