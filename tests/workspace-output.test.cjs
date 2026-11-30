// 直接装载发行用的 Vue Options，不连接 PerfDog、不依赖浏览器里已有的账号或工作簿。
// 这里测行数、是否构造重数据和窗口消息，而不是给机器速度设置不稳定的毫秒门槛。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');

function workspace(saved = {}) {
  let options;
  const origin = 'http://127.0.0.1:8765';
  const sandbox = { Vue: {createApp(o) { options = o; return {component(){},use(){},mount(){}}; }},
    TDesign: {}, location: {origin}, window: {location: {origin}}, localStorage: {
      getItem: k => saved[k] ?? null, setItem: (k,v) => {saved[k]=String(v);}}, setTimeout, clearTimeout, performance };
  vm.createContext(sandbox);
  for (const match of fs.readFileSync(path.join(root,'static/index.html'),'utf8').matchAll(/<script defer src="\/(static\/[\w-]+\.js)(?:\?[^" ]*)?"/g)) {
    vm.runInContext(fs.readFileSync(path.join(root,match[1]),'utf8'),sandbox,{filename:match[1]});
  }
  const parts = [...(options.mixins || []), options];
  const state = {$nextTick: async () => {}, $refs: {}};
  for (const p of parts) Object.assign(state,p.methods);
  for (const p of parts) if (p.data) Object.assign(state,p.data.call(state));
  for (const p of parts) for (const [name,fn] of Object.entries(p.computed || {})) {
    Object.defineProperty(state,name,typeof fn === 'function' ? {configurable:true,get:fn} : {...fn,configurable:true});
  }
  return {state, options, origin, sandbox};
}

function largeTable() {
  const columns = Array.from({length:30},(_,i)=>({id:'m'+i,kind:'metric',label:'指标 '+i}));
  return {columns, rows:Array.from({length:1000},(_,i)=>({report_id:'r'+i,label_id:'scene',key:'|r'+i+'|scene',
    cells:columns.map((c,j)=>({v:i+j,t:String(i+j)}))}))};
}

test('1000×30 先出一页，不提前构造工作簿；全量、当前页和临时输出彼此独立', () => {
  const {state:s,options}=workspace(); s.table=largeTable(); s.user={uid:'demo'};
  assert.equal(s.resultRenderer,'legacy');
  assert.equal(s.pageRows.length,50);
  assert.equal(s.univerData,null,'原表模式不能为深层监听器遍历全部工作簿单元格');
  s.page=2; assert.equal(s.pageRows[0].report_id,'r50');
  assert.equal(s.excelScope('filtered').rows.length,1000);
  assert.equal(s.excelScope('page').rows.length,50);
  s.pngCaptureRows=true; assert.equal(s.pageRows.length,1000);
  assert.equal(s.excelScope('page').rows[0].report_id,'r50');
  s.pngCaptureRows=false; assert.equal(s.pageRows.length,50);
  s.resultRenderer='univer'; assert.equal(s.univerData.table.rows.length,1000);
  assert.doesNotMatch(options.template,/v-else v-show="resultRenderer === 'legacy'[^>]+class="table-wrap"/);
  assert.equal(workspace({pd_result_renderer:'univer'}).state.resultRenderer,'univer','尊重曾经明确选过工作簿的用户');
});

test('工作簿切换受阻时，只用上次成功载入的导出范围；不接受别的窗口发来的回包', async () => {
  const {state:s,origin}=workspace(); const sent=[], calls=[];
  const frame={postMessage:m=>sent.push(m)};
  s.user={uid:'demo'}; s.resultRenderer='univer'; s.table=largeTable();
  s.$refs.univerFrame={contentWindow:frame}; s.univerReady=true; s.univerMounted=true;
  s.excelExportBody=()=>({row_keys:[s.table.rows[0].report_id]});
  s.exportUniver=(snap)=>{ calls.push([snap,s._univerBody.row_keys[0]]); };
  const receive=(data,source=frame)=>s.onUniverMessage({origin,source,data:{channel:'perfdog-univer-v1',...data}});
  await s.syncUniver(); const first=sent.at(-1); assert.ok(first.requestId);
  receive({type:'loaded',requestId:first.requestId});
  s.table={...s.table,rows:s.table.rows.slice(1)}; await s.syncUniver(); const second=sent.at(-1);
  assert.notEqual(first.requestId,second.requestId);
  receive({type:'load-blocked',requestId:second.requestId,message:'未保存'});
  receive({type:'export',requestId:first.requestId,snapshot:'假消息'},{});
  receive({type:'export',requestId:second.requestId,snapshot:'错范围'});
  receive({type:'export',requestId:first.requestId,snapshot:'旧簿'});
  assert.deepEqual(calls,[['旧簿','r0']]);
});

test('任务部分导出要核对最新清单；重试不默认接受部分导出，切换账号不能沿用旧确认', async () => {
  const {state:s}=workspace(); s.user={uid:'qa'}; s.taskId=12;
  const bodies=[], notices=[]; s.toast=(...msg)=>notices.push(msg);
  let fingerprint='first';
  s.api=async (_url,{body})=>{
    bodies.push(body); const error=new Error('有缺失');
    error.taskIssue={code:'task_export_incomplete',requested:3,succeeded:2,failed:1,
      confirmation:fingerprint,failures:[{report_id:'102',reason:'暂不可用'}]}; throw error;
  };
  await s.exportTask(); assert.equal(s.taskExportIssue?.detail.failed,1);
  assert.equal(bodies[0].allow_partial,undefined);
  fingerprint='updated'; await s.exportTask('retry'); assert.equal(bodies[1].allow_partial,undefined);
  await s.exportTask('partial'); assert.equal(bodies[2].allow_partial,true); assert.equal(bodies[2].confirmation,'updated');
  s.user={uid:'another'}; await s.exportTask('partial'); assert.equal(bodies.length,3);
  assert.equal(s.taskExportIssue,null); assert.ok(notices.length);
});

test('打印预览直接使用已有筛选行，不因保存纸张设置而清空表格或截断到当前页', async () => {
  const {state:s,sandbox}=workspace(); s.table=largeTable(); s.user={uid:'qa'}; s.page=2;
  s.printDraft={margin:'narrow',orientation:'landscape'};
  let saved=0, refreshes=0; const printed=[];
  s.saveSession=()=>{saved++;}; s.refreshTable=()=>{refreshes++;s.tableLoading=true;}; s.toast=()=>{};
  sandbox.document={getElementById:()=>({})};
  sandbox.window.print=()=>{printed.push({loading:s.tableLoading,rows:s.pageRows.length});};
  await s.applyPrint();
  assert.equal(refreshes,0,'仅纸张样式变更不应触发表数据重新加载');
  assert.equal(saved,1); assert.equal(s.tpl.print.margin,'narrow');
  assert.deepEqual(printed,[{loading:false,rows:1000}]);
  assert.equal(s.page,2); assert.equal(s.pageRows.length,50); assert.equal(s.printCaptureRows,false);
});
