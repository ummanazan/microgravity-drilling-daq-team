'use strict';
// Bring-up page: buttons for the tools/bringup stage checks. All checks run on the local server
// (tools/bringup/webapi.py). This script never flashes, never opens a port and never talks to a device.
(()=>{
 const q=id=>document.getElementById(id);
 const state={plan:null,root:'',listing:null,progress:{},status:null,card:'step0',shown:null,lastJobId:null,errors:[],busy:false};
 window.bringupView=state;
 const store={get(k){try{return localStorage.getItem('bringup.'+k);}catch(e){return null;}},set(k,v){try{localStorage.setItem('bringup.'+k,v);}catch(e){}}};
 function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined&&text!==null)n.textContent=text;if(cls)n.className=cls;return n;}
 function error(e){const m=String(e&&e.message||e);state.errors.push(m);q('error').textContent=m;q('error').hidden=false;}
 function clearError(){q('error').hidden=true;}
 async function request(path,payload){
  const opts=payload===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)};
  const r=await fetch(path,opts);let data={};try{data=await r.json();}catch(e){}
  if(!r.ok){const err=new Error(data.error||('Request failed ('+r.status+')'));err.status=r.status;throw err;}
  return data;
 }
 const act=fn=>async(ev)=>{try{clearError();await fn(ev);}catch(e){error(e);}};
 const fmtBytes=b=>b>=1e9?(b/1e9).toFixed(2)+' GB':b>=1e6?(b/1e6).toFixed(1)+' MB':b>=1e3?(b/1e3).toFixed(0)+' kB':b+' B';
 const fmtTime=iso=>iso?iso.replace('T',' ').replace('+00:00',' UTC'):'unknown time';
 const stageById=id=>state.plan.stages.find(s=>s.id===id);
 const CHECK_NAMES={ports:'Port list',listen:'Listen check',push:'Push test',session:'Session check'};

 async function copyText(text,button){
  let ok=false;
  try{if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(text);ok=true;}}catch(e){}
  if(!ok){const t=el('textarea');t.value=text;t.setAttribute('readonly','');t.className='sr-only';document.body.append(t);t.select();try{ok=document.execCommand('copy');}catch(e){}t.remove();}
  const old=button.textContent;button.textContent=ok?'Copied':'Select and copy by hand';setTimeout(()=>{button.textContent=old;},1600);
 }

 // ---- sessions folder
 function rootFromInput(){return q('rootInput').value.trim();}
 // chosen: the user picked this folder (Use folder, Create, Enter); only then is it remembered, so the default
 // (the session download folder, from the server) keeps following the app's data folder otherwise.
 async function loadSessions(create,chosen){
  const root=rootFromInput();
  if(!root){state.listing=null;q('rootInfo').textContent='No folder chosen yet.';renderCard();return;}
  const data=create?await request('/api/bringup/root',{root,create:true}):await request('/api/bringup/sessions?root='+encodeURIComponent(root));
  state.root=root;if(chosen)store.set('root',root);state.listing=data;
  q('createRoot').hidden=data.exists;
  q('rootInfo').textContent=data.exists?`${data.sessions.length} session folder(s)`+(data.groups.length?`, ${data.groups.length} folder(s) of sessions`:'')+` in ${data.root}`:`This folder does not exist yet: ${data.root}. Create it, then copy sessions into it.`;
  await loadProgress();
 }
 async function loadProgress(){
  const data=await request('/api/bringup/progress?root='+encodeURIComponent(state.root||''));
  state.progress=data.latest||{};renderStepper();renderCard();
 }

 // ---- stepper
 function cardVerdict(id){
  const keys=Object.keys(state.progress).filter(k=>k.startsWith(id+'/'));
  const pick=state.progress[id+'/session']||state.progress[id+'/ports']||keys.map(k=>state.progress[k]).sort((a,b)=>(b.created_utc||'').localeCompare(a.created_utc||''))[0];
  return pick||null;
 }
 function renderStepper(){
  if(!state.plan)return;
  q('stepper').replaceChildren(...state.plan.stages.map((s,i)=>{
   const b=el('button',null,'step-btn'+(s.id===state.card?' active':''));b.type='button';b.setAttribute('aria-current',s.id===state.card?'step':'false');
   const v=cardVerdict(s.id);const dot=el('span',null,'dot'+(v?' '+v.result:''));
   const text=el('span',null,'step-text');text.append(el('span',(i===0?'Step 0':'Stage '+'ABCDE'[i-1])+': '+s.short,'step-name'),el('span',v?`last ${v.result} ${fmtTime(v.created_utc)}`:'not run yet','step-meta'));
   b.append(dot,text);b.onclick=()=>selectCard(s.id);return b;
  }));
 }
 function selectCard(id){state.card=id;store.set('card',id);state.shown=null;renderStepper();renderCard();window.scrollTo({top:0});}

 // ---- card
 function list(items,ordered){const l=el(ordered?'ol':'ul');for(const t of items)l.append(el('li',t));return l;}
 function wiringPart(s){
  const part=el('section',null,'part');part.append(el('h3','1 / What to wire'),list(s.wiring));
  const doc=s.wiring_doc;
  if(doc){for(const t of doc.tables){
   if(t.caption)part.append(el('p',t.caption,'table-caption'));
   const wrap=el('div',null,'table-scroll'),table=el('table',null,'wiring-table'),head=el('tr');
   for(const h of t.header)head.append(el('th',h));const thead=el('thead');thead.append(head);const body=el('tbody');
   for(const r of t.rows){const tr=el('tr');for(const c of r)tr.append(el('td',c));body.append(tr);}
   table.append(thead,body);wrap.append(table);part.append(wrap);
  }}
  const p=el('p');const a=el('a','Full wiring sheet (docs/WIRING_BENCH.md, PROVISIONAL) ↗');a.href='/bringup/wiring';a.target='_blank';a.rel='noopener';p.append(a);part.append(p);
  return part;
 }
 function firmwarePart(s){
  const part=el('section',null,'part');part.append(el('h3','2 / Firmware'));
  if(!s.firmware.length){part.append(el('p','No flashing in this step. A brand new Teensy may show no port until the logger is flashed in Stage A.'));return part;}
  for(const f of s.firmware){
   part.append(el('p',`Variant ${f.variant}: ${f.label}`,'variant-label'));
   const row=el('div',null,'cmd'),code=el('code',f.command),btn=el('button','Copy command');btn.type='button';btn.onclick=()=>copyText(f.command,btn);row.append(code,btn);part.append(row);
  }
  part.append(el('p',state.plan.flash_note,'warning'));
  return part;
 }
 function stepsPart(s){const part=el('section',null,'part');part.append(el('h3','3 / Steps'),list(s.steps,true));return part;}
 function lastLine(card,check){
  const v=state.progress[card+'/'+check];const p=el('p',null,'last');
  if(!v){p.textContent=`Last ${CHECK_NAMES[check].toLowerCase()}: not run yet.`;return p;}
  p.append(document.createTextNode(`Last ${CHECK_NAMES[check].toLowerCase()}: `),el('span',v.result,v.result),document.createTextNode(` ${fmtTime(v.created_utc)}${v.synthetic?' (SYNTHETIC)':''}${v.session?' on '+v.session:''}. Saved: ${v.path}`));
  const b=el('button','Show');b.type='button';b.onclick=act(async()=>{const data=await request('/api/bringup/result?root='+encodeURIComponent(state.root||'')+'&path='+encodeURIComponent(v.path));state.shown={card,result:data.result,saved:data.path};renderResult();});
  p.append(b);return p;
 }
 function linkHint(){
  const link=state.status&&state.status.data_link;if(link&&link.connected)return null;
  const p=el('p',null,'hint');p.append(document.createTextNode('No data link is connected. Open '));
  // Inside the app shell this link switches to the Connect tab (embed.js); on its own it opens /connections.
  const inShell=window.orbitalEmbed&&window.orbitalEmbed.embedded;
  const a=el('a',inShell?'the Connect tab':'Connect data link');a.href='/connections';p.append(a,document.createTextNode(inShell?', connect the USB device, then come back. This page never opens the port itself.':' (or use it in the mission page sidebar), then come back. This page never opens the port itself.'));return p;
 }
 function numberField(id,label,value,attrs){const w=el('div'),l=el('label',label),i=el('input');l.htmlFor=id;i.id=id;i.type='number';i.value=value;for(const [k,v] of Object.entries(attrs||{}))i.setAttribute(k,v);w.append(l,i);return w;}
 function selectField(id,label,options,value){const w=el('div'),l=el('label',label),s=el('select');l.htmlFor=id;s.id=id;for(const [v,t] of options){const o=el('option',t);o.value=v;s.append(o);}if(value!==undefined)s.value=value;w.append(l,s);return w;}
 function checkField(id,label){const l=el('label',null,'inline-check'),i=el('input');i.type='checkbox';i.id=id;l.append(i,el('span',label));return l;}
 function runButton(id,text,disabled){const b=el('button',text,'run-btn');b.type='button';b.id=id;b.disabled=disabled;return b;}
 const jobRunning=()=>!!(state.status&&state.status.job&&(state.status.job.status==='running'||state.status.job.stopping));

 function portsBlock(s){
  const b=el('div',null,'check-block');b.append(el('h3','List serial ports'),el('p','Lists the serial ports this computer knows about (COM5 on Windows, /dev/cu.usbmodem... on a Mac) and flags the Teensy by its USB id (16C0:0483). It never opens a port.'));
  const btn=runButton('runPorts','List ports',jobRunning());btn.onclick=act(()=>start('ports',{}));b.append(btn,lastLine(s.id,'ports'));return b;
 }
 function listenBlock(s){
  const b=el('div',null,'check-block');const names=s.expect.map(d=>state.plan.devices[d]||d);
  b.append(el('h3','Listen check (data link)'),el('p',`Listens to the connected data link and checks the hello, golden self-test, SD card, line CRC, rate and health.${names.length?' Must be live: '+names.join(', ')+'.':''}`));
  const row=el('div',null,'field-row');row.append(numberField('listenSeconds','Listen for, seconds',20,{min:2,max:120,step:1}));b.append(row);
  const hint=linkHint();if(hint)b.append(hint);
  const btn=runButton('runListen','Run listen check',jobRunning()||!!hint);btn.onclick=act(()=>start('listen',{seconds:Number(q('listenSeconds').value),expect:s.expect}));
  b.append(btn,lastLine(s.id,'listen'));return b;
 }
 function pushBlock(s){
  const b=el('div',null,'check-block');
  b.append(el('h3','Guided push test (data link)'),el('p','The page checks the stream for 5 s, then for each cell counts down a hands-off window and tells you when to push. Push the named cell firmly by hand and hold until the count ends.'));
  const row=el('div',null,'field-row');row.append(selectField('pushCell','Cells',[['both','Both cells (axial, then torque)'],['axial','Axial cell only'],['torque','Torque cell only']],'both'));b.append(row);
  const cd=el('div',null,'countdown');cd.id='countdown';cd.hidden=true;cd.append(el('div','','count-msg'),el('div','','count-num'));b.append(cd);
  const hint=linkHint();if(hint)b.append(hint);
  const btn=runButton('runPush','Start push test',jobRunning()||!!hint);btn.onclick=act(()=>start('push',{cell:q('pushCell').value}));
  b.append(btn,lastLine(s.id,'push'));return b;
 }
 function sessionChoices(card){
  const L=state.listing;if(!L||!L.exists)return null;
  if(card==='stage-a'&&q('optMode')&&q('optMode').value==='power_cuts')return L.groups.map(g=>[g.path,`${g.path}/ (${g.session_count} sessions, newest ${fmtTime(g.modified_utc)})`]);
  return L.sessions.map(x=>[x.path,`${x.path} | ${x.segments} seg | ${fmtBytes(x.bytes)} | ${x.variant||'?'} | ${x.provenance||'?'} | ${fmtTime(x.modified_utc)}`]);
 }
 function fillSessions(card){
  const sel=q('sessionSelect');if(!sel)return;const choices=sessionChoices(card);sel.replaceChildren();
  if(!choices){sel.append(el('option',state.root?'Sessions folder does not exist yet':'Choose a sessions folder first'));sel.value='';sel.disabled=true;}
  else if(!choices.length){sel.append(el('option',card==='stage-a'&&q('optMode').value==='power_cuts'?'No folder of sessions found: put the power-cut sessions in their own folder':'No session folders found yet'));sel.value='';sel.disabled=true;}
  else{sel.disabled=false;for(const [v,t] of choices){const o=el('option',t);o.value=v;sel.append(o);}const saved=store.get('session.'+card);if(saved&&choices.some(c=>c[0]===saved))sel.value=saved;}
  sessionMeta(card);
 }
 function sessionMeta(card){
  const sel=q('sessionSelect'),meta=q('sessionMeta');if(!sel||!meta)return;meta.replaceChildren();
  const x=state.listing&&state.listing.sessions&&state.listing.sessions.find(s=>s.path===sel.value);
  if(x){meta.append(el('div',`Firmware: ${x.firmware_name||'unknown'} ${x.firmware_version||''}, build ${x.variant||'unknown'}, provenance ${x.provenance||'unknown'}${x.header_problem?', header: '+x.header_problem:''}`));
   if(!x.from_teensy&&!q('rehearsal').checked)meta.append(el('div','This session was not written by the Teensy firmware (laptop rehearsal data, SYNTHETIC). Tick Rehearsal to practise with it.','hint'));}
  const btn=q('runSession');if(btn)btn.disabled=jobRunning()||!sel.value;
 }
 function sessionBlock(s){
  const b=el('div',null,'check-block');b.append(el('h3','Session check (folder copied off the microSD card)'));
  const opts=el('div',null,'field-row');
  if(s.id==='stage-a'){
   opts.append(selectField('optMode','Which Stage A check',[['log','30-minute log (synth build)'],['stall','Stall test (stall_synth build)'],['power_cuts','Power cuts (folder holding all sessions)']],store.get('stageA.mode')||'log'));
   opts.append(numberField('optMinutes','Required logging time, minutes',30,{min:0.01,max:1440,step:'any'}));
   opts.append(numberField('optCuts','Power cuts made',10,{min:1,max:100,step:1}));
  }else{
   opts.append(numberField('optTolerance','Allowed rate error, %',2,{min:0.1,max:20,step:0.1}));
  }
  if(s.id==='stage-c'){
   opts.append(selectField('optCell','Cells',[['both','Both cells'],['axial','Axial only'],['torque','Torque only']],'both'));
   opts.append(numberField('optCapacity','Cell capacity, N (optional)','',{min:0.001,step:'any'}));
   opts.append(numberField('optMvV','Cell output, mV/V',2,{min:0.1,max:20,step:'any'}));
  }
  const pick=el('div');const l=el('label','Session folder (newest first)'),sel=el('select');l.htmlFor='sessionSelect';sel.id='sessionSelect';pick.append(l,sel);
  b.append(pick,el('div',null,'session-meta'));b.lastChild.id='sessionMeta';b.append(opts);
  if(s.id==='stage-c')b.append(checkField('optNoPush','Skip the push-response check (no push in this recording)'));
  if(s.id==='stage-e')b.append(checkField('optHall','A magnet was waved past the Hall sensor during the recording'));
  const btn=runButton('runSession','Run session check',true);btn.onclick=act(runSession);
  const refresh=el('button','Refresh session list');refresh.type='button';refresh.onclick=act(()=>loadSessions(false));
  const row=el('div',null,'buttons');row.append(btn,refresh);b.append(row,lastLine(s.id,'session'));
  return b;
 }
 function syncStageA(){
  const mode=q('optMode');if(!mode)return;store.set('stageA.mode',mode.value);
  q('optCuts').parentElement.hidden=mode.value!=='power_cuts';q('optMinutes').parentElement.hidden=mode.value==='power_cuts';
  q('optMinutes').value=mode.value==='stall'?2:30;fillSessions('stage-a');
 }
 function renderCard(){
  if(!state.plan)return;const s=stageById(state.card)||state.plan.stages[0];const idx=state.plan.stages.indexOf(s);
  const card=el('section',null,'stage-card');const head=el('div',null,'stage-head');const left=el('div');
  left.append(el('div',`${idx===0?'STEP 0':'STAGE '+'ABCDE'[idx-1]} / ${idx+1} OF ${state.plan.stages.length}`,'eyebrow'),el('h2',s.title));head.append(left);card.append(head);
  const job=el('div',null,'job-line');job.id='jobLine';job.hidden=true;
  const checks=el('section',null,'part');checks.append(el('h3','4 / Run checks'));
  for(const c of s.checks)checks.append({ports:portsBlock,listen:listenBlock,push:pushBlock,session:sessionBlock}[c](s));
  const result=el('section',null,'result-panel');result.id='resultPanel';result.hidden=true;
  const nav=el('div',null,'stage-nav');const prev=el('button','← Previous stage'),next=el('button','Next stage →');prev.type=next.type='button';
  prev.disabled=idx===0;next.disabled=idx===state.plan.stages.length-1;prev.onclick=()=>selectCard(state.plan.stages[idx-1].id);next.onclick=()=>selectCard(state.plan.stages[idx+1].id);nav.append(prev,next);
  q('stageMain').replaceChildren(card,wiringPart(s),firmwarePart(s),stepsPart(s),job,checks,result,nav);
  if(q('optMode')){q('optMode').onchange=syncStageA;syncStageA();}else fillSessions(s.id);
  if(q('sessionSelect'))q('sessionSelect').onchange=()=>{store.set('session.'+s.id,q('sessionSelect').value);sessionMeta(s.id);};
  renderJob();renderResult();
 }

 // ---- running
 function sessionOptions(card){
  const o={};
  if(card==='stage-a'){o.mode=q('optMode').value;if(o.mode==='power_cuts')o.power_cuts=Number(q('optCuts').value);else o.min_minutes=Number(q('optMinutes').value);}
  else o.rate_tolerance=Number(q('optTolerance').value)/100;
  if(card==='stage-c'){o.cell=q('optCell').value;o.no_push=q('optNoPush').checked;o.mv_per_v=Number(q('optMvV').value);if(q('optCapacity').value!=='')o.capacity_n=Number(q('optCapacity').value);}
  if(card==='stage-e')o.expect_hall=q('optHall').checked;
  return o;
 }
 async function runSession(){await start('session',sessionOptions(state.card),q('sessionSelect').value);}
 async function start(check,options,session){
  options.rehearsal=q('rehearsal').checked;
  const payload={card:state.card,check,options};if(check==='session'){payload.root=state.root;payload.session=session;}
  state.shown=null;const data=await request('/api/bringup/run',payload);state.status=data;state.lastJobId=null;renderJob();poll();
 }
 function renderJob(){
  const line=q('jobLine');if(!line)return;const job=state.status&&state.status.job;
  const cd=q('countdown');
  if(!job||!(job.status==='running'||job.stopping)){line.hidden=true;if(cd)cd.hidden=true;setButtons();return;}
  line.hidden=false;line.replaceChildren();
  const label=`${CHECK_NAMES[job.check]||job.check} (${job.card}) ${job.status==='running'?'running':job.status+', stopping'}: ${job.elapsed_s.toFixed(1)} s`;
  line.append(el('strong',label),el('span',job.messages.slice(-1)[0]||'','messages'));
  if(job.status==='running'){const c=el('button','Cancel','cancel-btn');c.type='button';c.onclick=act(async()=>{state.status=await request('/api/bringup/cancel',{});renderJob();});line.append(c);}
  if(cd&&job.check==='push'&&job.card===state.card&&job.phase){
   cd.hidden=false;cd.className='countdown'+(job.phase.name==='push'?' push':'');
   cd.firstChild.textContent=job.phase.name==='listen'?'Getting ready: checking the data link':job.phase.message;
   cd.lastChild.textContent=Math.ceil(job.phase.remaining_s)+' s';
  }
  setButtons();
 }
 function setButtons(){
  const busy=jobRunning();const hint=!(state.status&&state.status.data_link&&state.status.data_link.connected);
  for(const id of ['runPorts'])if(q(id))q(id).disabled=busy;
  for(const id of ['runListen','runPush'])if(q(id))q(id).disabled=busy||hint;
  if(q('runSession'))q('runSession').disabled=busy||!(q('sessionSelect')&&q('sessionSelect').value);
 }
 function renderResult(){
  const panel=q('resultPanel');if(!panel)return;const shown=state.shown;
  if(!shown||shown.card!==state.card){panel.hidden=true;updateBanner();return;}
  const r=shown.result;panel.hidden=false;panel.replaceChildren();
  panel.append(el('h3','Result'));
  panel.append(el('div',`${r.result}: ${r.stage} ${r.title}${r.target?' ('+r.target+')':''} / ${r.failed} failed, ${r.warnings} warnings`,'verdict '+r.result));
  if(r.label)panel.append(el('div',r.label,'result-label'));
  const ul=el('ul',null,'checks-list');
  for(const c of r.checks){const li=el('li',null,'check-row');const body=el('div');body.append(el('div',c.name,'check-name'),el('div',c.detail,'check-detail'));
   if(c.why&&(c.status==='FAIL'||c.status==='WARN'))body.append(el('p','Probably: '+c.why,'check-why'));
   if(c.next&&(c.status==='FAIL'||c.status==='WARN'))body.append(el('p','Next: '+c.next,'check-next'));
   li.append(el('span',c.status,'chip '+c.status),body);ul.append(li);}
  panel.append(ul);
  for(const n of r.notes||[])panel.append(el('p','Note: '+n,'muted'));
  panel.append(el('div','Next step: '+r.next_step,'next-step'));
  const saved=el('div','Saved: '+shown.saved,'saved-path');const b=el('button','Copy path');b.type='button';b.onclick=()=>copyText(shown.saved,b);saved.append(document.createTextNode(' '),b);panel.append(saved);
  updateBanner();
 }
 function updateBanner(){
  const r=state.shown&&state.shown.card===state.card?state.shown.result:null;const link=state.status&&state.status.data_link;
  const synthetic=(r&&(r.synthetic||r.rehearsal))||q('rehearsal').checked||(link&&link.connected&&link.provenance==='SYNTHETIC');
  q('syntheticBanner').hidden=!synthetic;
  q('syntheticBanner').textContent=r&&(r.synthetic||r.rehearsal)?'SYNTHETIC REHEARSAL: this result comes from generated data, not hardware evidence':link&&link.connected&&link.provenance==='SYNTHETIC'?'SYNTHETIC: the connected data link declares SYNTHETIC data (SYNTH build or test fixture)':'Rehearsal mode is on: SYNTHETIC practice data is accepted';
 }
 function renderLink(){
  const link=state.status&&state.status.data_link;const p=q('linkState');
  if(!link){p.textContent='Unknown';p.className='link-state';return;}
  p.textContent=link.connected?`Connected: ${link.port}, ${link.state}, provenance ${link.provenance||'not declared yet'}`:`Not connected (${link.state})`;p.className='link-state'+(link.connected?' ok':'');
 }
 let pollTimer=null,pollPending=false;
 async function poll(){
  clearTimeout(pollTimer);if(pollPending)return;pollPending=true;
  let wasConnected=state.status&&state.status.data_link&&state.status.data_link.connected;
  try{
   const data=await request('/api/bringup/status');state.status=data;renderLink();
   const job=data.job;
   if(job&&job.status!=='running'&&job.id!==state.lastJobId){
    state.lastJobId=job.id;
    if(job.status==='done'&&job.result){state.shown={card:job.card,result:job.result,saved:job.saved};await loadProgress();if(q('resultPanel')&&!q('resultPanel').hidden)q('resultPanel').scrollIntoView({block:'start'});}
    else if(job.status==='error'||job.status==='timeout'||job.status==='cancelled'){if(job.error)error(job.error);}
   }
   if(!!wasConnected!==!!data.data_link.connected)renderCard();else{renderJob();updateBanner();}
  }catch(e){q('linkState').textContent='Local server unreachable';q('linkState').className='link-state';}
  finally{pollPending=false;const running=jobRunning();pollTimer=setTimeout(poll,running?250:1500);}
 }

 // ---- start
 q('useRoot').onclick=act(()=>loadSessions(false,true));
 q('createRoot').onclick=act(()=>loadSessions(true,true));
 q('rootInput').addEventListener('keydown',ev=>{if(ev.key==='Enter')act(()=>loadSessions(false,true))();});
 q('rehearsal').onchange=()=>{updateBanner();sessionMeta(state.card);};
 (async()=>{
  state.plan=await request('/api/bringup/plan');
  const savedCard=store.get('card');if(savedCard&&state.plan.stages.some(s=>s.id===savedCard))state.card=savedCard;
  // A stored copy of the old default (saved automatically before 2026-11-27) is not a choice: use the new default.
  const savedRoot=store.get('root');
  q('rootInput').value=(savedRoot&&savedRoot!==state.plan.old_default_root)?savedRoot:state.plan.default_root;
  renderStepper();renderCard();
  try{await loadSessions(false);}catch(e){error(e);await loadProgress();}
  await poll();
 })().catch(error);
})();
