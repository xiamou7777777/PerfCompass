import test from 'node:test';
import assert from 'node:assert/strict';
import {createClipboardAdapter,readPlainCopyPreference,savePlainCopyPreference,PLAIN_COPY_KEY} from '../src/clipboard.mjs';
function fixture() {
  const calls=[];
  const delegate={supportClipboard:true,write:(...x)=>{calls.push(['rich',...x]);return Promise.resolve();},writeText:x=>{calls.push(['plain',x]);return Promise.resolve();},read:()=>Promise.resolve(['item']),readText:()=>Promise.resolve('text'),dispose:()=>calls.push(['dispose'])};
  let plain=false;
  return {calls,delegate,adapter:createClipboardAdapter(delegate,()=>plain),set:v=>plain=v};
}
test('default copy delegates full HTML and custom formula MIME without changing it',async()=>{
 const f=fixture(),html='<table style="background:#0052d9"><td>Avg(FPS)</td></table>',data={'web application/x-univer-sheets-formula':'formula'};
 await f.adapter.write('Avg(FPS)',html,data);assert.deepEqual(f.calls,[['rich','Avg(FPS)',html,data]]);
});
test('plain option drops HTML/style/formula MIME but preserves TSV including zero and blanks',async()=>{
 const f=fixture();f.set(true);const text='Avg(FPS)\t设备\n0\t00123\n\t中文 & <标签>\n12.50\t多行内容';
 await f.adapter.write(text,'<table style="background:blue">ignored</table>',{'web application/x-univer-sheets-formula':'=SUM(1,2)'});
 assert.deepEqual(f.calls,[['plain',text]]);
});
test('changing option takes effect immediately and is reversible',async()=>{
 const f=fixture();f.set(true);await f.adapter.write('x','html');f.set(false);await f.adapter.write('x','html');assert.deepEqual(f.calls,[['plain','x'],['rich','x','html',undefined]]);
});
test('read, native plain text and support detection remain delegated',async()=>{
 const f=fixture();f.delegate.supportClipboard=false;assert.equal(f.adapter.supportClipboard,false);assert.deepEqual(await f.adapter.read(),['item']);assert.equal(await f.adapter.readText(),'text');await f.adapter.writeText('direct');f.adapter.dispose();assert.deepEqual(f.calls,[['plain','direct'],['dispose']]);
});
test('native write rejection is not silently retried as styled HTML',async()=>{
 const f=fixture();f.set(true);f.delegate.writeText=()=>Promise.reject(Error('denied'));await assert.rejects(f.adapter.write('x','html'),/denied/);assert.deepEqual(f.calls,[]);
});
test('preference is default off, persisted locally and never modifies a workbook',()=>{
 const items=new Map(),storage={getItem:k=>items.get(k),setItem:(k,v)=>items.set(k,v)};
 assert.equal(readPlainCopyPreference(storage),false);savePlainCopyPreference(storage,true);assert.equal(items.get(PLAIN_COPY_KEY),'1');assert.equal(readPlainCopyPreference(storage),true);savePlainCopyPreference(storage,false);assert.equal(readPlainCopyPreference(storage),false);
});
test('blocked local storage does not break the current copy option',()=>{
 const storage={getItem:()=>{throw Error('blocked');},setItem:()=>{throw Error('blocked');}};assert.equal(readPlainCopyPreference(storage),false);assert.doesNotThrow(()=>savePlainCopyPreference(storage,true));
});
