import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

// 与页面使用同一份经典脚本；只替换窗口和时钟，明确控制延迟切换的顺序。
const source = readFileSync(new URL('../static/workbook-bridge.js', import.meta.url), 'utf8');
function bridge() {
  const origin = 'http://localhost:8765', sent = [], exported = [], timers = new Map();
  let seq = 0;
  const frame = {postMessage: m => sent.push(m)};
  const mixin = runInNewContext(source + '\n;WorkbookBridge', {
    location: {origin}, clearTimeout: id => timers.delete(id),
    setTimeout: fn => { timers.set(++seq, fn); return seq; },
  });
  const s = {...mixin.data(), ...mixin.methods, user: {uid:'fixture'}, resultRenderer:'univer',
    univerMounted:true, univerReady:true, $refs:{univerFrame:{contentWindow:frame}},
    $nextTick: async () => {}, excelExportBody() { return {range:this.univerData.name}; },
    exportUniver(snapshot) { exported.push([this._univerBody.range, snapshot]); },
  };
  const message = (type, fields={}) => s.onUniverMessage({origin, source:frame,
    data:{channel:'perfdog-univer-v1', type, ...fields}});
  const want = async name => { s.univerData = {name}; await s.syncUniver(); return sent.at(-1).requestId; };
  const tick = async () => { for (const [id, fn] of [...timers]) { timers.delete(id); await fn(); } };
  return {s, sent, exported, want, message, tick};
}

test('留在 A 会撤销 B；不立即重发，导出仍用 A 的范围，明确重开后可再载入 B', async () => {
  const {s,sent,exported,want,message,tick} = bridge();
  const a = await want('A'); message('loaded',{requestId:a}); message('dirty',{requestId:a});
  const b = await want('B'); message('load-blocked',{requestId:b,activeRequestId:a});
  s.scheduleUniver(); // 模拟页面已有一个尚未触发的筛选同步定时器。
  message('load-cancelled',{requestId:b,activeRequestId:a,reason:'stay'});
  assert.equal(s.univerBlocked,false); assert.equal(s._univerPending,null);
  assert.equal(s.univerHasBook,true); assert.equal(s.univerDirty,true);
  const before = sent.length; await tick(); assert.equal(sent.length,before);
  s.requestWorkbookExport(); assert.equal(sent.at(-1).requestId,a);
  message('export',{requestId:b,snapshot:'B 的快照'}); message('export',{requestId:a,snapshot:'A 的快照'});
  assert.deepEqual(exported,[['A','A 的快照']]);
  message('saved',{requestId:a}); assert.equal(s.univerDirty,false);
  const retry = await want('B'); assert.notEqual(retry,b); assert.equal(sent.at(-1).type,'load');
  message('loaded',{requestId:retry}); assert.equal(s._univerBody.range,'B');
});

test('B 载入出错后仍处理最新的 C；错误前保留下来的 A 不冒充 B', async () => {
  const {s,sent,want,message,tick} = bridge();
  const a = await want('A'); message('loaded',{requestId:a});
  const b = await want('B'); await want('C');
  message('error',{requestId:b,activeRequestId:a,message:'B 超出单元格限制'});
  assert.equal(s._univerActiveId,a); assert.equal(s._univerBody.range,'A');
  assert.equal(s._univerPending,null); assert.equal(s.univerBusy,false);
  await tick(); assert.equal(sent.at(-1).payload.name,'C');
  const c = sent.at(-1).requestId; assert.notEqual(c,b);
  message('loaded',{requestId:c}); assert.equal(s._univerBody.range,'C');
});

test('旧簿的自动保存、备份/导出错误不能释放新载入；只认活动编号的脏状态', async () => {
  const {s,want,message} = bridge();
  const a = await want('A'); message('loaded',{requestId:a});
  const b = await want('B');
  message('error',{message:'旧簿导出失败'}); message('save-error',{requestId:a,message:'写盘失败'});
  message('error',{requestId:a,message:'旧请求的迟到错误'});
  assert.equal(s.univerBusy,true); assert.equal(s._univerPending.requestId,b);
  message('dirty',{requestId:b}); assert.equal(s.univerDirty,false);
  message('dirty',{requestId:a}); assert.equal(s.univerDirty,true);
  message('saved',{requestId:a}); assert.equal(s.univerDirty,false);
  message('loaded',{requestId:b}); message('dirty',{requestId:b});
  message('saved',{requestId:a}); assert.equal(s.univerDirty,true);
  message('ready'); assert.equal(s.univerDirty,false);
  s.resetWorkbookFrame(); assert.equal(s.univerDirty,false);
});

test('若新投影挂载阶段已销毁 A，不能继续提供 A 的导出入口', async () => {
  const {s,sent,want,message} = bridge();
  const a = await want('A'); message('loaded',{requestId:a});
  const b = await want('B'); message('error',{requestId:b,activeRequestId:null,message:'新工作簿未能挂载'});
  assert.equal(s.univerHasBook,false); assert.equal(s._univerActiveId,null); assert.equal(s._univerBody,null);
  const before = sent.length; s.requestWorkbookExport(); assert.equal(sent.length,before);
});
