// Pure adapter. No credentials, requests, DOM or Univer runtime dependencies here.
export const SOURCE_ID = 'pd-source';
export const SOURCE_NAME = '原始数据';
export const MAX_CELLS = 500000;
const clone = v => structuredClone(v);
const COLORS = {'基础信息':'#44546A',FPS:'#2F5597',CPU:'#548235',Memory:'#BF8F00',GPU:'#7030A0',Network:'#2E75B6',Power:'#C55A11',Temperature:'#C00000','判定':'#262626'};
const BORDER = {s:1,cl:{rgb:'#D9D9D9'}};
export function fingerprint(value) {
  const text = JSON.stringify(value, (_key, v) => v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])) : v); let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return (h >>> 0).toString(16) + '-' + text.length;
}
export function columnLetter(index) {
  let out = ''; for (let n = index + 1; n; n = Math.floor((n - 1) / 26)) out = String.fromCharCode(65 + (n - 1) % 26) + out;
  return out;
}
export function safeLink(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url) ? url : null;
}
export function sourceValue(cell, column) {
  // An id, serial, platform or model that looks numeric must remain literal text.
  if (column.kind === 'metric') return typeof cell.v === 'number' && Number.isFinite(cell.v) ? cell.v : null;
  return cell.t == null ? (cell.v == null ? '' : String(cell.v)) : String(cell.t);
}
function styleFor(cell, col, template) {
  const a = {...cell.s, ...cell.cs};
  const s = {ff:'Microsoft YaHei',fs:a.size || 10,bl:a.bold ? 1 : 0,it:a.italic ? 1 : 0,
    ht:col.kind === 'metric' ? 3 : 1,vt:2,tb:template.wrap_text ? 3 : 2,
    cl:{rgb:a.color || (cell.link ? '#0052D9' : '#1F2329')},
    bd:{t:BORDER,b:BORDER,l:BORDER,r:BORDER}};
  if (a.fill) s.bg = {rgb:a.fill};
  if (cell.nf) s.n = {pattern:cell.nf};
  if (cell.link) s.ul = {s:1};
  return s;
}
export function buildWorkbook(payload) {
  const {columns = [], rows = []} = payload.table || {};
  if (!columns.length) throw Error('没有可显示的列');
  if ((rows.length + 2) * columns.length * 2 > MAX_CELLS) throw Error('工作簿超过 500,000 个单元格，请减少报告或显示列');
  const template = payload.template || {}, cellData = {}, mergeData = [], columnData = {}, rowData = {0:{h:26},1:{h:32}};
  const links = [];
  const header = color => ({ff:'Microsoft YaHei',fs:10,bl:1,cl:{rgb:'#FFFFFF'},bg:{rgb:color},ht:2,vt:2,tb:3,bd:{t:BORDER,b:BORDER,l:BORDER,r:BORDER}});
  cellData[0] = {}; cellData[1] = {};
  let start = 0;
  columns.forEach((c, i) => {
    const color = COLORS[c.group] || '#6B7280';
    cellData[0][i] = {v:c.group || '',t:1,s:header(color),custom:{pdHeader:'group',pdColumn:c.id}};
    cellData[1][i] = {v:c.label,t:1,s:header(color),custom:{pdHeader:'label',pdColumn:c.id}};
    columnData[i] = {w:Math.max(60, Math.min(640, Number(template.col_widths?.[c.id]) || (c.kind === 'info' ? 180 : 110)))};
    if (i === columns.length - 1 || columns[i + 1].group !== c.group) {
      if (i > start) mergeData.push({startRow:0,endRow:0,startColumn:start,endColumn:i});
      start = i + 1;
    }
  });
  rows.forEach((row, r) => {
    const target = {}, key = row.key || [row.account_id || '',row.report_id,row.label_id].join('|');
    columns.forEach((c, i) => {
      const cell = row.cells[i] || {}, value = sourceValue(cell,c);
      target[i] = {v:value,t:typeof value === 'number' ? 2 : 1,s:styleFor(cell,c,template),custom:{pdRow:key,pdColumn:c.id}};
      const url = safeLink(cell.link);
      if (url) links.push({row:r+2,column:i,url,label:String(value || '')});
    });
    cellData[r + 2] = target;
    if (template.row_height && template.row_height !== 'auto') rowData[r+2] = {h:Math.max(20,Math.min(120,Number(template.row_height)||26))};
  });
  const source = {id:SOURCE_ID,name:SOURCE_NAME,tabColor:'#0052D9',rowCount:Math.max(100,rows.length+2),columnCount:Math.max(26,columns.length),
    defaultColumnWidth:110,defaultRowHeight:26,cellData,columnData,rowData,mergeData,
    freeze:{xSplit:1,ySplit:2,startRow:2,startColumn:1},showGridlines:1,zoomRatio:1,
    rowHeader:{width:44},columnHeader:{height:24},scrollTop:0,scrollLeft:0,hidden:0};
  const analysis = clone(source); analysis.id = 'pd-analysis'; analysis.name = '分析'; analysis.tabColor='#059669';
  analysis.rowCount += 100;
  for (const cells of Object.values(analysis.cellData)) for (const cell of Object.values(cells)) delete cell.custom;
  // The analysis is explicitly a working copy, never a second data source for threshold evaluation.
  const snapshot = {id:'pd-workbook',name:payload.title || 'PerfDog 性能分析',appVersion:'1.6.1',locale:'zhCN',styles:{},
    sheetOrder:[SOURCE_ID,analysis.id],sheets:{[SOURCE_ID]:source,[analysis.id]:analysis}};
  // Only the actual source projection/format/link state determines the local book.
  // Transient API metadata and normalized-but-unused template fields must not lose analyses.
  return {snapshot,links,signature:fingerprint({source,links})};
}
export function sourceColumnOrder(sheet, origin) {
  const original = Object.values(origin.cellData[1]).map(c=>c.custom.pdColumn);
  const order = original.map((_id,c)=>sheet.cellData?.[1]?.[c]?.custom?.pdColumn);
  if (order.some(id=>!original.includes(id)) || new Set(order).size !== original.length) throw Error('原始列标识变化或列集合不完整');
  return order;
}
export function assertSourceUnchanged(snapshot, expected) {
  const sheet = snapshot?.sheets?.[SOURCE_ID], origin = expected?.sheets?.[SOURCE_ID];
  if (!sheet || sheet.name !== SOURCE_NAME) throw Error('原始数据页不可删除或重命名');
  const identity = cell => JSON.stringify(cell.custom?.pdHeader ? ['header',cell.custom.pdHeader,cell.custom.pdColumn] : ['data',cell.custom?.pdRow,cell.custom?.pdColumn]);
  const before = new Map();
  for (const [r,cells] of Object.entries(origin.cellData)) for (const [c,cell] of Object.entries(cells)) before.set(identity(cell),{v:cell.v,r:+r,c:+c});
  const order = sourceColumnOrder(sheet,origin), positions = new Map(order.map((id,c)=>[id,c]));
  const seen = new Set();
  for (const [r,cells] of Object.entries(sheet.cellData || {})) {
    let rowIdentity;
    for (const [c,cell] of Object.entries(cells)) {
      if (!cell) continue;
      const key = identity(cell), original = before.get(key);
      if (original) {
        const rich = cell.p?.body?.dataStream;
        const value = rich == null ? cell.v : rich.endsWith('\r\n') ? rich.slice(0,-2) : rich;
        if (seen.has(key) || cell.f || cell.si || +c !== positions.get(cell.custom.pdColumn) || (cell.custom.pdHeader ? +r !== original.r : +r < 2) || !Object.is(value ?? null,original.v ?? null)) throw Error('检测到原始数据变化；请在分析页编辑');
        if (!cell.custom.pdHeader) {
          if (rowIdentity != null && rowIdentity !== cell.custom.pdRow) throw Error('部分列排序导致原始报告行关联错位');
          rowIdentity = cell.custom.pdRow;
        }
        seen.add(key);
      } else if (cell.v != null && cell.v !== '' || cell.f || cell.p) throw Error('原始数据页不能新增数值');
    }
  }
  if (seen.size !== before.size) throw Error('原始数据不完整，不能保存或导出');
  return true;
}
export function validateSnapshot(snapshot, expected) {
  if (!snapshot || !snapshot.sheets || !Array.isArray(snapshot.sheetOrder) || snapshot.sheetOrder.length > 12 || !snapshot.sheetOrder.length) throw Error('无效工作簿（最多 12 页）');
  let count = 0;
  for (const id of snapshot.sheetOrder) {
    const s = snapshot.sheets[id];
    if (!s || !s.cellData || s.rowCount > 50000 || s.columnCount > 512 || s.rowCount < 1 || s.columnCount < 1) throw Error('无效工作表尺寸');
    for (const [r,cells] of Object.entries(s.cellData)) {
      if (!/^\d+$/.test(r) || Number(r) >= s.rowCount) throw Error('无效行索引');
      for (const [c,cell] of Object.entries(cells)) {
        if (!/^\d+$/.test(c) || Number(c) >= s.columnCount) throw Error('无效列索引');
        if (++count > MAX_CELLS) throw Error('工作簿超过 500,000 个单元格');
        if (typeof cell?.v === 'string' && cell.v.length > 32767) throw Error('单元格文本过长');
      }
    }
  }
  assertSourceUnchanged(snapshot,expected);
  return true;
}
export function exportSnapshot(workbook) {
  const snapshot = workbook.save();
  // Include hyperlinks as an explicit allowlisted bridge instead of parsing every plugin's opaque resources.
  snapshot.pdLinks = {}; snapshot.pdFilters = {}; snapshot.pdConditional = {};
  for (const sheet of workbook.getSheets()) {
    const id = sheet.getSheetId();
    snapshot.pdLinks[id] = sheet.getDataRange().getHyperLinks().filter(l=>safeLink(l.url));
    const filter = sheet.getFilter();
    if (filter) {
      const range = filter.getRange().getRange(), columns = [];
      for (let c=range.startColumn;c<=range.endColumn;c++) {
        const criteria=filter.getColumnFilterCriteria(c);
        if (criteria) columns.push({...criteria,colId:c-range.startColumn});
      }
      snapshot.pdFilters[id] = {range,columns,filteredRows:filter.getFilteredOutRows()};
    }
    snapshot.pdConditional[id] = sheet.getConditionalFormattingRules();
  }
  return snapshot;
}
