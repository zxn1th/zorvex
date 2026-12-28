const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const vm = require('vm');
const cp = require('child_process');
const crypto = require('crypto');
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'zorvex-bridge-test-'));
let handler, trusted = true, terminalCount = 0;
class EventEmitter { constructor() { this.event=()=>{}; } fire() {} }
const vscode = {EventEmitter, workspace: {get isTrusted() {return trusted;}}, window: {
 registerUriHandler(h) {handler=h; return {dispose(){}};},
 createTerminal({pty}) {terminalCount++; pty.open(); return {show(){}};},
 showErrorMessage(message) {throw Error(message);}
}};
const context = {module:{exports:{}}, require(name) {if(name==='vscode')return vscode;if(name==='./bridge-root.json')return {root};return require(name);},
 process, Buffer, URLSearchParams, setTimeout, clearTimeout, setInterval, clearInterval};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../integrations/vscode/extension.js'),'utf8'),context);
context.module.exports.activate({subscriptions:[]});
function request(argv, timeout=5) {
 const id=crypto.randomBytes(16).toString('hex'), token=crypto.randomBytes(24).toString('hex');
 fs.writeFileSync(path.join(root,id+'.request.json'),JSON.stringify({argv,cwd:root,timeout,created:Date.now(),token}));
 return {id,uri:{path:'/run',query:new URLSearchParams({id,token}).toString()}};
}
async function wait(id) {
 for(let i=0;i<200;i++){
  const file=path.join(root,id+'.status.json');
  if(fs.existsSync(file)){const state=JSON.parse(fs.readFileSync(file));if(state.status!=='running')return state;}
  await new Promise(resolve=>setTimeout(resolve,25));
 }
 throw Error('Job did not finish');
}
(async()=>{
 const success=request([process.execPath,'-e','console.log("verified output")']);
 await handler.handleUri(success.uri);
 assert.equal((await wait(success.id)).status,'succeeded');
 assert(fs.readFileSync(path.join(root,success.id+'.log'),'utf8').includes('verified output'));
 await handler.handleUri(success.uri); assert.equal(terminalCount,1,'duplicate ran twice');
 const bad=request([process.execPath,'-e','process.exit(7)']);
 await handler.handleUri(bad.uri); assert.equal((await wait(bad.id)).exit_code,7);
 const invalid=request([process.execPath,'-e','process.exit(0)']);
 await handler.handleUri({...invalid.uri,query:new URLSearchParams({id:invalid.id,token:'wrong'}).toString()});
 assert(!fs.existsSync(path.join(root,invalid.id+'.status.json')));
 const blocked=request([process.execPath,'-e','process.exit(0)']); trusted=false;
 await handler.handleUri(blocked.uri);assert.equal((await wait(blocked.id)).status,'blocked');trusted=true;
 const timeout=request([process.execPath,'-e','setTimeout(()=>{},10000)'],.1);
 await handler.handleUri(timeout.uri);assert.equal((await wait(timeout.id)).status,'timed_out');
 const cancelled=request([process.execPath,'-e','setTimeout(()=>{},10000)']);
 await handler.handleUri(cancelled.uri);fs.writeFileSync(path.join(root,cancelled.id+'.cancel'),'');
 assert.equal((await wait(cancelled.id)).status,'cancelled');
 console.log('VS Code bridge: execution, output, exit codes, duplicate delivery, bad tokens, trust, timeout and cancellation passed.');
})().finally(()=>{context.module.exports.deactivate();fs.rmSync(root,{recursive:true,force:true});}).catch(error=>{console.error(error);process.exitCode=1;});
