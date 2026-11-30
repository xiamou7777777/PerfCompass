import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';
import {SOURCE_ID, buildWorkbook, validateSnapshot} from '../src/model.mjs';
import {createDraftGuard} from '../src/draft-guard.mjs';

// 跑真实的 iframe 入口和按钮/消息处理器，只替换 DOM、SDK 画布和本机存储，不依赖浏览器或网络。
const entry=(await readFile(new URL('../src/main.js',import.meta.url),'utf8')).replace(/^import\s[^;]+;\s*$/gm,'');
const channel='perfdog-univer-v1', origin='http://localhost:8765';
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const settle=async()=>{for(let i=0;i<5;i++)await tick();};
function gate(){let release;const promise=new Promise(r=>release=r);return {promise,release};}
function payload(name){return {storageKey:'demo',table:{columns:[{id:'name',kind:'info',group:'报告',label:'名称'}],rows:[{key:name,cells:[{t:name}]}]}};}
function harness({write=async()=>{},confirm=()=>true}={}){
  const elements=new Map(), handlers={}, posts=[], files=[];
  function node(id){
    if(!elements.has(id))elements.set(id,{classList:{toggle(){}},hidden:false,disabled:false,focus(){},click(){}});
    return elements.get(id);
  }
  const parent={postMessage(message){posts.push(message);}},win={addEventListener:(id,fn)=>handlers[id]=fn};
  const document={getElementById:node,createElement:()=>({click(){}})};
  const plugin={}, preset=()=>({}), scope={window:win,document,parent,location:{origin},console,confirm,structuredClone,Blob,
    URL:{createObjectURL:b=>{files.push(b);return 'blob:backup';},revokeObjectURL(){}},
    setTimeout:()=>1,clearTimeout(){},readBook:async()=>null,saveBook:write,SOURCE_ID,buildWorkbook,validateSnapshot,createDraftGuard,
    exportSnapshot:book=>structuredClone(book.data),readPlainCopyPreference:()=>false,readPlainCopy:()=>false,
    createClipboardAdapter(){},installColumnReorder:()=>({before(){},after(){},dispose(){}}),
    LocaleType:{ZH_CN:1},mergeLocales(){},coreLocale:{},filterLocale:{},sortLocale:{},linkLocale:{},conditionalLocale:{},
    UniverSheetsCorePreset:()=>({plugins:[[plugin,{}]]}),UniverUIPlugin:plugin,
    UniverSheetsFilterPreset:preset,UniverSheetsSortPreset:preset,UniverSheetsHyperLinkPreset:preset,UniverSheetsConditionalFormattingPreset:preset,
    IClipboardInterfaceService:{},LocaleService:{},ILogService:{},INotificationService:{},
    createUniver(){
      const events={},sheet={getWorksheetPermission:()=>({isProtected:()=>true,applyConfig:async()=>{}})};
      const api={Enum:{WorksheetPermissionPoint:{}},Event:{BeforeCommandExecute:'before',BeforeUndo:'beforeUndo',BeforeRedo:'beforeRedo',Undo:'undo',Redo:'redo',CommandExecuted:'done'},
        addEvent(name,cb){events[name]=cb;},emit(name,event){events[name]?.(event);},setProtectedRangeShadowStrategy(){},
        createWorkbook:data=>({data:structuredClone(data),getSheetBySheetId:()=>sheet,isCellEditing:()=>false})};
      return {univerAPI:api,univer:{dispose(){}}};
    }};
  vm.runInNewContext(entry,scope,{filename:'univer/src/main.js'});
  const send=(type,extra={},from=parent,at=origin)=>handlers.message({origin:at,source:from,data:{channel,type,...extra}});
  function edit(value){const {api,workbook}=win.__PD_UNIVER__;workbook.data.sheets['pd-analysis'].cellData[2][0].v=value;api.emit('done',{id:'sheet.mutation.set-range-values'});}
  return {node,posts,files,send,edit,current:()=>win.__PD_UNIVER__,load:(name)=>send('load',{requestId:name,payload:payload(name)})};
}
const value=data=>data.sheets['pd-analysis'].cellData[2][0].v;

test('IndexedDB 写失败：切筛选不销毁当前分析；JSON 与工作簿 Excel 都可带走未落盘草稿',async()=>{
  let attempts=0;const h=harness({write:async()=>{attempts++;throw Error('QuotaExceededError');}});
  h.load('A');await settle();const original=h.current().workbook;
  h.edit('未保存的 A');h.load('B');await settle();
  assert.equal(attempts,1);assert.equal(h.current().workbook,original,'保存失败时不能卸载当前簿');
  assert.ok(h.posts.some(e=>e.type==='load-blocked'&&e.requestId==='B'&&e.activeRequestId==='A'));
  await h.node('download').onclick();assert.equal(value(JSON.parse(await h.files.at(-1).text()).snapshot),'未保存的 A');
  h.send('request-export');await settle();const out=h.posts.find(e=>e.type==='export');
  assert.equal(out.requestId,'A');assert.equal(value(out.snapshot),'未保存的 A');
});

test('手动保存途中有新编辑和切换：两次写入串行，最后一次成功前不报已保存或替换',async()=>{
  const first=gate(),second=gate(),writes=[];let active=0,peak=0;
  const h=harness({write:async(_key,_signature,snapshot)=>{active++;peak=Math.max(active,peak);writes.push(value(snapshot));await (writes.length===1?first:second).promise;active--;}});
  h.load('A');await settle();const original=h.current().workbook;
  h.edit('第 1 版');const manual=h.node('save').onclick();await settle();
  h.edit('第 2 版');h.load('B');await settle();first.release();await settle();
  assert.equal(peak,1,'同一簿不能用多个并行写事务覆盖较新的保存');
  assert.equal(h.current().workbook,original);assert.equal(h.posts.some(e=>e.type==='saved'),false);
  assert.deepEqual(writes,['第 1 版','第 2 版']);second.release();await manual;await settle();
  assert.ok(h.posts.some(e=>e.type==='loaded'&&e.requestId==='B'));
});

test('失败期间多次切换仅保留最新目的地；恢复存储后重试原草稿，不虚报旧目的地已载入',async()=>{
  let broken=true;const writes=[];const h=harness({write:async(_key,_signature,s)=>{writes.push(value(s));if(broken)throw Error('disk full');}});
  h.load('A');await settle();h.edit('保留');h.load('B');await settle();h.load('C');await settle();
  assert.equal(writes.length,1,'阻塞后不能因每次筛选更新反复写盘');
  assert.ok(h.posts.some(e=>e.type==='load-cancelled'&&e.requestId==='B'));
  assert.ok(h.posts.some(e=>e.type==='load-blocked'&&e.requestId==='C'));
  broken=false;await h.node('retry-save').onclick();await settle();
  assert.deepEqual(writes,['保留','保留']);assert.equal(h.posts.some(e=>e.type==='loaded'&&e.requestId==='B'),false);
  assert.ok(h.posts.some(e=>e.type==='loaded'&&e.requestId==='C'));
});

test('切换正在等待落盘时才开始输入的单元格，也必须提交编辑框并保存后再离开',async()=>{
  const first=gate(),writes=[];
  const h=harness({write:async(_k,_s,data)=>{writes.push(value(data));if(writes.length===1)await first.promise;}});
  h.load('A');await settle();h.edit('先前的公式');h.load('B');await settle();
  const old=h.current().workbook;let typing=true;
  old.isCellEditing=()=>typing;
  old.endEditingAsync=async shouldSave=>{assert.equal(shouldSave,true);typing=false;h.edit('后来输入的公式');return true;};
  first.release();await settle();
  assert.deepEqual(writes,['先前的公式','后来输入的公式']);
  assert.ok(h.posts.some(e=>e.type==='loaded'&&e.requestId==='B'));
});

test('父窗离开先等待：可留下继续编辑；明确确认放弃才准许销毁；他源和兄弟帧不能导出',async()=>{
  let approve=false;const h=harness({write:async()=>{throw Error('存储不可用');},confirm:()=>approve});
  h.load('A');await settle();h.edit('未落盘');
  h.send('request-export',{},undefined,'http://elsewhere.test');h.send('request-export',{},{});await settle();
  assert.equal(h.posts.some(e=>e.type==='export'),false);
  h.send('prepare-leave',{requestId:'leave1'});await settle();
  assert.ok(h.posts.some(e=>e.type==='leave-blocked'&&e.requestId==='leave1'));
  assert.equal(h.posts.some(e=>e.type==='leave-result'),false);
  await h.node('keep-draft').onclick();assert.ok(h.posts.some(e=>e.type==='leave-result'&&e.requestId==='leave1'&&!e.ok));
  h.send('prepare-leave',{requestId:'leave2'});await settle();await h.node('discard-draft').onclick();await settle();
  assert.equal(h.posts.some(e=>e.type==='leave-result'&&e.requestId==='leave2'),false);
  approve=true;await h.node('discard-draft').onclick();await settle();
  assert.ok(h.posts.some(e=>e.type==='leave-result'&&e.requestId==='leave2'&&e.ok));
});
