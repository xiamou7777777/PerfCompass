import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

// 运行工作台自身的 computed / methods；不模拟浏览器、登录或发出网络请求。
let options;
const scripts = ['workbook-bridge.js','app.js'].map(name => readFileSync(new URL('../static/'+name, import.meta.url), 'utf8'));
runInNewContext(scripts.join('\n'), {
  Vue: {createApp(config) { options = config; return {component() {}, use() {}, mount() {}}; }}, TDesign: {},
  AbortController, confirm: () => true,
});
const row = (source, device_model, label_id, fps) => ({
  key: `${source}|shared|${label_id}`, report_id: 'shared', label_id, device: '同一昵称', device_model,
  cells: [{v: fps, t: String(fps)}, {t: `场景${label_id}`}, {t: `运行 ${device_model}`}],
});
const [a1, b1, b2] = [row('aaa', 'A', '1', 60), row('bbb', 'B', '1', 45), row('bbb', 'B', '2', 48)];

function view() {
  const columns = [{id:'fps_avg', kind:'metric'}, {id:'info:label'}, {id:'info:case_name'}];
  const vm = {...options.methods, table: {columns, rows:[a1,b1,b2]}, columns, visibleRows:[b2],
    metricMeta:{fps_avg:{good:'high'}}, baselineKey:a1.key, baselineKeys:[b1.key],
    tpl:{}, findTpl:()=>null, excelFilename:()=> 'test.xlsx', currentSelection:()=>[], activePlatform:'Android'};
  for (const [k, get] of Object.entries(options.computed)) {
    if (!(k in vm) && typeof get === 'function') Object.defineProperty(vm, k, {get});
  }
  return vm;
}

test('两账号同报告/场景下拉可区分，隐藏基线后仍按设备比较，重排序列不影响身份', () => {
  const vm = view();
  assert.deepEqual(Array.from(vm.baselineOptions, x => x.value), ['',a1.key,b1.key,b2.key]);
  assert.match(vm.baselineOptions[2].label, /运行 B/);
  assert.equal(vm.baselineHidden, true);
  assert.equal(vm.displayRows[0].cells[0].diff, 3);
  assert.match(vm.displayRows[0].baseLabel, /场景1/);
  vm.baselineKey = '';
  assert.equal(vm.baselineFor(a1), null);
  assert.equal(vm.displayRows[0].cells[0].diff, 3);
});

test('原表 Excel 发送所选基线行键，框选不附基线', () => {
  const vm = view(), scope = {rows:[b2], columns:[{column:vm.columns[0]}]};
  const req = vm.excelExportBody('filtered', scope);
  assert.equal(req.baseline.key, a1.key);
  assert.deepEqual(Array.from(req.device_baselines, r => r.key), [b1.key]);
  const selected = vm.excelExportBody('selection', scope);
  assert.equal(selected.baseline, null);
  assert.deepEqual(Array.from(selected.device_baselines), []);
});

test('保存并恢复报告集保留多基线，旧单基线唯一匹配时升级、过期时不覆盖当前工作区', async () => {
  const vm = view();
  const rename = (r, rid) => ({...r, report_id:rid, key:`|${rid}|${r.label_id}`});
  const [a, b, cur] = [rename(a1, 'A'), rename(b1, 'B'), rename(b2, 'B')];
  const result = {columns:vm.columns, rows:[a,b,cur]};
  vm.table = result;
  vm.baselineKey = a.key;
  vm.baselineKeys = [b.key];
  vm.reports = ['A','B'].map(id => ({report_id:id, platform:'Android', labels:[{id:'1'},{id:'2'}]}));
  vm.currentSelection = () => vm.reports.map(r => ({report_id:r.report_id, labels:r.labels.map(l=>l.id)}));
  vm.setDraftName = '日常回归'; vm.settings = {aliases:{},connections:{}}; vm.accounts = [];
  vm.fetchReportBatch = async () => ({reports:vm.reports});
  for (const method of ['syncStyleFromTpl','clearSelection','saveSession','refreshCatalog']) vm[method] = () => {};
  let saved, message;
  vm.toast = txt => { message = txt; };
  vm.api = async (route, {body}) => {
    if (route.endsWith('/report-sets')) { saved = JSON.parse(JSON.stringify(body)); return {sets:[saved]}; }
    assert.ok(route.endsWith('/table')); return result;
  };
  await vm.saveCurrentSet();
  assert.equal(saved.baseline, a.key);
  assert.deepEqual(saved.device_baseline_keys, [b.key]);
  vm.baselineKey = ''; vm.baselineKeys = [];
  await vm.applySet(saved);
  assert.match(message, /已恢复/);
  assert.equal(vm.baselineKey, a.key);
  assert.deepEqual(Array.from(vm.baselineKeys), [b.key]);
  await vm.applySet({...saved, baseline:'A|1', device_baseline_keys:undefined});
  assert.match(message, /已恢复/);
  assert.equal(vm.baselineKey, a.key);
  assert.deepEqual(Array.from(vm.baselineKeys), []);
  const before = vm.reports;
  await vm.applySet({...saved, device_baseline_keys:['|removed|1']});
  assert.match(message, /原工作区未更改/);
  assert.equal(vm.reports, before);
  assert.equal(vm.baselineKey, a.key);
});
