import {createUniver, LocaleType, mergeLocales, LocaleService, ILogService} from '@univerjs/presets';
import {BrowserClipboardService, IClipboardInterfaceService, INotificationService, UniverUIPlugin} from '@univerjs/ui';
import {UniverSheetsCorePreset} from '@univerjs/preset-sheets-core';
import {UniverSheetsFilterPreset} from '@univerjs/preset-sheets-filter';
import {UniverSheetsSortPreset} from '@univerjs/preset-sheets-sort';
import {UniverSheetsHyperLinkPreset} from '@univerjs/preset-sheets-hyper-link';
import {UniverSheetsConditionalFormattingPreset} from '@univerjs/preset-sheets-conditional-formatting';
import coreLocale from '@univerjs/preset-sheets-core/locales/zh-CN';
import filterLocale from '@univerjs/preset-sheets-filter/locales/zh-CN';
import sortLocale from '@univerjs/preset-sheets-sort/locales/zh-CN';
import linkLocale from '@univerjs/preset-sheets-hyper-link/locales/zh-CN';
import conditionalLocale from '@univerjs/preset-sheets-conditional-formatting/locales/zh-CN';
import '@univerjs/preset-sheets-core/lib/index.css';
import '@univerjs/preset-sheets-filter/lib/index.css';
import '@univerjs/preset-sheets-sort/lib/index.css';
import '@univerjs/preset-sheets-hyper-link/lib/index.css';
import '@univerjs/preset-sheets-conditional-formatting/lib/index.css';
import './style.css';
import {SOURCE_ID,buildWorkbook,validateSnapshot,exportSnapshot} from './model.mjs';
import {readBook,saveBook} from './storage.mjs';
import {createClipboardAdapter,readPlainCopyPreference,savePlainCopyPreference} from './clipboard.mjs';
import {installColumnReorder} from './column-reorder.mjs';

const $ = id => document.getElementById(id);
let plainCopy=false;
try { plainCopy=readPlainCopyPreference(window.localStorage); } catch {}
$('plain-copy').checked=plainCopy;
$('plain-copy').onchange=()=>{
  plainCopy=$('plain-copy').checked;
  try { savePlainCopyPreference(window.localStorage,plainCopy); } catch {}
};
const CHANNEL = 'perfdog-univer-v1';
let api, instance, workbook, expected, payload, signature, key, timer, columnReorder, loading=false, changed=false, loadSeq=0;
const post = (type,extra={}) => { if (parent !== window) parent.postMessage({channel:CHANNEL,type,...extra},location.origin); };
const status = (text,error=false) => { $('state').textContent=text; $('state').classList.toggle('error',error); };
const fail = e => {status(e.message || String(e),true);post('error',{message:e.message || String(e)});};
const buttons = disabled => ['save','export','add','download','import','plain-copy'].forEach(id=>$(id).disabled=disabled);
function snapshot() { const data=exportSnapshot(workbook);validateSnapshot(data,expected);return data; }
async function save() {
  if (!workbook || loading) return;
  clearTimeout(timer);
  try {await saveBook(key,signature,snapshot());changed=false;status('已保存到本机 · '+new Date().toLocaleTimeString());post('saved');}
  catch(e) {fail(e);}
}
async function protectSource() {
  const source=workbook.getSheetBySheetId(SOURCE_ID), p=source.getWorksheetPermission();
  if (!p.isProtected()) await p.protect({name:'PerfDog 原始报告值保护'});
  const E=api.Enum.WorksheetPermissionPoint;
  await p.applyConfig({points:{[E.View]:true,[E.Copy]:true,[E.Edit]:true,[E.SetCellValue]:false,
    [E.SetCellStyle]:true,[E.SetColumnStyle]:true,[E.SetRowStyle]:true,[E.Sort]:true,[E.Filter]:true,
    [E.InsertRow]:false,[E.InsertColumn]:false,[E.DeleteRow]:false,[E.DeleteColumn]:false,
    [E.InsertHyperlink]:false,[E.DeleteProtection]:false}});
  api.setProtectedRangeShadowStrategy('none');
}
function guard(event) {
  if (loading || !workbook) return;
  const {id,params={}}=event;
  const sourceTarget = params.subUnitId === SOURCE_ID || params.sheetId === SOURCE_ID ||
    (!params.subUnitId && !params.sheetId && workbook.getActiveSheet()?.getSheetId() === SOURCE_ID);
  if (!id.startsWith('sheet.')) {columnReorder?.before(event);return;}
  if (!sourceTarget) { columnReorder?.before(event); return; }
  let blocked = /(?:remove-sheet|set-worksheet-name|rename-sheet|delete-protection|remove-worksheet-protection|insert-row|insert-col|remove-row|remove-col|move-row|move-range|merge|unmerge|clear-selection|clear-content|cut)/.test(id);
  if (/move-cols/.test(id)) blocked = !columnReorder?.allowed(params);
  if (columnReorder?.internalHeaderChange && /^sheet\.mutation\.(add|remove)-worksheet-merge$/.test(id)) blocked=false;
  if (/set-range-values/.test(id)) {
    // Style commands use the same low-level mutation. Only value/formula/rich-text writes are forbidden.
    const hasValue = v => v && typeof v === 'object' && (Object.hasOwn(v,'v') || Object.hasOwn(v,'f') || Object.hasOwn(v,'p') || Object.values(v).some(x=>x && typeof x==='object' && hasValue(x)));
    blocked = blocked || hasValue(params.value || params.cellValue || params.cellData);
  }
  if (/sort-range|reorder-range/.test(id)) {
    const r=params.range, first=r ? r.startRow + (params.hasTitle ? 1 : 0) : 0;
    blocked = blocked || !r || first < 2 || r.startColumn !== 0 || r.endColumn < payload.table.columns.length-1;
  }
  if (blocked) {event.cancel=true;status('原始数据受保护；可整列重排，数值编辑请在「分析」页进行',true);}
  else columnReorder?.before(event);
}
async function mount(data) {
  columnReorder?.dispose();columnReorder=null;
  if (instance) { instance.dispose(); instance=null; }
  const corePreset=UniverSheetsCorePreset({container:'app',header:true,toolbar:true,formulaBar:true,footer:true,disableAutoFocus:true,sheets:{protectedRangeShadow:'none'}});
  // Core's override covers core services only. Clipboard is registered by the UI
  // plugin, whose public config has its own override; the preset doesn't forward it.
  const uiPlugin=corePreset.plugins.find(p=>Array.isArray(p) && p[0]===UniverUIPlugin);
  if(!uiPlugin)throw Error('Univer UI preset changed: clipboard override cannot be installed');
  uiPlugin[1]={...uiPlugin[1],override:[[IClipboardInterfaceService,{useFactory:(locale,log,notification)=>createClipboardAdapter(new BrowserClipboardService(locale,log,notification),()=>plainCopy),deps:[LocaleService,ILogService,INotificationService]}]]};
  const created=createUniver({locale:LocaleType.ZH_CN,locales:{[LocaleType.ZH_CN]:mergeLocales(coreLocale,filterLocale,sortLocale,linkLocale,conditionalLocale)},
    presets:[corePreset,
      UniverSheetsFilterPreset(),UniverSheetsSortPreset(),UniverSheetsHyperLinkPreset({urlHandler:{navigateToOtherWebsite: url=>{if(/^https?:\/\//i.test(url))window.open(url,'_blank','noopener,noreferrer');}}}),UniverSheetsConditionalFormattingPreset()]});
  api=created.univerAPI;instance=created.univer;
  workbook=api.createWorkbook(data);
  // A narrow facade is exposed for regression tests. It does not contain the token or network client.
  window.__PD_UNIVER__={api,workbook,get expected(){return expected;},get snapshot(){return snapshot();},get columnMoveStatus(){return columnReorder?.status;},save};
  await protectSource();
  columnReorder=installColumnReorder({instance,api,book:workbook,count:payload.table.columns.length,groups:payload.table.columns.map(c=>c.group),onError:fail});
  api.addEvent(api.Event.BeforeCommandExecute,guard);
  // Undo/Redo are explicitly excluded from the SDK's generic command events.
  for(const event of [api.Event.BeforeUndo,api.Event.BeforeRedo])api.addEvent(event,e=>columnReorder?.before(e));
  for(const event of [api.Event.Undo,api.Event.Redo])api.addEvent(event,e=>columnReorder?.after(e));
  api.addEvent(api.Event.CommandExecuted,e=>{
    columnReorder?.after(e);
    if (loading || !e.id.startsWith('sheet.') || /permission|selection|activate|scroll|zoom/.test(e.id)) return;
    changed=true;status('未保存（将自动保存到本机）');post('dirty');clearTimeout(timer);timer=setTimeout(save,1000);
  });
}
let loadQueue=Promise.resolve();
function requestLoad(next) {
  const seq=++loadSeq;
  loadQueue=loadQueue.then(()=>seq===loadSeq ? load(next,seq) : undefined).catch(fail);
}
async function load(next,seq) {
  if(changed && workbook && !loading) await save();
  loading=true;buttons(true);status('正在打开工作簿…');clearTimeout(timer);
  try {
    const built=buildWorkbook(next);expected=structuredClone(built.snapshot);payload=next;signature=built.signature;
    key=String(next.storageKey || 'anonymous')+'|'+signature;
    let saved;
    try {saved=await readBook(key);} catch {status('本机存储不可用，仍可编辑并下载备份',true);}
    if(seq!==loadSeq)return;
    let data=built.snapshot;
    let restored=false;
    if(saved?.signature===signature){try{validateSnapshot(saved.snapshot,expected);data=saved.snapshot;restored=true;}catch{status('旧备份不匹配，本次使用报告原值',true);}}
    await mount(data);
    if(!restored){
      // Set genuine hyperlink plugin objects before enabling value protection in the command guard.
      for(const sheetId of [SOURCE_ID,'pd-analysis']) {
        const sheet=workbook.getSheetBySheetId(sheetId);
        for(const link of built.links) await sheet.getRange(link.row,link.column).setHyperLink(link.url,undefined,'打开 PerfDog 原报告');
      }
    }
    loading=false;changed=false;buttons(false);status(restored?'已恢复本机工作簿':'原始数据 '+next.table.rows.length+' 行 · 分析页可编辑');post('loaded',{signature});
  }catch(e){loading=false;fail(e);}
}
$('save').onclick=save;
$('export').onclick=()=>{try{post('export',{snapshot:snapshot()});status('正在生成 Excel…');}catch(e){fail(e);}};
$('add').onclick=()=>{
  if(workbook.getSheets().length>=12)return status('最多 12 个工作表',true);
  const name=prompt('分析页名称','分析 '+workbook.getSheets().length);
  if(!name)return;
  if(name.length>31 || /[\\/?*\[\]:]/.test(name) || workbook.getSheetByName(name))return status('名称无效或重复',true);
  const sheet=workbook.create(name,200,26);workbook.setActiveSheet(sheet);changed=true;save();
};
function download(data,name) {const url=URL.createObjectURL(new Blob([JSON.stringify(data)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),30000);}
$('download').onclick=()=>{try{download({schema:1,signature,snapshot:snapshot()},'PerfDog_Univer工作簿.json');}catch(e){fail(e);}};
$('import').onclick=()=>$('file').click();
$('file').onchange=async()=>{
  const file=$('file').files[0];$('file').value='';if(!file)return;
  try{
    if(file.size>30*1024*1024)throw Error('备份不能超过 30 MB');
    const backup=JSON.parse(await file.text());
    if(backup.schema!==1 || backup.signature!==signature)throw Error('备份不属于当前报告、行列或模板，请先切换到对应的数据');
    validateSnapshot(backup.snapshot,expected);
    if(!confirm('恢复将替换当前分析页和格式，是否继续？'))return;
    loading=true;await mount(backup.snapshot);loading=false;await save();
  }catch(e){loading=false;fail(e);}
};
window.addEventListener('message',e=>{
  if(e.origin!==location.origin || e.source!==parent || e.data?.channel!==CHANNEL)return;
  if(e.data.type==='load')requestLoad(e.data.payload);
  else if(e.data.type==='exported')status('Excel 已生成');
  else if(e.data.type==='export-error')fail(Error(e.data.message));
});
window.addEventListener('beforeunload',e=>{if(changed){e.preventDefault();e.returnValue='';}});
post('ready');
