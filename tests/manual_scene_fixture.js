/* 只允许 tests/serve_workspace_fixture.py --manual 在回环测试页引用。
 * 公共手册不应截图开发者的登录态：在生产脚本加载之前隔离偏好、禁用凭据及持久会话；
 * 下面只装入服务端给出的公开合成样例，沿用实际 Vue 组件，不模拟键鼠、不运行官方写工具。 */
(() => {
  'use strict';
  const doc = document.documentElement;
  if (location.hostname !== '127.0.0.1' || !location.pathname.startsWith('/fixture/manual/')) return;
  doc.dataset.manualStatus = 'loading';
  const fail = error => {
    doc.dataset.manualStatus = 'error';
    doc.dataset.manualError = String(error?.message || error).slice(0, 200);
    document.querySelectorAll('[data-manual-figure]').forEach(el => el.removeAttribute('data-manual-figure'));
  };
  const cache = new Map();
  try {
    Object.defineProperty(window, 'localStorage', {value:{
      getItem:k=>cache.get(k) ?? null, setItem:(k,v)=>cache.set(k,String(v)),
      removeItem:k=>cache.delete(k), clear:()=>cache.clear(), key:i=>[...cache.keys()][i] ?? null,
      get length(){return cache.size;}
    }});
  } catch (_) { fail('无法隔离浏览器偏好，不可取图'); return; }

  const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
  const visible = el => el && el.getBoundingClientRect().width > 1 && el.getBoundingClientRect().height > 1 && getComputedStyle(el).visibility !== 'hidden';
  function dialog(title) {
    return [...document.querySelectorAll('.t-dialog')].find(el => visible(el) && el.querySelector('.t-dialog__header')?.textContent.includes(title));
  }
  async function waitFor(test, name) {
    for (let n = 0; n < 180; n++) { const result = test(); if (result) return result; await sleep(80); }
    throw Error('场景没有就绪：' + name);
  }

  async function setup() {
    const data = JSON.parse(document.getElementById('manual-data').textContent);
    const scene = data.scene, vm = await waitFor(()=>window.__PD_APP__, '工作台');
    vm.workspaceLayout = 'steps'; vm.sidebarCollapsed = false;
    vm.user = {uid:'offline-manual', name:'文档演示'};
    vm.activePlatform = data.platform;
    vm.reports = data.reports; vm.sel = Object.fromEntries(data.selection.map(r=>[r.report_id, {all:false,labels:r.labels}]));
    vm.tpl = data.template; vm.catalog = data.catalog; vm.table = data.table;
    vm.settings = {aliases:data.aliases, connections:{}};
    vm.referenceReportId = data.selection[0].report_id;
    vm.devicesSeen = Object.fromEntries(data.reports.map(r=>[r.device,r.platform]));
    vm.templates = {personal:[{...data.template,name:'性能回归检查',shared:false}],shared:[]};
    vm.pageSize = 50; vm.page = 1; vm.workspaceView = 'results';
    // 等待账号/工作区监听器清理上个工作簿后，再打开所需视图。
    await vm.$nextTick();

    let selector = '.cc-result-preview', title = '', choose = null;
    switch (scene) {
      case 'overview': vm.workspaceView='import'; selector='.workspace-header'; break;
      case 'topbar': selector='.topbar'; break;
      case 'platforms': selector='#workspace-sidebar'; break;
      case 'import': vm.workspaceView='import'; vm.linksText='101\n102'; selector='.import-form'; break;
      case 'reports': vm.workspaceView='reports'; selector='#workspace-reports'; break;
      case 'task': case 'task-filters': case 'connections':
        vm.workspaceView='import'; vm.srcTab='task'; vm.tasks=[{task_id:300,task_name:'演示 · 版本回归'}]; vm.taskId=300;
        vm.cases=data.reports.filter(r=>r.platform===data.platform).map(r=>({...r,project:'演示项目'}));
        vm.caseCount=vm.cases.length;
        vm.caseConn=Object.fromEntries(vm.cases.map((r,i)=>[r.report_id, i%2 ? 'wireless' : 'wired']));
        vm.caseAdv=scene==='task-filters';
        selector=scene==='connections'?'.case-table':'.cc-task-browser'; break;
      case 'template': vm.workspaceView='template'; selector='#workspace-template'; break;
      case 'metrics': case 'ios': vm.workspaceView='template'; await vm.openParams(); title='参数显示设置'; break;
      case 'device-params': vm.workspaceView='template'; await vm.openParams(); vm.paramSearch='设备'; title='参数显示设置'; break;
      case 'rules': vm.workspaceView='template'; await vm.openRules(); title='阈值规则'; break;
      case 'tiers': vm.workspaceView='template'; vm.openTiers(); title='档位与设备'; break;
      case 'templates': vm.workspaceView='template'; vm.openTplManager(); title='模板管理'; break;
      case 'filters': vm.openFilters('fps_avg'); title='筛选'; break;
      case 'columns': vm.openColsDlg(); title='显示列与行号'; break;
      case 'format': vm.openFormatDlg(); title='数字格式与行高'; break;
      case 'selection': vm.selRange={a:{r:0,c:1},f:{r:1,c:4}}; break;
      case 'pagination': vm.page=2; selector='.table-foot'; break;
      case 'features': selector='#workspace-results'; break;
      case 'search': vm.tableSearch='商店'; selector='#workspace-results'; break;
      case 'results': case 'device-fields': case 'format-table': break;
      case 'export': vm.openExcelExportDlg(); title='Excel 导出预览'; break;
      case 'partial':
        vm.taskExportIssue={detail:{requested:3,succeeded:2,failed:1,detail:'报告未全部读取，请核对缺失清单。',
          failures:[{report_id:'00000000-0000-4000-8000-000000000103',reason:'报告不可读取，请检查原报告是否存在、访问权限及分享限制。'}]}};
        title='任务报告未全部就绪'; break;
      case 'baseline': vm.baselineKey=vm.table.rows[0].key; vm.baselineKeys=[vm.table.rows[1].key]; vm.openCompare(); title='多报告对比'; break;
      case 'workbook': case 'workbook-tools': case 'column-guide':
        vm.switchResultRenderer('univer');
        await waitFor(()=>vm.univerHasBook && !vm.univerBusy,'工作簿数据载入'); selector='iframe.univer-frame';
        if (scene==='workbook-tools') choose=()=>vm.$refs.univerFrame?.contentDocument?.getElementById('bar');
        // 这张图只说明如何整列移动，取工作簿原生的操作提示，不伪造已执行的拖动。
        if (scene==='column-guide') choose=()=>vm.$refs.univerFrame?.contentDocument?.getElementById('notice');
        break;
      case 'snapshot-expiry':
        // 仅记录已有有效期选项；不要生成真实快照或截整个含密码输入的对话框。
        vm.openSnapshot(); vm.snapHours=0; title='分享只读快照';
        choose=()=>[...(dialog(title)?.querySelectorAll('.row') || [])].find(r=>r.querySelector('span.hint')?.textContent.trim()==='有效期');
        break;
      case 'mcp': vm.openMcpWorkbench(); selector='.mcp-workbench-layout'; break;
      default: throw Error('未知场景');
    }
    await vm.$nextTick();
    const region = await waitFor(()=>{const el=choose ? choose() : title ? dialog(title) : [...document.querySelectorAll(selector)].find(visible); return visible(el) && el;},title || selector);
    // 即便将来模板改了，旧的截图选择器也不能顺带发布账号表单。iframe 也需要检查同源内容。
    const sensitive = root => [...root.querySelectorAll('input,textarea')].some(el =>
      el.type === 'password' || /password|token|credential|secret|密码|令牌|凭据/i.test([el.id,el.name,el.placeholder,el.autocomplete,el.getAttribute('aria-label')].join(' ')));
    if (sensitive(region) || (region.matches('iframe') && (!region.contentDocument || sensitive(region.contentDocument)))) {
      throw Error('候选区域含敏感输入控件，拒绝发布');
    }
    if (vm.token || vm.accounts.length || vm.password) throw Error('当前不是无凭据的手册样例');
    await document.fonts.ready; await sleep(350);
    region.setAttribute('data-manual-figure',scene); doc.dataset.manualStatus='ready';
    // 对外只公布已验证的区域及状态；截图程序不需要读取组件状态、网络请求或账号表单。
  }
  document.addEventListener('DOMContentLoaded',()=>setup().catch(fail),{once:true});
})();
