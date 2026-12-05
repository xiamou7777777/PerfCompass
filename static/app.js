/* PerfDog 报告导出 — 前端（Vue 3 + TDesign，无构建工具）
 *
 * 结构：
 *   TEMPLATE     页面模板（Vue 运行时编译；字符串写法可以保留组件大小写与自闭合标签）
 *   data()       全局状态：token、报告、选择、模板、表格、弹窗状态
 *   computed     派生数据：表格行、分组表头、模板列表、弹窗内的过滤结果
 *   methods      API 调用、报告解析、Label 勾选、模板增删改查、表格选区复制、导出
 *
 * 几个关键设计：
 *   1. token 只存浏览器 localStorage，随请求头 X-PerfDog-Token 发给服务器，服务器不落盘。
 *   2. 表格支持「矩形选区」：按下鼠标从 Avg(FPS) 拖到某列，复制时只取这个矩形，
 *      不会像浏览器默认文本选择那样把下一行前面的列也带上。
 *   3. 模板 = 列 + 阈值规则 + 档位 + 默认样式，存服务器 data/ 目录，支持个人/团队两种。
 *   4. 未保存的模板修改随会话快照存 localStorage，刷新页面不丢。
 */
'use strict';

const { createApp } = Vue;
const { MessagePlugin, DialogPlugin } = TDesign;

const BUILTIN = '__builtin__';
const SIDEBAR_PREF = 'pd_sidebar_collapsed';
const WORKSPACE_LAYOUT_PREF = 'pd_workspace_layout';
const CUSTOM = 'custom';
const WORK_PLATFORMS = [
  { label: 'Android', value: 'Android', code: 1 },
  { label: 'iOS', value: 'iOS', code: 2 },
  { label: 'PC（Windows）', value: 'Windows', code: 4 },
];
function clone(v) { return JSON.parse(JSON.stringify(v)); }

// 这里记的是浏览器本次操作到 DOM 更新的耗时，不是上游测速。每项只留最近一次，
// 方便在性能面板区分启动、拉报告和生成结果；不记录报告名、行内容或账号，也不上传。
function recordWorkspaceTime(name, start) {
  try {
    const p = window.performance;
    if (!p?.measure) return;
    const entry = 'PerfCompass:' + name;
    p.clearMeasures(entry); p.measure(entry, {start, end:p.now()});
  } catch (_) { /* 旧浏览器没有 User Timing Level 3，不影响正常出表。 */ }
}

function initialPreviewPageSize() {
  try {
    const size = localStorage.getItem('pd_preview_page_size');
    if (size !== null && ['0','50','100','200'].includes(size)) return Number(size);
  } catch (_) { /* 存储不可用时，这次仍可手动切换。 */ }
  return 50;
}

function sidebarIsNarrow() {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(max-width: 840px)').matches;
}

function initialSidebarState() {
  // 偏好只作用于当前浏览器；禁用存储时仍可以在本次页面中操作。
  try {
    const saved = localStorage.getItem(SIDEBAR_PREF);
    if (saved === '1' || saved === '0') return saved === '1';
  } catch (e) { /* 退回到当前窗口宽度 */ }
  return sidebarIsNarrow();
}

function workspaceViewFromHash(hash) {
  // 白名单保持旧锚点可用；未知片段由浏览器自己处理，不参与工作视图切换。
  return /^#workspace-(import|reports|template|results)$/.exec(hash || '')?.[1];
}

function initialWorkspaceLayout() {
  // 偏好只存当前浏览器，不随账号上传；没有偏好时默认连续单页。
  try { if (localStorage.getItem(WORKSPACE_LAYOUT_PREF) === 'steps') return 'steps'; }
  catch (e) { /* 禁用存储时仍可在本页切换 */ }
  return 'single';
}

/* 默认列：没选模板时用这一套 */
const DEFAULT_COLUMNS = [
  'info:case_name', 'info:label', 'info:device_model', 'info:device', 'info:platform', 'info:tier', 'info:duration',
  'fps_avg', 'smooth', 'fps_1low', 'fps_min', 'jank', 'big_jank', 'stutter',
  'cpu_app', 'cpu_total', 'gpu_usage', 'mem_avg', 'mem_peak', 'v:verdict', 'v:fails',
];

/* 样式预设：与后端 core/rules.py 的 STYLE_PRESETS 保持一致，仅用于前端预览 */
const STYLE_PRESETS = {
  none: {}, red_bold: { bold: true, color: '#C00000' }, red: { color: '#C00000' },
  red_fill: { color: '#9C0006', fill: '#FFC7CE' }, red_solid: { bold: true, color: '#FFFFFF', fill: '#C00000' },
  orange_bold: { bold: true, color: '#ED7D31' }, yellow_fill: { color: '#9C5700', fill: '#FFEB9C' },
  green_bold: { bold: true, color: '#00B050' }, green: { color: '#00B050' },
  green_fill: { color: '#006100', fill: '#C6EFCE' }, bold: { bold: true },
};
const STYLE_OPTIONS = [
  { label: '不标记', value: 'none' }, { label: '加粗红字', value: 'red_bold' },
  { label: '红字', value: 'red' }, { label: '浅红底', value: 'red_fill' },
  { label: '红底白字', value: 'red_solid' }, { label: '加粗橙字', value: 'orange_bold' },
  { label: '浅黄底', value: 'yellow_fill' }, { label: '加粗绿字', value: 'green_bold' },
  { label: '绿字', value: 'green' }, { label: '浅绿底', value: 'green_fill' },
  { label: '仅加粗', value: 'bold' }, { label: '自定义…', value: CUSTOM },
];
const OPS = [
  { label: '≥', value: 'ge' }, { label: '>', value: 'gt' },
  { label: '≤', value: 'le' }, { label: '<', value: 'lt' },
  { label: '介于', value: 'between' }, { label: '不介于', value: 'outside' },
];

/* 分组表头配色：越靠前的指标组颜色越"主"，判定组用深灰收尾 */
const GROUP_COLORS = {
  '基础信息': '#4E5969', FPS: '#0052D9', CPU: '#059669', Memory: '#B45309',
  'Memory Detail': '#92400E', GPU: '#7C3AED', 'GPU Counter': '#6D28D9',
  Network: '#0284C7', Power: '#C2410C', Temperature: '#DC2626',
  Render: '#0F766E', IO: '#0E7490', Process: '#4D7C0F', Disk: '#9D174D',
  PlayStation: '#003791', Xbox: '#107C10', 'Custom Data': '#0D9488',
  Traffic: '#0891B2', 'GPU Group': '#8B5CF6',
  Other: '#6B7280', '其他指标': '#6B7280', '判定': '#1F2937',
};

/* ---------- 小工具 ---------- */
function resolveStyle(v, fallback) {
  if (v == null || v === '' || v === 'default') return fallback === undefined ? {} : resolveStyle(fallback);
  if (typeof v === 'string') return STYLE_PRESETS[v] || {};
  return v;
}
function styleCss(st) {
  if (!st) return '';
  let s = '';
  if (st.bold) s += 'font-weight:700;';
  if (st.italic) s += 'font-style:italic;';
  if (st.size) s += 'font-size:' + Number(st.size) + 'px;';
  if (st.color) s += 'color:' + st.color + ';';
  if (st.fill) s += 'background-color:' + st.fill + ';';
  return s;
}
function normDev(s) { return String(s || '').replace(/\s+/g, '').toLowerCase(); }
function baselineRowKey(row) { return row.key || [row.account_id || '', row.report_id, row.label_id].join('|'); }
function baselineRef(row) { return {key:baselineRowKey(row), report_id:row.report_id, label_id:row.label_id}; }
function baselineDevices(row) {
  // 使用原始型号避免两个型号共享同一显示别名；无型号的数据才用设备名。
  return String(row.device_model || row.device || '').split(/[;,，；]/).map(normDev).filter(Boolean);
}
function indexBaselineRows(rows) {
  const result = new Map();
  for (const row of rows) {
    result.set(baselineRowKey(row), row);
    const legacy = row.report_id + '|' + row.label_id;
    // 旧报告集的键没有账号，只有唯一命中时才能升级，不能默选另一个来源。
    result.set(legacy, result.has(legacy) ? null : row);
  }
  return result;
}
function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}
function triggerDownload(blob, filename) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}

/* ------------------------------------------------------------------ 图标
 * 自绘 SVG（Feather 风格），不引入 tdesign-icons：那个包 UMD 有 7.7MB，
 * 会让 exe 变大且首屏变慢。这里只保留实际用到的十几个，总共几 KB。
 */
const ICON_PATHS = {
  plus: '<path d="M12 5v14M5 12h14"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/>',
  // 所有图标都控制在 2~22 的安全区内：贴边的线条会被 viewBox 裁掉一半，看起来像"偏了"
  refresh: '<path d="M21 4v5h-5M3 20v-5h5"/><path d="M3.51 9a8.5 8.5 0 0 1 14.14-3.36L21 9M3 15l4.64 4.36A8.5 8.5 0 0 0 20.49 15"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6"/>',
  edit: '<path d="M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/>',
  copy: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V3a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v1"/>',
  save: '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8M7 3v5h8"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/>',
  sliders: '<path d="M5 21v-7M5 10V4M12 21v-9M12 8V4M19 21v-5M19 12V4M2 14h6M9 8h6M16 16h6"/>',
  layers: '<path d="M12 3 3 7.5l9 4.5 9-4.5L12 3zM3 17l9 4.5 9-4.5M3 12.5l9 4.5 9-4.5"/>',
  chart: '<path d="M12 20V10M18 20V4M6 20v-4"/>',
  share: '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 10.5 6.8-4M8.6 13.5l6.8 4"/>',
  infinity: '<path d="M12 12c-2-3-3.2-5-5.5-5a5 5 0 0 0 0 10c2.3 0 3.5-2 5.5-5s3.2-5 5.5-5a5 5 0 0 1 0 10c-2.3 0-3.5-2-5.5-5z"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M16 13H8M16 17H8M10 9H8"/>',
  filter: '<path d="M20 4H4l7 8.28V18l3 1.5v-7.22L20 4z"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  close: '<path d="M18 6 6 18M6 6l12 12"/>',
  inbox: '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
  alert: '<circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/>',
  star: '<path d="M12 3.2l2.9 5.9 6.5.95-4.7 4.58 1.11 6.47L12 18.05 6.19 21.1 7.3 14.63 2.6 10.05l6.5-.95L12 3.2z"/>',
  image: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>',
  pin: '<path d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1z"/>',
  // 连接方式（人工标记）：有线插头 / 无线信号
  wired: '<path d="M9 2v6M15 2v6"/><path d="M6 8h12v3a6 6 0 0 1-12 0V8z"/><path d="M12 17v5"/>',
  wireless: '<path d="M2.5 8.5a15 15 0 0 1 19 0"/><path d="M5.5 12a10.5 10.5 0 0 1 13 0"/><path d="M8.5 15.5a6 6 0 0 1 7 0"/><circle cx="12" cy="19" r="1"/>',
  // 平台标识：手机 / 苹果 / 显示器
  phone: '<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M10.5 18.5h3"/>',
  apple: '<path d="M16.85 12.62c-.02-2.33 1.9-3.45 1.99-3.5-1.08-1.58-2.76-1.8-3.36-1.83-1.43-.14-2.79.84-3.52.84-.73 0-1.85-.82-3.04-.8-1.56.02-3 .91-3.8 2.3-1.62 2.81-.42 6.98 1.16 9.27.77 1.12 1.69 2.37 2.9 2.32 1.16-.05 1.6-.75 3-.75s1.8.75 3.04.73c1.25-.02 2.04-1.14 2.81-2.26.88-1.3 1.25-2.55 1.27-2.62-.03-.01-2.43-.93-2.45-3.7zM14.6 5.73c.64-.78 1.07-1.86.95-2.94-.92.04-2.03.61-2.69 1.38-.59.69-1.11 1.79-.97 2.85 1.03.08 2.07-.52 2.71-1.29z"/>',
  monitor: '<rect x="3" y="4" width="18" height="12.5" rx="2"/><path d="M8.5 20.5h7M12 16.5v4"/>',
  eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  printer: '<path d="M6 9V3h12v6"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="7" rx="1"/>',
  activity: '<path d="M2 12h5l3-7 4 14 3-7h5"/>',
  chevron: '<path d="m6 9 6 6 6-6"/>',
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16m5-11 3 3-3 3"/>',
};

// 苹果 logo 是实心图标：只填充、不描边（其余图标沿用线性描边）
const ICON_FILLED = new Set(['apple']);

const PdIcon = {
  name: 'PdIcon',
  props: { name: { type: String, required: true }, size: { type: [Number, String], default: 15 } },
  computed: {
    path() { return ICON_PATHS[this.name] || ''; },
    filled() { return ICON_FILLED.has(this.name); },
  },
  template: `<svg class="pd-icon" :class="{ 'pd-icon-filled': filled }" :width="size" :height="size"
     viewBox="0 0 24 24" :fill="filled ? 'currentColor' : 'none'"
     :stroke="filled ? 'none' : 'currentColor'" stroke-width="2" stroke-linecap="round"
     stroke-linejoin="round" aria-hidden="true"><g v-html="path"></g></svg>`,
};

/* ------------------------------------------------------------------ 页面模板 */
const TEMPLATE = `
<div class="app">
  <a class="skip-link" href="#workspace-main">跳到工作区</a>
  <header class="topbar">
    <div class="brand">
      <img class="logo" src="/static/icon.svg?v=63" width="36" height="36" alt="" />
      <div class="brand-txt">
        <div class="t1">PerfDog</div>
      </div>
      <span class="cc-brand-divider" aria-hidden="true"></span><span class="cc-product">报告工作台</span>
    </div>
    <div class="user">
      <span class="account-status" :class="{ 'is-connected': user }" :title="user ? (user.name || user.uid) : ''">
        <span class="status-dot" aria-hidden="true"></span>{{ user ? (user.name || user.uid) : '未连接账号' }}
      </span>
      <t-tag v-if="multiMode && accountStats" variant="light" theme="success">
        共 {{ accountStats.total_reports }} 份报告 · {{ accountStats.total_tasks }} 个任务
      </t-tag>
      <t-button variant="outline" size="small" @click="openAccountDlg()">
        <pd-icon name="layers" /> 账号<span v-if="accounts.length"> {{ accounts.length }}</span>
      </t-button>
      <t-button variant="outline" size="small" @click="openMcpWorkbench()"><pd-icon name="activity" /> MCP 工具</t-button>
      <t-button variant="outline" size="small" @click="manualDlg = true"><pd-icon name="file" /> 使用说明</t-button>
      <!-- 不随登录状态降级：更新凭据是安全关键入口，始终维持品牌蓝和醒目字重。 -->
      <t-button class="token-entry" theme="primary" variant="base" size="small" @click="openTokenDlg()">设置 Token</t-button>
    </div>
  </header>

  <main id="workspace-main" class="main workspace-layout" :class="{'sidebar-collapsed': sidebarCollapsed}"
        tabindex="-1" @keydown.esc="onSidebarEscape" @click="onWorkspaceLink">
    <button v-if="!sidebarCollapsed" type="button" class="sidebar-backdrop" aria-label="收起工作导航"
            tabindex="-1" @click="closeSidebarFromOverlay"></button>
    <aside id="workspace-sidebar" class="workspace-sidebar" aria-label="工作区导航">
      <div class="sidebar-head">
        <span class="sidebar-label">工作台导航</span>
        <button type="button" class="sidebar-toggle" ref="sidebarToggle"
                :aria-label="sidebarCollapsed ? '展开工作导航' : '收起工作导航'"
                :title="sidebarCollapsed ? '展开工作导航' : '收起工作导航'"
                :aria-expanded="!sidebarCollapsed" aria-controls="workspace-sidebar-menu" @click="toggleSidebar">
          <pd-icon name="sidebar" :size="19" />
        </button>
      </div>
      <div id="workspace-sidebar-menu">
        <!-- 折叠时只隐藏可见文字，平台和步骤按钮仍可点击、键盘可达。 -->
        <section class="platform-bar" aria-label="切换平台">
          <span class="platform-label sidebar-label">平台工作区</span>
          <div class="platform-tabs" role="group" aria-label="报告平台">
            <button v-for="p in workspacePlatforms" :key="p.value" type="button" :title="p.label + ' · ' + p.count + ' 份报告'"
                    :aria-label="p.label + ' · ' + p.count + ' 份报告'" :aria-pressed="activePlatform === p.value"
                    :class="['platform-tab', { active: activePlatform === p.value }]" @click="switchPlatform(p.value)">
              <pd-icon :name="platformIcon(p.value)" :size="17" /><span class="platform-name sidebar-label">{{ p.label }}</span>
              <span class="platform-count sidebar-label" aria-hidden="true">{{ platformCountLabel(p.count) }}</span>
            </button>
          </div>
        </section>
        <nav class="workflow-nav" aria-label="工作步骤">
          <span class="sidebar-kicker sidebar-label">工作步骤</span>
          <a href="#workspace-import" title="添加报告" aria-label="添加报告" :aria-current="workspaceView === 'import' ? 'page' : null" @click="closeSidebarOnNarrow"><span class="step-index" aria-hidden="true">01</span><span class="sidebar-label">添加报告</span></a>
          <a href="#workspace-reports" title="报告与场景" aria-label="报告与场景" :aria-current="workspaceView === 'reports' ? 'page' : null" @click="closeSidebarOnNarrow"><span class="step-index" aria-hidden="true">02</span><span class="sidebar-label">报告与场景</span></a>
          <a href="#workspace-template" title="指标与阈值" aria-label="指标与阈值" :aria-current="workspaceView === 'template' ? 'page' : null" @click="closeSidebarOnNarrow"><span class="step-index" aria-hidden="true">03</span><span class="sidebar-label">指标与阈值</span></a>
          <a href="#workspace-results" title="结果与导出" aria-label="结果与导出" :aria-current="workspaceView === 'results' ? 'page' : null" @click="closeSidebarOnNarrow"><span class="step-index" aria-hidden="true">04</span><span class="sidebar-label">结果与导出</span></a>
        </nav>
      </div>
    </aside>
    <div class="workspace-content">
    <section class="workspace-header" aria-labelledby="workspace-title">
      <div class="workspace-intro">
        <div class="cc-breadcrumb"><span>工作台</span><span aria-hidden="true">/</span><strong>{{ platformLabel }}</strong></div>
        <h1 id="workspace-title">性能报告工作台</h1>
        <p>从多份测试报告中选取场景、对比指标，整理成可交付的结果。</p>
        <div class="workspace-layout-choice" role="group" aria-label="页面布局">
          <span>页面布局</span>
          <div class="workspace-layout-switch">
            <button type="button" :aria-pressed="workspaceLayout === 'single'" title="连续显示所有步骤" @click="setWorkspaceLayout('single')">单页</button>
            <button type="button" :aria-pressed="workspaceLayout === 'steps'" title="每次只显示一个步骤" @click="setWorkspaceLayout('steps')">分步</button>
          </div>
        </div>
      </div>
      <dl class="workspace-stats" aria-label="当前平台概览">
        <div><dt><pd-icon name="file" /> 已加载报告</dt><dd>{{ activeReports.length }} <small>份</small></dd></div>
        <div><dt><pd-icon name="sliders" /> 已配置指标</dt><dd>{{ tpl.columns.length }} <small>项</small></dd></div>
        <div><dt><pd-icon name="layers" /> 结果数据</dt><dd>{{ summary ? summary.rows : 0 }} <small>行</small></dd></div>
      </dl>
    </section>
    <div v-if="multiMode && accountStats" class="account-strip">
      <span class="hint">账号统计</span>
      <t-tag v-for="s in accountStats.accounts" :key="s.account_id" variant="light"
             :theme="s.error ? 'danger' : 'primary'">
        {{ s.alias }}：{{ s.reports }} 份报告 · {{ s.tasks }} 个任务<span v-if="s.error">（失效）</span>
      </t-tag>
    </div>
    <section class="sec cc-view" id="workspace-import" aria-labelledby="import-title" tabindex="-1" ref="importView" v-show="workspaceLayout === 'single' || workspaceView === 'import'">
      <div class="sec-head cc-section-heading">
        <div><span class="cc-eyebrow">01 / 数据接入</span><h2 id="import-title" class="sec-title">添加报告</h2>
          <p>粘贴链接快速导入，或从已连接账号的任务中选择。</p></div>
        <a class="cc-action" href="#workspace-reports">查看报告与场景 <span aria-hidden="true">→</span></a>
      </div>
      <div class="cc-import-layout" :class="{ 'is-task': srcTab === 'task' }">
        <div class="cc-import-composer">
        <div class="row wrap source-switch" role="group" aria-label="添加方式">
          <button type="button" class="source-tab" :aria-pressed="srcTab==='paste'" @click="srcTab='paste'"><pd-icon name="file" /> 粘贴链接</button>
          <button type="button" class="source-tab" :aria-pressed="srcTab==='task'" @click="switchToTask"><pd-icon name="layers" /> 按任务选择</button>
        </div>
        <div v-show="srcTab==='paste'" class="sec-body import-form">
        <label for="report-links" class="field-label">报告链接或 ID</label>
        <textarea id="report-links" v-model="linksText" class="report-links" rows="3"
                  aria-describedby="report-links-hint" placeholder="粘贴 PerfDog 报告链接、report UUID 或数字 caseId"></textarea>
        <p id="report-links-hint" class="hint import-hint">支持批量粘贴，可用换行、逗号或空格分隔。分享链接带 ?password= 时自动使用其中的密码。</p>
        <div class="row wrap import-actions">
          <t-select v-if="multiMode" v-model="pasteAccountId" :options="accountOptions" class="w-180" placeholder="报告所属账号" />
          <t-button theme="primary" :loading="resolving" @click="resolveFromText"><pd-icon name="search" /> 解析报告</t-button>
          <button class="link" type="button" :aria-expanded="passwordOpen" aria-controls="report-password-row"
                  @click="passwordOpen = !passwordOpen">{{ passwordOpen ? '收起分享密码' : '填写分享密码' }}</button>
          <span v-if="!user && !resolveMsg" class="hint">首次使用需设置 PerfDog Token。</span>
        </div>
        <div v-show="passwordOpen" id="report-password-row" class="row">
          <label v-if="passwordOpen" for="report-password" class="filter-label">分享密码</label>
          <input v-if="passwordOpen" id="report-password" v-model="password" class="report-search" type="password" autocomplete="off" />
          <span v-if="passwordOpen" class="hint">链接里已带密码时无需填写；这里填的密码用于不带密码的链接。</span>
        </div>
      </div>
      <div v-if="srcTab==='task'" class="sec-body cc-task-browser">
        <div class="row wrap">
          <t-select v-model="taskId" :options="taskOptions" class="w-260" placeholder="全部任务" @change="onCaseTaskChange" />
          <t-tag variant="light" theme="primary">{{ platformLabel }} 报告</t-tag>
          <t-input v-model="caseName" class="w-200" placeholder="用例名 / 报告名关键字"
                   clearable @input="onCaseFilterInput" @keydown.enter="searchCases(1)" />
          <t-select v-model="caseProject" :options="projectOptions" class="w-160" placeholder="全部项目" clearable @change="onCaseProjectChange" />
          <span class="filter-pair"><span class="filter-label">设备</span>
            <t-select v-model="caseDevice" :options="caseDeviceOptions" class="w-160"
                      placeholder="全部设备" clearable filterable
                      @change="searchCases(1)" />
          </span>
          <t-button variant="outline" :loading="caseLoading" @click="searchCases(1)"><pd-icon name="search" /> 搜索</t-button>
          <t-button variant="text" @click="toggleCaseAdv"><pd-icon name="filter" /> {{ caseAdv ? '收起筛选' : '更多筛选' }}</t-button>
          <t-button v-if="filterActive" variant="text" @click="resetCaseFilters"><pd-icon name="refresh" /> 重置筛选</t-button>
          <t-button v-if="taskId" variant="text" :theme="isFavTask(taskId) ? 'warning' : 'default'" @click="toggleFavTask()">
            <pd-icon name="star" :class="{ 'fav-on': isFavTask(taskId) }" /> {{ isFavTask(taskId) ? '已收藏任务' : '收藏任务' }}
          </t-button>
        </div>
        <div v-show="caseAdv" class="case-adv">
          <div class="row wrap">
            <span class="hint">应用版本</span>
            <t-select v-model="caseAppVersion" :options="caseAppVersionOptions" class="w-130" clearable placeholder="全部" @change="searchCases(1)" />
            <span class="hint">版本号</span>
            <t-select v-model="caseVersionCode" :options="caseVersionCodeOptions" class="w-130" clearable placeholder="全部" @change="searchCases(1)" />
            <span class="hint">用例类型</span>
            <t-select v-model="caseType" :options="caseTypeOptions" class="w-110" @change="searchCases(1)" />
            <span class="hint">CPU</span>
            <t-select v-model="caseCpu" :options="caseCpuOptions" class="w-150" clearable placeholder="全部" @change="searchCases(1)" />
            <span class="hint">GPU</span>
            <t-select v-model="caseGpu" :options="caseGpuOptions" class="w-170" clearable placeholder="全部" @change="searchCases(1)" />
            <span class="hint">OS</span>
            <t-select v-model="caseOs" :options="caseOsOptions" class="w-150" clearable placeholder="全部" @change="searchCases(1)" />
          </div>
          <div class="row wrap">
            <span class="hint">包名</span>
            <t-input v-model="casePkg" class="w-240" placeholder="com.xxx.xxx" clearable
                     @input="onCaseFilterInput" @keydown.enter="searchCases(1)" />
            <span class="hint">设备/版本/CPU/GPU/OS 选项来自 PerfDog 筛选接口（当前 token 可见范围）；「来源 / 进程类型」接口没有提供，暂不支持</span>
          </div>
        </div>
        <div v-if="favoriteTasks.length || favoriteProjects.length" class="row wrap fav-row">
          <span class="hint"><pd-icon name="star" /> 收藏</span>
          <t-tag v-for="t in favoriteTasks" :key="'ft' + t.task_id" class="fav-chip"
                 :theme="taskId === t.task_id ? 'primary' : 'default'" variant="light" closable
                 @click="goTask(t.task_key || t.task_id)" @close="toggleFavTask(t.task_key || t.task_id)">{{ t.task_name }}</t-tag>
          <t-tag v-for="p in favoriteProjects" :key="'fp' + p" class="fav-chip"
                 :theme="caseProject === p ? 'primary' : 'default'" variant="light" closable
                 @click="goProject(p)" @close="toggleFavProject(p)">{{ p }}</t-tag>
        </div>
        <div class="hint" style="margin:6px 0 0">
          采集方式：有 Battery 功耗数据（功率/电流/电压，只有无线能采到）时临时推断为无线，没有则推断为有线，并标「（推断）」；电池温度、电量有线也能采，不作为依据。PerfDog 没有可靠连接字段，可在下拉框里手动改，人工标记优先。
        </div>
        <div class="case-wrap">
          <table class="case-table">
            <!-- 没数据时连表头一起收起来，只留居中的空状态提示 -->
            <thead v-if="cases.length || caseLoading"><tr>
              <th class="w-check"><t-checkbox :checked="caseAllPicked" :indeterminate="caseSomePicked" @change="toggleCaseAll" /></th>
              <th>报告名</th><th>平台</th><th v-if="multiMode">账号</th><th>采集方式</th><th>设备</th><th>项目</th><th>上传时间</th>
            </tr></thead>
            <tbody>
              <tr v-for="c in cases" :key="c.account_id + ':' + c.report_id" :class="{added: isAdded(c.report_id), picked: !!picked[c.report_id]}"
                  @click="toggleCaseRow(c)">
                <td @click.stop><t-checkbox :checked="!!picked[c.report_id]" :disabled="isAdded(c.report_id)" @change="v=>setPicked(c.report_id,v)" /></td>
                <td class="cell-name">{{ c.case_name }}<span v-if="isAdded(c.report_id)" class="hint">（已添加）</span></td>
                <td><t-tag size="small" :theme="platTheme(c.platform)" variant="light">{{ c.platform }}</t-tag></td>
                <td v-if="multiMode" class="hint">{{ c.account_alias || '账号' }}</td>
                <td class="case-conn" :title="caseConnTitle(c)" @click.stop>
                  <template v-if="caseConnInfo(c)">
                    <pd-icon :name="caseConnInfo(c).mode" :size="13"
                             :class="'cell-ico ' + caseConnInfo(c).mode" />
                    <span :class="{ 'conn-auto': !caseConnInfo(c).manual }">{{ caseConnLabel(c) }}<template v-if="!caseConnInfo(c).manual">（推断）</template></span>
                  </template>
                  <span v-else-if="caseConnLoading" class="conn-unset">识别中…</span>
                  <span v-else-if="caseConnError" class="hint warn" :title="caseConnError">识别失败，可手动选择</span>
                  <span v-else class="conn-unset">—</span>
                  <select class="conn-select" :value="caseConnInfo(c) && caseConnInfo(c).manual ? caseConnInfo(c).mode : ''"
                          @change="setCaseConnection(c, $event.target.value)">
                    <option value="">{{ caseConnInfo(c) && !caseConnInfo(c).manual ? '自动（' + caseConnLabel(c) + '）' : '未标注' }}</option>
                    <option value="wired">有线</option>
                    <option value="wireless">无线</option>
                  </select>
                </td>
                <td>{{ aliasOf(c.device) }}</td>
                <td class="cell-proj">
                  <div class="proj-cell">
                    <span>{{ c.project }}</span>
                    <a class="fav-btn" :class="{ on: isFavProject(c.project) }" @click.stop="toggleFavProject(c.project)"
                       :title="isFavProject(c.project) ? '取消收藏项目' : '收藏项目，下次一键筛选'">
                      <pd-icon name="star" :size="13" />
                    </a>
                  </div>
                </td>
                <td class="hint">{{ c.report_time }}</td>
              </tr>
              <tr v-if="caseLoading"><td :colspan="multiMode ? 8 : 7" class="empty-cell"><t-loading size="small" text="搜索中…" /></td></tr>
              <tr v-else-if="!cases.length">
                <td :colspan="multiMode ? 8 : 7">
                  <div class="empty-state">
                    <pd-icon name="inbox" :size="36" />
                    <div class="es-title">{{ filterActive ? '没有符合筛选条件的报告' : '这个任务下还没有报告' }}</div>
                    <div class="es-sub">试试切换任务或平台，或放宽机型 / 报告名关键字</div>
                    <t-button v-if="filterActive" size="small" variant="outline" @click="resetCaseFilters">清空筛选条件</t-button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="row wrap batch-row">
          <t-button theme="primary" :disabled="!pickedCount || resolving" :loading="resolving" @click="addPicked"><pd-icon name="plus" /> 添加选中报告（{{ pickedCount }}）</t-button>
          <t-button size="small" variant="outline" @click="pickPage">全选本页</t-button>
          <t-button size="small" variant="outline" :loading="casePickingAll" @click="pickAll">全选全部结果</t-button>
          <t-button size="small" variant="outline" :loading="taskExporting" @click="exportTask()">导出本任务</t-button>
          <t-button size="small" variant="text" :disabled="!pickedCount" @click="clearPicked">清空选择</t-button>
          <span v-if="pickedCount" class="hint">已选 {{ pickedCount }} 个（可跨页，最多 300）</span>
        </div>
        <div class="row between" v-if="caseCount">
          <span class="hint">共 {{ caseCount }} 条数据</span>
          <t-pagination v-if="caseCount > 50" :current="casePage" :total="caseCount" :page-size="50"
                        :show-total="false" @change="p=>searchCases(p.current)" />
        </div>
      </div>
        </div>
        <aside v-if="srcTab === 'paste'" class="cc-import-guide" aria-labelledby="cc-import-guide-title">
          <span class="cc-guide-icon"><pd-icon name="inbox" :size="21" /></span>
          <h3 id="cc-import-guide-title">导入说明</h3>
          <dl><div><dt>支持的来源</dt><dd>PerfDog 报告链接、report UUID 或数字 caseId。</dd></div>
              <div><dt>批量导入</dt><dd>一行一份最容易核对，也可以用逗号或空格分隔。</dd></div>
              <div><dt>导入之后</dt><dd>{{ workspaceLayout === 'single' ? '报告按平台归档，向下滚动即可选择场景。' : '成功后直接进入「报告与场景」，可继续选择场景。' }}</dd></div></dl>
        </aside>
      </div>
      <p v-if="reportErrorsFromImport && resolveMsg" class="hint" role="status">{{ resolveMsg }}</p>
      <div v-if="reportErrorsFromImport && errors.length" class="err-box" role="status">
        <div v-for="(e,i) in errors" :key="i">{{ e.input }}：{{ e.error }}</div>
      </div>
    </section>

    <!-- ② 报告与场景 -->
     <section class="sec cc-view" id="workspace-reports" aria-labelledby="reports-title" tabindex="-1" ref="reportsView" v-show="workspaceLayout === 'single' || workspaceView === 'reports'">
      <div class="sec-head cc-section-heading">
        <div><span class="cc-eyebrow">02 / 样本管理</span><h2 id="reports-title" class="sec-title">报告与场景 <span class="cnt">{{ activeReports.length }}</span></h2>
          <p>选择要比较的场景和整场数据；报告、模板和结果均按平台分开。</p></div>
        <div class="cc-actions"><a class="cc-action" href="#workspace-template">配置指标与阈值</a><a class="cc-action cc-action-primary" href="#workspace-results">查看结果 <span aria-hidden="true">→</span></a></div>
      </div>
      <div class="cc-report-tools" v-if="activeReports.length || reportQuery">
         <div class="row wrap">
           <t-button size="small" variant="outline" :disabled="!activeReports.length" @click="labelsAll"><pd-icon name="check" /> 场景全选</t-button>
           <t-button size="small" variant="outline" :disabled="!activeReports.length" @click="labelsNone"><pd-icon name="close" /> 场景全不选</t-button>
           <t-button size="small" variant="outline" :disabled="!activeReports.length" :loading="resolving" @click="refreshReports"><pd-icon name="refresh" /> 刷新数据</t-button>
           <t-button size="small" variant="outline" theme="danger" :disabled="!activeReports.length" @click="clearReports"><pd-icon name="trash" /> 清空</t-button>
        </div>
      </div>
       <div v-if="errors.length && (!reportErrorsFromImport || workspaceLayout === 'steps')" class="err-box" role="status">
        <div v-for="(e,i) in errors" :key="i">✗ {{ e.input }}：{{ e.error }}</div>
      </div>
       <div v-if="activeReports.length > 1 || reportQuery" class="row wrap report-toolbar">
         <label for="report-search" class="filter-label">查找报告</label>
         <input id="report-search" v-model="reportQuery" class="report-search" type="search"
                aria-describedby="report-search-count" placeholder="名称、设备、版本或账号" @keydown.esc.stop="reportQuery = ''" />
         <span id="report-search-count" class="hint" role="status">显示 {{ filteredActiveReports.length }} / {{ activeReports.length }} 份 · 仅筛选清单，不改变导出和场景选择</span>
       </div>
      <div v-if="!activeReports.length" class="empty-state boxed">
        <pd-icon name="inbox" :size="38" />
        <div class="es-title">当前 {{ platformLabel }} 工作区还没有报告</div>
        <div class="es-sub">在「添加报告」粘贴 PerfDog 报告链接，或从任务中勾选报告。</div>
        <a href="#workspace-import" class="cc-action">添加报告 <span aria-hidden="true">→</span></a>
      </div>
       <div v-else-if="!filteredActiveReports.length" class="empty-state boxed">
         <pd-icon name="search" :size="38" />
         <div class="es-title">没有符合关键字的报告</div>
         <t-button size="small" variant="outline" @click="reportQuery = ''">清空关键字</t-button>
       </div>
       <div v-else class="rep-list">
         <article v-for="r in filteredActiveReports" :key="r.report_id" class="rep cc-report-card">
          <div class="cc-report-title">
          <t-tag :theme="platTheme(r.platform)" variant="light" class="rep-plat">{{ r.platform }}</t-tag>
          <div class="rep-main">
            <div class="rep-name" :title="r.case_name">{{ r.case_name }}</div>
            <div class="rep-sub">{{ r.app_version || '—' }} · {{ r.test_time }}
              <t-tag v-if="multiMode" size="small" variant="outline" theme="success">{{ r.account_alias || '账号' }}</t-tag>
            </div>
            <button type="button" class="link" :aria-label="'MCP 分析：' + (r.case_name || r.report_id)" @click="openMcpWorkbench(r)">MCP 分析</button>
          </div>
          </div>
          <div class="rep-dev">
            <div class="cc-meta-label">设备与采集方式</div>
            <div>
              {{ aliasOf(r.device) }}
              <t-tag v-if="tierOf(r.device)" size="small" variant="outline" theme="warning">{{ tierOf(r.device) }}</t-tag>
            </div>
            <div class="rep-sub">{{ Math.round(r.duration || 0) }}s · {{ r.os }}</div>
            <div class="rep-conn" v-if="isMobilePlatform"
                 title="有 Battery 功耗数据（功率/电流/电压）时临时推断为无线，没有则推断为有线；按钮可人工覆盖">
              <button class="conn-btn" :class="{ active: connOf(r) === 'wired', 'is-wired': connOf(r) === 'wired' }"
                      :title="connManual(r) === 'wired' ? '已手动标记为有线，再次点击取消' : '手动标记为有线'"
                      @click.stop="setConnection(r, 'wired')"><pd-icon name="wired" :size="12" />有线</button>
              <button class="conn-btn" :class="{ active: connOf(r) === 'wireless', 'is-wireless': connOf(r) === 'wireless' }"
                      :title="connManual(r) === 'wireless' ? '已手动标记为无线，再次点击取消' : '手动标记为无线'"
                      @click.stop="setConnection(r, 'wireless')"><pd-icon name="wireless" :size="12" />无线</button>
              <span v-if="!connOf(r) && connAuto(r)" class="conn-auto">自动：{{ connLabel(connAuto(r)) }}（推断）</span>
              <span v-else-if="!connOf(r)" class="conn-unset">未标注</span>
            </div>
          </div>
          <div class="labels">
            <span class="cc-meta-label">纳入分析的场景</span>
            <template v-if="r.labels.length > 1">
              <button type="button" class="link" @click="setLabels(r, true)">全选</button>
              <button type="button" class="link" @click="setLabels(r, false)">全不选</button>
            </template>
            <t-checkbox v-for="l in r.labels" :key="l.id" class="lab" :checked="labelOn(r, l.id)"
                        @change="v=>toggleLabel(r, l.id, v)">
              {{ l.name }}<span class="rg">{{ Math.round(l.start) }}-{{ Math.round(l.end) }}s</span>
            </t-checkbox>
            <t-checkbox v-if="r.has_all" class="lab all" :checked="selOf(r).all" @change="v=>setAllLabel(r, v)">整场(All)</t-checkbox>
          </div>
           <t-button variant="text" theme="danger" shape="circle" :aria-label="'移除报告：' + (r.case_name || r.report_id)" @click="removeReport(r)"><pd-icon name="close" /></t-button>
        </article>
      </div>
    </section>

    <!-- ③ 模板 -->
     <section class="sec cc-view" id="workspace-template" aria-labelledby="template-title" tabindex="-1" ref="templateView" v-show="workspaceLayout === 'single' || workspaceView === 'template'">
      <div class="sec-head cc-section-heading">
        <div><span class="cc-eyebrow">03 / 分析口径</span><h2 id="template-title" class="sec-title">模板、指标与阈值</h2>
          <p>设置当前平台的指标、判定规则和设备分档。</p></div>
        <a class="cc-action cc-action-primary" href="#workspace-results">查看结果 <span aria-hidden="true">→</span></a>
      </div>
      <div class="cc-template-grid">
        <div class="cc-template-panel">
          <h3>报告模板</h3>
          <div class="row wrap">
            <span class="hint">{{ platformLabel }} 模板</span>
            <t-select v-model="tplKey" :options="tplOptions" class="w-300" @change="onTplSelect" />
            <t-tag v-if="tplKey !== BUILTIN" size="small" variant="outline">{{ tplKey.startsWith('s:') ? '团队' : '个人' }}</t-tag>
          </div>
         <div class="row wrap">
          <span v-if="dirty" class="dirty">● 未保存</span>
          <t-button size="small" :disabled="!dirty" @click="saveCurrent"><pd-icon name="save" /> 保存</t-button>
          <t-button size="small" variant="outline" @click="openSaveAs"><pd-icon name="copy" /> 另存为</t-button>
          <t-button size="small" variant="outline" @click="openTplManager"><pd-icon name="sliders" /> 模板管理</t-button>
          <t-button size="small" variant="text" @click="exportTpl"><pd-icon name="download" /> 导出模板</t-button>
          <t-button size="small" variant="text" @click="$refs.tplFile.click()"><pd-icon name="upload" /> 导入模板</t-button>
          <input ref="tplFile" type="file" accept=".json" class="hidden" @change="importTpl" />
        </div>
        </div>
        <div class="cc-template-panel cc-rule-preview">
          <h3>判定标记</h3>
          <span class="hint">默认超阈值</span>
          <t-select v-model="styleFail" :options="styleOptions" class="w-140" @change="onDefaultStyle" />
          <span class="swatch" :style="swatchCss(styleFail)">28.06</span>
          <span class="hint">默认达标</span>
          <t-select v-model="stylePass" :options="styleOptions" class="w-140" @change="onDefaultStyle" />
          <span class="swatch" :style="swatchCss(stylePass)">44.10</span>
        </div>
      </div>
      <div class="cc-config-grid" aria-label="配置项目">
        <button type="button" class="cc-config-card" @click="openParams"><pd-icon name="sliders" :size="21" /><span><strong>参数显示设置</strong><small>选择列、排序与显示精度</small></span><span class="cnt">{{ tpl.columns.length }}</span></button>
        <button type="button" class="cc-config-card" @click="openRules"><pd-icon name="filter" :size="21" /><span><strong>阈值规则</strong><small>设置每项指标的合格条件</small></span><span class="cnt">{{ tpl.rules.length }}</span></button>
        <button type="button" class="cc-config-card" @click="openTiers"><pd-icon name="layers" :size="21" /><span><strong>档位与设备</strong><small>分类设备并设置显示别名</small></span><span class="cnt">{{ tpl.tiers.length }}</span></button>
      </div>
    </section>

    <!-- ④ 结果 -->
     <section class="sec" id="workspace-results" ref="resultsView" aria-labelledby="results-title" tabindex="-1" v-show="workspaceLayout === 'single' || workspaceView === 'results'">
        <div class="sec-head cc-section-heading">
          <div class="cc-result-heading-copy">
            <div class="cc-eyebrow" aria-hidden="true"><span class="step-index">04</span> 分析输出</div>
            <h2 id="results-title" class="sec-title">结果与导出</h2>
            <p class="cc-result-description">筛选、对比性能数据，按需导出分析结果。</p>
          </div>
          <t-button variant="outline" @click="openSets"><pd-icon name="save" /> 报告集</t-button>
        </div>

        <!-- 原始结果的统计与当前筛选后的导出口径分别显示，避免把两类计数混淆。 -->
        <dl v-if="summary" class="cc-result-summary" aria-label="结果汇总">
          <div><dt>全部行</dt><dd>{{ summary.rows }}</dd></div>
          <div :class="{ 'cc-result-passed': summary.pass }"><dt>合格</dt><dd>{{ summary.pass }}</dd></div>
          <div :class="{ 'cc-result-failed': summary.fail }"><dt>不合格</dt><dd>{{ summary.fail }}</dd></div>
          <div v-if="summary.unjudged"><dt>未判定</dt><dd>{{ summary.unjudged }}</dd></div>
        </dl>
        <div class="res-actions">
          <div class="row wrap result-primary" role="group" aria-label="结果筛选和主要操作">
            <div class="cc-result-search-panel" role="group" aria-label="查找与筛选">
              <span class="cc-result-control-title" aria-hidden="true">查找与筛选</span>
              <div class="row wrap cc-result-filter-controls">
                <t-input v-model="tableSearch" class="table-search" aria-label="搜索结果表格" placeholder="搜索报告名、设备或场景" clearable>
                  <template #prefix-icon><pd-icon name="search" :size="15" /></template>
                </t-input>
                <t-button variant="outline" :disabled="!table || tableLoading" @click="openFilters('', $event)"><pd-icon name="filter" /> {{ activeFilterText() }}</t-button>
                <t-checkbox v-model="onlyFail" @change="onResultFilterChange">只看不合格</t-checkbox>
                <t-button v-if="activeFilterChips.length" size="small" variant="text" @click="clearAllFilters">清除筛选</t-button>
              </div>
            </div>
            <div class="cc-result-export-panel" role="group" aria-label="Excel 导出">
              <span class="cc-result-control-title" aria-hidden="true">Excel 导出</span>
              <div class="result-main-actions">
                <span v-if="table && !tableLoading" class="hint excel-export-count">报告数据 {{ visibleRows.length }} 行 × {{ excelVisibleColumns.length }} 列</span>
                <t-button variant="outline" :disabled="tableLoading || !table || !table.rows.length || exporting" @click="openExcelExportDlg"><pd-icon name="sliders" /> 报告导出选项</t-button>
                <t-button v-if="resultRenderer === 'legacy'" theme="primary" :disabled="tableLoading || !visibleRows.length || !excelVisibleColumns.length || exporting" :loading="exporting && !exportDlg" @click="exportExcel()"><pd-icon name="download" /> 导出报告数据</t-button>
                <t-button v-else theme="primary" :disabled="!univerHasBook || univerBusy || tableLoading || !visibleRows.length || exporting" :loading="exporting && !exportDlg" @click="requestWorkbookExport"><pd-icon name="download" /> 导出工作簿（含分析页）</t-button>
              </div>
            </div>
          </div>
          <div class="result-options">
            <details class="result-options-group">
              <summary><pd-icon name="sliders" /> 显示设置 <pd-icon name="chevron" :size="13" /></summary>
              <div class="row wrap result-option-controls">
                <t-button size="small" variant="outline" @click="openColsDlg">显示列 <span class="cnt">{{ visibleColCount }}</span></t-button>
                <t-button size="small" variant="outline" @click="openFormatDlg" title="数字格式、行高和自动换行，随模板保存">格式</t-button>
                <t-button size="small" variant="outline" @click="openCellStyleDlg" :disabled="!selRange" title="给选中的单元格加粗、斜体、改字号/字色/底色；随模板保存">单元格样式</t-button>
                <t-button size="small" variant="outline" @click="autoFitCols" title="按当前可见行的内容自动计算列宽">列宽自适应</t-button>
                <span class="hint"><pd-icon name="pin" /> 冻结到</span>
                <t-select v-model="freezeCol" :options="freezeOptions" aria-label="冻结到" style="width:150px" @change="onFreezeChange" />
              </div>
            </details>
            <details class="result-options-group">
              <summary><pd-icon name="chart" /> 基线与对比 <pd-icon name="chevron" :size="13" /></summary>
              <div class="row wrap result-option-controls">
                <t-select v-model="baselineKey" :options="baselineOptions" aria-label="基线" filterable clearable style="width:250px" />
                <t-select v-model="baselineKeys" :options="baselineOptions.filter(o=>o.value)" aria-label="多基线" multiple filterable clearable style="width:250px"
                          placeholder="多基线（按设备匹配）" title="按设备型号匹配，同型号取所选第一条；无匹配时用主基线，不自动匹配场景" />
                <t-button size="small" variant="outline" :disabled="!table" @click="openCompare">对比视图</t-button>
              </div>
            </details>
            <details class="result-options-group">
              <summary><pd-icon name="copy" /> 复制与输出设置 <pd-icon name="chevron" :size="13" /></summary>
              <div class="row wrap result-option-controls">
                <t-checkbox v-model="copyWithHeader">复制带列名</t-checkbox>
                <t-checkbox v-model="copyWithBorder">复制带边框</t-checkbox>
                <t-select v-model="copyBorderWidth" :options="copyBorderWidthOptions" aria-label="复制边框线型" size="small" style="width:92px" :disabled="!copyWithBorder" title="复制 HTML 的边框线型" />
                <t-button size="small" variant="outline" @click="openCopyPreview" :disabled="!table || !visibleRows.length"><pd-icon name="eye" /> 预览</t-button>
                <span class="hint">导出文件名</span>
                <t-input v-model="fileName" aria-label="导出文件名" style="width:220px" :placeholder="defaultFileName" clearable />
              </div>
            </details>
          </div>
          <span v-if="baselineHidden" class="hint warn" role="status">基线行被筛选隐藏，差值仍按它计算</span>
        </div>

      <!-- 预览外框不限制表格宽度；只由 tableWrap 处理滚动，导出 PNG 也只克隆这个滚动容器。 -->
      <div class="cc-result-preview" role="region" aria-labelledby="result-preview-title" :aria-busy="tableLoading ? 'true' : 'false'">
        <div class="cc-result-preview-bar">
          <div>
            <h3 id="result-preview-title">表格预览</h3>
            <p v-if="table && table.rows.length" class="hint result-overflow-tip">可横向滚动；在「显示设置」中可冻结名称列。</p>
          </div>
          <div v-if="table && table.rows.length" class="row wrap result-secondary" role="group" aria-label="其他输出方式">
            <t-button v-if="resultRenderer === 'legacy'" size="small" variant="outline" :disabled="!selRange" @click="copyRange">
              <pd-icon name="copy" /> 复制选区<span v-if="selRange" class="cnt">{{ selText }}</span>
            </t-button>
            <t-button size="small" variant="outline" :disabled="!table || !visibleRows.length" @click="copyAll"
                      title="复制原始报告可见行；Univer 分析页请在工作簿中选择并按 Ctrl+C"><pd-icon name="copy" /> {{ resultRenderer === 'univer' ? '复制原始报告' : '复制整表' }}</t-button>
            <t-button size="small" variant="outline" :disabled="tableLoading || !visibleRows.length" :loading="pngLoading" @click="exportPng"><pd-icon name="image" /> 导出 PNG</t-button>
            <t-button size="small" variant="outline" @click="openPrintDlg"><pd-icon name="printer" /> 打印</t-button>
            <t-button size="small" variant="outline" @click="openSnapshot"><pd-icon name="share" /> 分享快照</t-button>
          </div>
        </div>
      <div v-if="table && activeFilterChips.length" class="result-filterbar" role="group" aria-label="已启用的筛选条件">
        <span class="result-filtercount hint" role="status">匹配 {{ visibleRows.length }} / {{ table.rows.length }} 行</span>
        <button v-for="chip in activeFilterChips" :key="chip.key" type="button" class="result-filterchip"
                :title="'移除条件：' + chip.label" :aria-label="'移除条件：' + chip.label" @click="removeResultFilter(chip)">
          <span class="result-filterchip-label">{{ chip.label }}</span><pd-icon name="close" :size="12" />
        </button>
      </div>
      <div v-if="table && table.rows.length" class="univer-switch row wrap" role="group" aria-label="结果表引擎">
        <t-button size="small" :theme="resultRenderer === 'legacy' ? 'primary' : 'default'" :aria-pressed="resultRenderer === 'legacy'" @click="switchResultRenderer('legacy')">原表预览</t-button>
        <t-button size="small" :theme="resultRenderer === 'univer' ? 'primary' : 'default'" :aria-pressed="resultRenderer === 'univer'" @click="switchResultRenderer('univer')">Univer 工作簿</t-button>
        <span class="hint" role="status" v-if="resultRenderer === 'univer'">{{ univerStatus || (visibleRows.length ? '首次打开正在加载离线组件…' : '选择场景后可打开工作簿') }}</span>
      </div>
      <p v-if="resultRenderer === 'univer' && table && table.rows.length" class="hint univer-output-note">要带走公式和分析页，用「导出工作簿（含分析页）」。要导出报告的行列，用「报告导出选项」；PNG、打印、分享也按原表。切换报告或筛选前会先保存当前工作簿。</p>
      <div v-if="tableLoading" class="table-loading"><t-loading size="small" text="正在生成表格…" /></div>
      <div v-else-if="!table || !table.rows.length" class="empty-state">
        <pd-icon name="chart" :size="42" />
        <div class="es-title">暂无结果数据</div>
        <div class="es-sub">{{ activeReports.length ? '在「报告与场景」中勾选要分析的场景，即可生成预览。' : '先添加该平台的报告，再选择要分析的场景。' }}</div>
        <a v-if="!activeReports.length" class="empty-next" href="#workspace-import">去添加报告</a>
        <a v-else class="empty-next" href="#workspace-reports">去选择场景</a>
      </div>
      <div v-else-if="resultRenderer === 'legacy' || pngCaptureRows || printCaptureRows" class="table-wrap" :class="{'output-staging':resultRenderer !== 'legacy'}" ref="tableWrap" role="region" aria-label="性能结果表" tabindex="0">
        <table class="res" :class="{ 'no-group': freezeCol >= 0, 'wrap-text': tpl.wrap_text }" :style="tableStyle">
          <thead>
            <!-- 冻结列时隐藏分组表头：分组单元格跨列，无法单独吸附，会错位 -->
            <tr v-if="freezeCol < 0" class="grp-row">
              <th v-if="showRowNo" class="grp grp-no"></th>
              <th v-for="(g, gi) in columnGroups" :key="gi" :colspan="g.span" class="grp" scope="colgroup" :style="{ '--metric-tone': g.color }">{{ g.name }}</th>
            </tr>
            <tr>
              <th v-if="showRowNo" class="mh rn" :class="{fz: freezeCol >= 0}" title="行号">#</th>
              <th v-for="(c,i) in columns" :key="c.id" v-show="!isHidden(c)"
                  :class="['mh', { fz: isFrozen(i), 'fz-edge': i === freezeEdge, dragging: dragCol === i, 'drop-target': dragOver === i && dragCol !== i }]"
                  :data-ci="i" scope="col"
                  :style="[metricHeadStyle(c), frozenStyle(i), colStyle(c)]"
                  draggable="true" title="点击排序；Shift+点击追加排序；按住拖动可调整列顺序"
                  @click="sortBy(i, $event)"
                  @dragstart="onColDragStart(i, $event)"
                  @dragover="onColDragOver(i, $event)"
                  @dragleave="onColDragLeave(i, $event)"
                  @drop="onColDrop(i, $event)"
                  @dragend="onColDragEnd">
                {{ c.label }}<span v-if="c.whole_only" class="wh col-wh" title="该指标只有整场(All)统计数据">整场</span><span v-if="sortMark(i)" class="sort-mark">{{ sortMark(i) }}</span>
                <!-- 漏斗的鼠标动作和拖列/排序隔离；保留按钮的 Tab、Enter、Space 操作。 -->
                <button type="button" class="column-filter-trigger" :class="{ active: filterActiveFor(colFilters[c.id]) }"
                        :aria-label="'筛选：' + c.label + (filterActiveFor(colFilters[c.id]) ? '（已筛选）' : '')"
                        :title="'按列筛选：' + c.label" aria-haspopup="dialog" draggable="false"
                        @mousedown.stop.prevent="$event.currentTarget.focus()" @dragstart.stop.prevent
                        @click.stop="openFilters(c.id, $event)"><pd-icon name="filter" :size="13" /></button>
                <span class="col-resizer" title="拖动调整列宽" @mousedown.stop.prevent="startResizeCol(i, $event)" @click.stop></span>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!pageRows.length">
              <td :colspan="visibleColCount" class="empty-cell">没有符合搜索 / 筛选条件的行</td>
            </tr>
            <tr v-for="(row,ri) in pageRows" :key="row.key || (row.report_id + ':' + row.label_id)"
                :class="{ 'base-row': row.isBaseline }" :style="rowStyle">
              <td v-if="showRowNo" class="rn" :class="{fz: freezeCol >= 0}">{{ pageOffset + ri + 1 }}</td>
              <td v-for="(cell,ci) in row.cells" :key="ci" v-show="!isHidden(columns[ci])"
                  :class="[cellClass(ci), { fz: isFrozen(ci), 'fz-edge': ci === freezeEdge }]"
                  :style="[cellCss(pageOffset + ri, ci), frozenStyle(ci), colStyle(columns[ci])]"
                  :data-r="pageOffset + ri" :data-c="ci"
                  @mousedown="startSel($event, pageOffset + ri, ci)">
                <div class="cell-main" :class="{'cell-preview': !pngCaptureRows && canInspectCell(columns[ci], cell)}">
                  <pd-icon v-if="cell.icon" :name="cell.icon" :size="13" :class="'cell-ico ' + cell.icon"
                           :title="cell.auto ? '根据报告中的功耗指标推断；可在报告卡上手动修正' : ''" />
                  <a v-if="cell.link" class="rep-link" :href="cell.link" target="_blank" rel="noopener"
                     :style="cellStyleCss(cell)"
                     :title="'打开 PerfDog 原报告：' + cell.t" @mousedown.stop @click.stop>{{ cell.t }}</a>
                   <span v-else-if="!pngCaptureRows && metricIsMissing(columns[ci], cell)" class="cell-missing"
                         title="无数据" aria-label="无数据">—</span>
                   <span v-else class="cell-value">{{ cell.t }}</span>
                   <button v-if="!pngCaptureRows && canInspectCell(columns[ci], cell)" type="button" class="cell-inspect"
                           :aria-label="'查看全文：' + columns[ci].label" title="查看全文"
                           @mousedown.stop @click.stop="openTableCellDetail(columns[ci], cell)"><pd-icon name="eye" :size="14" /></button>
                </div>
                 <div v-if="cell.diff != null" class="diff" :class="cell.diff_cls" :title="'对比基线：' + row.baseLabel">{{ fmtDiff(ci, cell) }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="resultRenderer === 'univer' && !visibleRows.length && !tableLoading && (univerDirty || table?.rows.length)" class="hint" role="status">当前没有匹配行。{{ univerDirty ? '下方保留着上一次的草稿，可先备份或保存。' : '清除筛选后可继续查看工作簿。' }}</p>
      <iframe v-if="univerMounted && user" v-show="resultRenderer === 'univer' && (univerBlocked || (!tableLoading && (visibleRows.length > 0 || univerDirty)))"
              :key="(multiMode ? workspaceId : user.uid) + ':' + multiMode" ref="univerFrame" class="univer-frame"
              src="/static/univer/index.html?v=73" title="Univer 性能分析工作簿" allow="clipboard-read; clipboard-write"></iframe>
      <div v-if="resultRenderer === 'legacy' && !tableLoading && table && table.rows.length" class="row between table-foot">
        <span class="hint">共 {{ table.rows.length }} 行<span v-if="visibleRows.length !== table.rows.length">，筛选后 {{ visibleRows.length }} 行</span></span>
        <div class="row">
          <span class="hint">每页</span>
          <t-select v-model="pageSize" :options="pageSizeOptions" aria-label="每页行数" style="width:110px" @change="page = 1" />
          <nav v-if="pageSize && pageCount > 1" class="preview-pages" aria-label="原表分页">
            <t-button size="small" variant="outline" :disabled="page <= 1" @click="page--">上一页</t-button>
            <label>第 <input type="number" min="1" :max="pageCount" step="1" :value="page" aria-label="跳转到原表页码"
                      @change="jumpPreviewPage($event.target)" @keydown.enter="$event.target.blur()"> / {{ pageCount }} 页</label>
            <t-button size="small" variant="outline" :disabled="page >= pageCount" @click="page++">下一页</t-button>
          </nav>
        </div>
      </div>
      </div>
      <div v-if="table && table.rows.length" class="hint tip">
        表格操作：拖动单元格选区可复制局部数据；拖动表头调整列顺序，拖动表头右缘调整列宽；点击表头排序，Shift + 点击添加排序列。行号可在「显示列」中关闭。
      </div>
    </section>
    </div>
  </main>

  <!-- 原报告链接保留在表格中；只读详情用纯文本展示，绝不把报告内容当作 HTML。 -->
  <!-- 弹层使用透传类名：即使组件挂到 body，也能使用工作台的颜色、表单和操作栏。 -->
  <t-dialog v-if="tableCellDetail" dialog-class-name="pd-dialog" :visible="true" :header="tableCellDetail.label + ' · 查看全文'"
            :footer="false" width="600px" @update:visible="visible => { if (!visible) tableCellDetail = null; }">
    <pre class="cell-detail-text" tabindex="0" aria-label="单元格完整内容">{{ tableCellDetail.text }}</pre>
    <div class="dlg-foot"><t-button variant="outline" @click="tableCellDetail = null">关闭</t-button></div>
  </t-dialog>

  <!-- 关闭窗口即卸载工具表单，避免在切换账号后残留结果和分享密码。 -->
  <t-dialog v-model:visible="mcpDlg" dialog-class-name="pd-dialog pd-dialog-mcp" header="PerfDog MCP 工具" :footer="false"
            width="1120px" :close-on-overlay-click="false">
    <mcp-workbench v-if="mcpDlg" :request="api" :accounts="multiMode ? accountOptions : []"
                   :report-id="mcpReportId" :report-account-id="mcpReportAccountId" />
  </t-dialog>

  <!-- 使用说明：有 PDF 时预览 PDF，否则显示随包 README。 -->
  <t-dialog v-model:visible="manualDlg" dialog-class-name="pd-dialog pd-dialog-manual" header="网站使用说明" :footer="false" width="92%"
            placement="center" :close-on-overlay-click="true">
     <iframe v-if="manualDlg" class="manual-frame" :src="manualUrl" title="网站使用说明"></iframe>
    <div class="dlg-foot">
      <a class="link" :href="manualUrl" target="_blank" rel="noopener">在新窗口查看使用说明</a>
      <t-button variant="outline" @click="manualDlg = false">关闭</t-button>
    </div>
  </t-dialog>

  <!-- 设置 Token -->
  <t-dialog v-if="tokenDlg" v-model:visible="tokenDlg" dialog-class-name="pd-dialog pd-dialog-auth" header="设置 PerfDog Token" :footer="false" width="540px" :close-on-overlay-click="false">
    <p class="pd-dialog-note">使用在 PerfDog 网页生成的 MCP Token。凭据只保存在当前浏览器，能访问的报告由该账号权限决定。</p>
    <label class="field-label" for="pd-token">MCP Token</label>
    <t-input id="pd-token" v-model="tokenInput" :type="tokenShow ? 'text' : 'password'" autocomplete="off" placeholder="mcp_xxxxxxxx" />
    <t-checkbox v-model="tokenShow" style="margin-top:8px">显示 token</t-checkbox>
    <div class="msg" :class="tokenErr ? 'err' : 'ok'">{{ tokenMsg }}</div>
    <div class="dlg-foot">
      <t-button theme="primary" :loading="logging" @click="doLogin">保存并验证</t-button>
      <t-button variant="outline" theme="danger" @click="logout">退出登录</t-button>
    </div>
  </t-dialog>

  <!-- 多账号（请求级，不写入服务端） -->
  <t-dialog v-if="accountDlg" v-model:visible="accountDlg" dialog-class-name="pd-dialog pd-dialog-auth" header="多账号" :footer="false" width="760px" :close-on-overlay-click="false">
    <p class="pd-dialog-note">最多连接 5 个 PerfDog 账号，可在同一张表里比较报告。Token 只保存在当前浏览器，备注名仅用于识别账号。</p>
    <div v-for="(a, i) in accountDraft" :key="i" class="account-row">
      <t-input v-model="a.alias" class="w-140" placeholder="备注名，如 张三" />
      <t-input v-model="a.token" type="password" style="flex:1" placeholder="mcp_xxxxxxxx" />
      <t-button variant="text" theme="danger" :disabled="accountDraft.length <= 1" @click="removeAccountRow(i)">删除</t-button>
    </div>
    <div class="row" style="margin-top:8px">
      <t-button variant="outline" :disabled="accountDraft.length >= 5" @click="addAccountRow">+ 添加账号</t-button>
      <span class="hint">同一 token 只算一个账号；保存时会逐个验证。</span>
    </div>
    <div class="msg" :class="accountErr ? 'err' : 'ok'">{{ accountMsg }}</div>
    <div class="dlg-foot">
      <t-button theme="primary" :loading="accountSaving" @click="saveAccounts">保存并连接</t-button>
      <t-button variant="outline" @click="accountDlg = false">关闭</t-button>
      <t-button v-if="accounts.length" variant="text" theme="danger" @click="disableMulti">退出多账号</t-button>
    </div>
  </t-dialog>

  <!-- 参数显示设置（仿 PerfDog） -->
  <t-dialog v-model:visible="paramsDlg" dialog-class-name="pd-dialog" :header="platformLabel + ' · 参数显示设置'" :footer="false" width="820px" placement="center">
    <div class="row wrap param-tools">
      <t-input v-model="paramSearch" style="width:220px" placeholder="搜索指标…" clearable />
      <t-checkbox v-model="paramHideNA" :disabled="!activeReports.length">只显示参考报告有数据的参数</t-checkbox>
      <span class="hint">已选 {{ paramCount }} 项</span>
    </div>
    <div class="row param-reference" v-if="activeReports.length">
      <span class="hint">参考报告</span>
      <t-select v-model="referenceReportId" :options="referenceReportOptions" filterable style="flex:1" @change="onReferenceChange" />
      <a class="link" :href="'https://perfdog.qq.com/case_detail/' + referenceReportId" target="_blank" rel="noopener">PerfDog 原报告 ↗</a>
    </div>
    <p class="hint pd-note">只使用 {{ platformLabel }} 参数；按参考报告的统计字段显示，未登记的接口字段不再额外追加。导出信息和判定列在底部。</p>
    <t-loading v-if="catalogLoading" text="正在读取参数…" size="small" />
    <div class="params-body">
      <div class="pd-all"><t-checkbox :checked="paramAllOn" :indeterminate="paramSomeOn" @change="toggleAllVisible">全部</t-checkbox></div>
      <div v-for="g in paramGroups" :key="g.name" class="pd-group">
        <div class="pd-gh">
          <t-checkbox :checked="groupState(g).all" :indeterminate="groupState(g).some" @change="v=>toggleGroup(g, v)">{{ g.name }}</t-checkbox>
          <span class="cnt">{{ groupState(g).on }}/{{ g.items.length }}</span>
          <a v-if="g.items.length > 9" class="link" @click.prevent="toggleFold(g.name)">{{ folded[g.name] ? '展开' : '收起' }}</a>
        </div>
        <div v-if="!folded[g.name] || paramSearch" class="pd-grid">
          <t-checkbox v-for="it in g.items" :key="it.id" class="pd-item" :checked="!!draft[it.id]"
                      :title="itemTip(it)" @change="v=>setDraft(it.id, v)">
            {{ it.label }}
          </t-checkbox>
        </div>
      </div>
      <div v-if="!paramGroups.length" class="empty">没有匹配的指标</div>
    </div>
    <div class="dlg-foot center">
      <t-button theme="primary" class="pd-ok" @click="applyParams">确认</t-button>
      <t-button class="pd-cancel" @click="paramsDlg=false">取消</t-button>
    </div>
  </t-dialog>

  <!-- 阈值规则 -->
  <t-dialog v-model:visible="rulesDlg" dialog-class-name="pd-dialog" header="阈值规则" :footer="false" width="1240px">
    <div class="row wrap">
      <t-button size="small" theme="primary" @click="addRule">+ 添加规则</t-button>
      <t-button size="small" variant="outline" @click="addRulesForSelected">为已勾选指标批量添加</t-button>
      <span class="hint">优先级：档位 &gt; 平台 &gt; 全部；同一层级多条规则需同时满足；未显示的指标也参与「判定」。</span>
    </div>
    <div class="rules-body">
      <table class="grid">
        <thead><tr>
          <th class="w-50">启用</th><th>指标</th><th>范围</th><th class="w-90">条件</th><th class="w-170">阈值</th>
          <th>超阈值样式</th><th>达标样式</th><th class="w-150">预览</th><th class="w-50"></th>
        </tr></thead>
        <tbody>
          <tr v-for="(r,i) in rulesDraft" :key="i" :class="{ off: r.enabled === false }">
            <td><t-checkbox v-model="r.enabled" /></td>
            <td><t-select v-model="r.metric" :options="metricOptions" filterable class="w-280" /></td>
            <td><t-select v-model="r.scope" :options="scopeOptions" class="w-150" /></td>
            <td><t-select v-model="r.op" :options="opOptions" class="w-90" /></td>
            <td class="vals">
              <t-input v-model="r.v1" type="number" class="w-90" />
              <template v-if="r.op === 'between' || r.op === 'outside'">
                <span class="hint">~</span>
                <t-input v-model="r.v2" type="number" class="w-90" />
              </template>
            </td>
            <td>
              <t-select :value="styleSelValue(r.fail_style)" :options="ruleStyleOptions" class="w-140" @change="v=>setRuleStyle(r,'fail_style',v)" />
              <div v-if="isCustomStyle(r.fail_style)" class="custom-style">
                <input type="color" :value="r.fail_style.color || '#C00000'" @input="e=>setCustom(r.fail_style,'color',e.target.value)" title="字色">
                <input type="color" :value="r.fail_style.fill || '#FFFFFF'" @input="e=>setCustom(r.fail_style,'fill',e.target.value)" title="底色">
                <t-checkbox :checked="!!r.fail_style.bold" @change="v=>setCustom(r.fail_style,'bold',v)">粗</t-checkbox>
                <t-checkbox :checked="!r.fail_style.fill" @change="v=>setCustom(r.fail_style,'noFill',v)">无底</t-checkbox>
              </div>
            </td>
            <td>
              <t-select :value="styleSelValue(r.pass_style)" :options="ruleStyleOptions" class="w-140" @change="v=>setRuleStyle(r,'pass_style',v)" />
              <div v-if="isCustomStyle(r.pass_style)" class="custom-style">
                <input type="color" :value="r.pass_style.color || '#00B050'" @input="e=>setCustom(r.pass_style,'color',e.target.value)" title="字色">
                <input type="color" :value="r.pass_style.fill || '#FFFFFF'" @input="e=>setCustom(r.pass_style,'fill',e.target.value)" title="底色">
                <t-checkbox :checked="!!r.pass_style.bold" @change="v=>setCustom(r.pass_style,'bold',v)">粗</t-checkbox>
                <t-checkbox :checked="!r.pass_style.fill" @change="v=>setCustom(r.pass_style,'noFill',v)">无底</t-checkbox>
              </div>
            </td>
            <td class="preview">
              <span class="swatch" :style="swatchCssOf(r.fail_style, 'fail')">超标</span>
              <span class="swatch" :style="swatchCssOf(r.pass_style, 'pass')">达标</span>
            </td>
            <td><t-button variant="text" theme="danger" @click="rulesDraft.splice(i, 1)">×</t-button></td>
          </tr>
          <tr v-if="!rulesDraft.length"><td colspan="9" class="empty-cell">还没有规则。点「+ 添加规则」，或「为已勾选指标批量添加」。</td></tr>
        </tbody>
      </table>
    </div>
    <div class="dlg-foot">
      <t-button theme="primary" @click="applyRules">确定</t-button>
      <t-button variant="outline" @click="rulesDlg=false">取消</t-button>
    </div>
  </t-dialog>

  <!-- 档位与设备 -->
  <t-dialog v-model:visible="tiersDlg" dialog-class-name="pd-dialog" header="档位与设备" :footer="false" width="920px">
    <div class="tier-grid">
      <div>
        <h3>档位 <t-button size="small" variant="text" @click="presetTiers"><pd-icon name="layers" /> 用 高/中/低</t-button></h3>
        <div v-for="(t,i) in tierDraft" :key="i" class="tier-item">
          <t-input v-model="t.name" size="small" class="w-120" @change="onTierRename(i)" />
          <span class="hint">{{ (t.devices || []).length }} 台</span>
          <t-button size="small" variant="text" :disabled="i === 0" @click="moveTier(i, -1)">↑</t-button>
          <t-button size="small" variant="text" theme="danger" @click="removeTier(i)">×</t-button>
        </div>
        <div v-if="!tierDraft.length" class="hint" style="margin-bottom:8px">还没有档位</div>
        <div class="row">
          <t-input v-model="tierNew" size="small" class="w-140" placeholder="新档位名" />
          <t-button size="small" @click="addTier"><pd-icon name="plus" /> 添加</t-button>
        </div>
        <p class="hint small">档位保存在模板里；阈值规则可以按档位设置。一台设备只属于一个档位。</p>
      </div>
      <div>
        <h3>设备 <span class="hint small">（别名是个人设置，所有模板共用）</span></h3>
        <table class="grid">
          <thead><tr><th>设备型号</th><th class="w-90">平台</th><th>别名</th><th class="w-130">档位</th></tr></thead>
          <tbody>
            <tr v-for="d in devices" :key="d.model">
              <td>{{ d.model }}</td>
              <td><t-tag v-if="d.platform" size="small" :theme="platTheme(d.platform)" variant="light">{{ d.platform }}</t-tag></td>
              <td><t-input v-model="aliasDraft[d.model]" size="small" class="w-160" placeholder="如 小米17ProMax" /></td>
              <td><t-select :value="draftTierOf(d.model)" :options="tierOptions" size="small" class="w-120" @change="v=>setDeviceTier(d.model, v)" /></td>
            </tr>
            <tr v-if="!devices.length"><td colspan="4" class="empty-cell">先添加报告，或手动添加设备型号</td></tr>
          </tbody>
        </table>
        <div class="row">
          <t-input v-model="devNew" class="w-240" placeholder="手动添加设备型号，如 2509FPN0BC" />
          <t-button size="small" @click="addDevice"><pd-icon name="plus" /> 添加</t-button>
        </div>
      </div>
    </div>
    <div class="dlg-foot">
      <t-button theme="primary" @click="applyTiers">确定</t-button>
      <t-button variant="outline" @click="tiersDlg=false">取消</t-button>
    </div>
  </t-dialog>

  <!-- 模板管理（增删改查） -->
  <t-dialog v-model:visible="tplDlg" dialog-class-name="pd-dialog" :header="platformLabel + ' · 模板管理'" :footer="false" width="860px">
    <div class="row">
      <t-input v-model="tplSearch" class="w-240" placeholder="搜索模板名" clearable />
      <t-button size="small" theme="primary" @click="creating = true"><pd-icon name="plus" /> 新建模板</t-button>
      <span class="hint">这里只列出 {{ platformLabel }} 模板；同名模板在其他平台独立保存</span>
    </div>
    <div v-if="creating" class="row create-row">
      <t-input v-model="newTplName" class="w-220" placeholder="模板名称（1-40 字）" />
      <t-select v-model="newTplBase" :options="baseOptions" class="w-200" />
      <t-button size="small" theme="primary" @click="createTpl">创建</t-button>
      <t-button size="small" variant="text" @click="creating = false">取消</t-button>
    </div>
    <div class="tpl-list">
      <div v-for="t in filteredTpls" :key="t.key" class="tpl-item">
        <div class="tpl-name">
          <t-input v-if="renamingKey === t.key" v-model="renamingName" size="small" class="w-220" />
          <span v-else class="name">{{ t.name }}</span>
          <t-tag v-if="!t.builtin" size="small" :theme="t.shared ? 'warning' : 'primary'" variant="light">{{ t.shared ? '团队' : '个人' }}</t-tag>
          <t-tag size="small" variant="outline">{{ platformLabel }}</t-tag>
           <t-tag v-if="t.migrated" size="small" variant="light">旧版兼容副本</t-tag>
           <t-tag v-if="t.key === tplKey" size="small" variant="outline">使用中</t-tag>
          <t-tag v-if="t.shared && !t.mine" size="small" variant="outline">只读</t-tag>
        </div>
        <div class="tpl-meta">{{ t.columns }} 列 · {{ t.rules }} 条规则 · {{ t.updated || '—' }}</div>
        <div class="tpl-ops">
          <t-button size="small" variant="text" @click="applyTpl(t)"><pd-icon name="check" /> 应用</t-button>
          <t-button size="small" variant="text" @click="duplicateTpl(t)"><pd-icon name="copy" /> 复制</t-button>
          <template v-if="renamingKey === t.key">
            <t-button size="small" variant="text" theme="primary" @click="saveRename(t)"><pd-icon name="save" /> 保存</t-button>
            <t-button size="small" variant="text" @click="renamingKey = ''">取消</t-button>
          </template>
          <t-button v-else-if="!t.builtin && (!t.shared || t.mine)" size="small" variant="text" @click="startRename(t)"><pd-icon name="edit" /> 重命名</t-button>
          <t-button v-if="!t.builtin && (!t.shared || t.mine)" size="small" variant="text" theme="danger" @click="removeTpl(t)"><pd-icon name="trash" /> 删除</t-button>
        </div>
      </div>
      <div v-if="!filteredTpls.length" class="empty">没有匹配的模板</div>
    </div>
  </t-dialog>

  <!-- 另存为 -->
  <t-dialog v-model:visible="saveAsDlg" dialog-class-name="pd-dialog" :header="platformLabel + ' · 另存为模板'" :footer="false" width="480px">
    <t-input v-model="saveAsName" placeholder="模板名称（1-40 字）" />
    <t-checkbox v-model="saveAsShared" style="margin-top:8px">保存为团队共享模板（同事都能用，只有你能改）</t-checkbox>
    <div class="dlg-foot">
      <t-button theme="primary" @click="doSaveAs">保存</t-button>
      <t-button variant="outline" @click="saveAsDlg = false">取消</t-button>
    </div>
  </t-dialog>

  <!-- 复制预览：按当前边框/列名设置展示实际会写入剪贴板的表格 -->
  <t-dialog v-model:visible="copyPreviewDlg" dialog-class-name="pd-dialog" header="复制预览" :footer="false" width="1000px">
    <p class="hint">与当前选区实时同步，最多预览前 20 行。默认「细线」匹配飞书原生边框；「最细」是桌面 Excel 的 hairline，云表格可能不支持，网页仅显示近似效果。</p>
    <div class="row">
      <t-checkbox v-model="copyWithBorder">复制带边框</t-checkbox>
      <t-checkbox v-model="copyWithHeader">复制带列名</t-checkbox>
      <t-select v-model="copyBorderWidth" :options="copyBorderWidthOptions" style="width:150px" :disabled="!copyWithBorder" />
    </div>
    <div class="copy-preview" v-html="copyPreviewHtml"></div>
    <div class="dlg-foot">
      <t-button theme="primary" @click="copyPreviewDlg=false">关闭</t-button>
    </div>
  </t-dialog>

  <!-- 行筛选：单列和全表共用草稿、校验和应用逻辑，取消不会修改结果。 -->
  <t-dialog v-model:visible="filterDlg" dialog-class-name="pd-dialog pd-dialog-filter" :header="filterColumnId ? '按列筛选：' + filterDraft[0]?.label : '行筛选'" :footer="false"
            :width="filterColumnId ? '540px' : '860px'" :close-on-esc-keydown="true" :close-on-overlay-click="false"
            @opened="onFilterDialogOpened" @closed="onFilterDialogClosed">
    <p class="pd-dialog-note">文本列支持搜索和多选。数值区间包含上下限，留空表示不限；实际的 0 不属于无数据。</p>
    <div class="filter-body" :class="{ 'filter-body-single': filterColumnId }">
      <div v-for="f in filterDraft" :key="f.id" class="filter-item">
        <div class="fi-label" :title="f.label">{{ f.label }}</div>
        <div class="fi-ctl">
          <div v-if="f.kind === 'values' && filterColumnId" class="single-column-choices">
            <input ref="filterQuery" v-model="f.query" class="filter-query" type="search" aria-label="搜索可选值" placeholder="搜索可选值" />
            <div v-if="singleFilterOptions.shown.length" class="column-filter-options" role="group" :aria-label="f.label + ' 可选值'">
              <button v-for="opt in singleFilterOptions.shown" :key="opt.value" type="button" class="column-filter-option"
                      role="checkbox" :aria-checked="singleFilterOptions.selected.has(opt.value)" @click="toggleFilterValue(f, opt.value)">
                <span class="column-filter-check" aria-hidden="true"><pd-icon v-if="singleFilterOptions.selected.has(opt.value)" name="check" :size="12" /></span>
                <span>{{ opt.label }}</span>
              </button>
            </div>
            <div v-else class="hint filter-choice-meta" role="status">{{ f.query.trim() ? '没有匹配的可选值' : '没有可选值' }}</div>
            <div v-if="singleFilterOptions.total > singleFilterOptions.shown.length" class="hint filter-choice-meta" role="status">
              匹配 {{ singleFilterOptions.total }} 个，只显示前 {{ singleFilterOptions.shown.length }} 个；继续输入关键词可查找其他值。
            </div>
          </div>
          <t-select v-else-if="f.kind === 'values'" v-model="f.values" multiple filterable clearable
                    :options="f.options" :scroll="{ type: 'virtual' }" empty="没有可选值"
                    placeholder="全部（输入关键词搜索）" class="filter-values" />
          <template v-else>
            <input v-model="f.min" :disabled="f.onlyMissing" type="number" step="any" class="filter-bound" :aria-label="f.label + ' 最小值'" placeholder="最小值" @input="filterError = ''" />
            <span class="hint" aria-hidden="true">~</span>
            <input v-model="f.max" :disabled="f.onlyMissing" type="number" step="any" class="filter-bound" :aria-label="f.label + ' 最大值'" placeholder="最大值" @input="filterError = ''" />
            <button type="button" class="column-filter-option" role="checkbox" :aria-checked="f.onlyMissing" @click="onFilterMissingChange(f, !f.onlyMissing)">
              <span class="column-filter-check" aria-hidden="true"><pd-icon v-if="f.onlyMissing" name="check" :size="12" /></span>仅无数据
            </button>
          </template>
          <t-button v-if="filterActiveFor(f)" size="small" variant="text" theme="danger" @click="filterResetOne(f)">清除</t-button>
        </div>
      </div>
    </div>
    <p v-if="filterError" class="filter-error" role="alert">{{ filterError }}</p>
    <div class="dlg-foot">
      <t-button v-if="!filterColumnId" variant="outline" @click="clearColFilters">全部清除</t-button>
      <t-button theme="primary" @click="applyFilters">应用</t-button>
      <t-button variant="outline" @click="filterDlg = false">取消</t-button>
    </div>
  </t-dialog>

  <!-- 显示列 / 行号 -->
  <t-dialog v-model:visible="colsDlg" dialog-class-name="pd-dialog" header="显示列与行号" :footer="false" width="620px">
    <div class="row wrap">
      <t-input v-model="colsSearch" class="w-240" placeholder="搜索列名 / 分组" clearable />
      <t-button size="small" variant="outline" @click="toggleAllCols(true)">全选</t-button>
      <t-button size="small" variant="outline" @click="toggleAllCols(false)">全不选</t-button>
      <t-checkbox :checked="tpl.show_row_no !== false" @change="setRowNo">显示行号</t-checkbox>
    </div>
    <p class="hint">列顺序仍可直接拖动表头调整；列宽拖表头右缘；这些都随模板保存。</p>
    <div class="cols-body">
      <t-checkbox v-for="c in colsFiltered" :key="c.id" class="pd-item" :checked="!!colsDraft[c.id]"
                  @change="v => colsDraft = Object.assign({}, colsDraft, { [c.id]: v })">
        <span class="col-group-dot" :style="{ background: GROUP_COLORS[c.group] || '#6B7280' }"></span>{{ c.group }} · {{ c.label }}
      </t-checkbox>
      <div v-if="!colsFiltered.length" class="empty">没有匹配的列</div>
    </div>
    <div class="dlg-foot">
      <t-button theme="primary" @click="applyCols">应用</t-button>
      <t-button variant="outline" @click="colsDlg=false">取消</t-button>
    </div>
  </t-dialog>

  <!-- P0：数字格式 / 行高 / 换行 -->
  <t-dialog v-model:visible="formatDlg" dialog-class-name="pd-dialog" :header="platformLabel + ' · 数字格式与行高'" :footer="false" width="860px">
    <p class="hint">格式只影响显示、复制 HTML 和 Excel，不改原始值；缺失值仍是「—」，不会变成 0。百分号只对单位为 % 的指标开放，数值不乘 100。</p>
    <div class="format-head">
      <span>指标</span><span>小数位</span><span>千分位</span><span>百分号</span>
    </div>
    <div class="format-body">
      <div v-for="c in formatColumns" :key="c.id" class="format-row">
        <span class="format-name" :title="c.group + ' · ' + c.label">{{ c.label }} <span class="hint">{{ c.unit }}</span></span>
        <t-select v-model="formatDraft[c.id].decimals" :options="decimalsOptions" class="w-100" size="small" />
        <t-checkbox v-model="formatDraft[c.id].thousands">千分位</t-checkbox>
        <t-checkbox v-model="formatDraft[c.id].percent" :disabled="c.unit !== '%'">百分比</t-checkbox>
      </div>
      <div v-if="!formatColumns.length" class="empty">当前表格还没有数值指标</div>
    </div>
    <div class="row wrap" style="margin-top:12px">
      <span class="hint">行高</span>
      <t-select v-model="rowHeightDraft" :options="rowHeightOptions" class="w-120" />
      <t-checkbox v-model="wrapDraft">自动换行（长报告名/场景名不被截断）</t-checkbox>
      <span class="hint">选「自动」时由浏览器按内容撑高；固定行高对导出 Excel 也生效。</span>
    </div>
    <div class="dlg-foot">
      <t-button theme="primary" @click="applyFormat">应用</t-button>
      <t-button variant="outline" @click="formatDlg = false">取消</t-button>
    </div>
  </t-dialog>

  <!-- 单元格级样式：只作用于当前选中的矩形区域 -->
  <t-dialog v-model:visible="cellStyleDlg" dialog-class-name="pd-dialog" :header="'单元格样式 · ' + selText" :footer="false" width="560px">
    <p class="hint">只作用于当前选中的单元格，随模板保存；网页、复制 HTML、Excel、快照共用同一份样式。不会改变原始值、排序或阈值判定。</p>
    <div class="cell-style-grid">
      <span class="hint">字形</span>
      <div class="row wrap">
        <t-checkbox v-model="cellStyleDraft.bold">加粗</t-checkbox>
        <t-checkbox v-model="cellStyleDraft.italic">斜体</t-checkbox>
      </div>
      <span class="hint">字号</span>
      <t-select v-model="cellStyleDraft.size" :options="cellFontSizeOptions" class="w-140" clearable placeholder="默认" />
      <span class="hint">字体颜色</span>
      <t-select v-model="cellStyleDraft.color" :options="cellColorOptions" class="w-160" clearable placeholder="默认" />
      <span class="hint">单元格底色</span>
      <t-select v-model="cellStyleDraft.fill" :options="cellFillOptions" class="w-160" clearable placeholder="无" />
    </div>
    <div class="dlg-foot">
      <t-button variant="outline" theme="danger" @click="clearCellStyle">清除选中样式</t-button>
      <t-button theme="primary" @click="applyCellStyle">应用</t-button>
      <t-button variant="outline" @click="cellStyleDlg = false">取消</t-button>
    </div>
  </t-dialog>

  <!-- P0：打印设置 -->
  <t-dialog v-model:visible="printDlg" dialog-class-name="pd-dialog" :header="platformLabel + ' · 打印设置'" :footer="false" width="560px">
    <p class="hint">这些设置同时用于浏览器打印、导出 Excel 的页面设置和只读快照，尽量保持同一版式。</p>
    <div class="print-grid">
      <span class="hint">纸张方向</span>
      <t-radio-group v-model="printDraft.orientation" variant="default-filled">
        <t-radio-button value="landscape">横向</t-radio-button>
        <t-radio-button value="portrait">纵向</t-radio-button>
      </t-radio-group>
      <span class="hint">页边距</span>
      <t-select v-model="printDraft.margin" :options="printMarginOptions" class="w-160" />
      <span class="hint">缩放 / 表头</span>
      <div class="row wrap">
        <t-checkbox v-model="printDraft.fit_width">缩放到一页宽</t-checkbox>
        <t-checkbox v-model="printDraft.repeat_header">每页重复表头</t-checkbox>
      </div>
      <span class="hint">页脚</span>
      <t-checkbox v-model="printDraft.footer">显示「第 x 页 / 共 y 页」</t-checkbox>
    </div>
    <div class="dlg-foot">
      <t-button theme="primary" @click="applyPrint">应用并打印</t-button>
      <t-button variant="outline" @click="printDlg = false">取消</t-button>
    </div>
  </t-dialog>

  <!-- 报告集 -->
  <t-dialog v-model:visible="setsDlg" dialog-class-name="pd-dialog" header="报告集（报告 + 模板 + 基线 + 筛选）" :footer="false" width="720px">
    <div class="row">
      <t-input v-model="setDraftName" class="w-300" placeholder="给当前这套配置起个名字，如 骑马 v1.2 回归" maxlength="40" />
      <t-button theme="primary" :loading="setLoading" @click="saveCurrentSet"><pd-icon name="save" /> 保存当前</t-button>
    </div>
    <p class="hint">保存当前平台的报告、Label 选择、模板（含列宽/隐藏列/列顺序）、主基线与表格筛选；恢复时一键还原。</p>
    <t-loading v-if="setLoading" size="small" text="读取中…" />
    <div class="sets-body">
      <div v-for="s in reportSets" :key="s.id" class="set-item">
        <div class="set-main">
          <div class="set-name">{{ s.name }}</div>
          <div class="hint">{{ s.platform }} · {{ (s.report_ids || []).length }} 份报告 · {{ s.template && (s.template.columns||[]).length || 0 }} 列 · 更新 {{ s.updated_at ? new Date(s.updated_at*1000).toLocaleString() : '—' }}</div>
        </div>
        <t-button size="small" variant="text" @click="applySet(s)"><pd-icon name="refresh" /> 恢复</t-button>
        <t-button size="small" variant="text" theme="danger" @click="deleteSet(s)"><pd-icon name="trash" /> 删除</t-button>
      </div>
      <div v-if="!setLoading && !reportSets.length" class="empty">还没有报告集，保存一套当前配置吧</div>
    </div>
    <div class="dlg-foot"><t-button variant="outline" @click="setsDlg = false">关闭</t-button></div>
  </t-dialog>

  <!-- 多报告对比 -->
  <t-dialog v-model:visible="cmpDlg" dialog-class-name="pd-dialog" header="多报告对比" :footer="false" width="92%" placement="center">
    <div class="row wrap">
      <span class="hint">分组</span>
      <t-radio-group v-model="cmpGroupBy" variant="default-filled">
        <t-radio-button value="device">按设备</t-radio-button>
        <t-radio-button value="version">按应用版本</t-radio-button>
      </t-radio-group>
      <span class="hint">对比指标</span>
      <t-select v-model="cmpMetricIds" :options="cmpMetricOptions" multiple filterable clearable class="w-360" placeholder="默认前 5 个数值指标" />
      <span class="hint">设备基线 {{ deviceBaselineRows.length }} 条 · {{ baselineRow ? '未匹配时使用主基线' : '无主基线，未匹配行不比较' }}</span>
    </div>
    <p class="hint">每个指标相对基线计算 Δ；绿=更好、红=更差（按指标好坏方向判定）。</p>
    <div v-if="!compareGroups.length" class="empty-state boxed"><div class="es-title">没有可对比的数据</div><div class="es-sub">先添加报告并选择基线；基线与自身不参与对比。</div></div>
    <div v-for="g in compareGroups" :key="g.name" class="cmp-group">
      <div class="cmp-head">{{ g.name }} <span class="hint">{{ g.rows.length }} 行</span></div>
      <table class="grid cmp-table">
        <thead><tr>
          <th>报告 · 场景</th><th>使用的基线</th><th>胜负</th>
          <th v-for="m in g.rows[0].metrics" :key="m.id">{{ m.group }} · {{ m.label }}</th>
        </tr></thead>
        <tbody>
          <tr v-for="r in g.rows" :key="r.row.key || (r.row.report_id + ':' + r.row.label_id)">
            <td class="cmp-name">{{ baselineTitle(r.row) }}</td>
            <td :title="r.base && r.base.key">{{ r.base ? baselineTitle(r.base) : '未匹配' }}</td>
            <td><span v-if="r.base" class="hint">胜 {{ r.win }} / 负 {{ r.lose }}</span><span v-else>—</span></td>
            <td v-for="m in r.metrics" :key="m.id" :class="m.cls" :title="m.id">
              <span>{{ m.v == null ? '—' : m.v }}</span>
              <span v-if="m.diff != null" class="cmp-diff">Δ{{ m.diff > 0 ? '+' : '' }}{{ Math.round(m.diff*100)/100 }}<template v-if="m.pct != null">（{{ m.pct > 0 ? '+' : '' }}{{ Math.round(m.pct*10)/10 }}%）</template></span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </t-dialog>

  <!-- 任务部分成功不是普通下载成功：保留清单，让用户看清、重试或明确接受缺失。 -->
  <t-dialog :visible="!!taskExportIssue" header="任务报告未全部就绪" :footer="false" width="min(560px, 94vw)"
            :close-on-overlay-click="false" @close="!taskExporting && (taskExportIssue = null)">
    <template v-if="taskExportIssue">
      <p v-if="taskExportIssue.detail.detail" role="alert">{{ taskExportIssue.detail.detail }}</p>
      <p role="status">请求 {{ taskExportIssue.detail.requested }} 份，成功 {{ taskExportIssue.detail.succeeded }} 份，失败 {{ taskExportIssue.detail.failed }} 份。尚未下载文件。</p>
      <ul class="task-export-errors" aria-label="缺失报告">
        <li v-for="item in taskExportIssue.detail.failures" :key="(item.account_id || '') + '|' + item.report_id"><span v-if="item.account_alias">{{ item.account_alias }} · </span>{{ item.report_id }}：{{ item.reason }}</li>
      </ul>
      <p class="hint">重试会复用已成功加载的报告。如仅导出成功项，Excel 会附上缺失清单；名单发生变化时需要重新确认。</p>
      <div class="dlg-foot row wrap">
        <t-button variant="text" :disabled="taskExporting" @click="taskExportIssue=null">取消</t-button>
        <t-button v-if="taskExportIssue.detail.succeeded" variant="outline" :disabled="taskExporting" @click="exportTask('partial')">仅导出成功的 {{ taskExportIssue.detail.succeeded }} 份</t-button>
        <t-button theme="primary" :loading="taskExporting" @click="exportTask('retry')">重试失败项</t-button>
      </div>
    </template>
  </t-dialog>

  <!-- 调整导出范围；所见范围与实际请求共用同一份行、列计算。 -->
  <t-dialog v-model:visible="exportDlg" dialog-class-name="pd-dialog pd-dialog-export" header="Excel 导出预览" :footer="false" width="720px" :close-on-overlay-click="false">
    <fieldset class="excel-scope-list" :disabled="exporting">
      <legend>数据范围</legend>
      <label v-for="item in excelScopeOptions" :key="item.value" :class="{ 'excel-scope-active': exportScopeName === item.value }">
        <input type="radio" name="excel-scope" v-model="exportScopeName" :value="item.value" :disabled="item.disabled" />
        <span><strong>{{ item.label }}</strong><small>{{ item.hint }}</small></span>
      </label>
    </fieldset>
    <div class="excel-file-options">
      <label for="excel-file-name" class="field-label">导出文件名</label>
      <input id="excel-file-name" v-model="exportFileDraft" class="report-search" type="text" maxlength="120" :placeholder="defaultFileName" :disabled="exporting" />
      <t-checkbox v-model="exportAuxiliary" :disabled="exporting">附带阈值规则和档位</t-checkbox>
      <span class="hint">有对应配置时才生成说明页；不影响表格内的判定和样式。</span>
    </div>
    <div class="excel-preview-summary" role="status" aria-live="polite">
      <strong>{{ excelPreview.rows.length }} 行 × {{ excelPreview.columns.length }} 列</strong>
      <span>{{ excelFilename(exportFileDraft) }}</span>
    </div>
    <p v-if="exportScopeName === 'all' && excelPreview.rows.length > visibleRows.length" class="hint warn">这个范围会包含当前筛选隐藏的 {{ excelPreview.rows.length - visibleRows.length }} 行。</p>
    <p v-if="exportScopeName === 'selection'" class="hint">仅导出框选范围内的可见列，不附带基线对比工作表。</p>
    <p v-if="tableLoading" class="hint">正在更新表格，暂不能下载。</p>
    <div v-else-if="excelPreview.rows.length && excelPreview.columns.length" class="excel-preview-table" role="region" aria-label="Excel 样例表格" tabindex="0">
      <table class="grid">
        <caption>样例（最多前 4 行 × 5 列，不限制实际导出范围）</caption>
        <thead><tr><th v-for="{column} in excelPreview.columns.slice(0, 5)" :key="column.id" scope="col">{{ column.label }}</th></tr></thead>
        <tbody>
          <tr v-for="row in excelPreview.rows.slice(0, 4)" :key="row.key || row.report_id + '|' + row.label_id">
            <td v-for="{column, index} in excelPreview.columns.slice(0, 5)" :key="column.id" :title="row.cells[index]?.t">{{ row.cells[index]?.t ?? '' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="hint warn">当前范围没有可导出的行或可见数据列，请更改范围或返回调整筛选和显示列。</p>
    <div class="dlg-foot">
      <t-button variant="outline" :disabled="exporting" @click="exportDlg = false">取消</t-button>
      <t-button theme="primary" :loading="exporting" :disabled="tableLoading || !excelPreview.rows.length || !excelPreview.columns.length || exporting" @click="exportExcel(exportScopeName)"><pd-icon name="download" /> 下载 Excel</t-button>
    </div>
  </t-dialog>

  <!-- 只读分享快照 -->
  <t-dialog v-model:visible="snapDlg" dialog-class-name="pd-dialog" header="分享只读快照" :footer="false" width="620px">
    <p class="hint">生成一个<b>不包含 token</b> 的静态网页；拿到链接的人在有效期内可直接查看，不需要登录 PerfDog。链接即权限，请只发给需要的人。</p>
    <div class="row"><span class="hint w-90">标题</span><t-input v-model="snapTitle" class="w-360" maxlength="100" /></div>
    <div class="row"><span class="hint w-90">有效期</span>
      <t-select v-model="snapHours" :options="[{label:'1 小时',value:1},{label:'24 小时',value:24},{label:'7 天',value:168},{label:'30 天',value:720},{label:'永久有效',value:0}]" class="w-160" />
    </div>
    <p v-if="snapHours === 0" class="hint"><pd-icon name="infinity" /> 永久快照不自动过期，建议设置访问密码；服务需要持续运行，快照文件也需保留。</p>
    <div class="row"><span class="hint w-90">访问密码</span><t-input v-model="snapPassword" type="password" class="w-240" placeholder="可留空；建议加密码" maxlength="64" /></div>
    <p class="hint">快照会按当前表格筛选导出可见行；表格样式与模板一致。服务端仅保存静态 HTML，过期自动失效。</p>
    <div v-if="snapResult" class="msg ok">
      <div>已生成，<template v-if="snapResult.expires === 0"><pd-icon name="infinity" /> 永久有效</template><template v-else>有效期至 {{ new Date(snapResult.expires*1000).toLocaleString() }}</template><template v-if="snapResult.password">（需要密码）</template></div>
      <div class="row">
        <a class="link" :href="snapResult.url" target="_blank" rel="noopener noreferrer">{{ snapResult.url }}</a>
        <t-button size="small" variant="outline" @click="copySnapUrl">复制链接</t-button>
      </div>
    </div>
    <div class="dlg-foot">
      <t-button theme="primary" :loading="snapCreating" @click="createSnapshot">生成快照</t-button>
      <t-button variant="outline" @click="snapDlg=false">关闭</t-button>
    </div>
  </t-dialog>
</div>
`;

/* ------------------------------------------------------------------ 应用 */
const app = createApp({
  mixins: [WorkbookBridge],
  template: TEMPLATE,
  data() {
    return {
      BUILTIN,
      GROUP_COLORS,
      // 登录 / 个人设置
      token: localStorage.getItem('pd_token') || '',
      user: null,
      settings: { aliases: {}, connections: {} },
      // 多账号：token 只在浏览器 localStorage；请求时放 header，服务端不落盘
      accounts: [],
      accountStats: null,
      accountDlg: false,
      accountDraft: [],
      accountSaving: false,
      accountMsg: '',
      accountErr: false,
      workspaceId: localStorage.getItem('pd_workspace') || '',
      multiMode: false,
      pasteAccountId: '',
      logging: false,
      tokenDlg: false,
      tokenInput: '',
      tokenMsg: '',
      tokenErr: false,
      tokenShow: false,
      manualDlg: false,
      manualUrl: '/guide',
      mcpDlg: false,
      mcpReportId: '',
      mcpReportAccountId: '',
      sidebarCollapsed: initialSidebarState(),
      workspaceView: workspaceViewFromHash(typeof window === 'undefined' ? '' : window.location?.hash) || 'import',
      workspaceNavSeq: 0,
      workspaceLayout: initialWorkspaceLayout(),
      tableCellDetail: null,
      // 先给第一次使用的人一张轻量原表；曾主动选择工作簿的用户仍直接进工作簿。
      resultRenderer: localStorage.getItem('pd_result_renderer') === 'univer' ? 'univer' : 'legacy',

      // 报告
      reports: [],
      reportQueries: {},
      activePlatform: 'Android',
      platformDrafts: {},        // 每个平台独立保存未保存的列/阈值/档位，切换不丢
      switchingPlatform: false,
      referenceReportId: '',
      catalogLoading: false,
      platformRequestSeq: 0,
      catalogRequestSeq: 0,
      tableRequestSeq: 0,
      sel: {},          // report_id -> {all:boolean, labels:[id]}
      errors: [],
      resolving: false,
      linksText: '',
      password: '',
      passwordOpen: false,
      resolveMsg: '',
      reportErrorsFromImport: false,

      // 按任务选择
      srcTab: 'paste',
      tasks: [],
      taskId: 0,
      casePlat: 1,
      caseDevice: '',
      caseName: '',
      caseProject: '',
      caseAdv: false,
      caseAppVersion: '',
      caseVersionCode: '',
      caseCpu: '',
      caseGpu: '',
      caseOs: '',
      casePkg: '',
      caseType: 0,
      caseOptions: { version_names: [], version_codes: [], models: [], cpu_types: [], gpu_types: [], os_versions: [] },
      caseOptLoading: false,
      casePickingAll: false,
      _caseOptSeq: 0,
      _caseOptKey: '',
      cases: [],
      caseCount: 0,
      casePage: 1,
      caseMsg: '',
      caseLoading: false,
      picked: {},
      caseAccountMap: {},         // report_id -> account_id，添加时恢复来源
      caseRequestSeq: 0,          // 请求序号：防止慢返回覆盖新结果
      caseConn: {},               // 列表里的自动推断结果（人工标记仍在 settings.connections）
      caseConnDone: {},
      caseConnLoading: false,
      caseConnSeq: 0,
      caseConnError: '',
      _caseConnAbort: null,
      // 收藏 / 上次筛选（都存在个人设置里，跨浏览器生效）
      favorites: { tasks: [], projects: [] },
      savedCaseFilters: { task_id: 0, platform: 0 },

      // 指标目录 / 模板
      catalog: null,
      tpl: {
        columns: DEFAULT_COLUMNS.slice(), rules: [], tiers: [], styles: { fail: 'red_bold', pass: 'none' },
        formats: {}, wrap_text: false, row_height: 'auto', cell_styles: {},
        print: { orientation: 'landscape', fit_width: true, repeat_header: true, margin: 'normal', footer: true },
      },
      tplKey: BUILTIN,
      dirty: false,
      templates: { personal: [], shared: [] },
      styleFail: 'red_bold',
      stylePass: 'none',

      // 参数显示设置
      paramsDlg: false,
      draft: {},
      paramSearch: '',
      paramHideNA: true,
      folded: { 'GPU Counter': true, '基础信息': true, '判定': true },

      // 阈值规则
      rulesDlg: false,
      rulesDraft: [],

      // 档位
      tiersDlg: false,
      tierDraft: [],
      aliasDraft: {},
      extraDevs: [],
      tierNew: '',
      devNew: '',
      devicesSeen: {},

      // 模板管理
      tplDlg: false,
      tplSearch: '',
      creating: false,
      newTplName: '',
      newTplBase: 'blank',
      renamingKey: '',
      renamingName: '',
      saveAsDlg: false,
      saveAsName: '',
      saveAsShared: false,

      // 表格
      table: null,
      sorts: [],              // 多列排序：[{col,dir}]，按住 Shift 点表头可追加
      onlyFail: false,
      selRange: null,
      dragging: false,
      fileName: '',
      exporting: false,
      exportDlg: false,
      exportScopeName: 'filtered',
      exportFileDraft: '',
      exportAuxiliary: true,
      tableLoading: false,
      copyWithHeader: true,   // 复制时是否带列名（也可以只复制选中的单元格）
      copyWithBorder: true,   // 复制 HTML 时是否写入单元格框线
      copyBorderWidth: 'thin', // 复制边框：hairline/thin/medium/thick/dashed/dotted/double
      copyBorderWidthOptions: [
        { label: '最细', value: 'hairline' },
        { label: '细线', value: 'thin' },
        { label: '中等', value: 'medium' },
        { label: '粗线', value: 'thick' },
        { label: '虚线', value: 'dashed' },
        { label: '点线', value: 'dotted' },
        { label: '双线', value: 'double' },
      ],
      copyPreviewDlg: false,
      tableSearch: '',        // 表格搜索（空格分隔多个关键字，需同时命中）
      dragCol: -1,            // 正在拖动的列下标
      dragOver: -1,           // 拖到哪一列上（用于显示插入位置）
      // 表格：行筛选 / 冻结列 / 基线 / 导出 PNG
      colFilters: {},         // 列 ID → 文本多选、闭区间或仅无数据；搜索与失败开关独立叠加
      filterDlg: false,
      filterDraft: [],
      filterColumnId: '',    // 空为批量编辑；列头打开时只修改这一列的条件
      filterError: '',
      freezeCol: -1,          // -1=不冻结；>=0 表示冻结到第 N 列（含）
      colLefts: [],
      baselineKeys: [],       // 多基线：同一设备优先匹配自己的基线
      baselineKey: '',        // 主基线（导出/对比视图用）
      pngLoading: false,
      pngCaptureRows: false,
      printCaptureRows: false,
      page: 1,
      pageSize: initialPreviewPageSize(), // 0 仍代表用户主动选择“不分页”；不改变全量 Excel 的范围。
      colsDlg: false,
      colsDraft: {},
      colsSearch: '',
      // P0：数字格式 / 行高换行 / 打印
      formatDlg: false,
      formatDraft: {},
      rowHeightDraft: 'auto',
      wrapDraft: false,
      decimalsOptions: [
        { label: '默认', value: '' }, { label: '0 位', value: '0' }, { label: '1 位', value: '1' },
        { label: '2 位', value: '2' }, { label: '3 位', value: '3' }, { label: '4 位', value: '4' },
      ],
      rowHeightOptions: [
        { label: '自动', value: 'auto' }, { label: '20 px', value: 20 }, { label: '24 px', value: 24 },
        { label: '28 px', value: 28 }, { label: '32 px', value: 32 }, { label: '36 px', value: 36 },
        { label: '40 px', value: 40 }, { label: '48 px', value: 48 }, { label: '56 px', value: 56 },
        { label: '64 px', value: 64 }, { label: '72 px', value: 72 },
      ],
      printDlg: false,
      printDraft: { orientation: 'landscape', fit_width: true, repeat_header: true, margin: 'normal', footer: true },
      printOrientationOptions: [{ label: '横向', value: 'landscape' }, { label: '纵向', value: 'portrait' }],
      printMarginOptions: [{ label: '普通', value: 'normal' }, { label: '窄边距', value: 'narrow' }],
      // 单元格级样式：按选区缓存到模板 cell_styles，行标识用 key（账号|报告|Label）
      cellStyleDlg: false,
      cellStyleDraft: { bold: false, italic: false, size: '', color: '', fill: '' },
      cellFontSizeOptions: [
        { label: '默认', value: '' }, { label: '10 px', value: 10 }, { label: '11 px', value: 11 },
        { label: '12 px', value: 12 }, { label: '14 px', value: 14 }, { label: '16 px', value: 16 },
        { label: '18 px', value: 18 }, { label: '20 px', value: 20 }, { label: '24 px', value: 24 },
      ],
      cellColorOptions: [
        { label: '默认', value: '' }, { label: '红色', value: '#C00000' },
        { label: '橙色', value: '#C55A11' }, { label: '绿色', value: '#047857' },
        { label: '蓝色', value: '#0052D9' }, { label: '灰色', value: '#6B7280' },
      ],
      cellFillOptions: [
        { label: '无', value: '' }, { label: '浅黄', value: '#FFF2CC' },
        { label: '浅红', value: '#FCE4D6' }, { label: '浅绿', value: '#E2EFDA' },
        { label: '浅蓝', value: '#DDEBF7' }, { label: '浅灰', value: '#F2F2F2' },
      ],
      // 报告集
      setsDlg: false,
      reportSets: [],
      setLoading: false,
      setDraftName: '',
      // 多报告对比
      cmpDlg: false,
      cmpGroupBy: 'device',
      cmpMetricIds: [],
      cmpBaselineKey: '',
      // 只读分享快照
      snapDlg: false,
      snapTitle: '',
      snapHours: 24,
      snapPassword: '',
      snapCreating: false,
      snapResult: null,
      // 任务级批量导出
      taskExporting: false,
      taskExportIssue: null,
      taskSplit: true,
    };
  },

  computed: {
    workspacePlatforms() {
      // 固定平台保持顺序且保留零计数。其他平台按首次出现顺序追加，同一轮统计各平台报告数。
      const platforms = new Map(WORK_PLATFORMS.map(p => [p.value, { ...p, count: 0 }]));
      for (const { platform } of this.reports) {
        if (!platform) continue;
        if (!platforms.has(platform)) platforms.set(platform, { label: platform, value: platform, count: 0 });
        platforms.get(platform).count++;
      }
      return [...platforms.values()];
    },
    platformLabel() { return this.activePlatform === 'Windows' ? 'PC（Windows）' : this.activePlatform; },
    isMobilePlatform() { return ['Android', 'iOS', 'HarmonyOS'].includes(this.activePlatform); },
    platformCode() { return ({Android:1,iOS:2,Windows:4,HarmonyOS:7,Switch:3,PlayStation:5,Xbox:6})[this.activePlatform] || 1; },
    activeReports() { return this.reports.filter(r => r.platform === this.activePlatform); },
    reportQuery: {
      get() { return this.reportQueries[this.activePlatform] || ''; },
      set(value) { this.reportQueries[this.activePlatform] = value; },
    },
    reportSearchIndex() {
      return this.activeReports.map(report => [report, [report.case_name, report.report_id, report.device,
        this.aliasOf(report.device), report.app_version, report.account_alias, report.os].join(' ').toLowerCase()]);
    },
    filteredActiveReports() {
      const terms = this.reportQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
      if (!terms.length) return this.activeReports;
      return this.reportSearchIndex.filter(([, text]) => terms.every(term => text.includes(term))).map(([report]) => report);
    },
    referenceReportOptions() { return this.activeReports.map(r => ({ label: r.case_name + ' · ' + this.aliasOf(r.device), value: r.report_id })); },
    styleOptions() { return STYLE_OPTIONS; },
    /* 规则里的样式下拉多一个「默认」：表示沿用模板的默认超阈值/达标样式 */
    ruleStyleOptions() { return [{ label: '默认', value: 'default' }].concat(STYLE_OPTIONS); },
    opOptions() { return OPS; },
    baseOptions() {
      return [{ label: '空白（默认列）', value: 'blank' }, { label: '复制默认模板', value: 'default' },
        { label: '复制当前模板', value: 'current' }];
    },
    accountOptions() {
      return this.accounts.map(a => ({ label: (a.alias || '账号') + '（' + (a.account_id || '').slice(0, 6) + '…）', value: a.account_id }));
    },
    taskOptions() {
      return [{ label: '全部任务', value: 0 }].concat(this.tasks.map(t => ({
        label: (this.multiMode && t.account_alias ? (t.account_alias + ' · ') : '')
          + t.task_name + (t.creator ? '（' + t.creator + '）' : ''),
        value: this.multiMode ? (t.task_key || t.task_id) : t.task_id,
      })));
    },
    platOptions() {
      return [{ label: '全部平台', value: 0 }, { label: 'Android', value: 1 }, { label: 'iOS', value: 2 },
        { label: 'HarmonyOS', value: 7 }, { label: 'Windows', value: 4 }];
    },
    tplOptions() {
      const p = this.templates.personal.map(t => ({ label: '个人 · ' + t.name, value: 'p:' + t.name }));
      const s = this.templates.shared.map(t => ({
        label: '团队 · ' + t.name + (t.mine ? '' : '（' + (t.owner_name || '他人') + '）'), value: 's:' + t.name,
      }));
      return [{ label: this.platformLabel + ' · 默认模板', value: BUILTIN }].concat(p, s);
    },
    columns() { return this.table ? this.table.columns : []; },
    formatColumns() { return this.columns.filter(c => c.kind === 'metric'); },
    tableStyle() {
      return { whiteSpace: this.tpl.wrap_text ? 'normal' : 'nowrap' };
    },
    rowStyle() {
      return this.tpl.row_height && this.tpl.row_height !== 'auto'
        ? { height: Number(this.tpl.row_height) + 'px' } : {};
    },
    hiddenCols() { return new Set(this.tpl && this.tpl.hidden_columns || []); },
    showRowNo() { return !this.tpl || this.tpl.show_row_no !== false; },
    freezeEdge() {
      // 最后一个可见冻结列才有分隔线；隐藏冻结目标列时，退回最近的可见列。
      for (let ci = Math.min(this.freezeCol, this.columns.length - 1); ci >= 0; ci--) {
        if (!this.isHidden(this.columns[ci])) return ci;
      }
      return -1;
    },
    columnGroups() {
      const out = [];
      this.columns.filter(c => !this.isHidden(c)).forEach(c => {
        const last = out[out.length - 1];
        if (last && last.name === c.group) last.span += 1;
        else out.push({ name: c.group, span: 1, color: GROUP_COLORS[c.group] || '#6B7280' });
      });
      return out;
    },
    /** 表格排序：sorts=[{col,dir}]，第一列为主排序，其次按追加顺序稳定比较 */
    sort() { return this.sorts.length ? this.sorts[0] : null; },
    addedReportIds() { return new Set(this.reports.map(r => r.report_id)); },
    visibleRows() {
      if (!this.table) return [];
      let rows = this.table.rows.slice();
      // 按列 ID 预编译规则：移动列/隐藏列不会把条件误用到别的列，也不在每行重复建集合。
      const active = this.activeColumnFilters;
      if (active.length) {
        rows = rows.filter(row => active.every(f => {
          const value = row.cells[f.index]?.v;
          if (f.choices) return value != null && f.choices.has(String(value));
          // 用原始值而非显示文本；0 是有效数据，空值不能被 Number(null) 误读成 0。
          const n = this.filterNumber(value);
          if (f.onlyMissing) return n === null;
          return n !== null && (f.min === null || n >= f.min) && (f.max === null || n <= f.max);
        }));
      }
      if (this.onlyFail) rows = rows.filter(r => r.verdict === 'fail');
      // 表格搜索：空格分隔的多个关键字需同时命中（跨所有列，忽略大小写）
      if (this.searchTokens.length) {
        const toks = this.searchTokens;
        rows = rows.filter(r => {
          if (!this._searchTextCache) this._searchTextCache = new WeakMap();
          let hay = this._searchTextCache.get(r);
          if (hay === undefined) {
            hay = r.cells.map(c => (c.t == null ? '' : String(c.t))).join(' ').toLowerCase();
            this._searchTextCache.set(r, hay);
          }
          return toks.every(t => hay.includes(t));
        });
      }
      return this.sortResultRows(rows);
    },
    pageCount() {
      if (!this.pageSize) return 1;
      return Math.max(1, Math.ceil(this.visibleRows.length / this.pageSize));
    },
    pageOffset() {
      if (!this.pageSize || this.pngCaptureRows || this.printCaptureRows) return 0;
      return (Math.min(this.page, this.pageCount) - 1) * this.pageSize;
    },
    pageRows() {
      const rows = this.displayRows;
      if (!this.pageSize || this.pngCaptureRows || this.printCaptureRows) return rows;
      return rows.slice(this.pageOffset, this.pageOffset + this.pageSize);
    },
    /** 多基线：每台设备都优先用自己的基线行；没有设备基线时回落到主基线 */
    baselineIndex() { return indexBaselineRows(this.table?.rows || []); },
    deviceBaselineRows() {
      return [...new Set(this.baselineKeys.map(k => this.baselineIndex.get(k)).filter(Boolean))];
    },
    baselineMap() {
      const map = new Map();
      for (const row of this.deviceBaselineRows) {
        for (const code of baselineDevices(row)) if (!map.has(code)) map.set(code, row);
      }
      return map;
    },
    baselineRow() {
      return this.baselineKey ? this.baselineIndex.get(this.baselineKey) || null : null;
    },
    baselineColumnIds() { return Object.fromEntries((this.table?.columns || []).map((c, i) => [c.id, i])); },
    /** 指标元信息（好/坏方向），基线对比上色用 */
    metricMeta() {
      const map = {};
      if (this.catalog) {
        this.catalog.groups.forEach(g => g.items.forEach(it => { map[it.id] = it; }));
      }
      return map;
    },
    /** 基线下拉：每一行（报告 · 场景）都可以当基线 */
    baselineOptions() {
      if (!this.table) return [{ label: '不对比', value: '' }];
      return [{ label: '不对比', value: '' }].concat(this.table.rows.map(r => ({
        label: this.baselineTitle(r), value: baselineRowKey(r),
      })));
    },
    freezeOptions() {
      return [{ label: '不冻结', value: -1 }].concat(this.columns.map((c, i) => ({ label: c.label, value: i })));
    },
    pageSizeOptions() {
      return [{ label: '不分页', value: 0 }, { label: '50 行/页', value: 50 },
        { label: '100 行/页', value: 100 }, { label: '200 行/页', value: 200 }];
    },
    visibleColCount() { return this.columns.filter(c => !this.isHidden(c)).length + (this.showRowNo ? 1 : 0); },
    colsFiltered() {
      const q = this.colsSearch.trim().toLowerCase();
      return this.columns.filter(c => !q || (c.label || '').toLowerCase().includes(q) || (c.group || '').toLowerCase().includes(q));
    },
    cmpMetricOptions() {
      return this.columns.map((c, i) => ({ c, i })).filter(x => x.c.kind === 'metric')
        .map(x => ({ label: x.c.group + ' · ' + x.c.label, value: x.c.id }));
    },
    /** 多报告对比：按设备/应用版本分组，每个指标相对各自基线算 Δ 与胜负 */
    compareGroups() {
      if (!this.table) return [];
      const ids = this.cmpMetricIds.length ? this.cmpMetricIds : this.cmpMetricOptions.slice(0, 5).map(o => o.value);
      const idx = {};
      this.columns.forEach((c, i) => { idx[c.id] = i; });
      const gkey = (row) => {
        if (this.cmpGroupBy === 'version') {
          const ci = idx['info:app_version'];
          return ci == null ? (row.device || '') : String(row.cells[ci] && row.cells[ci].t || '未知版本');
        }
        return row.device || row.device_model || '未知设备';
      };
      const groups = {};
      this.displayRows.filter(r => !r.isBaseline).forEach(row => {
        const base = this.baselineFor(row);
        const k = gkey(row);
        if (!groups[k]) groups[k] = { name: k, rows: [] };
        let win = 0, lose = 0;
        const metrics = ids.map(id => {
          const ci = idx[id];
          const col = this.columns[ci];
          const c = row.cells[ci] || {};
          const bc = base ? (base.cells[ci] || {}) : {};
          const v = typeof c.v === 'number' ? c.v : null;
          const bv = typeof bc.v === 'number' ? bc.v : null;
          const diff = v != null && bv != null ? v - bv : null;
          const pct = diff != null && bv ? diff / bv * 100 : null;
          const good = (this.metricMeta[id] || {}).good;
          let cls = '';
          if (diff != null && good === 'high') cls = diff > 0 ? 'better' : diff < 0 ? 'worse' : '';
          else if (diff != null && good === 'low') cls = diff < 0 ? 'better' : diff > 0 ? 'worse' : '';
          if (cls === 'better') win += 1; else if (cls === 'worse') lose += 1;
          return { id, label: col ? col.label : id, group: col ? col.group : '', v, bv, diff, pct, cls, good };
        });
        groups[k].rows.push({ row, base, win, lose, metrics });
      });
      return Object.keys(groups).map(k => groups[k]);
    },
    activeColumnFilters() {
      return this.columns.flatMap((column, index) => {
        const f = this.colFilters[column.id];
        if (!this.filterActiveFor(f)) return [];
        return [{
          column, index, choices: f.kind === 'values' ? new Set(f.values.map(String)) : null,
          min: this.filterNumber(f.min), max: this.filterNumber(f.max), onlyMissing: f.kind === 'range' && f.onlyMissing === true,
        }];
      });
    },
    activeFilterCount() { return this.activeColumnFilters.length; },
    singleFilterOptions() {
      const draft = this.filterColumnId && this.filterDraft[0];
      if (!draft || draft.kind !== 'values') return { shown: [], selected: new Set(), total: 0 };
      const query = draft.query.trim().toLowerCase();
      const matches = query ? draft.options.filter(opt => opt.label.toLowerCase().includes(query)) : draft.options;
      // 单列面板只渲染前 100 个，但搜索面向完整列表；避免上千个按钮挤进 DOM。
      return { shown: matches.slice(0, 100), selected: new Set(draft.values), total: matches.length };
    },
    activeFilterChips() {
      const chips = this.activeColumnFilters.map(f => {
        const summary = f.choices ? [...f.choices].map(value => this.filterValueLabel(f.column.id, value)) : [];
        const detail = f.choices ? summary.slice(0, 2).join('、') + (summary.length > 2 ? ' 等 ' + summary.length + ' 项' : '')
          : f.onlyMissing ? '仅无数据' : [f.min === null ? '' : '≥ ' + f.min, f.max === null ? '' : '≤ ' + f.max].filter(Boolean).join(' 且 ');
        return { key: 'column:' + f.column.id, kind: 'column', id: f.column.id, label: f.column.label + '：' + detail };
      });
      if (this.searchActive) chips.push({ key: 'search', kind: 'search', label: '搜索：' + this.tableSearch.trim() });
      if (this.onlyFail) chips.push({ key: 'fail', kind: 'fail', label: '只看不合格' });
      return chips;
    },
    searchTokens() {
      return this.tableSearch.trim().toLowerCase().split(/\s+/).filter(Boolean);
    },
    searchActive() { return this.searchTokens.length > 0; },
    /** 基线行被「行筛选」隐藏时提示一下，避免用户以为差值没生效 */
    baselineHidden() {
      const selected = [this.baselineRow, ...this.deviceBaselineRows].filter(Boolean);
      if (!selected.length) return false;
      const visible = new Set(this.visibleRows.map(baselineRowKey));
      return selected.some(r => !visible.has(baselineRowKey(r)));
    },
    /** 渲染用：在 visibleRows 基础上给非基线行追加差值（不改原始数据，复制仍是纯值） */
    displayRows() {
      const rows = this.visibleRows;
      if (!this.baselineKeys.length && !this.baselineKey) return rows;
      return rows.map(row => {
        const base = this.baselineFor(row);
        if (!base) return row;
        if (baselineRowKey(row) === baselineRowKey(base)) {
          return Object.assign({}, row, { isBaseline: true });
        }
        const cells = row.cells.map((c, ci) => {
          const col = this.columns[ci];
          if (!col || col.kind !== 'metric' || typeof c.v !== 'number') return c;
          const bc = base.cells[ci];
          if (!bc || typeof bc.v !== 'number') return c;
          const diff = c.v - bc.v;
          const pct = bc.v !== 0 ? (diff / bc.v * 100) : null;
          const good = (this.metricMeta[col.id] || {}).good;
          let cls = '';
          if (good === 'high') cls = diff > 0 ? 'better' : diff < 0 ? 'worse' : '';
          else if (good === 'low') cls = diff < 0 ? 'better' : diff > 0 ? 'worse' : '';
          return Object.assign({}, c, { diff, pct, diff_cls: cls });
        });
        return Object.assign({}, row, { cells, baseLabel: this.baselineTitle(base) });
      });
    },
    copyPreviewHtml() {
      if (!this.copyPreviewDlg || !this.table || !this.visibleRows.length) return '';
      const r = this.normRange() || { r1: 0, r2: this.visibleRows.length - 1, c1: 0, c2: this.columns.length - 1 };
      const m = this.buildCopyMatrix({ ...r, r2: Math.min(r.r2, r.r1 + 19) });
      return this.matrixToHtml(m, this.copyWithHeader, true);
    },
    summary() { return this.table ? this.table.summary : null; },
    selText() {
      if (!this.selRange) return '';
      const r = this.normRange();
      return (r.r2 - r.r1 + 1) + '×' + (r.c2 - r.c1 + 1);
    },
    pickedCount() { return Object.keys(this.picked).filter(k => this.picked[k]).length; },
    /** 是否处于筛选状态：决定空列表时提示「没有符合条件」还是「任务下没有报告」 */
    filterActive() {
      return !!(this.caseProject || (this.caseDevice || '').trim() || this.caseName.trim()
        || this.caseAppVersion || this.caseVersionCode || this.caseCpu || this.caseGpu
        || this.caseOs || this.casePkg.trim() || this.caseType);
    },
    caseTypeOptions() {
      return [{ label: '全部类型', value: 0 }, { label: '普通', value: 1 },
        { label: 'Pro', value: 2 }, { label: '网络', value: 3 }];
    },
    caseDeviceOptions() { return this.caseOptList(this.caseOptions.models, '全部设备'); },
    caseAppVersionOptions() { return this.caseOptList(this.caseOptions.version_names); },
    caseVersionCodeOptions() { return this.caseOptList(this.caseOptions.version_codes); },
    caseCpuOptions() { return this.caseOptList(this.caseOptions.cpu_types); },
    caseGpuOptions() { return this.caseOptList(this.caseOptions.gpu_types); },
    caseOsOptions() { return this.caseOptList(this.caseOptions.os_versions); },
    /** 项目下拉：收藏的项目 + 当前列表里出现过的项目 */
    projectOptions() {
      const set = new Set((this.favorites.projects || []).slice());
      this.cases.forEach(c => { if (c.project) set.add(c.project); });
      return [{ label: '全部项目', value: '' }].concat(Array.from(set).sort().map(p => ({ label: p, value: p })));
    },
    favoriteTasks() { return this.favorites.tasks || []; },
    favoriteProjects() { return this.favorites.projects || []; },
    /** 导出文件名占位：模板名 + 时间，用户不填就用它 */
    defaultFileName() {
      const t = this.findTpl(this.tplKey);
      const name = this.tplKey === BUILTIN || !t ? 'PerfDog' : t.name;
      const d = new Date();
      const p = (n) => String(n).padStart(2, '0');
      return name + '_' + this.activePlatform + '_' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '_' + p(d.getHours()) + p(d.getMinutes()) + '.xlsx';
    },
    univerData() {
      // 仅把 iframe 隐藏并不够：深度监听仍会拷贝/遍历所有单元格。原表模式不构造投影。
      if (this.resultRenderer !== 'univer' || !this.table || this.tableLoading || !this.visibleRows.length || !this.excelVisibleColumns.length) return null;
      const entries = this.excelVisibleColumns;
      const rows = this.visibleRows.map(r => Object.assign({}, r, {cells: entries.map(e => r.cells[e.index])}));
      return {
        storageKey: (this.multiMode ? 'workspace:' + this.workspaceId : 'user:' + (this.user && this.user.uid)) + ':' + this.activePlatform,
        title: 'PerfDog ' + this.platformLabel + ' 性能分析', template: this.tpl,
        table: {columns: entries.map(e => e.column), rows},
      };
    },
    excelVisibleColumns() {
      // 保留原单元格的下标供取样/框选相交使用；网页行号不属于数据列。
      return this.columns.map((column, index) => ({column, index})).filter(({column}) => !this.isHidden(column));
    },
    excelPreview() {
      return this.exportDlg ? this.excelScope(this.exportScopeName) : { rows: [], columns: [] };
    },
    excelScopeOptions() {
      const selected = this.excelScope('selection');
      return [
        { value: 'filtered', label: '筛选后的全部行', hint: '不限当前页，与一键导出一致' },
        { value: 'page', label: '当前页', hint: this.pageSize ? '只导出原表预览的第 ' + Math.min(this.page,this.pageCount) + ' 页（每页 ' + this.pageSize + ' 行）' : '原表未分页，与筛选后的全部行相同' },
        { value: 'selection', label: '仅导出选区', hint: '只保留框选行和对应的可见列', disabled: !selected.rows.length || !selected.columns.length },
        { value: 'all', label: '未筛选全部行', hint: '忽略筛选，仍保留排序与显示列' },
      ];
    },
    caseAllPicked() {
      const addable = this.cases.filter(c => !this.isAdded(c.report_id));
      return addable.length > 0 && addable.every(c => this.picked[c.report_id]);
    },
    caseSomePicked() {
      const addable = this.cases.filter(c => !this.isAdded(c.report_id));
      const n = addable.filter(c => this.picked[c.report_id]).length;
      return n > 0 && n < addable.length;
    },
    paramCount() { return Object.keys(this.draft).filter(k => this.draft[k]).length; },
    paramGroups() {
      if (!this.catalog) return [];
      const q = this.paramSearch.trim().toLowerCase();
      const groups = this.catalog.groups.map(g => {
        const items = g.items.filter(it => {
          // 参考报告无数据就隐藏，即便旧模板曾经选过，也不追加其它平台或自造项。
          if (this.paramHideNA && this.activeReports.length && !(it.available || []).length
              && g.name !== '基础信息' && g.name !== '判定') return false;
          return !q || (it.label || '').toLowerCase().includes(q) || (it.desc || '').toLowerCase().includes(q);
        });
        return { name: g.name, items };
      }).filter(g => g.items.length);
      // 原生性能参数在前，工具额外的报告信息/判定列折叠放底部。
      return groups.filter(g => g.name !== '基础信息' && g.name !== '判定')
        .concat(groups.filter(g => g.name === '基础信息' || g.name === '判定'));
    },
    visibleParamIds() {
      const ids = [];
      this.paramGroups.forEach(g => g.items.forEach(it => ids.push(it.id)));
      return ids;
    },
    paramAllOn() { return this.visibleParamIds.length > 0 && this.visibleParamIds.every(id => this.draft[id]); },
    paramSomeOn() {
      const n = this.visibleParamIds.filter(id => this.draft[id]).length;
      return n > 0 && n < this.visibleParamIds.length;
    },
    scopeOptions() {
      const plats = [this.activePlatform];
      return [{ label: '全部', value: 'all' }]
        .concat(plats.map(p => ({ label: '平台: ' + p, value: 'platform:' + p })))
        .concat(this.tpl.tiers.map(t => ({ label: '档位: ' + t.name, value: 'tier:' + t.name })));
    },
    metricOptions() {
      if (!this.catalog) return [];
      const out = [];
      this.catalog.groups.forEach(g => {
        if (g.name === '基础信息' || g.name === '判定') return;
        g.items.forEach(it => out.push({ label: g.name + ' · ' + it.label, value: it.id }));
      });
      return out;
    },
    tierOptions() { return [{ label: '未分档', value: '' }].concat(this.tpl.tiers.map(t => ({ label: t.name, value: t.name }))); },
    devices() {
      const m = new Map();
      Object.entries(this.devicesSeen || {}).forEach(([d, p]) => { if (p === this.activePlatform) m.set(d, p); });
      this.activeReports.forEach(r => m.set(r.device, r.platform));
      this.extraDevs.forEach(d => { if (!m.has(d)) m.set(d, ''); });
      this.tierDraft.forEach(t => (t.devices || []).forEach(d => { if (!m.has(d)) m.set(d, ''); }));
      Object.keys(this.aliasDraft).forEach(d => { if (!m.has(d)) m.set(d, ''); });
      return Array.from(m.entries()).filter(([d]) => d).map(([model, platform]) => ({ model, platform }))
        .sort((a, b) => String(a.platform).localeCompare(String(b.platform)) || a.model.localeCompare(b.model));
    },
    filteredTpls() {
      const q = this.tplSearch.trim().toLowerCase();
      const rows = [];
      if (!q) rows.push({ key: BUILTIN, name: this.platformLabel + ' 默认模板', shared: false, mine: false, builtin: true, columns: this.blankTpl().columns.length, rules: 0, updated: '' });
      const push = (list, shared) => list.forEach(t => {
        if (q && !t.name.toLowerCase().includes(q)) return;
        rows.push({ key: (shared ? 's:' : 'p:') + t.name, name: t.name, shared, mine: t.mine !== false, builtin: false,
          columns: (t.columns || []).length, rules: (t.rules || []).length, migrated: !!t.migrated,
          updated: t.updated_at ? new Date(t.updated_at * 1000).toLocaleString() : '' });
      });
      push(this.templates.personal, false);
      push(this.templates.shared, true);
      return rows;
    },
  },

  methods: {
    openMcpWorkbench(report) {
      this.mcpReportId = report?.report_id || '';
      this.mcpReportAccountId = report?.account_id || '';
      this.mcpDlg = true;
    },
    setWorkspaceLayout(mode) {
      if (!['single', 'steps'].includes(mode) || mode === this.workspaceLayout) return;
      this.workspaceLayout = mode;
      // 布局只切换显隐，不重建表单；切换瞬间的导入请求也不再抢导航。
      this.workspaceNavSeq++;
      try { localStorage.setItem(WORKSPACE_LAYOUT_PREF, mode); }
      catch (e) { /* 本次切换仍然生效 */ }
    },
    syncWorkspaceHash() {
      const hash = window.location.hash;
      const view = hash ? workspaceViewFromHash(hash) : 'import';
      if (view && view !== this.workspaceView) { this.workspaceNavSeq++; this.workspaceView = view; }
      if (view && hash) this.$nextTick(() => {
        if (window.location.hash === hash) this.$refs[`${view}View`]?.scrollIntoView({ block: 'start' });
      });
    },
    onWorkspaceLink(event) {
      if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const hash = event.target?.closest('a[href^="#workspace-"]')?.getAttribute('href');
      const view = workspaceViewFromHash(hash);
      if (!view) return;
      event.preventDefault();
      this.openWorkspaceView(view);
    },
    openWorkspaceView(view) {
      // 手动导航与导入完成共用地址、焦点和滚动逻辑，浏览器后退仍可回到导入页。
      const hash = '#workspace-' + view;
      if (hash !== window.location?.hash) window.history?.pushState(null, '', hash);
      if (view !== this.workspaceView) this.workspaceNavSeq++;
      this.workspaceView = view;
      this.$nextTick(() => {
        if (this.workspaceView !== view) return;
        const section = this.$refs[`${view}View`];
        section?.focus({ preventScroll: true });
        section?.scrollIntoView({ block: 'start' });
      });
    },
    toggleSidebar() {
      this.sidebarCollapsed = !this.sidebarCollapsed;
      try { localStorage.setItem(SIDEBAR_PREF, this.sidebarCollapsed ? '1' : '0'); }
      catch (e) { /* 手动状态仍在内存中生效 */ }
    },
    closeSidebarOnNarrow() {
      // 窄屏覆盖层随导航关闭，但不改用户主动点击开关时保存的偏好。
      if (sidebarIsNarrow()) this.sidebarCollapsed = true;
    },
    closeSidebarFromOverlay() {
      this.closeSidebarOnNarrow();
      this.$refs.sidebarToggle?.focus();
    },
    onSidebarEscape(event) {
      if (!this.sidebarCollapsed && sidebarIsNarrow() && !event.defaultPrevented) this.closeSidebarFromOverlay();
    },
    /* ---------------- 平台工作区 ---------------- */
    platformIcon(p) {
      if (p === 'iOS') return 'apple';
      if (p === 'Windows') return 'monitor';
      return 'phone';                       // Android / HarmonyOS 及其他移动平台
    },
    reportCount(p) { return this.reports.filter(r => r.platform === p).length; },
    platformCountLabel(count) {
      // 只限制徽标的绘制宽度；鼠标提示与读屏文字均使用真实数量。
      return count > 999 ? '999+' : String(count);
    },
    currentSelection() {
      return this.activeReports.map(r => ({ report_id: r.report_id, account_id: r.account_id || '',
        labels: this.selOf(r).labels, all: !!this.selOf(r).all }))
        .filter(s => s.all || s.labels.length);
    },
    rememberPlatformDraft() {
      // 快速连续切换时，中途工作区尚在加载默认值，不能把它覆盖到已有快照。
      if (this.switchingPlatform) return;
      this.platformDrafts[this.activePlatform] = { tpl: clone(this.tpl), tplKey: this.tplKey, dirty: this.dirty,
        referenceReportId: this.referenceReportId };
    },
    async switchPlatform(platform, restoring = false) {
      if (!platform || (platform === this.activePlatform && !restoring)) return;
      if (!restoring) this.rememberPlatformDraft();
      const seq = ++this.platformRequestSeq;
      ++this.tableRequestSeq; ++this.catalogRequestSeq;
      this.cancelCaseRequests(); if (this._tableAbort) this._tableAbort.abort();
      this.activePlatform = platform;
      this.casePlat = this.platformCode;
      this.picked = {}; this.cases = []; this.caseCount = 0;
      this.table = null; this.catalog = null; this.tableLoading = false; this.catalogLoading = false;
      this.colFilters = {}; this.sorts = []; this.onlyFail = false; this.baselineKey = ''; this.baselineKeys = [];
      this.page = 1;
      this.freezeCol = -1; this.clearSelection();
      this.paramsDlg = false; this.rulesDlg = false; this.tiersDlg = false; this.filterDlg = false;
      this.tplDlg = false; this.saveAsDlg = false;
      this.switchingPlatform = true;
      this.tpl = this.blankTpl(); this.tplKey = BUILTIN; this.dirty = false;
      try {
        if (this.token) await this.loadTemplates(false);
        if (seq !== this.platformRequestSeq) return;
        const saved = this.platformDrafts[platform];
        if (saved && saved.tpl) {
          const clean = this.token
            ? await this.api('/api/template/normalize', { method: 'POST', body: {platform, template: saved.tpl} })
            : clone(saved.tpl);
          if (seq !== this.platformRequestSeq) return;
          this.tpl = clean;
          this.tplKey = this.findTpl(saved.tplKey) ? saved.tplKey : BUILTIN;
          this.dirty = !!saved.dirty;
          this.referenceReportId = saved.referenceReportId || '';
          this._lastTplKey = this.tplKey;
          this.syncStyleFromTpl();
        } else {
          const key = (this.settings.last_templates || {})[platform] || BUILTIN;
          this.applyTpl({ key: this.findTpl(key) ? key : BUILTIN }, false);
          this.referenceReportId = '';
        }
        if (!this.token) return;
        await this.refreshCatalog();
        if (seq !== this.platformRequestSeq) return;
        await this.refreshTable();
        if (seq !== this.platformRequestSeq) return;
        this.switchingPlatform = false;
        if (!restoring) this.saveSession();
        if (this.srcTab === 'task') { this.loadCaseOptions(); this.searchCases(1); }
        if (this.user) this.api('/api/settings', {method:'PUT',body:{active_platform:platform}}).catch(() => {});
      } catch (e) { if (seq === this.platformRequestSeq) this.toast('切换平台失败：' + e.message, 'error'); }
      finally { if (seq === this.platformRequestSeq) this.switchingPlatform = false; }
    },
    async onReferenceChange() { await this.refreshCatalog(); this.rememberPlatformDraft(); this.saveSession(); },

    /* ---------------- 通用 ---------------- */
    platTheme(p) {
      return p === 'Android' ? 'success' : p === 'iOS' ? 'default' : p === 'HarmonyOS' ? 'danger' : 'primary';
    },
    aliasOf(device) { return (this.settings.aliases && this.settings.aliases[device]) || device || ''; },
    /* 人工标记优先；没有人工标记时使用报告摘要里的临时推断 */
    connManual(r) {
      const v = this.settings.connections && this.settings.connections[r && r.report_id];
      return v === 'wired' || v === 'wireless' ? v : '';
    },
    connAuto(r) {
      const v = r && r.connection;
      return (v === 'wired' || v === 'wireless') && r.connection_auto !== false ? v : '';
    },
    connOf(r) { return this.connManual(r); },
    connLabel(mode) { return mode === 'wired' ? '有线' : mode === 'wireless' ? '无线' : '未标注'; },
    async setConnection(r, mode) {
      if (!r || !r.report_id) return;
      const cur = this.connManual(r);
      const next = cur === mode ? '' : mode;   // 再点一次同一个按钮 = 清除手动标记
      try {
        const res = await this.api('/api/connections', {
          method: 'PUT', body: { report_id: r.report_id, mode: next },
        });
        this.settings.connections = (res && res.connections) || {};
        if (next && this.isMobilePlatform && !this.tpl.columns.includes('info:connection')) {
          // 当前模板没有连接方式列时自动补上，并提示保存；已有模板不被偷偷改写。
          const cols = this.tpl.columns.slice();
          const at = cols.indexOf('info:platform');
          cols.splice(at >= 0 ? at + 1 : cols.length, 0, 'info:connection');
          this.tpl.columns = cols;
          this.dirty = true;
          this.saveSession();
        }
        await this.refreshTable();
        this.toast(next ? ('已手动标记为' + this.connLabel(next) + '连接')
                        : '已清除人工标记，恢复自动推断');
      } catch (e) { this.toast('标记连接方式失败：' + e.message, 'error'); }
    },
    tierOf(device) {
      const d = normDev(device);
      const t = this.tpl.tiers.find(x => (x.devices || []).some(v => normDev(v) === d));
      return t ? t.name : '';
    },
    selOf(r) { return this.sel[r.report_id] || { all: false, labels: [] }; },
    labelOn(r, id) { return this.selOf(r).labels.includes(id); },
    isAdded(rid) { return this.addedReportIds.has(rid); },

    async api(path, { method = 'GET', body, raw = false, signal } = {}) {
      const requestToken = this.token;
      const headers = { 'X-PerfDog-Token': requestToken };
      if (this.multiMode && this.accounts.length) {
        // header 只能是 latin-1：备注名可能含中文，先 percent-encode
        headers['X-PerfDog-Accounts'] = encodeURIComponent(JSON.stringify(
          this.accounts.map(a => ({ alias: a.alias || '', token: a.token }))));
        if (this.workspaceId) headers['X-PerfDog-Workspace'] = this.workspaceId;
      }
      if (body !== undefined) headers['Content-Type'] = 'application/json';
      const res = await fetch(path, { method, headers, signal, body: body !== undefined ? JSON.stringify(body) : undefined });
      if (res.status === 401) {
        let d = '';
        try { d = (await res.json()).detail; } catch (e) { /* 忽略 */ }
        if (requestToken === this.token && !(signal && signal.aborted)) this.openTokenDlg(d || '请先填写 PerfDog token');
        throw new Error(d || '未登录');
      }
      if (!res.ok) {
        let data;
        try { data = await res.json(); } catch (_) { /* 代理也可能返回非 JSON 的错误页。 */ }
        const error = new Error(data?.detail || res.statusText);
        if (res.status === 409 && data?.code === 'task_export_incomplete') error.taskIssue = data;
        throw error;
      }
      return raw ? res : res.json();
    },
    toast(msg, type = 'success') {
      if (type === 'error') MessagePlugin.error({ content: msg, duration: 4000 });
      else MessagePlugin.success(msg);
    },

    /* ---------------- 多账号 ---------------- */
    multiPath(single) {
      const map = {
        '/api/tasks': '/api/multi/tasks',
        '/api/cases': '/api/multi/cases',
        '/api/cases/connections': '/api/multi/cases/connections',
        '/api/reports': '/api/multi/reports',
        '/api/catalog': '/api/multi/catalog',
        '/api/table': '/api/multi/table',
        '/api/export': '/api/multi/export',
        '/api/task-export': '/api/multi/task-export',
        '/api/snapshots': '/api/multi/snapshots',
      };
      return this.multiMode ? (map[single] || single) : single;
    },
    accountLabel(a) { return (a && (a.alias || a.account_alias)) || '账号'; },
    accountByReport(rid) {
      const rep = this.reports.find(r => r.report_id === rid);
      return rep ? rep.account_id : '';
    },
    persistAccounts() {
      try { localStorage.setItem('pd_accounts', JSON.stringify(this.accounts)); } catch (e) { /* 忽略 */ }
      if (this.workspaceId) localStorage.setItem('pd_workspace', this.workspaceId);
      else localStorage.removeItem('pd_workspace');
    },
    openAccountDlg() {
      this.accountDraft = this.accounts.length
        ? this.accounts.map(a => ({ alias: a.alias || '', token: a.token || '' }))
        : [{ alias: '', token: this.token || '' }];
      this.accountMsg = '';
      this.accountErr = false;
      this.accountDlg = true;
    },
    addAccountRow() {
      if (this.accountDraft.length >= 5) return;
      this.accountDraft.push({ alias: '', token: '' });
    },
    removeAccountRow(i) {
      if (this.accountDraft.length <= 1) return;
      this.accountDraft.splice(i, 1);
    },
    async validateAccount(token) {
      const res = await fetch('/api/login', { method: 'POST', headers: { 'X-PerfDog-Token': token } });
      if (!res.ok) {
        let d = 'token 不可用';
        try { d = (await res.json()).detail || d; } catch (e) { /* 忽略 */ }
        throw new Error(d);
      }
      return res.json();
    },
    async saveAccounts() {
      if (this.accountSaving) return;
      const rows = this.accountDraft
        .map((a, i) => ({ alias: String(a.alias || '').trim().slice(0, 20) || ('账号' + (i + 1)),
                          token: String(a.token || '').trim() }))
        .filter(a => a.token);
      if (!rows.length) { this.accountMsg = '请至少填写一个 token'; this.accountErr = true; return; }
      if (rows.length > 5) { this.accountMsg = '最多 5 个账号'; this.accountErr = true; return; }
      const uniq = [];
      for (const a of rows) {
        if (!uniq.some(x => x.token === a.token)) uniq.push(a);
      }
      this.accountSaving = true;
      this.accountMsg = '正在逐个验证…';
      this.accountErr = false;
      try {
        const checked = [];
        for (const a of uniq) {
          const u = await this.validateAccount(a.token);
          checked.push({ account_id: u.uid, alias: a.alias || u.name || ('账号' + (checked.length + 1)), token: a.token });
        }
        if (!await this.prepareWorkbookLeave()) return;
        this.cancelReportResolution();
        this.accounts = checked;
        for (const a of this.accounts) a.alias = this.accountLabel(a);
        this.token = this.accounts[0].token;
        this.multiMode = this.accounts.length > 1;
        if (!this.workspaceId) this.workspaceId = 'g' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
        await this.login();
        if (this.multiMode) { await this.enterMulti(); this.ensureAccountColumn(); }
        else this.accountStats = null;
        this.persistAccounts();
        this.accountDlg = false;
        await this.refreshCatalog();
        await this.refreshTable();
        this.toast('已连接 ' + this.accounts.length + ' 个账号');
      } catch (e) {
        this.accountMsg = '验证失败：' + e.message;
        this.accountErr = true;
      } finally { this.accountSaving = false; }
    },
    async enterMulti() {
      const ws = await this.api('/api/multi/workspace', { method: 'POST', body: { workspace_id: this.workspaceId } });
      this.workspaceId = ws.workspace_id || this.workspaceId;
      this.settings = ws.settings || this.settings;
      this.settings.aliases = this.settings.aliases || {};
      this.settings.connections = this.settings.connections || {};
      this.persistAccounts();
      await this.loadTemplates(true);
      this.ensureAccountColumn();
      await this.loadAccountStats();
    },
    async loadAccountStats() {
      if (!this.multiMode) { this.accountStats = null; return; }
      try {
        const stats = await this.api('/api/multi/stats', {
          method: 'POST', body: { platform: this.platformCode },
        });
        this.accountStats = stats;
        if (Array.isArray(stats.accounts)) {
          let changed = false;
          this.accounts = this.accounts.map((a, i) => {
            const s = stats.accounts[i];
            if (!s) return a;
            if (!a.account_id && s.account_id) changed = true;
            return { ...a, account_id: a.account_id || s.account_id || '', alias: a.alias || s.alias || '账号' };
          });
          if (changed) this.persistAccounts();
        }
      } catch (e) { this.accountStats = null; }
    },
    ensureAccountColumn() {
      if (!this.multiMode) return;
      if (this.tpl.columns.includes('info:account')) return;
      const cols = this.tpl.columns.slice();
      let at = cols.indexOf('info:platform');
      if (at < 0) at = cols.indexOf('info:case_name');
      cols.splice(at < 0 ? 0 : at + 1, 0, 'info:account');
      this.tpl = Object.assign({}, this.tpl, { columns: cols });
      this.dirty = true;
    },
    async disableMulti() {
      if (!this.accounts.length) return;
      if (!await this.prepareWorkbookLeave()) return;
      this.cancelReportResolution();
      this.multiMode = false;
      this.accountStats = null;
      this.accounts = [];
      this.accountDraft = [];
      this.workspaceId = '';
      this.persistAccounts();
      this.accountDlg = false;
      await this.login();
      await this.refreshCatalog();
      await this.refreshTable();
      this.toast('已退出多账号，保留当前主账号');
    },

    /* ---------------- 登录 ---------------- */
    openTokenDlg(msg) {
      // 模板里写 @click="openTokenDlg" 会把点击事件当参数传进来，
      // 之前就直接显示成 "[object PointerEvent]" 这种莫名其妙的话。
      // 这里只接受字符串；其它一律当没有提示。
      if (typeof msg !== 'string') msg = '';
      this.tokenInput = this.token;
      this.tokenShow = false; // 每次打开默认掩码，不沿用上次的明文显示状态。
      this.tokenMsg = msg;
      this.tokenErr = !!msg;
      this.tokenDlg = true;
    },
    async doLogin() {
      if (this.logging) return;
      const v = (this.tokenInput || '').trim();
      if (!v) { this.tokenMsg = '请填写 token'; this.tokenErr = true; return; }
      this.logging = true;
      this.tokenMsg = '验证中…';
      this.tokenErr = false;
      const old = this.token;
      if (old !== v && !await this.prepareWorkbookLeave()) { this.logging = false; return; }
      if (old !== v) this.cancelReportResolution();
      this.token = v;
      try {
        await this.login();
        if (this.token !== v) return;
        localStorage.setItem('pd_token', v);
        this.tokenDlg = false;
        this.tokenMsg = '';
        if (old && old !== v) {
          this.reports = []; this.sel = {}; this.errors = [];
          this.reportQueries = {};
          this.refreshTable();
          this.saveSession();
        }
        await this.refreshCatalog();
        if (this.token !== v) return;
        if (!old) await this.restoreSession();
        if (this.token === v && this.user) this.toast('登录成功：' + (this.user.name || this.user.uid));
      } catch (e) {
        if (this.token !== v) return;
        this.token = old;
        this.tokenMsg = '验证失败：' + e.message;
        this.tokenErr = true;
      } finally { this.logging = false; }
    },
    async login() {
      const requestToken = this.token;
      const r = await this.api('/api/login', { method: 'POST' });
      if (requestToken !== this.token) throw new Error('登录会话已变化');
      if (!this.user || this.user.uid !== r.uid) {
        this.cancelReportResolution();
        this.cancelCaseRequests(true);
        if (this._tableAbort) this._tableAbort.abort();
        ++this.tableRequestSeq;
      }
      this.user = r;
      this.settings = r.settings || { aliases: {}, connections: {} };
      this.settings.aliases = this.settings.aliases || {};
      this.settings.connections = this.settings.connections || {};
      this.devicesSeen = this.settings.devices_seen || {};
      this.favorites = Object.assign({ tasks: [], projects: [] }, this.settings.favorites || {});
      this.savedCaseFilters = this.settings.case_filters || { task_id: 0, platform: 0 };
      this.activePlatform = this.settings.active_platform || this.activePlatform;
      this.casePlat = this.platformCode;
      this.platformDrafts = {};
      await this.loadTemplates(true);
    },
    async logout() {
      if (!await this.prepareWorkbookLeave()) return;
      this.cancelReportResolution();
      this.cancelCaseRequests(true);
      if (this._tableAbort) this._tableAbort.abort();
      this._tablePending = null;
      ++this.tableRequestSeq; ++this.catalogRequestSeq; ++this.platformRequestSeq;
      this.tableLoading = false; this.catalogLoading = false; this.switchingPlatform = false;
      this.settings = {aliases:{}, connections:{}};
      localStorage.removeItem('pd_token');
      localStorage.removeItem('pd_session');
      localStorage.removeItem('pd_accounts');
      localStorage.removeItem('pd_workspace');
      this.accounts = []; this.multiMode = false; this.accountStats = null;
      this.accountDraft = []; this.accountDlg = false;
      this.workspaceId = '';
      this.token = ''; this.user = null; this.reports = []; this.sel = {}; this.errors = [];
      this.reportQueries = {}; this.passwordOpen = false;
      this.tokenInput = ''; this.tokenShow = false; this.password = ''; this.linksText = '';
      this.platformDrafts = {}; this.templates = {personal:[],shared:[]}; this.catalog = null;
      this.table = null; this.tokenDlg = true; this.tokenMsg = '已退出登录'; this.tokenErr = false;
    },
    async changeToken() { this.openTokenDlg(''); },

    /* ---------------- 会话快照（刷新不丢） ---------------- */
    saveSession() {
      try {
        this.rememberPlatformDraft();
        localStorage.setItem('pd_session', JSON.stringify({
          version: 2, uid: this.user && this.user.uid,
          ids: this.reports.map(r => r.report_id), sel: this.sel,
          reportAccounts: this.reports.reduce((m, r) => { if (r.account_id) m[r.report_id] = r.account_id; return m; }, {}),
          activePlatform: this.activePlatform, platformDrafts: this.platformDrafts,
        }));
      } catch (e) { /* 忽略超配额 */ }
    },
    async restoreSession() {
      let s = null;
      try { s = JSON.parse(localStorage.getItem('pd_session') || 'null'); } catch (e) { return; }
      if (!s || (s.uid && this.user && s.uid !== this.user.uid)) return;
      if (s.version === 2) {
        this.platformDrafts = s.platformDrafts || {};
        await this.switchPlatform(s.activePlatform || this.activePlatform, true);
      } else if (s.tpl) {
        // 旧混合会话不删除；按当前平台建立一个兼容快照，再由后端去重复/不适用列。
        const clean = await this.api('/api/template/normalize', {method:'POST',body:{platform:this.activePlatform,template:s.tpl}});
        this.tpl = clean; this.dirty = true; this.syncStyleFromTpl();
      }
      if (s.ids && s.ids.length) {
        await this.resolveReports(s.ids, '', s.sel || {}, false, true,
          this.multiMode ? (s.reportAccounts || null) : null);
      }
    },

    /* ---------------- 报告解析 ---------------- */
    async switchToTask() {
      this.srcTab = 'task';
      if (!this.tasks.length) await this.loadTasks();
    },
    async loadTasks() {
      try {
        const r = await this.api(this.multiPath('/api/tasks'));
        this.tasks = r.tasks || [];
        if (r.errors && r.errors.length) {
          this.toast('部分账号任务加载失败：' + r.errors.map(e => e.alias + '：' + e.error).join('；'), 'error');
        }
        // 恢复上次的任务 / 平台筛选（任务不存在时回退到全部/唯一任务）
        const saved = this.savedCaseFilters || {};
        const savedKey = saved.task_key || '';
        const savedTask = Number(saved.task_id || 0);
        if (savedKey && this.multiMode && this.tasks.some(t => t.task_key === savedKey)) {
          this.taskId = savedKey;
        } else if (savedTask && this.tasks.some(t => t.task_id === savedTask)) {
          this.taskId = savedTask;
        } else if (this.tasks.length === 1) {
          this.taskId = this.multiMode ? (this.tasks[0].task_key || this.tasks[0].task_id) : this.tasks[0].task_id;
        }
        this.casePlat = this.platformCode;
        if (saved.platform) this.casePlat = this.platformCode;
        await this.searchCases(1);
        this.loadCaseOptions();
      } catch (e) { this.toast('加载任务失败：' + e.message, 'error'); }
    },
    /**
     * 按任务/平台/机型/报告名搜索报告。
     * 带请求序号：快速切换筛选时，先发出的慢响应不会覆盖后发出的新结果。
     */
    cancelCaseRequests(clear = false) {
      ++this.caseRequestSeq;
      ++this.caseConnSeq;
      if (this._caseAbort) this._caseAbort.abort();
      if (this._caseConnAbort) this._caseConnAbort.abort();
      this._caseConnAbort = null;
      this.caseLoading = false;
      this.caseConnLoading = false;
      if (clear) {
        this.cases = []; this.caseCount = 0; this.picked = {};
        this.caseConn = {}; this.caseConnDone = {}; this.caseConnError = '';
        this._caseOptKey = ''; ++this._caseOptSeq;
      }
    },
    async searchCases(page) {
      this.cancelCaseRequests();
      const controller = new AbortController(); this._caseAbort = controller;
      const q = this.caseQuery(page, 50);
      const seq = ++this.caseRequestSeq;
      this.caseLoading = true;
      this.caseMsg = '';
      try {
        const r = await this.api(this.multiPath('/api/cases') + '?' + q.toString(), {signal: controller.signal});
        if (seq !== this.caseRequestSeq) return;
        this.cases = (r.cases || []).filter(c => c.platform === this.activePlatform);
        this.caseCount = r.count || 0;
        this.casePage = page;
        const amap = Object.assign({}, this.caseAccountMap);
        this.cases.forEach(c => { if (c.account_id) amap[c.report_id] = c.account_id; });
        this.caseAccountMap = amap;
        // 服务端缓存过的推断值随列表一起返回，避免重复抓取
        const cached = r.connections || {};
        if (Object.keys(cached).length) {
          const next = Object.assign({}, this.caseConn);
          const done = Object.assign({}, this.caseConnDone);
          Object.keys(cached).forEach(rid => { next[rid] = cached[rid] || ''; done[rid] = true; });
          this.caseConn = next; this.caseConnDone = done;
        }
        this.saveCaseFilters();       // 记住这次的任务/平台，下次打开恢复
        this.loadCaseConnections();   // 异步补全当前页，列表本身先显示
      } catch (e) {
        if (seq === this.caseRequestSeq && e.name !== 'AbortError') this.toast('搜索失败：' + e.message, 'error');
      } finally {
        if (seq === this.caseRequestSeq) this.caseLoading = false;
      }
    },
    /** 当前报告的人工标记或自动推断；都没有返回 null（显示「—」） */
    caseConnInfo(c) {
      const manual = ((this.settings && this.settings.connections) || {})[c.report_id];
      if (manual === 'wired' || manual === 'wireless') return { mode: manual, manual: true };
      const auto = this.caseConn[c.report_id];
      return auto === 'wired' || auto === 'wireless' ? { mode: auto, manual: false } : null;
    },
    caseConnLabel(c) {
      const info = this.caseConnInfo(c);
      return this.connLabel(info ? info.mode : '');
    },
    caseConnTitle(c) {
      const info = this.caseConnInfo(c);
      if (info && info.manual) return '个人手动标记；改选「未标注」可清除，恢复自动推断';
      if (info) return '根据报告里的 Battery 功耗指标（功率/电流/电压）临时推断；可下拉手动改';
      return 'PerfDog 接口不返回连接方式；正在识别或识别失败，可手动选择';
    },
    /** 轻量逐条补全当前页的推断值；列表先出来，不阻塞。 */
    async loadCaseConnections() {
      if (!this.isMobilePlatform) return;
      const manual = (this.settings && this.settings.connections) || {};
      const pending = this.cases
        .filter(c => c.platform === this.activePlatform && !manual[c.report_id] && !this.caseConnDone[c.report_id]);
      if (!pending.length) return;
      const items = pending.map(c => ({ report_id: c.report_id, account_id: c.account_id || '' }));
      const ids = pending.map(c => c.report_id);
      const seq = ++this.caseConnSeq;
      const controller = new AbortController();
      this._caseConnAbort = controller;
      this.caseConnLoading = true;
      this.caseConnError = '';
      try {
        const res = await this.api(this.multiPath('/api/cases/connections'), {
          method: 'POST', body: this.multiMode ? { items, stream: true } : { report_ids: ids, stream: true },
          raw: true, signal: controller.signal,
        });
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          let at;
          while ((at = buf.indexOf('\n')) >= 0) {
            const line = buf.slice(0, at).trim();
            buf = buf.slice(at + 1);
            if (!line) continue;
            let ev = null;
            try { ev = JSON.parse(line); } catch (e) { continue; }
            if (seq !== this.caseConnSeq) return;
            if (ev.fatal || ev.error) {
              this.caseConnError = ev.error || '识别失败';
              continue;
            }
            if (ev.report_id) {
              const next = Object.assign({}, this.caseConn);
              next[ev.report_id] = ev.mode || '';
              this.caseConn = next;
              const done = Object.assign({}, this.caseConnDone);
              done[ev.report_id] = true;
              this.caseConnDone = done;
            }
          }
        }
      } catch (e) {
        if (e.name !== 'AbortError' && seq === this.caseConnSeq) this.caseConnError = e.message;
      } finally {
        if (seq === this.caseConnSeq) this.caseConnLoading = false;
        if (this._caseConnAbort === controller) this._caseConnAbort = null;
      }
    },
    /** 在「添加报告」列表人工标记；写入个人设置，自动推断立即被覆盖。 */
    async setCaseConnection(c, mode) {
      if (!c || !['', 'wired', 'wireless'].includes(mode)) return;
      const rid = c.report_id;
      const old = ((this.settings && this.settings.connections) || {})[rid] || '';
      if (old === mode) return;
      try {
        const r = await this.api('/api/connections', {method: 'PUT', body: {report_id: rid, mode}});
        if (!this.settings) this.settings = {};
        this.settings.connections = r.connections || {};
        if (this.activeReports.some(x => x.report_id === rid)) this.refreshTable();
        this.toast(mode ? ('已手动标记为' + (mode === 'wired' ? '有线' : '无线'))
          : '已清除人工标记，恢复自动推断');
      } catch (e) {
        this.toast('标记失败：' + e.message, 'error');
      }
    },
    /** 把当前筛选条件拼成查询参数（搜索、全选全部结果共用） */
    caseQuery(page, size) {
      const taskKey = typeof this.taskId === 'string' && this.taskId.includes(':') ? this.taskId : '';
      const q = new URLSearchParams({
        task_id: taskKey ? 0 : (this.taskId || 0), platform: this.platformCode,
        devices: (this.caseDevice || '').trim(), case_name: this.caseName.trim(),
        project_name: (this.caseProject || '').trim(),
        app_versions: this.caseAppVersion || '', version_codes: this.caseVersionCode || '',
        cpu_types: this.caseCpu || '', gpu_types: this.caseGpu || '',
        os_versions: this.caseOs || '', package_name: this.casePkg.trim(),
        case_type: this.caseType || 0,
        page_no: page, page_size: size,
      });
      if (taskKey) q.set('task_key', taskKey);
      return q;
    },
    onCaseTaskChange() { this.loadCaseOptions(); this.searchCases(1); },
    onCaseProjectChange() { this.loadCaseOptions(); this.searchCases(1); },
    toggleCaseAdv() {
      this.caseAdv = !this.caseAdv;
      if (this.caseAdv) this.loadCaseOptions();
    },
    caseOptList(list, allLabel = '全部') {
      return [{ label: allLabel, value: '' }].concat(
        (list || []).map(v => ({ label: v, value: v })));
    },
    /** 拉取 PerfDog 的筛选可选值（应用版本 / 版本号 / CPU / GPU / OS） */
    async loadCaseOptions(force = false) {
      if (!this.user) return;
      const key = [this.platformCode, this.taskId, this.caseProject, this.casePkg, this.caseType].join('|');
      if (!force && key === this._caseOptKey) return;
      this._caseOptKey = key;
      const seq = ++this._caseOptSeq;
      const q = new URLSearchParams({
        platform: this.platformCode, task_id: this.taskId || 0,
        project_name: (this.caseProject || '').trim(), package_name: this.casePkg.trim(),
        case_type: this.caseType || 0,
      });
      this.caseOptLoading = true;
      try {
        const r = await this.api('/api/case-options?' + q.toString());
        if (seq === this._caseOptSeq) this.caseOptions = Object.assign({}, this.caseOptions, r);
      } catch (e) { /* 选项拉不到不影响搜索 */ }
      finally { if (seq === this._caseOptSeq) this.caseOptLoading = false; }
    },
    onCaseFilterInput() {
      clearTimeout(this._filterTimer);
      this._filterTimer = setTimeout(() => this.searchCases(1), 500);
    },
    resetCaseFilters() {
      this.casePlat = this.platformCode;
      this.caseProject = '';
      this.caseDevice = '';
      this.caseName = '';
      this.caseAppVersion = '';
      this.caseVersionCode = '';
      this.caseCpu = '';
      this.caseGpu = '';
      this.caseOs = '';
      this.casePkg = '';
      this.caseType = 0;
      this.searchCases(1);
    },
    pickPage() {
      const p = Object.assign({}, this.picked);
      this.cases.forEach(c => { if (!this.isAdded(c.report_id)) p[c.report_id] = true; });
      this.picked = p;
    },
    /** 把当前筛选条件下的所有结果都选上（跨页，最多 300 个，和服务端上限一致） */
    async pickAll() {
      if (!this.caseCount) return;
      this.casePickingAll = true;
      const limit = Math.min(this.caseCount, 300);
      const p = Object.assign({}, this.picked);
      try {
        let page = 1;
        while (Object.keys(p).length < limit && page <= Math.ceil(limit / 100) + 1) {
          const r = await this.api(this.multiPath('/api/cases') + '?' + this.caseQuery(page, 100).toString());
          const list = r.cases || [];
          if (!list.length) break;
          list.forEach(c => {
            if (c.account_id) this.caseAccountMap[c.report_id] = c.account_id;
            if (!this.isAdded(c.report_id) && Object.keys(p).length < limit) p[c.report_id] = true;
          });
          page++;
        }
        this.picked = p;
        this.toast('已选中 ' + Object.keys(p).length + ' 个' + (this.caseCount > 300 ? '（单次最多 300）' : ''));
      } catch (e) { this.toast('批量选择失败：' + e.message, 'error'); }
      finally { this.casePickingAll = false; }
    },
    clearPicked() { this.picked = {}; },
    /** 整行点击即可勾选（复选框本身的点击不重复触发） */
    toggleCaseRow(c) {
      if (this.isAdded(c.report_id)) return;
      this.setPicked(c.report_id, !this.picked[c.report_id]);
    },
    setPicked(rid, v) {
      const item = this.cases.find(c => c.report_id === rid);
      if (v && (!item || item.platform !== this.activePlatform)) return;
      const p = Object.assign({}, this.picked);
      if (v) p[rid] = true; else delete p[rid];
      this.picked = p;
    },
    toggleCaseAll(v) {
      const p = Object.assign({}, this.picked);
      this.cases.forEach(c => { if (this.isAdded(c.report_id)) return; if (v) p[c.report_id] = true; else delete p[c.report_id]; });
      this.picked = p;
    },
    async addPicked() {
      const picked = this.picked;
      const ids = this.cases.filter(c => c.platform === this.activePlatform && this.picked[c.report_id]).map(c => c.report_id);
      // 跨页选择时 picked 里可能有别的页，补上非当前页的 id
      Object.keys(this.picked).forEach(rid => { if (this.picked[rid] && !ids.includes(rid)) ids.push(rid); });
      if (!ids.length) return;
      if (ids.length > 300) return this.toast('一次最多添加 300 个报告，请减少选择', 'error');
      const amap = {};
      ids.forEach(rid => { if (this.caseAccountMap[rid]) amap[rid] = this.caseAccountMap[rid]; });
      const ok = await this.resolveReports(ids, '', null, false, false, amap, () => this.srcTab === 'task' && this.picked === picked);
      if (ok && this.picked === picked) {
        // 部分成功时保留未导入的选择，返回导入页还能重试，不会重复选中已有报告。
        this.picked = Object.fromEntries(Object.entries(picked).filter(([id]) => !this.isAdded(id)));
      }
    },
    splitInputs(text) {
      return (text || '').split(/[\s,，;；]+/).map(s => s.trim()).filter(Boolean);
    },
    async resolveFromText() {
      const text = this.linksText;
      const inputs = this.splitInputs(text);
      if (!inputs.length) return this.toast('请先粘贴报告链接', 'error');
      const ok = await this.resolveReports(inputs, this.password.trim(), null, false, false, null,
        () => this.srcTab === 'paste' && this.linksText === text);
      if (ok && !this.errors.length && this.linksText === text) this.linksText = '';
    },
    cancelReportResolution() {
      if (this._reportsAbort) this._reportsAbort.abort();
      this._reportsAbort = null;
      this.resolving = false;
      this.resolveMsg = '';
    },
    async fetchReportBatch(inputs, { password = '', force = false, accountMap = null, signal } = {}) {
      if (!this.multiMode) {
        return this.api('/api/reports', { method: 'POST', body: { inputs, password, force }, signal });
      }
      const groups = new Map();
      for (const rid of inputs) {
        const aid = (accountMap && accountMap[rid]) || this.pasteAccountId || (this.accounts[0] && this.accounts[0].account_id) || '';
        if (!groups.has(aid)) groups.set(aid, []);
        groups.get(aid).push(rid);
      }
      const reports = [], errors = [];
      for (const [aid, ids] of groups) {
        if (signal && signal.aborted) break;
        try {
          const one = await this.api('/api/multi/reports', {
            method: 'POST', body: { inputs: ids, password, force, account_id: aid }, signal,
          });
          reports.push(...(one.reports || []));
          errors.push(...(one.errors || []));
        } catch (e) {
          if (!(signal && signal.aborted)) errors.push({ input: aid, error: e.message });
        }
      }
      return { reports, errors };
    },
    /**
     * 解析一批报告并合并进列表。
     * - 同一报告重复添加时只更新、不重复出现
     * - 新报告默认勾选全部 Label（可再手动取消）
     * - force=true 绕过服务端缓存重新拉取（报告刚更新时用）
     */
    async resolveReports(inputs, password, presetSel, force = false, restoring = false, accountMap = null, importUnchanged = null) {
      if (this._reportsAbort) return false;
      const started = performance.now();
      const navigation = this.workspaceNavSeq;
      const platformVersion = this.platformRequestSeq;
      const controller = new AbortController();
      const { signal } = controller;
      this._reportsAbort = controller;
      this.resolving = true;
      this.reportErrorsFromImport = !!importUnchanged;
      this.errors = [];
      this.resolveMsg = '正在从 PerfDog 拉取 ' + inputs.length + ' 个报告…';
      // 不打断手动切页、切平台或已开始编辑的下一批；内部恢复和刷新不会请求自动跳转。
      const shouldAdvance = () => importUnchanged && (this.workspaceLayout === 'single' || this.workspaceView === 'import')
        && navigation === this.workspaceNavSeq && platformVersion === this.platformRequestSeq && importUnchanged();
      try {
        const r = await this.fetchReportBatch(inputs, { password, force, accountMap, signal });
        if (signal.aborted) return false;
        const reports = new Map(this.reports.map(rep => [rep.report_id, rep]));
        (r.reports || []).forEach(rep => {
          // 刷新已有报告时，用户在等待期间移除的报告不再复活。
          if (force && !reports.has(rep.report_id)) return;
          reports.set(rep.report_id, rep);
          const preset = presetSel && presetSel[rep.report_id];
          if (preset) this.sel[rep.report_id] = preset;
          else if (!this.sel[rep.report_id]) {
            this.sel[rep.report_id] = { all: false, labels: (rep.labels || []).map(l => l.id) };
          }
        });
        this.reports = Array.from(reports.values());
        if (r.reports?.length) this.$nextTick(() => { if (!signal.aborted) recordWorkspaceTime('报告列表更新', started); });
        this.errors = r.errors || [];
        const platforms = [...new Set((r.reports || []).map(rep => rep.platform))];
        this.resolveMsg = '成功 ' + (r.reports || []).length + ' 个' + (this.errors.length ? '，失败 ' + this.errors.length + ' 个' : '')
          + (platforms.length > 1 ? '；已按平台分开，请在左侧工作区切换查看' : '');
        if (importUnchanged && !platforms.length) return false;
        // 确保自动打开的是实际收到这批报告的平台。switchPlatform 自己会更新表格和会话。
        if (shouldAdvance() && platforms.length && !platforms.includes(this.activePlatform)) {
          if (this.workspaceLayout === 'steps') this.openWorkspaceView('reports');
          await this.switchPlatform(platforms[0]);
          if (!signal.aborted) this.saveSession();
          return !signal.aborted;
        }
        if (this.workspaceLayout === 'steps' && shouldAdvance() && platforms.length) this.openWorkspaceView('reports');
        this.saveSession();
        await this.refreshCatalog();
        if (signal.aborted) return false;
        await this.refreshTable();
        return !signal.aborted;
      } catch (e) {
        if (signal.aborted) return false;
        this.resolveMsg = '解析失败：' + e.message;
        this.toast(this.resolveMsg, 'error');
        return false;
      } finally {
        if (this._reportsAbort === controller) {
          this._reportsAbort = null;
          this.resolving = false;
        }
      }
    },
    async refreshReports() {
      if (!this.activeReports.length) return;
      const amap = {};
      this.activeReports.forEach(r => { if (r.account_id) amap[r.report_id] = r.account_id; });
      await this.resolveReports(this.activeReports.map(r => r.report_id), '', this.sel, true, false, amap);
    },
    removeReport(r) {
      this.reports = this.reports.filter(x => x.report_id !== r.report_id);
      delete this.sel[r.report_id];
      this.saveSession();
      this.refreshCatalog();
      this.refreshTable();
    },
    clearReports() {
      if (!this.activeReports.length) return;
      const platform = this.activePlatform;
      const dialog = DialogPlugin.confirm({
        header: '清空报告', body: '确定清空当前 ' + this.platformLabel + ' 报告？其他平台保留。', theme: 'warning',
        onConfirm: () => {
          this.cancelReportResolution();
          const ids = this.reports.filter(r => r.platform === platform).map(r => r.report_id);
          this.reports = this.reports.filter(r => r.platform !== platform);
          ids.forEach(id => { delete this.sel[id]; });
          this.errors = [];
          if (platform === this.activePlatform) {
            this.baselineKey = ''; this.baselineKeys = []; this.page = 1;
            this.refreshTable();
            this.refreshCatalog();
          }
          this.saveSession();
          dialog.destroy(); // TDesign 插件只调用 onConfirm，不会代替业务回调关窗。
        },
      });
    },
    setLabels(r, on) {
      const s = this.selOf(r);
      this.sel = Object.assign({}, this.sel, { [r.report_id]: { all: s.all, labels: on ? r.labels.map(l => l.id) : [] } });
      this.saveSession(); this.refreshTable();
    },
    toggleLabel(r, id, v) {
      const s = this.selOf(r);
      const labels = v ? s.labels.concat([id]) : s.labels.filter(x => x !== id);
      this.sel = Object.assign({}, this.sel, { [r.report_id]: { all: s.all, labels } });
      this.saveSession(); this.refreshTable();
    },
    setAllLabel(r, v) {
      const s = this.selOf(r);
      this.sel = Object.assign({}, this.sel, { [r.report_id]: { all: v, labels: s.labels } });
      this.saveSession(); this.refreshTable();
    },
    labelsAll() {
      this.activeReports.forEach(r => { this.sel[r.report_id] = { all: this.selOf(r).all, labels: r.labels.map(l => l.id) }; });
      this.saveSession(); this.refreshTable();
    },
    labelsNone() {
      this.activeReports.forEach(r => { this.sel[r.report_id] = { all: false, labels: [] }; });
      this.saveSession(); this.refreshTable();
    },

    /* ---------------- 上次筛选 / 收藏 ---------------- */
    saveCaseFilters() {
      clearTimeout(this._cfTimer);
      this._cfTimer = setTimeout(() => {
        if (!this.user) return;
        const body = { case_filters: {
          task_id: typeof this.taskId === 'number' ? (this.taskId || 0) : 0,
          task_key: typeof this.taskId === 'string' ? this.taskId : '',
          platform: this.casePlat || 0,
        } };
        this.api('/api/settings', { method: 'PUT', body })
          .then(r => { this.settings = r; })
          .catch(() => { /* 忽略：下次操作会再存 */ });
      }, 600);
    },
    isFavTask(id) {
      const key = String(id || '');
      return (this.favorites.tasks || []).some(t => String(t.task_key || t.task_id) === key);
    },
    isFavProject(name) { return (this.favorites.projects || []).includes(name); },
    saveFavorites() {
      // 防抖：连续收藏任务+项目时只发最后一次，避免请求乱序把前一次的数据覆盖掉
      clearTimeout(this._favTimer);
      this._favTimer = setTimeout(() => {
        if (!this.user) return;
        this.api('/api/settings', { method: 'PUT', body: { favorites: this.favorites } })
          .then(r => { this.settings = r; })
          .catch(e => this.toast('保存收藏失败：' + e.message, 'error'));
      }, 400);
    },
    toggleFavTask(id) {
      const tid = id || this.taskId;
      if (!tid) return this.toast('先选择一个任务再收藏', 'error');
      const list = (this.favorites.tasks || []).slice();
      const i = list.findIndex(t => String(t.task_key || t.task_id) === String(tid));
      if (i >= 0) list.splice(i, 1);
      else {
        const t = this.tasks.find(x => String(x.task_key || x.task_id) === String(tid));
        list.push({ task_id: t ? t.task_id : tid, task_key: t && t.task_key,
          task_name: (t && t.task_name) || ('任务 ' + tid) });
      }
      this.favorites = Object.assign({}, this.favorites, { tasks: list });
      this.saveFavorites();
    },
    toggleFavProject(name) {
      if (!name) return;
      const list = (this.favorites.projects || []).slice();
      const i = list.indexOf(name);
      if (i >= 0) list.splice(i, 1); else list.push(name);
      this.favorites = Object.assign({}, this.favorites, { projects: list });
      this.saveFavorites();
    },
    goTask(id) { this.taskId = id; this.searchCases(1); },
    goProject(name) {
      this.caseProject = this.caseProject === name ? '' : name;
      this.searchCases(1);
    },

    /* ---------------- 行筛选（列头快捷入口和全表入口共用规则） ---------------- */
    // 区间比较只接收有限数字。空串、空白、null 不是 0；不把带单位的文本截成半个数字。
    filterNumber(value) {
      if (typeof value !== 'number' && (typeof value !== 'string' || !value.trim())) return null;
      const number = Number(value);
      return Number.isFinite(number) ? number : null;
    },
    filterValueLabel(columnId, value) {
      return columnId === 'v:verdict' && value === '—' ? '未判定' : value;
    },
    openFilters(columnId = '', event) {
      if (!this.table) return this.toast('先生成表格', 'error');
      // 按列打开时仅为该列准备草稿；文本选项仍从未筛选的表取值，便于替换当前条件。
      const draft = [], rows = this.table.rows;
      this.columns.forEach((c, ci) => {
        if (columnId && c.id !== columnId) return;
        const cur = this.colFilters[c.id];
        const numeric = c.kind === 'metric' || c.id === 'info:duration';
        if (numeric) {
          draft.push({
            id: c.id, label: c.label, kind: 'range',
            min: cur?.kind === 'range' ? cur.min ?? '' : '',
            max: cur?.kind === 'range' ? cur.max ?? '' : '',
            onlyMissing: cur?.kind === 'range' && cur.onlyMissing === true,
          });
        } else {
          const values = cur?.kind === 'values' && Array.isArray(cur.values) ? cur.values.map(String) : [];
          const choices = new Set(values);
          for (const row of rows) {
            const value = row.cells[ci]?.v;
            if (value != null && String(value).trim()) choices.add(String(value));
          }
          // 不裁掉前 300 个之后的值；下拉面板使用虚拟列表，只渲染实际需要的选项。
          const opts = Array.from(choices).sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }));
          draft.push({
            id: c.id, label: c.label, kind: 'values', values, query: '',
            options: opts.map(value => ({ label: this.filterValueLabel(c.id, value), value })),
          });
        }
      });
      if (columnId && !draft.length) return;
      this.filterColumnId = columnId;
      this._filterTrigger = event?.currentTarget;
      this.filterError = '';
      this.filterDraft = draft;
      this.filterDlg = true;
    },
    onFilterDialogOpened() {
      // 模板 ref 位于 v-for 内，Vue 按数组提供；单列文本模式只会有一个输入框。
      this.$refs.filterQuery?.[0]?.focus({ preventScroll: true });
    },
    onFilterDialogClosed() {
      if (this.filterDlg) return;
      const trigger = this._filterTrigger;
      this._filterTrigger = null;
      this.filterDraft = [];
      this.filterColumnId = '';
      this.filterError = '';
      // 关闭弹窗后把焦点交还原按钮；切平台或重绘后按钮可能已被销毁。
      if (trigger?.isConnected) trigger.focus({ preventScroll: true });
    },
    filterActiveFor(f) {
      if (f?.kind === 'values') return Array.isArray(f.values) && f.values.length > 0;
      if (f?.kind !== 'range') return false;
      return f.onlyMissing === true || this.filterNumber(f.min) !== null || this.filterNumber(f.max) !== null;
    },
    onFilterMissingChange(f, value) {
      f.onlyMissing = value === true;
      if (f.onlyMissing) { f.min = ''; f.max = ''; }
      this.filterError = '';
    },
    toggleFilterValue(f, value) {
      f.values = f.values.includes(value) ? f.values.filter(item => item !== value) : [...f.values, value];
    },
    filterResetOne(f) {
      if (f.kind === 'range') { f.min = ''; f.max = ''; f.onlyMissing = false; }
      else { f.values = []; }
      this.filterError = '';
    },
    clearColFilters() { this.filterDraft.forEach(f => this.filterResetOne(f)); },
    applyFilters() {
      // 先校验所有输入，再一次提交。单列模式保留其他列的条件；批量模式以完整草稿替换。
      const out = this.filterColumnId ? { ...this.colFilters } : {};
      for (const f of this.filterDraft) {
        delete out[f.id];
        if (f.kind === 'range') {
          if (f.onlyMissing) { out[f.id] = { kind: 'range', onlyMissing: true }; continue; }
          const min = this.filterNumber(f.min), max = this.filterNumber(f.max);
          if ((String(f.min ?? '').trim() && min === null) || (String(f.max ?? '').trim() && max === null)) {
            this.filterError = f.label + '：请输入有效数字';
            return;
          }
          if (min !== null && max !== null && min > max) {
            this.filterError = f.label + '：最小值不能大于最大值';
            return;
          }
          if (min !== null || max !== null) out[f.id] = { kind: 'range', min, max };
        } else if (f.values?.length) {
          out[f.id] = { kind: 'values', values: f.values.slice() };
        }
      }
      this.colFilters = out;
      this.filterDlg = false;
      this.onResultFilterChange();
    },
    onResultFilterChange() {
      this.page = 1;
      this.clearSelection();
    },
    clearColFilter(id) {
      const next = Object.assign({}, this.colFilters);
      delete next[id];
      this.colFilters = next;
      this.onResultFilterChange();
    },
    removeResultFilter(chip) {
      if (chip.kind === 'column') { this.clearColFilter(chip.id); return; }
      if (chip.kind === 'search') this.tableSearch = '';
      else if (chip.kind === 'fail') this.onlyFail = false;
      this.onResultFilterChange();
    },
    clearAllFilters() {
      this.colFilters = {};
      this.onlyFail = false;
      this.tableSearch = '';
      this.onResultFilterChange();
    },
    activeFilterText() {
      return this.activeFilterCount ? '行筛选 ' + this.activeFilterCount : '行筛选';
    },

    /* ---------------- 冻结列 ---------------- */
    isFrozen(ci) { return this.freezeCol >= 0 && ci <= this.freezeCol; },
    frozenStyle(ci) {
      if (!this.isFrozen(ci)) return null;
      const left = this.colLefts[ci];
      return left == null ? null : { left: left + 'px' };
    },
    measureCols() {
      // 隐藏视图的节点宽度为零；等重新打开结果视图后再计算冻结列。
      if (this.workspaceLayout === 'steps' && this.workspaceView !== 'results') return;
      if (this.freezeCol < 0 || !this.$refs.tableWrap) { this.colLefts = []; return; }
      const table = this.$refs.tableWrap.querySelector('table.res');
      if (!table) { this.colLefts = []; return; }
      // 不读 sticky 元素的可见横坐标：用户滚动后，该坐标不再等于它原本的位置。
      // 从行号开始累加实际宽度，按 data-ci 写入数据列编号，隐藏列宽为零。
      const lefts = [];
      let left = 0;
      for (const th of table.querySelectorAll('thead tr:last-child th')) {
        if (th.dataset.ci !== undefined) lefts[Number(th.dataset.ci)] = left;
        left += th.getBoundingClientRect().width;
      }
      if (lefts.length !== this.colLefts.length || lefts.some((x, i) => x !== this.colLefts[i])) this.colLefts = lefts;
    },
    onFreezeChange() { this.$nextTick(this.measureCols); },

    /* ---------------- 基线对比 ---------------- */
    fmtDiff(ci, cell) {
      const col = this.columns[ci];
      const fmt = col && col.fmt != null ? col.fmt : 2;
      const d = cell.diff;
      const sign = d > 0 ? '+' : '';
      let s = sign + d.toFixed(fmt);
      if (cell.pct != null) s += ' (' + (cell.pct > 0 ? '+' : '') + cell.pct.toFixed(1) + '%)';
      return s;
    },

    /* ---------------- 导出 PNG ---------------- */
    loadPngRenderer() {
      if (typeof window.html2canvas === 'function') return Promise.resolve(window.html2canvas);
      if (!this._pngRendererPending) {
        const script = document.createElement('script');
        script.src = '/static/vendor/html2canvas.min.js';
        const loadError = () => new Error('截图组件加载失败，请重试');
        this._pngRendererPending = new Promise((resolve, reject) => {
          script.onload = () => {
            if (typeof window.html2canvas === 'function') resolve(window.html2canvas);
            else reject(loadError());
          };
          script.onerror = () => reject(loadError());
          document.head.appendChild(script);
        }).finally(() => {
          script.remove();
          this._pngRendererPending = null;
        });
      }
      return this._pngRendererPending;
    },
    async exportPng() {
      if (this.pngLoading) return;
      if (this.tableLoading) return this.toast('表格正在生成，请稍后导出', 'error');
      if (!this.table || !this.visibleRows.length) return this.toast('没有可导出的数据', 'error');
      // 先约束要生成的 DOM；实际图像大小在 clone 布局后另行检查。
      const tooManyCells = () => this.visibleRows.length * Math.max(1, this.columns.length) > 20000;
      const tooLarge = '表格太大，无法导出 PNG；请减少筛选结果或列数，或改用 Excel';
      if (tooManyCells()) return this.toast(tooLarge, 'error');
      this.pngLoading = true;
      const table = this.table;
      let clone;
      try {
        const render = await this.loadPngRenderer();
        if (this.table !== table || this.tableLoading || !this.visibleRows.length) {
          throw new Error('表格已变化，请重新导出');
        }
        if (tooManyCells()) throw new Error(tooLarge);
        const filename = this.defaultFileName.replace(/\.xlsx$/i, '.png');
        // 仅为快照临时展开所有可见行；不要覆盖用户的分页选择或表格选区。
        this.pngCaptureRows = true;
        try {
          await this.$nextTick();
          const wrap = this.$refs.tableWrap;
          if (this.table !== table || this.tableLoading || !wrap) throw new Error('表格已变化，请重新导出');
          clone = wrap.cloneNode(true);
          clone.classList.remove('output-staging');
        } finally {
          this.pngCaptureRows = false;
        }
        clone.classList.add('png-export');
        clone.setAttribute('aria-hidden', 'true');
        clone.inert = true;
        Object.assign(clone.style, { position: 'absolute', top: '0', left: '0', zIndex: '-1', width: 'max-content', maxWidth: 'none' });
        const title = document.createElement('div');
        title.className = 'png-title';
        const t = this.findTpl(this.tplKey);
        title.textContent = 'PerfDog ' + this.platformLabel + ' 性能数据' + (t && this.tplKey !== BUILTIN ? ' · ' + t.name : '')
          + '　' + new Date().toLocaleString();
        clone.prepend(title);
        const windowWidth = document.documentElement.scrollWidth;
        document.body.appendChild(clone);
        const width = clone.scrollWidth, height = clone.scrollHeight;
        if (!width || !height) throw new Error('无法读取表格尺寸，请重试');
        const scale = Math.min(2, 8192 / width, 8192 / height, Math.sqrt(16000000 / (width * height)));
        if (scale < 1) throw new Error(tooLarge);
        const canvas = await render(clone, { backgroundColor: '#ffffff', scale, width, height, windowWidth });
        const blob = await new Promise(res => canvas.toBlob(res, 'image/png'));
        if (!blob) throw new Error('生成图片失败');
        triggerDownload(blob, filename);
        this.toast('已导出 PNG');
      } catch (e) {
        this.toast('导出 PNG 失败：' + e.message, 'error');
      } finally {
        if (clone) clone.remove();
        this.pngLoading = false;
      }
    },

    /* ---------------- 指标目录 ---------------- */
    async refreshCatalog() {
      if (!this.user) return;
      const platform = this.activePlatform, seq = ++this.catalogRequestSeq;
      if (!this.activeReports.some(r => r.report_id === this.referenceReportId)) {
        this.referenceReportId = this.activeReports.length ? this.activeReports[0].report_id : '';
      }
      const reportIds = this.referenceReportId ? [this.referenceReportId] : [];
      const reportAccounts = {};
      const refRep = this.activeReports.find(r => r.report_id === this.referenceReportId);
      if (refRep && refRep.account_id) reportAccounts[this.referenceReportId] = refRep.account_id;
      this.catalogLoading = true;
      try {
        const result = await this.api(this.multiPath('/api/catalog'), {
          method:'POST', body:{platform,report_ids:reportIds,report_accounts:reportAccounts},
        });
        if (seq !== this.catalogRequestSeq || platform !== this.activePlatform) return;
        this.catalog = result;
        const f = Object.assign({}, this.folded);
        result.groups.forEach(g => { if (g.collapsed && f[g.name] === undefined) f[g.name] = true; });
        this.folded = f;
      } catch (e) { if (seq === this.catalogRequestSeq) this.toast('读取参数失败：' + e.message, 'error'); }
      finally { if (seq === this.catalogRequestSeq) this.catalogLoading = false; }
    },

    /* ---------------- 表格：只生成当前平台，快速切换时丢弃旧响应 ---------------- */
    switchResultRenderer(mode) {
      if (!['univer', 'legacy'].includes(mode)) return;
      this.resultRenderer = mode;
      localStorage.setItem('pd_result_renderer', mode);
      if (mode === 'univer') this.scheduleUniver();
      else this.$nextTick(this.measureCols);
    },
    jumpPreviewPage(input) {
      // 输入完成才翻页。不把清空输入时的空串当作第 0 页，也不允许过界留下空白表。
      const n = Number(input.value);
      if (input.value !== '' && Number.isInteger(n)) this.page = Math.min(this.pageCount, Math.max(1,n));
      input.value = String(this.page);
    },
    async exportUniver(snapshot) {
      if (this.exporting || !this._univerBody) return;
      const token = this.token, workspace = this.workspaceId, multi = this.multiMode;
      const changed = () => token !== this.token || workspace !== this.workspaceId || multi !== this.multiMode;
      this.exporting = true;
      try {
        const result = await this.api(this.multiPath('/api/univer/export'), {method:'POST', raw:true, body:Object.assign({}, this._univerBody, {snapshot})});
        const blob = await result.blob();
        if (changed()) return;
        triggerDownload(blob, 'PerfDog_Univer工作簿.xlsx');
        this.$refs.univerFrame?.contentWindow.postMessage({channel:'perfdog-univer-v1',type:'exported'},location.origin);
        this.toast('已导出原始数据与全部分析页');
      } catch(e) {
        if (!changed()) {
          this.toast('工作簿导出失败：'+e.message,'error');
          this.$refs.univerFrame?.contentWindow.postMessage({channel:'perfdog-univer-v1',type:'export-error',message:e.message},location.origin);
        }
      } finally { this.exporting = false; }
    },
    async refreshTable() {
      const selection = this.currentSelection(), platform = this.activePlatform;
      if (!selection.length) {
        if (this._tableAbort) this._tableAbort.abort();
        this._tableAbort = null; this._tablePending = null;
        ++this.tableRequestSeq;
        this.table = null; this.tableLoading = false; this.selRange = null;
        return;
      }
      const body = {platform,selection,template:this.tpl};
      const tenant = this.multiMode ? ('ws:' + this.workspaceId) : (this.user && this.user.uid);
      const key = JSON.stringify([tenant, body, this.settings.aliases, this.settings.connections]);
      if (this._tablePending && this._tablePending.seq === this.tableRequestSeq && this._tablePending.key === key) {
        return this._tablePending.promise;
      }
      if (this._tableAbort) this._tableAbort.abort();
      const seq = ++this.tableRequestSeq;
      const controller = new AbortController(); this._tableAbort = controller;
      const started = performance.now();
      this.tableLoading = true;
      const promise = (async () => {
        try {
          const result = await this.api(this.multiPath('/api/table'), {method:'POST',body,signal:controller.signal});
          if (seq !== this.tableRequestSeq || platform !== this.activePlatform) return;
          this.table = result; this.selRange = null;
        } catch (e) {
          if (seq === this.tableRequestSeq && e.name !== 'AbortError') {
            this.table = null; this.selRange = null;
            this.toast('生成表格失败：' + e.message, 'error');
          }
        } finally {
          if (seq === this.tableRequestSeq) {
            this.tableLoading = false;
            if (this.table) this.$nextTick(() => { if (seq === this.tableRequestSeq) recordWorkspaceTime('结果表更新', started); });
          }
          if (this._tablePending && this._tablePending.seq === seq) this._tablePending = null;
        }
      })();
      this._tablePending = {key,seq,promise};
      return promise;
    },
    metricHeadStyle(c) { return { borderBottom: '2px solid ' + (GROUP_COLORS[c.group] || '#6B7280') }; },
    /* 文本左对齐，数值指标右对齐，判定列保持居中。 */
    cellClass(ci) {
      const c = this.columns[ci];
      if (!c) return {};
      return { l: c.kind === 'info' || c.id === 'v:fails', 'metric-num': c.kind === 'metric', fails: c.id === 'v:fails' };
    },
    metricIsMissing(column, cell) {
      // 只给数值指标显示缺失标记。「0」是真实数值，不能用真值判断。
      return !!column && column.kind === 'metric' && !Number.isFinite(cell.v);
    },
    canInspectCell(column, cell) {
      return !!column && (column.id === 'info:case_name' || column.id === 'v:fails') && String(cell.t ?? '').trim() !== '';
    },
    openTableCellDetail(column, cell) {
      this.tableCellDetail = {label: column.label, text: String(cell.t ?? '')};
    },
    /* ---------------- 拖动表头调整列顺序 ---------------- */
    onColDragStart(i, e) {
      this.dragCol = i;
      this.dragOver = -1;
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        // Firefox 要求必须 setData 才会触发 drag 事件
        try { e.dataTransfer.setData('text/plain', String(i)); } catch (err) { /* 忽略 */ }
      }
    },
    onColDragOver(i, e) {
      if (this.dragCol < 0) return;
      e.preventDefault();                       // 关键：不 preventDefault 不会触发 drop
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      if (this.dragOver !== i) this.dragOver = i;
    },
    onColDragLeave(i) { if (this.dragOver === i) this.dragOver = -1; },
    onColDrop(i, e) {
      e.preventDefault();
      const from = this.dragCol;
      this.dragCol = -1;
      this.dragOver = -1;
      if (from < 0 || from === i) return;
      const cols = this.tpl.columns.slice();
      const sortIds = this.sorts.map(s => ({id: cols[s.col], dir: s.dir}));
      if (from >= cols.length) return;
      const moved = cols.splice(from, 1)[0];
      // 拖到目标列左半边=插到它前面；右半边=插到它后面
      const rect = e.currentTarget.getBoundingClientRect();
      let to = i + (e.clientX > rect.left + rect.width / 2 ? 1 : 0);
      if (from < to) to -= 1;
      cols.splice(Math.max(0, Math.min(to, cols.length)), 0, moved);
      this.tpl.columns = cols;
      this.sorts = sortIds.map(s => ({col: cols.indexOf(s.id), dir: s.dir})).filter(s => s.col >= 0);
      this.setDirty();                          // 重算表格；模板里也保存这个顺序
    },
    onColDragEnd() { this.dragCol = -1; this.dragOver = -1; },
    isHidden(c) { return this.hiddenCols.has(c.id); },
    sortMark(ci) {
      const i = this.sorts.findIndex(s => s.col === ci);
      if (i < 0) return '';
      return (this.sorts[i].dir > 0 ? '↑' : '↓') + (this.sorts.length > 1 ? String(i + 1) : '');
    },
    baselineFor(row) {
      if (this.baselineMap.size) {
        for (const code of baselineDevices(row)) if (this.baselineMap.has(code)) return this.baselineMap.get(code);
      }
      return this.baselineRow;
    },
    baselineTitle(row) {
      const text = id => row.cells[this.baselineColumnIds[id]]?.t;
      const account = text('info:account') || baselineRowKey(row).split('|')[0];
      return [text('info:case_name') || row.report_id, text('info:label') || String(row.label_id),
        row.device_model || row.device, account].filter(Boolean).join(' · ');
    },
    colStyle(c) {
      if (!c) return {};
      const w = (this.tpl.col_widths || {})[c.id];
      return w ? { width: w + 'px', minWidth: w + 'px', maxWidth: w + 'px' } : {};
    },
    startResizeCol(i, e) {
      const c = this.columns[i];
      if (!c) return;
      const th = e.currentTarget ? e.currentTarget.parentElement : null;
      const startW = th ? th.getBoundingClientRect().width : 100;
      const startX = e.clientX;
      const id = c.id;
      const move = (ev) => {
        const w = Math.max(56, Math.min(900, Math.round(startW + ev.clientX - startX)));
        const widths = Object.assign({}, this.tpl.col_widths, { [id]: w });
        this.tpl = Object.assign({}, this.tpl, { col_widths: widths });
        this.dirty = true;
      };
      const up = () => {
        document.removeEventListener('mousemove', move);
        document.removeEventListener('mouseup', up);
        this.saveSession();
      };
      document.addEventListener('mousemove', move);
      document.addEventListener('mouseup', up);
    },
    sortBy(i, e) {
      const exist = this.sorts.find(s => s.col === i);
      if (e && e.shiftKey) {
        if (!exist) this.sorts.push({ col: i, dir: 1 });
        else if (exist.dir > 0) exist.dir = -1;
        else this.sorts = this.sorts.filter(s => s.col !== i);
      } else {
        if (!exist || this.sorts[0].col !== i) this.sorts = [{ col: i, dir: 1 }];
        else if (exist.dir > 0) this.sorts = [{ col: i, dir: -1 }];
        else this.sorts = [];
      }
      this.page = 1;
      this.clearSelection();
      this.saveSession();
    },

    /* ---------------- 单元格选区 ---------------- */
    normRange() {
      const s = this.selRange;
      if (!s) return null;
      return { r1: Math.min(s.a.r, s.f.r), r2: Math.max(s.a.r, s.f.r), c1: Math.min(s.a.c, s.f.c), c2: Math.max(s.a.c, s.f.c) };
    },
    clearSelection() { this.selRange = null; },
    startSel(e, r, c) {
      if (e.button !== 0) return;
      e.preventDefault();               // 阻止浏览器文本选择，否则复制会带上别的行
      this.$refs.tableWrap?.focus({ preventScroll: true }); // 选区以后键盘操作归结果表，而不是整张长页。
      if (e.shiftKey && this.selRange) this.selRange = { a: this.selRange.a, f: { r, c } };
      else this.selRange = { a: { r, c }, f: { r, c } };
      this.dragging = true;
      this._lastMouse = { x: e.clientX, y: e.clientY };
    },
    onMouseMove(e) {
      if (!this.dragging) return;
      this._lastMouse = { x: e.clientX, y: e.clientY };
      this._extendSelAt(e.clientX, e.clientY);
      this._scheduleEdgeScroll();
    },
    onMouseUp() {
      this.dragging = false;
      this._stopEdgeScroll();
    },
    /** 把鼠标坐标（可以超出表格）换算成最近的单元格，用来扩展选区 */
    _extendSelAt(x, y) {
      const wrap = this.$refs.tableWrap;
      if (!wrap || !this.selRange) return;
      const rect = wrap.getBoundingClientRect();
      // 指针在表格外时收回到表格内侧；右侧/底部留出滚动条宽度，顶部留出表头高度
      let cx = x, cy = y;
      if (cx < rect.left) cx = rect.left + 12;
      else if (cx > rect.right) cx = rect.right - 14;
      if (cy < rect.top) cy = rect.top + 36;
      else if (cy > rect.bottom) cy = rect.bottom - 14;
      const el = document.elementFromPoint(cx, cy);
      const td = el && el.closest ? el.closest('td[data-r]') : null;
      if (!td) return;
      const r = +td.dataset.r, c = +td.dataset.c;
      if (this.selRange.f.r !== r || this.selRange.f.c !== c) {
        this.selRange = { a: this.selRange.a, f: { r, c } };
      }
    },
    /** 拖到表格边缘时自动滚动；鼠标停在边缘会持续滚动，不用再拖 */
    _edgeScroll(x, y) {
      const wrap = this.$refs.tableWrap;
      if (!wrap) return false;
      const rect = wrap.getBoundingClientRect();
      const edge = 56;
      let dx = 0, dy = 0;
      // 速度随“超出边缘的距离”增加，但封顶，避免一下冲到最右边不好控制
      if (x > rect.right - edge) dx = Math.min(22, 4 + (x - (rect.right - edge)) * 0.5);
      else if (x < rect.left + edge) dx = -Math.min(22, 4 + ((rect.left + edge) - x) * 0.5);
      if (y > rect.bottom - edge) dy = Math.min(16, 3 + (y - (rect.bottom - edge)) * 0.35);
      else if (y < rect.top + edge) dy = -Math.min(16, 3 + ((rect.top + edge) - y) * 0.35);
      if (!dx && !dy) return false;
      const beforeL = wrap.scrollLeft, beforeT = wrap.scrollTop;
      wrap.scrollLeft += dx;
      wrap.scrollTop += dy;
      return wrap.scrollLeft !== beforeL || wrap.scrollTop !== beforeT;
    },
    _scheduleEdgeScroll() {
      if (this._edgeRaf) return;
      this._edgeRaf = requestAnimationFrame(() => this._tickEdgeScroll());
    },
    _tickEdgeScroll() {
      this._edgeRaf = 0;
      if (!this.dragging || !this._lastMouse) return;
      const { x, y } = this._lastMouse;
      const moved = this._edgeScroll(x, y);
      this._extendSelAt(x, y);
      if (moved) this._scheduleEdgeScroll();
    },
    _stopEdgeScroll() {
      if (this._edgeRaf) cancelAnimationFrame(this._edgeRaf);
      this._edgeRaf = 0;
    },
    cellCss(ri, ci) {
      const row = this.displayRows[ri];
      if (!row) return '';
      let css = styleCss(row.cells[ci].s) + styleCss(row.cells[ci].cs);
      const r = this.pngCaptureRows ? null : this.normRange();
      if (r) {
        if (ri >= r.r1 && ri <= r.r2 && ci >= r.c1 && ci <= r.c2) {
          // 单侧绘制避免相邻边叠加；只预览选区，不改变数据或模板。
          if (this.copyWithBorder) {
            const line = this.copyBorderLine(true);
            css += 'border-right:' + line + ';border-bottom:' + line + ';';
            if (ri === r.r1) css += 'border-top:' + line + ';';
            if (ci === r.c1) css += 'border-left:' + line + ';';
          } else css += 'border:none;';
          const shadows = [];
          if (ri === r.r1) shadows.push('inset 0 2px 0 #0052D9');
          if (ri === r.r2) shadows.push('inset 0 -2px 0 #0052D9');
          if (ci === r.c1) shadows.push('inset 2px 0 0 #0052D9');
          if (ci === r.c2) shadows.push('inset -2px 0 0 #0052D9');
          shadows.push('inset 0 0 0 9999px rgba(0,82,217,0.10)');
          css += 'box-shadow:' + shadows.join(',') + ';';
        }
      }
      return css;
    },

    /* ---------------- 复制（选区 / 整表） ---------------- */
    buildCopyMatrix(range) {
      const rows = this.visibleRows.slice(range.r1, range.r2 + 1);
      const indices = this.columns.map((c, i) => i)
        .filter(i => i >= range.c1 && i <= range.c2 && !this.isHidden(this.columns[i]));
      const cols = indices.map(i => this.columns[i]);
      return { rows, cols, indices, includeGroup: range.c1 === 0, startCol: range.c1 };
    },
    escapeHtml(v) {
      return String(v == null ? '' : v).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
    },
    copyCellHtml(cell) {
      const text = this.escapeHtml(cell.t);
      const href = String(cell.link || '').trim();
      // 只允许 http(s)，避免剪贴板里的数据被当成 javascript: 链接；Excel/飞书均可识别 <a href>。
      if (!/^https?:\/\//i.test(href)) return text;
      return '<a href="' + this.escapeHtml(href) + '" target="_blank" rel="noopener noreferrer" style="color:#0052D9;text-decoration:underline">' + text + '</a>';
    },
    copyNumberStyle(cell) {
      const nf = String(cell.nf || '').replace(/'/g, '');
      // mso-number-format 让 Excel/飞书把数字按显示格式识别，而不是把格式化后的文本当字符串。
      return nf ? "mso-number-format:'" + nf + "';" : '';
    },
    openCopyPreview() {
      if (!this.table || !this.visibleRows.length) return;
      this.copyPreviewDlg = true;
    },
    copyBorderLine(preview = false) {
      // 实测飞书会将 0.75pt / 1px 转为 1pt；其原生细线为 0.5pt。
      // 同时经桌面 Excel 验证，0.5pt 仍是 xlThin (Weight=2)。
      const lines = { hairline: preview ? '0.5pt solid' : 'hairline',
        thin: '0.5pt solid', medium: '1pt solid', thick: '1.5pt solid',
        dashed: '0.5pt dashed', dotted: '0.5pt dotted', double: '0.5pt double' };
      return (lines[this.copyBorderWidth] || lines.thin) + ' #1f2329';
    },
    matrixToHtml(m, withHeader = true, preview = false) {
      // 显式输出四条单元格边，匹配飞书原生 HTML；table 不输出任何边框。
      const line = this.copyBorderLine(preview);
      const border = this.copyWithBorder
        ? ['top', 'right', 'bottom', 'left'].map(side => 'border-' + side + ':' + line + ';').join('')
        : 'border:none;';
      // style 外层是双引号，字体名必须用单引号；所有文本统一转义。
      const thBase = 'padding:3px 8px;' + border + "font-family:'Microsoft YaHei';font-size:12px;text-align:center;white-space:nowrap;";
      let html = '<table cellspacing="0" cellpadding="2" style="border-collapse:collapse;">';
      if (withHeader) {
        if (m.includeGroup) {
          const groups = [];
          m.cols.forEach(c => {
            const name = c.group || '基础信息';
            const last = groups[groups.length - 1];
            if (last && last.name === name) last.span += 1;
            else groups.push({ name, span: 1, color: GROUP_COLORS[name] || '#6B7280' });
          });
          html += '<tr>' + groups.map(g => '<th colspan="' + g.span + '" style="' + thBase +
            'background:' + g.color + ';color:#fff;font-weight:700">' + this.escapeHtml(g.name) + '</th>').join('') + '</tr>';
        }
        html += '<tr>' + m.cols.map(c => '<th style="' + thBase +
          'background:#EEF1F6;color:#1F2733;font-weight:600;">' + this.escapeHtml(c.label) + '</th>').join('') + '</tr>';
      }
      m.rows.forEach(row => {
        html += '<tr>';
        for (let i = 0; i < m.cols.length; i++) {
          const cell = row.cells[m.indices ? m.indices[i] : m.startCol + i] || {};
          html += '<td style="' + thBase + 'background:#fff;font-weight:400;' + this.copyNumberStyle(cell) + styleCss(cell.s) + styleCss(cell.cs) + '">' + this.copyCellHtml(cell) + '</td>';
        }
        html += '</tr>';
      });
      return html + '</table>';
    },
    matrixToTsv(m, withHeader = true) {
      const head = m.cols.map(c => c.label).join('\t');
      const body = m.rows.map(row => m.cols.map((c, i) => String((row.cells[m.indices ? m.indices[i] : m.startCol + i] || {}).t ?? '').replace(/[\t\n]/g, ' ')).join('\t'));
      return (withHeader ? [head].concat(body) : body).join('\n');
    },
    async writeClipboard(html, text) {
      try {
        if (navigator.clipboard && window.ClipboardItem && window.isSecureContext) {
          await navigator.clipboard.write([new ClipboardItem({
            'text/html': new Blob([html], { type: 'text/html' }),
            'text/plain': new Blob([text], { type: 'text/plain' }),
          })]);
          return true;
        }
      } catch (e) { /* 落到下面的兜底 */ }
      // 非 https（局域网 IP）没有 Clipboard API：用隐藏 contenteditable + execCommand
      const div = document.createElement('div');
      div.contentEditable = 'true';
      div.style.cssText = 'position:fixed;left:-9999px;top:0;';
      div.innerHTML = html;
      document.body.appendChild(div);
      const range = document.createRange();
      range.selectNodeContents(div);
      const sel = window.getSelection();
      sel.removeAllRanges(); sel.addRange(range);
      let ok = false;
      try { ok = document.execCommand('copy'); } finally { sel.removeAllRanges(); div.remove(); }
      return ok;
    },
    async copyRange() {
      const r = this.normRange();
      if (!r) return this.toast('先在表格里按住鼠标拖出一个区域', 'error');
      const m = this.buildCopyMatrix(r);
      const ok = await this.writeClipboard(this.matrixToHtml(m, this.copyWithHeader), this.matrixToTsv(m, this.copyWithHeader));
      this.toast(ok ? ('已复制 ' + this.selText + ' 区域') : '复制失败，请直接框选后 Ctrl+C');
    },
    async copyAll() {
      if (!this.visibleRows.length) return;
      const m = this.buildCopyMatrix({ r1: 0, r2: this.visibleRows.length - 1, c1: 0, c2: this.columns.length - 1 });
      const ok = await this.writeClipboard(this.matrixToHtml(m, this.copyWithHeader), this.matrixToTsv(m, this.copyWithHeader));
      this.toast(ok ? ('已复制整表（' + this.visibleRows.length + ' 行' + (this.copyWithHeader ? '，含表头' : '') + '）') : '复制失败，请直接框选后 Ctrl+C');
    },
    onKeydown(e) {
      // 对话框里的 Ctrl+A / Ctrl+C 应选取和复制全文，不能触发底层结果表快捷键。
      if (this.tableCellDetail || this.mcpDlg) return;
      // 在长页其他区按 Ctrl+A/C 不应该命中表格；滚动来到表格后聚焦或框选仍可使用快捷键。
      if (this.workspaceLayout === 'single' ? !e.target?.closest?.('#workspace-results') : this.workspaceView !== 'results') return;
      if (e.key === 'Escape') { this.clearSelection(); }
      const tag = (e.target && e.target.tagName) || '';
      const inInput = ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag) || (e.target && e.target.isContentEditable);
      if ((e.ctrlKey || e.metaKey) && String(e.key).toLowerCase() === 'c'
        && !inInput && this.selRange) {
        e.preventDefault();
        this.copyRange();
      }
      // Ctrl+A：没在输入框里时，全选表格所有单元格（方便一次复制整表）
      if ((e.ctrlKey || e.metaKey) && String(e.key).toLowerCase() === 'a'
        && !inInput && this.table && this.visibleRows.length) {
        e.preventDefault();
        this.selRange = { a: { r: 0, c: 0 }, f: { r: this.visibleRows.length - 1, c: this.columns.length - 1 } };
      }
    },

    /* ---------------- Excel 导出预览：预览、下载使用同一套范围计算 ---------------- */
    sortResultRows(rows) {
      // 调用方提供自己的数组；不要原地改 table.rows（服务端预览缓存的前端副本）。
      if (!this.sorts.length) return rows;
      return rows.sort((a, b) => {
        for (const s of this.sorts) {
          const x = a.cells[s.col]?.v, y = b.cells[s.col]?.v;
          // 缺失值始终排在末尾；升降序只改变有效数据之间的顺序。
          if (x == null || x === '') { if (y == null || y === '') continue; return 1; }
          if (y == null || y === '') return -1;
          const cmp = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'zh');
          if (cmp) return cmp * s.dir;
        }
        return 0;
      });
    },
    excelScope(name) {
      const columns = this.excelVisibleColumns;
      const rows = this.visibleRows;
      if (name === 'all') return { rows: this.sortResultRows((this.table?.rows || []).slice()), columns };
      if (name === 'page') {
        // PNG 抓图会临时展开整张表，Excel 当前页不能依赖那个渲染状态。
        const offset = this.pageSize ? (Math.min(this.page, this.pageCount) - 1) * this.pageSize : 0;
        return { rows: this.pageSize ? rows.slice(offset, offset + this.pageSize) : rows, columns };
      }
      if (name === 'selection') {
        // 选区行号是「过滤、排序后」全表坐标，不是当前页下标；隐藏数据列不随框带出。
        const range = this.normRange();
        return range ? {
          rows: rows.slice(range.r1, range.r2 + 1),
          columns: columns.filter(({index}) => index >= range.c1 && index <= range.c2),
        } : { rows: [], columns: [] };
      }
      return { rows, columns };
    },
    excelFilename(input) {
      // 保留中文和扩展名。先规范用户输入，再回落到实际的默认模板文件名。
      const clean = (s) => Array.from(String(s || '').replace(/[\\/:*?"<>|\u0000-\u001f]/g, '').trim()
        .replace(/\.xlsx$/i, '')).slice(0, 75).join('').replace(/[ .]+$/, '');
      return (clean(input) || clean(this.defaultFileName) || 'PerfDog') + '.xlsx';
    },
    openExcelExportDlg() {
      if (this.exporting || this.tableLoading || !this.table?.rows.length) return;
      this.exportScopeName = 'filtered';     // 不记住曾选的未筛选范围，防止下次误导出。
      this.exportFileDraft = this.fileName;
      this.exportAuxiliary = true;
      this.exportDlg = true;
    },
    excelExportBody(name, scope) {
      const fromPreview = name !== undefined;
      const data = scope || this.excelScope(name || 'filtered');
      const tpl = this.findTpl(this.tplKey);
      const base = name !== 'selection' && this.baselineRow;
      return {
        platform: this.activePlatform, selection: this.currentSelection(), template: this.tpl,
        filename: this.excelFilename(fromPreview ? this.exportFileDraft : this.fileName),
        title: 'PerfDog ' + this.platformLabel + ' 性能数据' + (tpl && this.tplKey !== BUILTIN ? ' - ' + tpl.name : ''),
        // 新接口使用精确行键，按账号、报告和场景区分重名/重复 ID，列也按预览顺序传入。
        row_keys: data.rows.map(r => r.key || '|' + r.report_id + '|' + r.label_id),
        column_ids: data.columns.map(({column}) => column.id),
        include_auxiliary: fromPreview ? this.exportAuxiliary : true,
        baseline: base ? baselineRef(base) : null,
        device_baselines: name === 'selection' ? [] : this.deviceBaselineRows.map(baselineRef),
      };
    },
    async exportExcel(scopeName) {
      if (this.exporting) return;
      if (this.tableLoading) return this.toast('表格正在生成，请稍后导出', 'error');
      if (!this.table || !this.table.rows.length) return this.toast('没有可导出的数据', 'error');
      if (scopeName !== undefined && !['filtered', 'page', 'selection', 'all'].includes(scopeName)) return;
      const data = this.excelScope(scopeName || 'filtered');
      if (!data.rows.length) return this.toast('当前范围没有可导出的行', 'error');
      if (!data.columns.length) return this.toast('当前范围没有可导出的数据列', 'error');
      const token = this.token, workspace = this.workspaceId, multi = this.multiMode;
      const sessionChanged = () => token !== this.token || workspace !== this.workspaceId || multi !== this.multiMode;
      this.exporting = true;
      try {
        const res = await this.api(this.multiPath('/api/export'), {
          method: 'POST', raw: true, body: this.excelExportBody(scopeName, data),
        });
        // 新端点同时回报行列数。若缓存或部署版本导致任何出入，不下载与预览不符的文件。
        const gotRows = res.headers.get('X-Export-Rows'), gotCols = res.headers.get('X-Export-Columns');
        if (Number(gotRows) !== data.rows.length || Number(gotCols) !== data.columns.length) {
          throw new Error('导出文件与预览范围不一致，请刷新后重试');
        }
        const blob = await res.blob();
        // 账号切换/注销后，迟到的文件不能自动下载到新的会话。
        if (sessionChanged()) return;
        const cd = res.headers.get('Content-Disposition') || '';
        const mm = cd.match(/filename\*=UTF-8''([^;]+)/);
        triggerDownload(blob, mm ? decodeURIComponent(mm[1]) : 'PerfDog.xlsx');
        if (scopeName !== undefined) this.exportDlg = false;
        this.toast('已导出 ' + data.rows.length + ' 行 × ' + data.columns.length + ' 列');
      } catch (e) { if (!sessionChanged()) this.toast('导出失败：' + e.message, 'error'); }
      finally { this.exporting = false; }
    },

    /* ---------------- 显示列 / 行号 ---------------- */
    openColsDlg() {
      const d = {};
      this.columns.forEach(c => { d[c.id] = !this.isHidden(c); });
      this.colsDraft = d;
      this.colsSearch = '';
      this.colsDlg = true;
    },
    toggleAllCols(v) { const d = Object.assign({}, this.colsDraft); this.colsFiltered.forEach(c => { d[c.id] = v; }); this.colsDraft = d; },
    applyCols() {
      const keep = this.columns.filter(c => this.colsDraft[c.id]);
      if (!keep.length) return this.toast('至少要保留一列', 'error');
      const hidden = this.columns.filter(c => !this.colsDraft[c.id]).map(c => c.id);
      this.tpl = Object.assign({}, this.tpl, { hidden_columns: hidden });
      this.colsDlg = false;
      this.setDirty();
    },
    setRowNo(v) {
      this.tpl = Object.assign({}, this.tpl, { show_row_no: v });
      this.setDirty();
    },

    /* ---------------- P0：数字格式 / 行高 / 打印 ---------------- */
    openFormatDlg() {
      const fm = this.tpl.formats || {};
      const draft = {};
      this.formatColumns.forEach(c => {
        const old = fm[c.id] || {};
        draft[c.id] = {
          decimals: old.decimals == null ? '' : String(old.decimals),
          thousands: old.thousands === true,
          percent: old.percent === true,
        };
      });
      this.formatDraft = draft;
      this.rowHeightDraft = this.tpl.row_height || 'auto';
      this.wrapDraft = this.tpl.wrap_text === true;
      this.formatDlg = true;
    },
    applyFormat() {
      const formats = {};
      this.formatColumns.forEach(c => {
        const f = this.formatDraft[c.id] || {};
        const decimals = f.decimals === '' || f.decimals == null ? null : Number(f.decimals);
        const percent = f.percent === true && c.unit === '%';
        if (decimals != null || f.thousands === true || percent) {
          formats[c.id] = { decimals, thousands: f.thousands === true, percent };
        }
      });
      this.tpl = Object.assign({}, this.tpl, {
        formats, wrap_text: !!this.wrapDraft, row_height: this.rowHeightDraft || 'auto',
      });
      this.formatDlg = false;
      this.setDirty();
      this.toast('已应用数字格式');
    },
    cellKey(row, col) {
      const base = row.key || [
        row.account_id || '', row.report_id || '',
        row.label_id == null ? 'all' : row.label_id,
      ].join('|');
      return base + '|' + col.id;
    },
    cellStyleCss(cell) {
      return styleCss(cell && cell.cs);
    },
    openCellStyleDlg() {
      const range = this.normRange();
      if (!range) return this.toast('请先在表格里选中单元格', 'error');
      const row = this.displayRows[range.r1];
      const col = this.columns[range.c1];
      if (!row || !col) return this.toast('请先在表格里选中单元格', 'error');
      const cs = (row.cells[range.c1] && row.cells[range.c1].cs) || {};
      this.cellStyleDraft = {
        bold: cs.bold === true,
        italic: cs.italic === true,
        size: cs.size == null ? '' : cs.size,
        color: cs.color || '',
        fill: cs.fill || '',
      };
      this.cellStyleDlg = true;
    },
    applyCellStyle() {
      const range = this.normRange();
      if (!range) { this.cellStyleDlg = false; return this.toast('请先在表格里选中单元格', 'error'); }
      const d = this.cellStyleDraft || {};
      const style = {};
      if (d.bold) style.bold = true;
      if (d.italic) style.italic = true;
      if (d.size !== '' && d.size != null) style.size = Number(d.size);
      if (d.color) style.color = d.color;
      if (d.fill) style.fill = d.fill;
      const validColor = v => /^#[0-9A-Fa-f]{6}$/.test(String(v || ''));
      if (style.color && !validColor(style.color)) delete style.color;
      if (style.fill && !validColor(style.fill)) delete style.fill;
      const hasStyle = Object.keys(style).length > 0;
      const map = Object.assign({}, this.tpl.cell_styles || {});
      const byKey = {};
      this.table.rows.forEach(r => {
        const base = r.key || [r.account_id || '', r.report_id || '', r.label_id == null ? 'all' : r.label_id].join('|');
        byKey[base] = r;
      });
      let count = 0;
      for (let r = range.r1; r <= range.r2; r++) {
        const row = this.displayRows[r];
        if (!row) continue;
        const base = row.key || [row.account_id || '', row.report_id || '', row.label_id == null ? 'all' : row.label_id].join('|');
        const target = byKey[base] || row;
        for (let c = range.c1; c <= range.c2; c++) {
          const col = this.columns[c];
          if (!col || this.isHidden(col)) continue;
          const key = base + '|' + col.id;
          target.cells[c] = Object.assign({}, target.cells[c]);
          if (hasStyle) {
            map[key] = Object.assign({}, style);
            target.cells[c].cs = Object.assign({}, style);
          } else {
            delete map[key];
            delete target.cells[c].cs;
          }
          count++;
        }
      }
      this.tpl = Object.assign({}, this.tpl, { cell_styles: map });
      this.table = Object.assign({}, this.table, { rows: this.table.rows.slice() });
      this.cellStyleDlg = false;
      this.dirty = true;
      this.saveSession();
      this.toast(hasStyle ? `已应用单元格样式（${count} 个）` : `已清除单元格样式（${count} 个）`);
    },
    clearCellStyle() {
      this.cellStyleDraft = { bold: false, italic: false, size: '', color: '', fill: '' };
      this.applyCellStyle();
    },
    autoFitCols() {
      if (!this.columns.length) return this.toast('请先生成表格', 'error');
      const widths = Object.assign({}, this.tpl.col_widths || {});
      const sample = this.visibleRows.slice(0, 500);
      const textWidth = (s) => {
        let w = 0;
        for (const ch of String(s == null ? '' : s)) w += /[^\x00-\xff]/.test(ch) ? 2 : 1;
        return w;
      };
      this.columns.forEach((c, ci) => {
        let max = textWidth(c.label) + 5;
        sample.forEach(row => {
          const cell = row.cells[ci];
          if (cell) max = Math.max(max, textWidth(cell.t));
        });
        widths[c.id] = Math.max(56, Math.min(300, max * 7 + 18));
      });
      this.tpl = Object.assign({}, this.tpl, { col_widths: widths });
      this.setDirty();
      this.toast('已按当前内容自适应列宽');
    },
    openPrintDlg() {
      this.printDraft = Object.assign({
        orientation: 'landscape', fit_width: true, repeat_header: true, margin: 'normal', footer: true,
      }, this.tpl.print || {});
      this.printDlg = true;
    },
    async applyPrint() {
      this.tpl = Object.assign({}, this.tpl, { print: Object.assign({}, this.printDraft) });
      this.printDlg = false;
      // 纸张设置要随模板保存，但不改变行列或数值。此处若复用 setDirty()，会在
      // window.print() 前进入 tableLoading，把已生成的原表替换成「正在生成表格」。
      this.dirty = true;
      this.saveSession();
      // 网页打印的 @page 不能从 Vue 模板动态传，这里注入一条临时样式；
      // Excel/快照使用同一份 print 配置，三处版式保持一致。
      let st = document.getElementById('pd-print-page');
      if (!st) { st = document.createElement('style'); st.id = 'pd-print-page'; document.head.appendChild(st); }
      const margin = this.printDraft.margin === 'narrow' ? '8mm' : '12mm';
      st.textContent = '@page{size:A4 ' + (this.printDraft.orientation === 'portrait' ? 'portrait' : 'landscape') + ';margin:' + margin + '}';
      this.toast('打印设置已应用，正在打开打印预览…');
      // 打印只在此时准备全部筛选行；工作簿模式也打印原表，不打印空容器或分析页画布。
      this.printCaptureRows = true;
      try { await this.$nextTick(); window.print(); }
      finally { this.printCaptureRows = false; }
    },

    /* ---------------- 报告集 ---------------- */
    async openSets() {
      this.setsDlg = true;
      this.setDraftName = '';
      await this.loadSets();
    },
    async loadSets() {
      if (!this.user) return;
      this.setLoading = true;
      try {
        const r = await this.api('/api/report-sets?platform=' + encodeURIComponent(this.activePlatform));
        this.reportSets = r.sets || [];
      } catch (e) { this.toast('读取报告集失败：' + e.message, 'error'); }
      finally { this.setLoading = false; }
    },
    async saveCurrentSet() {
      const name = this.setDraftName.trim();
      if (!name) return this.toast('请填写报告集名称', 'error');
      if (!this.activeReports.length) return this.toast('当前没有报告', 'error');
      const body = {
        id: 'rs_' + Date.now().toString(36),
        name, platform: this.activePlatform,
        report_ids: this.activeReports.map(r => r.report_id),
        report_accounts: this.activeReports.reduce((m, r) => { if (r.account_id) m[r.report_id] = r.account_id; return m; }, {}),
        selection: this.currentSelection(),
        template: this.tpl,
        baseline: this.baselineRow ? baselineRowKey(this.baselineRow) : '',
        device_baseline_keys: this.deviceBaselineRows.map(baselineRowKey),
        filters: {
          tableSearch: this.tableSearch, onlyFail: this.onlyFail, colFilters: this.colFilters,
          sorts: this.sorts, hidden_columns: this.tpl.hidden_columns || [],
          col_widths: this.tpl.col_widths || {}, show_row_no: this.tpl.show_row_no !== false,
          freezeCol: this.freezeCol,
        },
      };
      try {
        const r = await this.api('/api/report-sets', { method: 'PUT', body });
        this.reportSets = r.sets || [];
        this.setDraftName = '';
        this.toast('已保存报告集「' + name + '」');
      } catch (e) { this.toast('保存报告集失败：' + e.message, 'error'); }
    },
    async applySet(s) {
      if (this.resolving || this.switchingPlatform) return this.toast('工作区正在加载，请稍后恢复报告集', 'error');
      const platform = this.activePlatform;
      if (s.platform && s.platform !== platform) return this.toast('请先切换到 ' + s.platform + ' 工作区', 'error');
      const ids = [...new Set(s.report_ids || [])];
      if (!ids.length) return this.toast('报告集中没有可恢复的报告', 'error');
      if (!confirm('恢复报告集「' + s.name + '」？验证报告后，只替换当前平台的报告与表格设置。')) return;

      const controller = new AbortController();
      const { signal } = controller;
      const platformSeq = this.platformRequestSeq;
      const token = this.token, workspaceId = this.workspaceId, multiMode = this.multiMode;
      const viewKey = () => JSON.stringify([
        this.tpl, this.tplKey, this.dirty, this.currentSelection(), this.activeReports.map(r => r.report_id),
        this.tableSearch, this.onlyFail, this.colFilters, this.sorts, this.freezeCol,
        this.baselineKey, this.baselineKeys, this.referenceReportId, this.settings.aliases, this.settings.connections,
      ]);
      const initialView = viewKey();
      const stillCurrent = () => {
        if (signal.aborted) return false;
        if (platform !== this.activePlatform || platformSeq !== this.platformRequestSeq || token !== this.token ||
            workspaceId !== this.workspaceId || multiMode !== this.multiMode || initialView !== viewKey()) {
          throw new Error('等待期间工作区已变化，请重试');
        }
        return true;
      };
      this._reportsAbort = controller;
      this.resolving = true;
      this.resolveMsg = '正在验证报告集中的 ' + ids.length + ' 个报告…';
      this.setsDlg = false;
      try {
        const savedSel = new Map((s.selection || []).map(item => [item.report_id, item]));
        const primary = (this.accounts[0] && this.accounts[0].account_id) || '';
        const accountMap = Object.fromEntries(ids.map(id => [id,
          savedSel.get(id)?.account_id || (s.report_accounts || {})[id] || primary,
        ]));
        const r = await this.fetchReportBatch(ids, { accountMap, signal });
        if (!stillCurrent()) return;
        const fetched = new Map((r.reports || []).map(rep => [rep.report_id, rep]));
        const restored = ids.map(id => fetched.get(id));
        const incomplete = restored.filter((rep, i) => !rep || rep.platform !== platform ||
          (multiMode && accountMap[ids[i]] && rep.account_id !== accountMap[ids[i]])).length;
        if (incomplete || (r.errors && r.errors.length)) {
          const detail = r.errors?.[0]?.error;
          throw new Error((incomplete ? incomplete + ' 个报告不可用或归属不匹配' : '报告未完整载入') + (detail ? '：' + detail : ''));
        }

        // 只准备新状态，不先清空旧工作区。选区里的字符串 Label ID 转回摘要使用的类型。
        const newSelections = new Map(), selection = [];
        for (const rep of restored) {
          const saved = savedSel.get(rep.report_id);
          const wanted = new Set((saved?.labels || []).map(String));
          const labels = (rep.labels || []).filter(label => wanted.has(String(label.id))).map(label => label.id);
          if (labels.length !== wanted.size || (saved?.all && !rep.has_all)) throw new Error('保存的某个场景已不可用');
          const chosen = { labels, all: !!saved?.all };
          newSelections.set(rep.report_id, chosen);
          if (chosen.all || labels.length) selection.push({ report_id: rep.report_id, account_id: rep.account_id || '', ...chosen });
        }
        const template = clone(s.template || this.tpl);
        const table = selection.length ? await this.api(this.multiPath('/api/table'), {
          method: 'POST', body: { platform, selection, template }, signal,
        }) : null;
        if (!stillCurrent()) return;
        if (selection.length && (!Array.isArray(table?.columns) || !Array.isArray(table?.rows) || !table.rows.length)) {
          throw new Error('无法生成报告集的完整预览');
        }

        // 所有基线在新表中验证成功以后才替换工作区；丢失/歧义时保留原状态。
        const index = indexBaselineRows(table?.rows || []);
        const restoredKey = key => {
          const row = index.get(key);
          if (!row) throw new Error('保存的基线已无法唯一匹配，请检查报告及场景');
          return baselineRowKey(row);
        };
        const primaryKey = s.baseline ? restoredKey(s.baseline) : '';
        const deviceKeys = (s.device_baseline_keys || []).map(restoredKey);
        const remaining = this.reports.filter(rep => rep.platform !== platform);
        if (remaining.some(rep => newSelections.has(rep.report_id))) throw new Error('报告与其他平台的现有记录冲突');
        const sel = Object.fromEntries(remaining.map(rep => [rep.report_id, this.selOf(rep)]).concat([...newSelections]));
        const f = s.filters || {};
        if (this._tableAbort) this._tableAbort.abort();
        this._tableAbort = null; this._tablePending = null;
        ++this.tableRequestSeq;
        this.reports = remaining.concat(restored);
        this.sel = sel; this.picked = {}; this.errors = [];
        this.table = table; this.tableLoading = false; this.clearSelection();
        this.tpl = template; this.tplKey = BUILTIN; this._lastTplKey = BUILTIN; this.dirty = true;
        this.syncStyleFromTpl();
        this.tableSearch = f.tableSearch || '';
        this.onlyFail = !!f.onlyFail;
        this.colFilters = clone(f.colFilters || {});
        this.sorts = clone(f.sorts || []);
        this.freezeCol = Number.isInteger(f.freezeCol) ? f.freezeCol : -1;
        this.page = 1;
        this.baselineKey = primaryKey;
        this.baselineKeys = deviceKeys;
        this.catalog = null; this.referenceReportId = restored[0].report_id;
        this.saveSession();
        this.refreshCatalog();
        this.toast('已恢复报告集「' + s.name + '」');
      } catch (e) {
        if (!signal.aborted) this.toast('恢复报告集失败，原工作区未更改：' + e.message, 'error');
      } finally {
        if (this._reportsAbort === controller) {
          this._reportsAbort = null;
          this.resolving = false;
          this.resolveMsg = '';
        }
      }
    },
    async deleteSet(s) {
      if (!confirm('删除报告集「' + s.name + '」？')) return;
      try {
        const r = await this.api('/api/report-sets/' + encodeURIComponent(s.id), { method: 'DELETE' });
        this.reportSets = r.sets || [];
      } catch (e) { this.toast('删除失败：' + e.message, 'error'); }
    },

    /* ---------------- 多报告对比 ---------------- */
    openCompare() {
      if (!this.table) return;
      const metricIds = this.columns.filter(c => c.kind === 'metric').slice(0, 5).map(c => c.id);
      this.cmpMetricIds = metricIds;
      this.cmpBaselineKey = this.baselineKey;
      this.cmpGroupBy = 'device';
      this.cmpDlg = true;
    },

    /* ---------------- 只读分享快照 ---------------- */
    openSnapshot() {
      if (!this.table) return;
      this.snapTitle = 'PerfDog ' + this.platformLabel + ' 性能数据';
      this.snapHours = 24;
      this.snapPassword = '';
      this.snapResult = null;
      this.snapDlg = true;
    },
    async createSnapshot() {
      if (this.snapCreating) return;
      if (this.tableLoading) return this.toast('表格正在生成，请稍后再分享', 'error');
      if (!this.table || !this.visibleRows.length) return this.toast('没有可分享的数据行', 'error');
      this.snapCreating = true;
      try {
        const onlyRows = this.visibleRows.map(r => r.report_id + '|' + r.label_id);
        const r = await this.api(this.multiPath('/api/snapshots'), {
          method: 'POST',
          body: {
            platform: this.activePlatform, selection: this.currentSelection(), template: this.tpl,
            title: this.snapTitle.trim() || 'PerfDog 性能数据',
            expire_hours: Number(this.snapHours),
            password: this.snapPassword,
            only_rows: onlyRows,
          },
        });
        const s = r.snapshot;
        this.snapResult = { url: location.origin + s.path, expires: s.expires, password: !!s.password };
        this.toast('快照已生成');
      } catch (e) { this.toast('生成快照失败：' + e.message, 'error'); }
      finally { this.snapCreating = false; }
    },
    async copySnapUrl() {
      if (!this.snapResult) return;
      try { await navigator.clipboard.writeText(this.snapResult.url); this.toast('链接已复制'); }
      catch (e) { this.toast('复制失败，请手动选中链接复制', 'error'); }
    },

    /* ---------------- 任务级批量导出 ---------------- */
    taskExportContext() {
      // 不保存 Token；仅用身份、任务、平台判断异步回包是否还属于当前界面。
      return JSON.stringify([this.user?.uid, this.multiMode, this.workspaceId, this.accounts.map(a=>a.account_id), this.taskId, this.activePlatform]);
    },
    async exportTask(action = '') {
      if (this.taskExporting) return;
      if (!this.user) return this.toast('请先登录', 'error');
      if (!this.taskId) return this.toast('请先在「按任务选择」里选择一个任务', 'error');
      const context = this.taskExportContext(), previous = this.taskExportIssue;
      if (action && (!previous || previous.context !== context)) {
        this.taskExportIssue = null; return this.toast('任务或账号已变化，请重新导出当前任务', 'error');
      }
      const filters = {
        case_name: this.caseName.trim(), project_name: this.caseProject,
        devices: (this.caseDevice || '').trim(), app_versions: this.caseAppVersion,
        version_codes: this.caseVersionCode, cpu_types: this.caseCpu,
        gpu_types: this.caseGpu, os_versions: this.caseOs,
        package_name: this.casePkg.trim(), case_type: this.caseType,
      };
      const taskKey = typeof this.taskId === 'string' && this.taskId.includes(':') ? this.taskId : '';
      const taskId = taskKey ? 0 : Number(this.taskId || 0);
      // 恢复操作沿用首次展示清单时的筛选和模板；指纹必须来自最近一次 409，不能替用户跳过核对。
      const body = previous && action ? previous.body : clone({platform:this.activePlatform, task_id:taskId,
        task_key:taskKey, filters, all_pages:true, max_cases:300, split:this.taskSplit, template:this.tpl, whole:false, whole_only:false});
      this.taskExporting = true;
      try {
        const res = await this.api(this.multiPath('/api/task-export'), {
          method: 'POST', raw: true,
          body: action === 'partial' ? {...body,allow_partial:true,confirmation:previous.detail.confirmation} : body,
        });
        const blob = await res.blob();
        if (this.taskExportContext() !== context) return;
        this.taskExportIssue = null;
        const cd = res.headers.get('Content-Disposition') || '';
        const mm = cd.match(/filename\*=UTF-8''([^;]+)/);
        triggerDownload(blob, mm ? decodeURIComponent(mm[1]) : 'PerfDog_任务导出.xlsx');
        const ok = res.headers.get('X-Report-Count'), wanted = res.headers.get('X-Report-Requested') || ok;
        this.toast('已导出 ' + ok + '/' + wanted + ' 份报告' + (Number(res.headers.get('X-Report-Failed')) ? '，文件含缺失清单' : ''));
      } catch (e) {
        if (this.taskExportContext() !== context) return;
        if (e.taskIssue) this.taskExportIssue = {context,body,detail:e.taskIssue};
        else this.toast('任务导出失败：' + e.message, 'error');
      }
      finally { this.taskExporting = false; }
    },


    blankTpl() {
      const columns = DEFAULT_COLUMNS.filter(c => c !== 'gpu_usage');
      if (this.isMobilePlatform) {
        const at = columns.indexOf('info:platform');
        columns.splice(at >= 0 ? at + 1 : columns.length, 0, 'info:connection');
      }
      // 放在 CPU 两列之后、内存之前；不要写死下标，前面插入连接方式后下标会变
      const afterCpu = columns.indexOf('cpu_total') + 1;
      if (this.activePlatform === 'Android' || this.activePlatform === 'HarmonyOS') {
        columns.splice(afterCpu, 0, 'gpu_usage');
      } else if (this.activePlatform === 'iOS') {
        columns.splice(afterCpu, 0, 'gpu_device');
      }
      return {
        platform: this.activePlatform, columns, rules: [], tiers: [],
        styles: { fail: 'red_bold', pass: 'none' },
        col_widths: {}, hidden_columns: [], show_row_no: true,
        formats: {}, wrap_text: false, row_height: 'auto', cell_styles: {},
        print: { orientation: 'landscape', fit_width: true, repeat_header: true, margin: 'normal', footer: true },
      };
    },
    findTpl(key) {
      if (key === BUILTIN) return Object.assign({name:this.platformLabel + ' 默认模板'}, this.blankTpl());
      const [k, ...rest] = key.split(':');
      const name = rest.join(':');
      return (k === 's' ? this.templates.shared : this.templates.personal).find(t => t.name === name);
    },
    applyTpl(t, refresh = true) {
      const key = t.key;
      const src = this.findTpl(key);
      if (!src) return;
      this.tplKey = key;
      this.tpl = {
        platform: this.activePlatform,
        columns: (src.columns || DEFAULT_COLUMNS).slice(),
        rules: JSON.parse(JSON.stringify(src.rules || [])),
        tiers: JSON.parse(JSON.stringify(src.tiers || [])),
        styles: Object.assign({ fail: 'red_bold', pass: 'none' }, JSON.parse(JSON.stringify(src.styles || {}))),
        col_widths: Object.assign({}, src.col_widths || {}),
        hidden_columns: (src.hidden_columns || []).slice(),
        show_row_no: src.show_row_no !== false,
        formats: JSON.parse(JSON.stringify(src.formats || {})),
        wrap_text: src.wrap_text === true,
        row_height: src.row_height || 'auto',
        cell_styles: JSON.parse(JSON.stringify(src.cell_styles || {})),
        print: Object.assign({
          orientation: 'landscape', fit_width: true, repeat_header: true, margin: 'normal', footer: true,
        }, JSON.parse(JSON.stringify(src.print || {}))),
      };
      this.page = 1;
      this.dirty = false;
      this._lastTplKey = key;
      this.syncStyleFromTpl();
      this.tplDlg = false;
      if (refresh) { this.saveLastTemplate(key); this.refreshTable(); this.saveSession(); }
    },
    onTplSelect(key) {
      if (this.dirty && !confirm('当前模板有未保存的修改，切换会丢失，继续？')) {
        this.tplKey = this._lastTplKey || BUILTIN;   // 用户取消，恢复下拉框原值
        return;
      }
      this.applyTpl({ key });
    },
    syncStyleFromTpl() {
      const f = this.tpl.styles && this.tpl.styles.fail;
      const p = this.tpl.styles && this.tpl.styles.pass;
      this.styleFail = typeof f === 'string' ? f : 'red_bold';
      this.stylePass = typeof p === 'string' ? p : 'none';
    },
    onDefaultStyle() {
      this.tpl.styles = { fail: this.styleFail, pass: this.stylePass };
      this.setDirty();
    },
    swatchCss(v) { return styleCss(resolveStyle(v)); },
    swatchCssOf(v, fallbackKey) {
      return styleCss(resolveStyle(v, this.tpl.styles[fallbackKey]));
    },
    setDirty() {
      this.dirty = true;
      this.saveSession();
      this.refreshTable();
    },
    async saveLastTemplate(key) {
      if (!this.user) return;
      const body = { last_templates: { [this.activePlatform]:key }, active_platform:this.activePlatform };
      this.settings.last_templates = Object.assign({}, this.settings.last_templates, body.last_templates);
      try { await this.api('/api/settings', {method:'PUT',body}); } catch (e) { /* 本地快照仍保留 */ }
    },
    async loadTemplates(applyLast) {
      const { activePlatform: platform, token, platformRequestSeq } = this;
      const templates = await this.api('/api/templates?' + new URLSearchParams({platform}));
      if (platform !== this.activePlatform || token !== this.token || platformRequestSeq !== this.platformRequestSeq) return;
      this.templates = templates;
      if (applyLast && !this.dirty) {
        const last = (this.settings.last_templates || {})[platform];
        const legacy = this.settings.last_template
          ? (this.settings.last_template_shared ? 's:' : 'p:') + this.settings.last_template : BUILTIN;
        const key = last || legacy;
        this.applyTpl({ key:this.findTpl(key) ? key : BUILTIN }, false);
      }
    },
    async saveCurrent() {
      const key = this.tplKey;
      if (key === BUILTIN) return this.openSaveAs();
      const src = this.findTpl(key);
      if (src && src.shared && !src.mine) return this.openSaveAs();
      try {
        await this.api('/api/templates', { method: 'PUT', body: { platform: this.activePlatform, name: key.slice(2), shared: key.startsWith('s:'), template: this.tpl } });
        await this.loadTemplates(false);
        this.dirty = false;
        this.saveSession();
        this.toast('已保存模板「' + key.slice(2) + '」');
      } catch (e) { this.toast(e.message, 'error'); }
    },
    openSaveAs() {
      this.saveAsName = this.tplKey === BUILTIN ? '我的模板' : this.tplKey.slice(2) + ' 副本';
      this.saveAsShared = this.tplKey.startsWith('s:');
      this.saveAsDlg = true;
    },
    async doSaveAs() {
      const name = this.saveAsName.trim();
      if (!name) return this.toast('请填写模板名称', 'error');
      try {
        await this.api('/api/templates', { method: 'PUT', body: { platform: this.activePlatform, name, shared: this.saveAsShared, template: this.tpl } });
        await this.loadTemplates(false);
        this.tplKey = (this.saveAsShared ? 's:' : 'p:') + name;
        this.dirty = false;
        this.saveAsDlg = false;
        this.saveSession();
        this.saveLastTemplate(this.tplKey);
        this.toast('已保存');
      } catch (e) { this.toast(e.message, 'error'); }
    },
    openTplManager() { this.tplDlg = true; this.tplSearch = ''; this.creating = false; this.renamingKey = ''; },
    createTpl() {
      const name = this.newTplName.trim();
      if (!name) return this.toast('请填写模板名称', 'error');
      const base = this.newTplBase === 'current' ? this.tpl
        : this.newTplBase === 'default' ? this.blankTpl()
          : this.blankTpl();
      this.saveAsName = name;
      this.saveAsShared = false;
      // 直接创建：新模板内容取「基于」的选择
      this.api('/api/templates', { method: 'PUT', body: { platform: this.activePlatform, name, shared: false, template: base } })
        .then(async () => {
          await this.loadTemplates(false);
          this.creating = false;
          this.newTplName = '';
          this.tplKey = 'p:' + name;
          this.applyTpl({ key: 'p:' + name });
          this.toast('已创建模板「' + name + '」，可点「参数显示设置」挑选指标');
        })
        .catch(e => this.toast(e.message, 'error'));
    },
    startRename(t) { this.renamingKey = t.key; this.renamingName = t.name; },
    async saveRename(t) {
      const name = this.renamingName.trim();
      if (!name) return this.toast('名称不能为空', 'error');
      if (name === t.name) { this.renamingKey = ''; return; }
      const src = this.findTpl(t.key);
      const body = clone(src);                // 重命名不能丢失列宽/隐藏列/行号等布局字段
      try {
        await this.api('/api/templates', { method: 'PUT', body: { platform: this.activePlatform, name, shared: t.shared, template: body } });
        await this.api('/api/templates?' + new URLSearchParams({ platform:this.activePlatform, name:t.name, shared:String(t.shared) }), { method: 'DELETE' });
        if (this.tplKey === t.key) { this.tplKey = (t.shared ? 's:' : 'p:') + name; }
        this.renamingKey = '';
        await this.loadTemplates(false);
        this.toast('已重命名为「' + name + '」');
      } catch (e) { this.toast(e.message, 'error'); }
    },
    duplicateTpl(t) {
      const src = this.findTpl(t.key);
      const name = t.name + ' 副本';
      this.api('/api/templates', { method: 'PUT', body: { platform: this.activePlatform, name, shared: false, template: src } })
        .then(async () => { await this.loadTemplates(false); this.toast('已复制为「' + name + '」'); })
        .catch(e => this.toast(e.message, 'error'));
    },
    removeTpl(t) {
      const platform = this.activePlatform;
      let deleting = false;
      const dialog = DialogPlugin.confirm({
        header: '删除模板', body: '确定删除「' + t.name + '」？', theme: 'danger',
        onConfirm: async () => {
          // 插件不会自动关闭。防双击的状态必须在首个 await 之前设定。
          if (deleting) return;
          deleting = true;
          dialog.setConfirmLoading(true);
          try {
            const templates = await this.api('/api/templates?' + new URLSearchParams({ platform, name:t.name, shared:String(t.shared) }), { method: 'DELETE' });
            if (platform === this.activePlatform) {
              this.templates = templates;
              if (this.tplKey === t.key) this.applyTpl({ key: BUILTIN });
            }
            dialog.destroy();
            this.toast('已删除');
          } catch (e) {
            this.toast('删除模板失败：' + e.message, 'error');
            deleting = false;
            dialog.setConfirmLoading(false);
          }
        },
      });
    },
    exportTpl() {
      const t = this.findTpl(this.tplKey);
      const data = JSON.stringify(Object.assign({ name: t ? t.name : '模板' }, this.tpl), null, 2);
      triggerDownload(new Blob([data], { type: 'application/json' }), (t ? t.name : '模板') + '_' + this.activePlatform + '.perfdog-template.json');
    },
    async importTpl(e) {
      const f = e.target.files[0];
      if (!f) return;
      try {
        const j = JSON.parse(await f.text());
        if (j.platform && j.platform !== this.activePlatform) {
          this.toast('这是 ' + j.platform + ' 模板，请切换到对应工作区导入', 'error');
          return;
        }
        this.tpl = await this.api('/api/template/normalize', {method:'POST',body:{platform:this.activePlatform,template:j}});
        this.syncStyleFromTpl();
        this.dirty = true;
        this.saveSession();
        this.refreshTable();
        this.toast('已导入「' + (j.name || f.name) + '」，记得保存');
      } catch (err) { this.toast('导入失败：' + err.message, 'error'); } finally { e.target.value = ''; }
      e.target.value = '';
    },

    /* ---------------- 参数显示设置 ---------------- */
    async openParams() {
      if (!this.catalog) await this.refreshCatalog();
      const d = {};
      this.tpl.columns.forEach(id => { d[id] = true; });
      this.draft = d;
      this.paramSearch = '';
      this.paramHideNA = this.activeReports.length > 0;
      this.paramsDlg = true;
    },
    setDraft(id, v) { this.draft = Object.assign({}, this.draft, { [id]: v }); },
    toggleFold(name) { this.folded = Object.assign({}, this.folded, { [name]: !this.folded[name] }); },
    toggleGroup(g, v) { const d = Object.assign({}, this.draft); g.items.forEach(it => { if (v) d[it.id] = true; else delete d[it.id]; }); this.draft = d; },
    toggleAllVisible(v) { const d = Object.assign({}, this.draft); this.visibleParamIds.forEach(id => { if (v) d[id] = true; else delete d[id]; }); this.draft = d; },
    groupState(g) {
      const on = g.items.filter(it => this.draft[it.id]).length;
      return { on, all: on === g.items.length, some: on > 0 && on < g.items.length };
    },
    shortPlat(p) { return p === 'Android' ? 'A' : p === 'iOS' ? 'iOS' : p === 'Windows' ? 'Win' : p; },
    platBadge(it) {
      const p = (it.platforms || []).filter(Boolean);
      if (p.length === 1) return this.shortPlat(p[0]);
      // 动态指标没有静态平台标记，用「实际可用平台」兜底；只在混选多平台时提示
      const av = it.available || [];
      if (av.length === 1 && ((this.catalog && this.catalog.platforms) || []).length > 1) {
        return this.shortPlat(av[0]);
      }
      return '';
    },
    itemTip(it) {
      const parts = [it.label, it.desc, it.keys && it.keys.length ? '字段: ' + it.keys.join(', ') : ''];
      if (this.activeReports.length && !(it.available || []).length) parts.push('所选报告中无数据');
      return parts.filter(Boolean).join('\n');
    },
    applyParams() {
      const order = [];
      const groupOf = new Map();
      const groupOrder = [];
      this.catalog.groups.forEach((g, gi) => {
        groupOrder.push(g.name);
        g.items.forEach(it => { groupOf.set(it.id, g.name); if (this.draft[it.id]) order.push(it.id); });
      });

      // 保留用户拖动后的列顺序；新勾选的列按 catalog 分组位置插入，
      // 不再统一追加到判定列前（否则「连接方式/平台」等基础信息会跑到表尾）。
      const selected = new Set(order);
      const kept = this.tpl.columns.filter(id => selected.has(id));
      const cols = kept.slice();
      const added = order.filter(id => !kept.includes(id));
      for (const id of added) {
        const gname = groupOf.get(id);
        const gi = groupOrder.indexOf(gname);
        const at = order.indexOf(id);
        let pos = -1;

        // 先找同组中 catalog 顺序最近的已存在列：插在它后面
        for (let j = at - 1; j >= 0; j--) {
          if (groupOf.get(order[j]) !== gname) continue;
          const k = cols.indexOf(order[j]);
          if (k >= 0) { pos = k + 1; break; }
        }
        // 再找同组后面的已存在列：插在它前面
        if (pos < 0) {
          for (let j = at + 1; j < order.length; j++) {
            if (groupOf.get(order[j]) !== gname) continue;
            const k = cols.indexOf(order[j]);
            if (k >= 0) { pos = k; break; }
          }
        }
        // 整组都还没显示：插到第一个 catalog 顺序更靠后的分组之前
        if (pos < 0) {
          for (let k = 0; k < cols.length; k++) {
            const cg = groupOf.get(cols[k]);
            if (cg !== undefined && groupOrder.indexOf(cg) > gi) { pos = k; break; }
          }
        }
        // 否则放在同组/前面分组之后；仍没有就放在判定列之前
        if (pos < 0) {
          for (let k = cols.length - 1; k >= 0; k--) {
            const cg = groupOf.get(cols[k]);
            if (cg !== undefined && groupOrder.indexOf(cg) <= gi) { pos = k + 1; break; }
          }
        }
        if (pos < 0) {
          const vi = cols.findIndex(c => c.startsWith('v:'));
          pos = vi >= 0 ? vi : cols.length;
        }
        cols.splice(pos, 0, id);
      }
      // 被取消勾选的列不再留在隐藏列表里；否则以后重新勾选会被旧 hidden 状态挡住
      const hidden = (this.tpl.hidden_columns || []).filter(id => selected.has(id));
      this.tpl = Object.assign({}, this.tpl, { columns: cols, hidden_columns: hidden });
      this.paramsDlg = false;
      this.setDirty();
      this.refreshTable();
    },

    /* ---------------- 阈值规则 ---------------- */
    async openRules() {
      if (!this.catalog) await this.refreshCatalog();
      this.rulesDraft = JSON.parse(JSON.stringify(this.tpl.rules || []));
      this.rulesDlg = true;
    },
    newRule(metric) {
      const it = this.catalogItem(metric);
      return { metric, scope: 'all', op: it && it.good === 'high' ? 'ge' : 'le', v1: null, v2: null,
        fail_style: 'default', pass_style: 'default', enabled: true };
    },
    catalogItem(mid) {
      if (!this.catalog) return null;
      for (const g of this.catalog.groups) {
        const it = g.items.find(x => x.id === mid);
        if (it) return it;
      }
      return null;
    },
    addRule() {
      const first = this.tpl.columns.find(c => !c.startsWith('info:') && !c.startsWith('v:')) || 'fps_avg';
      this.rulesDraft.push(this.newRule(first));
    },
    addRulesForSelected() {
      const has = new Set(this.rulesDraft.map(r => r.metric));
      const add = this.tpl.columns.filter(c => !c.startsWith('info:') && !c.startsWith('v:') && !has.has(c));
      if (!add.length) return this.toast('已勾选的指标都有规则了', 'error');
      add.forEach(m => this.rulesDraft.push(this.newRule(m)));
      this.toast('已添加 ' + add.length + ' 条，请填写阈值（空的规则不生效）');
    },
    applyRules() {
      this.tpl.rules = JSON.parse(JSON.stringify(this.rulesDraft));
      const empty = this.rulesDraft.filter(r => r.v1 == null || r.v1 === '' || ((r.op === 'between' || r.op === 'outside') && (r.v2 == null || r.v2 === ''))).length;
      this.rulesDlg = false;
      this.setDirty();
      if (empty) this.toast(empty + ' 条规则阈值未填写，暂不生效', 'error');
    },
    styleSelValue(v) {
      if (v == null || v === 'default') return 'default';
      if (typeof v === 'object') return CUSTOM;
      return v;
    },
    isCustomStyle(v) { return !!v && typeof v === 'object'; },
    setRuleStyle(r, which, v) {
      if (v === CUSTOM) {
        const dflt = which === 'fail_style' ? { bold: true, color: '#C00000' } : { bold: true, color: '#00B050' };
        r[which] = dflt;
      } else r[which] = v;
    },
    setCustom(obj, key, v) {
      if (key === 'noFill') { if (v) delete obj.fill; else obj.fill = '#FFFFFF'; return; }
      if (key === 'bold') { obj.bold = v; return; }
      obj[key] = v;
    },

    /* ---------------- 档位与设备 ---------------- */
    openTiers() {
      this.tierDraft = JSON.parse(JSON.stringify(this.tpl.tiers || []));
      this.aliasDraft = Object.assign({}, this.settings.aliases || {});
      this.extraDevs = [];
      this.tiersDlg = true;
    },
    addTier() {
      const nm = this.tierNew.trim();
      if (!nm || this.tierDraft.some(t => t.name === nm)) return this.toast('档位名不能为空或重复', 'error');
      this.tierDraft.push({ name: nm, devices: [] });
      this.tierNew = '';
    },
    removeTier(i) {
      const t = this.tierDraft[i];
      const used = this.tpl.rules.filter(r => r.scope === 'tier:' + t.name).length;
      const doRemove = () => { this.tierDraft.splice(i, 1); };
      if (used) {
        const dialog = DialogPlugin.confirm({
          header: '删除档位', theme: 'warning',
          body: '有 ' + used + ' 条规则使用档位「' + t.name + '」，删除后这些规则会失效，继续？',
          onConfirm: () => { doRemove(); dialog.destroy(); },
        });
      } else doRemove();
    },
    moveTier(i, delta) {
      const j = i + delta;
      if (j < 0 || j >= this.tierDraft.length) return;
      const arr = this.tierDraft.slice();
      const tmp = arr[i]; arr[i] = arr[j]; arr[j] = tmp;
      this.tierDraft = arr;
    },
    onTierRename(i) {
      // 改名时同步更新引用该档位的规则范围，避免规则指向不存在的档位
      const t = this.tierDraft[i];
      const old = (this._tierOldNames || {})[i];
      if (old && old !== t.name) {
        this.rulesDraft.forEach(r => { if (r.scope === 'tier:' + old) r.scope = 'tier:' + t.name; });
        this.tpl.rules.forEach(r => { if (r.scope === 'tier:' + old) r.scope = 'tier:' + t.name; });
      }
      this._tierOldNames = Object.assign({}, this._tierOldNames, { [i]: t.name });
    },
    presetTiers() {
      ['高', '中', '低'].forEach(n => { if (!this.tierDraft.some(t => t.name === n)) this.tierDraft.push({ name: n, devices: [] }); });
    },
    addDevice() {
      const d = this.devNew.trim();
      if (!d) return;
      this.extraDevs.push(d);
      this.devNew = '';
    },
    draftTierOf(dev) {
      const d = normDev(dev);
      const t = this.tierDraft.find(x => (x.devices || []).some(v => normDev(v) === d));
      return t ? t.name : '';
    },
    setDeviceTier(dev, tierName) {
      this.tierDraft.forEach(t => { t.devices = (t.devices || []).filter(d => normDev(d) !== normDev(dev)); });
      if (tierName) {
        const t = this.tierDraft.find(x => x.name === tierName);
        if (t) t.devices.push(dev);
      }
      this.tierDraft = this.tierDraft.slice();
    },
    async applyTiers() {
      this.tpl.tiers = JSON.parse(JSON.stringify(this.tierDraft));
      this.dirty = true;
      this.saveSession();
      try {
        this.settings = await this.api('/api/settings', { method: 'PUT', body: { aliases: this.aliasDraft } });
      } catch (e) { this.toast('保存别名失败：' + e.message, 'error'); }
      this.tiersDlg = false;
      this.refreshTable();
    },
  },

  watch: {
    token() { this.mcpDlg = false; },
    univerData: {deep: true, handler() { this.scheduleUniver(); }},
    resultRenderer(mode) { if (mode === 'univer') this.scheduleUniver(); },
    'user.uid'() { this.taskExportIssue = null; this.resetWorkbookFrame(); this.scheduleUniver(); },
    workspaceId() { this.taskExportIssue = null; this.resetWorkbookFrame(); this.scheduleUniver(); },
    pageSize(size) { try { localStorage.setItem('pd_preview_page_size',String(size)); } catch (_) { /* 本次选择仍有效。 */ } },
    pageCount(max) { if (this.page > max) this.page = max; },
    // 冻结列或表格数据变化后，重新量一下每列左偏移（sticky left 需要）
    freezeCol() { this.$nextTick(this.measureCols); },
    'tpl.hidden_columns'() { this.$nextTick(this.measureCols); },
    'tpl.col_widths'() { this.$nextTick(this.measureCols); },
    showRowNo() { this.$nextTick(this.measureCols); },
    sidebarCollapsed() { this.$nextTick(this.measureCols); },
    workspaceView(view) { if (view === 'results') this.$nextTick(this.measureCols); },
    workspaceLayout() { this.$nextTick(this.measureCols); },
    table() { this._searchTextCache = new WeakMap(); this.$nextTick(this.measureCols); },
    srcTab(v) { if (v !== 'task') this.cancelCaseRequests(); },
    'colFilters': { deep: true, handler() { this.clearSelection(); } },
    tableSearch() { this.onResultFilterChange(); },
  },
  created() {
    try {
      const saved = JSON.parse(localStorage.getItem('pd_accounts') || '[]');
      if (Array.isArray(saved) && saved.length) {
        this.accounts = saved.filter(a => a && a.token).map(a => ({
          account_id: a.account_id || '', alias: a.alias || '账号', token: a.token,
        }));
        if (this.accounts.length) this.token = this.accounts[0].token;
        this.multiMode = this.accounts.length > 1;
      }
    } catch (e) { /* 忽略坏数据 */ }
  },
  mounted() {
    // 调试钩子：控制台里可直接用 __PD_APP__ 查看状态（不影响正常使用）
    window.__PD_APP__ = this;
    this.$nextTick(() => recordWorkspaceTime('工作台就绪', 0));
    this._beforePrint = () => { this.printCaptureRows = true; };
    this._afterPrint = () => { this.printCaptureRows = false; };
    window.addEventListener('beforeprint', this._beforePrint);
    window.addEventListener('afterprint', this._afterPrint);
    this._onResize = debounce(() => this.measureCols(), 200);
    window.addEventListener('resize', this._onResize);
    window.addEventListener('mousemove', this.onMouseMove);
    window.addEventListener('mouseup', this.onMouseUp);
    window.addEventListener('keydown', this.onKeydown);
    window.addEventListener('hashchange', this.syncWorkspaceHash);
    window.addEventListener('message', this.onUniverMessage);
    if (workspaceViewFromHash(window.location.hash)) this.syncWorkspaceHash(); // 首次链接定位须等待 Vue 显示目标。
    if (!this.token) return;
    this.login()
      .then(async () => {
        if (this.multiMode) await this.enterMulti();
        await this.refreshCatalog();
        await this.restoreSession();
      })
      .catch(() => { /* api() 已弹 token 窗口 */ });
  },
  beforeUnmount() {
    this.cancelReportResolution();
    this.cancelCaseRequests();
    if (this._tableAbort) this._tableAbort.abort();
    window.removeEventListener('resize', this._onResize);
    window.removeEventListener('beforeprint', this._beforePrint);
    window.removeEventListener('afterprint', this._afterPrint);
    window.removeEventListener('mousemove', this.onMouseMove);
    window.removeEventListener('mouseup', this.onMouseUp);
    window.removeEventListener('keydown', this.onKeydown);
    window.removeEventListener('hashchange', this.syncWorkspaceHash);
    window.removeEventListener('message', this.onUniverMessage);
    clearTimeout(this._univerSyncTimer);
  },
});

app.component('PdIcon', PdIcon);   // 自绘图标组件，模板里用 <pd-icon name="xxx" />
if (typeof McpWorkbench !== 'undefined') app.component('McpWorkbench', McpWorkbench);
app.use(TDesign);
app.mount('#app');
