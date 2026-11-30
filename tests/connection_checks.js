/* Browser QA only: run against tools/serial_browser_fixture.py, never a real port. */
window.acquisitionQA={done:false,checks:[],phase:'running',error:null};
void(async()=>{
 const q=id=>document.getElementById(id),sleep=ms=>new Promise(r=>setTimeout(r,ms));
 async function wait(f,label,timeout=10000){const end=performance.now()+timeout;while(!f()){if(performance.now()>end)throw new Error('Timeout: '+label);await sleep(80);}}
 function check(ok,label){if(!ok)throw new Error('Failed: '+label);acquisitionQA.checks.push(label);}
 await wait(()=>window.connectionView?.snapshot&&q('wiringRows').children.length===5,'initial state and wiring profile');
 check(q('portSelect').value==='TEST-FIXTURE','Only an explicitly labeled synthetic fixture is selected');
 check(q('connectPort').disabled&&!q('safeOpen').checked,'Port open is blocked before confirmation');
 check(q('startCapture').disabled,'Capture is blocked before a validated manifest');
 check(q('wiringBlockers').textContent.includes('firmware')&&document.body.textContent.includes('not physically verified'),'Wiring profile remains explicitly provisional with blockers');
 q('safeOpen').checked=true;q('safeOpen').dispatchEvent(new Event('change'));q('connectPort').click();
 await wait(()=>connectionView.snapshot.state==='STREAMING','fixture stream validated');
 check(q('provenance').textContent.includes('SYNTHETIC'),'Fixture provenance is preserved instead of presented as physical live data');
 check(q('channelRows').children.length===2&&q('channelRows').textContent.includes('VALID'),'Manifest channels and units appear with receive-age health');
 check(q('deviceMeta').textContent.includes('orbital-daq/1'),'Firmware identity, boot identity and protocol appear');
 q('captureDuration').value='20';q('startCapture').click();
 await wait(()=>connectionView.snapshot.recording,'host capture');await sleep(600);
 const id=connectionView.snapshot.run_id;
 q('stopCapture').click();await wait(()=>!connectionView.snapshot.recording,'host stop');
 const run=await(await fetch('/api/run/'+id)).json();
 check(run.frames.length>1&&run.provenance==='SYNTHETIC','Incoming OS byte-stream samples are actually recorded');
 const csv=await(await fetch('/api/export/'+id)).text();
 check(csv.includes('axial_force')&&csv.includes('SYNTHETIC')&&csv.trim().split('\n').length>2,'Recorded serial samples export with channel and provenance metadata');
 check(q('openRun').href.includes('?run='+id),'Capture links to the exact recorded run');
 q('startCapture').click();await wait(()=>connectionView.snapshot.recording,'second capture');
 acquisitionQA.phase='pause_source';
 await wait(()=>connectionView.snapshot.state==='STALE'&&!connectionView.snapshot.recording,'stale sample interruption',10000);
 check(q('channelRows').textContent.includes('STALE')&&q('recordingState').textContent==='NOT RECORDING','Stopped samples are stale and capture stops even when hello packets continue');
 acquisitionQA.phase='resume_source';
 await wait(()=>connectionView.snapshot.state==='STREAMING','source resumed');
 check(!connectionView.snapshot.recording,'Recovered telemetry never restarts recording automatically');
 const originalFetch=window.fetch;
 window.fetch=(path,...args)=>path==='/api/connections/state'?Promise.reject(new Error('Injected QA status outage')):originalFetch(path,...args);
 try {
  await wait(()=>q('connectionState').textContent==='HOST SERVICE UNREACHABLE','host status outage');
  check(q('recordingState').textContent==='UNKNOWN'&&q('channelRows').textContent.includes('UNKNOWN'),'Unreachable host status never leaves valid-looking readings or a claimed recording state');
 } finally {window.fetch=originalFetch;}
 await wait(()=>q('connectionState').textContent==='STREAMING','host status recovery');
 q('disconnectPort').click();await wait(()=>connectionView.snapshot.state==='DISCONNECTED','disconnect');
 check(q('startCapture').disabled&&q('connectionState').textContent==='DISCONNECTED','Disconnect closes the reader and disables capture');
 check(q('channelRows').textContent.includes('DISCONNECTED')&&!q('channelRows').textContent.includes('VALID'),'Disconnected channels never retain valid-looking live readings');
 check(connectionView.errors.length===0,'No application JavaScript errors in the connection workflow');
 check(document.documentElement.scrollWidth<=innerWidth,'Desktop connection workspace has no horizontal overflow');
 acquisitionQA.phase='complete';acquisitionQA.done=true;
})().catch(error=>{acquisitionQA.error=error.stack;acquisitionQA.done=true;});
