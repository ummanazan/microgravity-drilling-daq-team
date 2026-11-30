/* Run ONLY against tools/serial_browser_fixture.py. Opens a synthetic localhost socket, never a physical port. */
window.hardwareWorkspaceQA={done:false,checks:[],error:null};
void(async()=>{
 const q=id=>document.getElementById(id),sleep=ms=>new Promise(r=>setTimeout(r,ms));
 const check=(ok,label)=>{if(!ok)throw new Error(label);hardwareWorkspaceQA.checks.push(label);};
 async function wait(f,label){const end=performance.now()+8000;while(!f()){if(performance.now()>end)throw new Error('Timeout: '+label);await sleep(80);}}
 await wait(()=>window.orbitalMission,'mission UI ready');
 q('modeHardware').click();await wait(()=>orbitalMission.serialState && orbitalMission.serialPorts.length>0,'hardware UI ready');
 check(orbitalMission.serialPorts.length===1 && orbitalMission.serialPorts[0].device==='TEST-FIXTURE','Explicit synthetic fixture is the only permitted test source');
 check(!q('safeOpenCheckbox').checked && q('connectSerial').disabled,'Socket-fixture page does not open a port automatically');
 q('portSelect').value='TEST-FIXTURE';q('portSelect').dispatchEvent(new Event('change'));
 check(!q('safeOpenCheckbox').checked && q('connectSerial').disabled,'Choosing a port still requires explicit safety confirmation');
 q('safeOpenCheckbox').checked=true;q('safeOpenCheckbox').dispatchEvent(new Event('change'));q('connectSerial').click();
 await wait(()=>orbitalMission.serialState?.state==='STREAMING','synthetic stream');
 check(orbitalMission.serialState.manifest.provenance==='SYNTHETIC','Fixture identity and synthetic provenance are retained');
 q('startSerialCapture').click();await wait(()=>daqView.run?.status==='acquiring' && daqView.run.frames.length>4,'selected live recording');
 check(q('sourceBadge').textContent.includes('SYNTHETIC') && q('sourceBadge').textContent.includes('RECORDING'),'Header identifies actual selected recording, not a live-mode fiction');
 const count=daqView.run.frames.length;q('focusWorkspace').click();
 await sleep(600);check(daqView.run.frames.length>count,'Acquisition continues while library and health sidebars are hidden');
 check(!orbitalMission.imu?.available,'Partial angle channels do not invent a full hardware attitude');
 q('focusWorkspace').click();q('stopSerialCapture').click();await wait(()=>!orbitalMission.serialState.recording && daqView.run.status!=='acquiring','saved stop');
 check(daqView.run.frames.length>0 && daqView.run.provenance==='SYNTHETIC','Recorded fixture samples remain labeled synthetic');
 q('disconnectSerial').click();await wait(()=>orbitalMission.serialState.state==='DISCONNECTED','disconnect');
 check([...q('liveDevices').querySelectorAll('b')].every(el=>el.textContent==='DISCONNECTED'),'Retained channel rows explicitly show DISCONNECTED, never fresh values');
 check(orbitalMission.serialState.actuation_enabled===false,'Transport remains read-only');
 check(daqView.errors.length===0 && orbitalMission.errors.length===0,'No errors during hardware-page recording flow');
 hardwareWorkspaceQA.done=true;
})().catch(e=>{hardwareWorkspaceQA.error=e.stack;hardwareWorkspaceQA.done=true;});
