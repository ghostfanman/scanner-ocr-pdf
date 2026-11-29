// Erzeugt die echten Exportdateien (XRechnung-XML und ZUGFeRD-PDF) für alle Prüffälle über Chromium.
// Aufruf: node tools/export-samples.mjs [Zielordner]  (vorher den lokalen HTTP-Server starten)
import {spawn} from 'node:child_process';
import {mkdtempSync,mkdirSync,writeFileSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {invoice} from '../test/fixture.js';

const out=process.argv[2] || '.test-artifacts/exports';
const origin=process.env.INVOICE_KIT_TEST_ORIGIN || 'http://127.0.0.1:8765';

if(import.meta.url===`file://${process.argv[1]}`){
  mkdirSync(out,{recursive:true});
  const profile=mkdtempSync(join(tmpdir(),'invoice-kit-export-'));
  const port=String(10000+Math.floor(Math.random()*40000));
  const chrome=spawn(process.env.CHROMIUM || 'chromium',['--headless','--no-sandbox','--disable-dev-shm-usage','--no-first-run',`--user-data-dir=${profile}`,`--remote-debugging-port=${port}`,'about:blank'],{stdio:'ignore',detached:true});
  const pause=ms=>new Promise(r=>setTimeout(r,ms));
  let ws;const pending=new Map();let id=0;
  try{
    let target;
    for(let i=0;i<100;i++){try{target=await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`,{method:'PUT'})).json();break}catch{await pause(100)}}
    if(!target)throw new Error('Chromium konnte nicht gestartet werden');
    ws=new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((ok,err)=>{ws.onopen=ok;ws.onerror=err});
    ws.onmessage=e=>{const m=JSON.parse(e.data);const p=m.id&&pending.get(m.id);if(!p)return;pending.delete(m.id);m.error?p.reject(new Error(JSON.stringify(m.error))):p.resolve(m.result)};
    const cmd=(method,params={})=>new Promise((resolve,reject)=>{const key=++id;pending.set(key,{resolve,reject});ws.send(JSON.stringify({id:key,method,params}))});
    const evaluate=async expression=>{const r=await cmd('Runtime.evaluate',{expression,replMode:true,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw new Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result.value};
    await cmd('Runtime.enable');await cmd('Page.navigate',{url:origin+'/'});
    for(let i=0;i<100;i++){await pause(50);try{if(await evaluate('document.readyState==="complete"'))break}catch{}}
    await evaluate(`window.g=await import("./generator.js");for(const src of ['vendor/pdf-lib.min.js','vendor/fontkit.umd.min.js','vendor/fonts.js'])await new Promise((ok,err)=>{const s=document.createElement('script');s.src=src;s.onload=ok;s.onerror=err;document.head.append(s)});window.z=await import('./zugferd.js')`);
    await evaluate(`g.load(${JSON.stringify(invoice({buyerRef:'TEST-REFERENZ'}))});`);
    for(const button of ['xml','zugferd']){
      const message=await evaluate(`await (async()=>{document.getElementById('reviewed').checked=true;await document.getElementById('${button}').onclick();return document.getElementById('msg').textContent})()`);
      if(!message.includes('Geprüft und gespeichert:'))throw new Error(message);
      console.log(button+': '+message);
    }
    await cmd('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
    await evaluate('window.scrollTo(0,0)');
    const shot=await cmd('Page.captureScreenshot',{format:'png'});
    writeFileSync(join(out,'invoice-editor.png'),Buffer.from(shot.data,'base64'));
    await evaluate(`document.getElementById('from').dispatchEvent(new Event('input',{bubbles:true}));`);
    if(await evaluate(`document.getElementById('reviewed').checked`))throw new Error('Datenänderung muss Bestätigung aufheben');
    console.log('Änderungen setzen die Prüfbestätigung zurück.');

  }finally{ws?.close();try{process.kill(-chrome.pid,'SIGTERM')}catch{chrome.kill()}await new Promise(ok=>{if(chrome.exitCode!==null)ok();else{chrome.once("exit",ok);setTimeout(ok,10000)}});try{rmSync(profile,{recursive:true,force:true,maxRetries:10,retryDelay:200})}catch{/* Chromium-Hilfsprozesse schreiben noch: temporäres Profil bleibt liegen */}}
}
