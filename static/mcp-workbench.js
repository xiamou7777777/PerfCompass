/* PerfDog 工具箱：表单来自服务端白名单，本组件不自行拼接上游方法或保存凭据。 */
const McpWorkbench = (() => {
  const aliases = {
    list_tasks: '任务列表', search_cases: '报告搜索 用例检索', get_filter_options: '筛选项 设备筛选',
    list_projects: '项目视图 聚合', resolve_report_id: '转换 换码 caseId', get_metrics: '指标目录',
    get_report_data: '报告分析 统计 趋势 异常', list_labels: '场景标签 Label', compare_reports: '报告对比 数据对比',
    get_time_series: '趋势曲线 折线 降采样', get_time_range_detail: '区间 点级明细 截图',
    get_drop_context: '掉帧 帧率下降', analyze_root_cause: '性能诊断 瓶颈 根因 候选',
    create_compare: '官方分享 对比链接', gen_snapshot: '官网快照',
    custom_template_query: 'Web 指标展示 查询模板', custom_template_set: 'Web 指标展示 修改模板',
    custom_template_delete: 'Web 指标展示 删除模板',
  };
  const sequenceFields = new Set(['cids', 'report_ids']);
  const reportFields = new Set(['report_configs', 'password_reports']);
  const categoryOf = tool => tool.category || tool.group || 'PerfDog 工具';
  const vendors = new Set(['perfdog.qq.com', 'www.perfdog.qq.com']);
  const screenshotMime = new Set(['image/png', 'image/jpeg', 'image/webp']);
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const secretKey = key => /pass(?:word)?s?$|pwd$|token$|secret$|credential|authorization|api[_-]?key/i.test(key)
    && !/(?:need[_-]?pass|has[_-]?password|password[_-]?protected|prompt[_-]?tokens?)$/i.test(key);
  const toonHeader = /^( *)([\p{L}\p{N}_][\p{L}\p{N}_. -]{0,79})\[(\d{1,8})\]\{([^}\r\n]{1,2000})\}:\s*$/u;

  function maskToonCredentials(text) {
    // 结构化输出也可能是 TOON 文本。隐藏可识别的口令行和口令表，避免在原文面板或下载中暴露。
    const masked = text.replace(/(^[ \t]*(?:(?:share_|access_)?password|pwd|(?:access_)?token)[ \t]*:[ \t]*)[^\r\n]+/gim, '$1••••••');
    if (!masked.includes(']{')) return masked;
    const lines = masked.split('\n');
    for (let i = 0; i < lines.length; i++) {
      const header = lines[i].length <= 2400 && toonHeader.exec(lines[i]);
      if (!header || !header[4].split(',').some(key => secretKey(key.trim().replace(/^"|"$/g, '')))) continue;
      const indent = header[1].length;
      while (i + 1 < lines.length && /^ */.exec(lines[i + 1])[0].length > indent) lines[++i] = header[1] + '  ••••••';
    }
    return lines.join('\n');
  }

  function safeResponse(value, secrets = []) {
    // 报告结果可能回显分享密码，也可能直接嵌在 URL、错误字符串或任意深度的返回字段中。
    if (typeof value === 'string') {
      let text = value
        .replace(/\bmcp_[A-Za-z0-9_-]{6,}/g, '••••••')
        .replace(/([?&#](?:password|pwd|token|access_token|share_password)=)[^&#\s]+/gi, '$1••••••')
        .replace(/((?:["'](?:pwd|password|access_token|token)["']\s*:\s*["']))[^"']+/gi, '$1••••••');
      for (const secret of secrets) text = text.split(secret).join('••••••');
      return maskToonCredentials(text);
    }
    if (Array.isArray(value)) return value.map(item => safeResponse(item, secrets));
    if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, item]) => [
      safeResponse(key, secrets), secretKey(key) && item != null && item !== '' && typeof item !== 'boolean' ? '••••••' : safeResponse(item, secrets),
    ]));
    return value;
  }

  function collectSecrets(value, found = new Set()) {
    if (value && typeof value === 'object') for (const [key, item] of Object.entries(value)) {
      if (secretKey(key) && typeof item === 'string' && item) {
        found.add(item);
        try { found.add(encodeURIComponent(item)); } catch { /* 保留不能 URL 编码的原值供脱敏 */ }
      }
      else collectSecrets(item, found);
    }
    return found;
  }

  function screenshotSources(result) {
    // 服务端已限制图片大小与 MIME；再在浏览器限制一次，不加载任何第三方图片或 SVG。
    if (!Array.isArray(result?._mcp_images)) return [];
    return result._mcp_images.slice(0, 5).filter(item => screenshotMime.has(item?.mimeType)
      && typeof item.data === 'string' && item.data.length > 0 && item.data.length <= 1398104
      && /^[A-Za-z0-9+/]+={0,2}$/.test(item.data)).map(item => 'data:' + item.mimeType + ';base64,' + item.data);
  }

  function officialResultLinks(result) {
    const links = new Set();
    const visit = (value, depth) => {
      if (depth > 4 || links.size >= 4) return;
      if (typeof value === 'string') {
        if (value.includes('••••••') || value.includes('[已隐藏]')) return;
        try {
          const url = new URL(value);
          if (url.protocol === 'https:' && vendors.has(url.hostname) && !url.username && !url.password && !url.port) links.add(url.href);
        } catch { /* 其余内容在结构化结果中按纯文本显示 */ }
      } else if (value && !Array.isArray(value) && typeof value === 'object') {
        for (const item of Object.values(value)) visit(item, depth + 1);
      }
    };
    visit(result, 0);
    return [...links];
  }

  function reportUuid(value) {
    if (uuid.test(value)) return value.toLowerCase();
    // 仅把 PerfDog 官方详情页转换成 ID；不会导航或读取任意用户提供的网址。
    try {
      const url = new URL(value);
      if (url.protocol === 'https:' && vendors.has(url.hostname) && !url.username && !url.password && !url.port) {
        const segments = url.pathname.split('/');
        const candidate = segments.filter(Boolean).at(-1);
        if (/\/case_detail\//.test(url.pathname) && uuid.test(candidate)) return candidate.toLowerCase();
      }
    } catch { /* 由表单显示字段错误 */ }
    return '';
  }

  function defaultValues(fields, reportId) {
    return Object.fromEntries(fields.map(field => {
      if (field.name === 'report_id' && reportId) return [field.name, reportId];
      if (reportFields.has(field.name)) return [field.name, []];
      if (field.type === 'json' && field.default != null && typeof field.default !== 'string') {
        return [field.name, JSON.stringify(field.default)];
      }
      return [field.name, field.default ?? ''];
    }));
  }

  function parseFields(fields, values) {
    const args = {};
    for (const field of fields) {
      const { name, type, required } = field;
      const label = field.label || name;
      const raw = values[name];
      let value = typeof raw === 'string' && type !== 'password' ? raw.trim() : raw;
      if (value == null || value === '' || (Array.isArray(value) && !value.length)) {
        if (required) throw new Error('请填写「' + label + '」。');
        continue;
      }
      if (type === 'uuid') {
        value = reportUuid(value);
        if (!value) throw new Error('「' + label + '」需要报告 UUID，或 PerfDog 官网报告详情链接。');
      } else if (type === 'integer' || type === 'number') {
        value = Number(value);
        if (!Number.isFinite(value) || (type === 'integer' && !Number.isSafeInteger(value))
          || (field.min != null && value < field.min) || (field.max != null && value > field.max)) {
          throw new Error('「' + label + '」超出允许的数值范围。');
        }
      } else if (type === 'boolean') {
        value = value === true || value === 'true';
      } else if (reportFields.has(name)) {
        const privateRows = name === 'password_reports';
        value = value.map((row, index) => {
          const report_id = reportUuid(row.report_id.trim());
          const entry = privateRows ? row.pwd : row.name.trim();
          if (!report_id || !entry) throw new Error('「' + label + '」的第 ' + (index + 1) + ' 行需要有效报告 ID 和' + (privateRows ? '报告密码。' : '对比名称。'));
          return privateRows ? { report_id, pwd: entry } : { report_id, name: entry };
        });
      } else if (sequenceFields.has(name)) {
        let items;
        try { items = value.startsWith('[') ? JSON.parse(value) : value.split(/[\s,，;；]+/).filter(Boolean); }
        catch { throw new Error('「' + label + '」的列表格式不正确。'); }
        if (!Array.isArray(items)) throw new Error('「' + label + '」需要一组编号。');
        value = items.map(item => {
          const parsed = name === 'report_ids' ? reportUuid(String(item)) : /^\d+$/.test(String(item)) ? Number(item) : NaN;
          if (!parsed || (name === 'cids' && !Number.isSafeInteger(parsed))) throw new Error('「' + label + '」中存在无效编号。');
          return parsed;
        });
      } else if (type === 'json') {
        try { value = JSON.parse(value); }
        catch { throw new Error('「' + label + '」的 JSON 格式不正确。'); }
      }
      if (typeof value === 'string' && field.maxLength != null && value.length > field.maxLength) {
        throw new Error('「' + label + '」太长，请缩短后再试。');
      }
      args[name] = value;
    }
    return args;
  }

  const isScalar = value => value === null || typeof value !== 'object';

  function readToonRow(text, size) {
    // 仅支持逗号分隔的一行记录：引号内的字符串遵循 JSON 转义，其他值不做猜测。
    const cell = /[ \t]*("(?:[^"\\]|\\.)*"|[^",]*?)[ \t]*(,|$)/y;
    const cells = [];
    for (let i = 0; i < size; i++) {
      const match = cell.exec(text);
      if (!match || ((i < size - 1) !== (match[2] === ','))) return null;
      const value = match[1];
      if (value.startsWith('"')) {
        try { cells.push(JSON.parse(value)); } catch { return null; }
      } else if (value === 'true' || value === 'false' || value === 'null') cells.push(JSON.parse(value));
      else if (/^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(value) && Number.isFinite(Number(value))
        && (!/^-?\d+$/.test(value) || Number.isSafeInteger(Number(value)))) cells.push(Number(value));
      else cells.push(value);
    }
    return cell.lastIndex === text.length ? cells : null;
  }

  function toonTables(text, limit) {
    // 只识别 PerfDog 返回的「名称[固定行数]{列名}:」块，不做通用 TOON 解码，也不替换原始数据。
    if (limit <= 0 || text.length > 524288 || !text.includes(']{')) return [];
    const lines = text.split(/\r?\n/);
    const tables = [];
    for (let i = 0; i < lines.length && tables.length < limit; i++) {
      const header = lines[i].length <= 2400 && toonHeader.exec(lines[i]);
      if (!header) continue;
      const [, indent, title, countText, columnsText] = header;
      const count = Number(countText);
      const columns = columnsText.split(',').map(key => key.trim());
      if (count < 1 || count > 10000 || i + count >= lines.length || columns.length > 64
        || new Set(columns).size !== columns.length || columns.some(key => !/^[\p{L}\p{N}_.()/%+-]{1,72}$/u.test(key) || secretKey(key))) continue;
      const after = lines[i + count + 1];
      if (after?.trim() && /^ */.exec(after)[0].length > indent.length) continue;
      const rows = [];
      const rowIndent = /^ */.exec(lines[i + 1])[0].length;
      if (rowIndent <= indent.length) continue;
      let valid = true;
      for (let j = 1; j <= count; j++) {
        const line = lines[i + j];
        const values = /^ */.exec(line)[0].length === rowIndent && line.trim() && readToonRow(line.slice(rowIndent), columns.length);
        if (!values) { valid = false; break; }
        if (j <= 60) rows.push(Object.fromEntries(columns.map((key, k) => [key, values[k]])));
      }
      if (valid) { tables.push({ title, total: count, rows, columns: columns.slice(0, 12), toon: true }); i += count; }
    }
    return tables;
  }

  function resultTables(result) {
    const tables = [];
    const add = (array, path, total = array.length) => {
      const rows = array.slice(0, 60).map(value => value != null && !Array.isArray(value) && typeof value === 'object' ? value : { value });
      const columns = [...new Set(rows.flatMap(row => Object.keys(row)))].slice(0, 12);
      if (columns.length) tables.push({ title: path || '结果列表', rows, columns, total });
    };
    const visit = (node, path, depth) => {
      if (depth > 4 || tables.length >= 24) return;
      if (Array.isArray(node)) { if (node.length) add(node, path); }
      else if (typeof node === 'string') {
        for (const table of toonTables(node, 24 - tables.length)) {
          tables.push({ ...table, title: path ? path + ' / ' + table.title : table.title });
        }
      }
      else if (node && typeof node === 'object') {
        const entries = Object.entries(node);
        if (path && entries.length > 1 && entries.every(([, value]) => isScalar(value) && !(typeof value === 'string' && value.includes(']{')))) {
          // 元数据、计数、相关性有时是键值对象而非列表，直接做成可读的两列表格。
          add(entries.slice(0, 60).map(([key, value]) => ({ 字段: key, 值: value })), path, entries.length);
          return;
        }
        if (path && entries.length > 1 && entries.every(([, value]) => value && typeof value === 'object'
          && !Array.isArray(value) && Object.values(value).every(isScalar))) {
          // 指标统计通常是「指标名 → min/mean/max …」；保持原字段和值，不擅自计算或改写。
          add(entries.slice(0, 60).map(([key, value]) => ({ ...value, '指标／条目': key })), path, entries.length);
          return;
        }
        for (const [key, value] of entries) visit(value, path ? path + ' / ' + key : key, depth + 1);
      }
    };
    visit(result, '', 0);
    return tables;
  }

  function cellText(value) {
    if (value == null) return '—';
    if (typeof value === 'boolean') return value ? '是' : '否';
    const text = isScalar(value) ? String(value) : JSON.stringify(value);
    return text.length > 240 ? text.slice(0, 240) + '…' : text;
  }

  return {
    props: {
      request: { type: Function, required: true }, accounts: { type: Array, default: () => [] },
      reportId: { type: String, default: '' }, reportAccountId: { type: String, default: '' },
    },
    data: () => ({
      manifest: [], loading: false, loadError: '', query: '', activeId: '', inputs: {}, confirmed: false,
      accountId: '', running: false, runError: '', feedback: '', response: null, hasResult: false,
      activeTable: 0, showJson: false, revealSecret: false, revealableSecret: '',
      screenshots: [], manifestAbort: null, requestAbort: null,
    }),
    computed: {
      active() { return this.manifest.find(tool => tool.id === this.activeId); },
      activeFields() {
        // PerfDog 仅对密码链接应用有效期限；禁用密码后不要提交旧的期限值。
        return (this.active?.fields || []).filter(field => field.name !== 'expire_time' || this.inputs.need_pass !== false);
      },
      groups() {
        const grouped = new Map();
        const terms = this.query.trim().toLowerCase().split(/\s+/).filter(Boolean);
        for (const tool of this.manifest) {
          const category = categoryOf(tool);
          const hay = [tool.title, tool.id, tool.description, category, aliases[tool.id]].join(' ').toLowerCase();
          if (terms.some(term => !hay.includes(term))) continue;
          if (!grouped.has(category)) grouped.set(category, []);
          grouped.get(category).push(tool);
        }
        return [...grouped].map(([title, tools]) => ({ title, tools }));
      },
      tables() { return this.hasResult ? resultTables(this.response) : []; },
      facts() {
        if (!this.hasResult || Array.isArray(this.response)) return [];
        if (isScalar(this.response)) return [['返回值', this.response]];
        return Object.entries(this.response).filter(([, value]) => isScalar(value)).slice(0, 12);
      },
      jsonText() { return this.showJson ? JSON.stringify(this.response, null, 2) : ''; },
      shareLinks() { return ['create_compare', 'gen_snapshot'].includes(this.activeId) ? officialResultLinks(this.response) : []; },
    },
    watch: {
      accountId(value, previous) {
        if (value === previous) return;
        this.resetRun();
        if (this.active) this.inputs = defaultValues(this.active.fields, value === this.reportAccountId ? this.reportId : '');
      },
      accounts() {
        if (!this.accounts.some(option => option.value === this.accountId)) this.accountId = '';
      },
    },
    mounted() {
      if (this.accounts.some(option => option.value === this.reportAccountId)) this.accountId = this.reportAccountId;
      this.load();
    },
    beforeUnmount() {
      this.manifestAbort?.abort();
      this.requestAbort?.abort();
      this.inputs = {};
      this.revealableSecret = '';
    },
    methods: {
      isSequence(name) { return sequenceFields.has(name); },
      isReportRows(name) { return reportFields.has(name); },
      reportRowLimit(name) { return name === 'report_configs' ? 20 : 50; },
      categoryOf,
      cellText,
      async load() {
        this.manifestAbort?.abort();
        const controller = new AbortController();
        this.manifestAbort = controller;
        this.loading = true;
        this.loadError = '';
        try {
          const result = await this.request('/api/mcp/capabilities', { signal: controller.signal });
          if (controller.signal.aborted) return;
          const list = Array.isArray(result) ? result : result?.capabilities;
          if (!Array.isArray(list)) throw new Error('当前版本没有返回工具清单。');
          this.manifest = list.filter(tool => tool && tool.id && Array.isArray(tool.fields));
          const first = (this.reportId && this.manifest.find(tool => tool.id === 'get_metrics')) || this.manifest[0];
          if (first) this.choose(first);
        } catch (error) {
          if (!controller.signal.aborted) this.loadError = safeResponse(error?.message || '读取工具清单失败。');
        } finally {
          if (this.manifestAbort === controller) { this.manifestAbort = null; this.loading = false; }
        }
      },
      resetRun() {
        this.requestAbort?.abort();
        this.requestAbort = null;
        this.running = false;
        this.confirmed = false;
        this.runError = '';
        this.feedback = '';
        this.hasResult = false;
        this.response = null;
        this.activeTable = 0;
        this.showJson = false;
        this.revealSecret = false;
        this.revealableSecret = '';
        this.screenshots = [];
      },
      choose(tool) {
        if (this.activeId === tool.id || (this.running && this.active?.confirmation)) return;
        this.resetRun();
        this.activeId = tool.id;
        this.inputs = defaultValues(tool.fields, !this.accounts.length || this.accountId === this.reportAccountId ? this.reportId : '');
      },
      addReportRow(name) {
        const rows = this.inputs[name];
        if (rows.length >= this.reportRowLimit(name)) return;
        rows.push({ report_id: !rows.length && name === 'report_configs' && (!this.accounts.length || this.accountId === this.reportAccountId) ? this.reportId : '', name: '', pwd: '' });
      },
      cancel() {
        if (this.active?.confirmation) return; // 放弃浏览器等待并不能撤销已送至 PerfDog 的写请求。
        this.resetRun();
        this.feedback = '已停止等待，仅此页面不再显示该请求的结果。';
      },
      async run() {
        const tool = this.active;
        if (!tool || this.running) return;
        this.runError = '';
        this.feedback = '';
        if (this.accounts.length && !this.accountId) { this.runError = '请选择用于执行工具的账号。'; return; }
        if (tool.confirmation && !this.confirmed) { this.runError = '请先确认操作影响。'; return; }
        let args;
        try { args = parseFields(this.activeFields, this.inputs); }
        catch (error) { this.runError = error.message; return; }
        const secrets = [...collectSecrets(args)].sort((a, b) => b.length - a.length);
        const confirmed = !!tool.confirmation && this.confirmed;
        this.resetRun();
        const controller = new AbortController();
        this.requestAbort = controller;
        this.running = true;
        const body = { operation: tool.id, arguments: args, ...(this.accountId ? { account_id: this.accountId } : {}), ...(confirmed ? { confirmed } : {}) };
        try {
          const data = await this.request('/api/mcp/run', { method: 'POST', body, signal: controller.signal });
          if (controller.signal.aborted || this.requestAbort !== controller) return;
          if (!data || data.operation !== tool.id) throw new Error('收到不匹配的响应，请稍后重新操作。');
          // 仅对新生成的对比口令提供点按查看，不把用户输入的报告密码再展示一次。
          if (tool.id === 'create_compare') {
            const output = data.result?.data ?? data.result;
            const password = output?.password ?? output?.pwd ?? output?.share_password ?? output?.sharePassword;
            if (typeof password === 'string' && password && !secrets.includes(password) && !/^mcp_/i.test(password)) this.revealableSecret = password;
          }
          const raw = data.result;
          this.screenshots = args.include_screenshots === true ? screenshotSources(raw) : [];
          // JSON 面板和下载不混入大块图片编码；页面仅在请求截图时单独显示内联缩略图。
          if (raw && !Array.isArray(raw) && typeof raw === 'object' && Object.prototype.hasOwnProperty.call(raw, '_mcp_images')) {
            const { _mcp_images, ...rest } = raw;
            this.response = safeResponse({ ...rest, _mcp_image_count: this.screenshots.length }, secrets);
          } else this.response = safeResponse(raw, secrets);
          this.hasResult = true;
          this.feedback = '执行完成。结果默认隐藏口令和敏感字段。';
          for (const field of tool.fields) {
            if (field.type === 'password' || (field.secret && !reportFields.has(field.name))) this.inputs[field.name] = '';
            if (field.name === 'password_reports') this.inputs[field.name].forEach(row => { row.pwd = ''; });
          }
        } catch (error) {
          if (!controller.signal.aborted && this.requestAbort === controller) {
            this.runError = safeResponse(error?.message || 'PerfDog 请求失败。', secrets);
            if (tool.confirmation) this.runError += ' 请先在 PerfDog 核对是否已生效，再决定是否重试。';
          }
        } finally {
          if (this.requestAbort === controller) { this.requestAbort = null; this.running = false; }
        }
      },
      download() {
        if (!this.hasResult || !this.active || this.active.confirmation) return;
        // 复用项目下载入口；用户显式触发，文件包含的是脱敏视图而非原始响应。
        triggerDownload(new Blob([JSON.stringify(this.response, null, 2) + '\n'], { type: 'application/json' }), 'PerfDog-' + this.active.id + '.json');
      },
    },
    template: `
      <div class="mcp-workbench">
        <div class="mcp-workbench-lead">
          <span class="mcp-workbench-mark" aria-hidden="true"><pd-icon name="activity" :size="18" /></span>
          <div><strong>查询、分析与官网工具</strong><p>使用当前已连接的 PerfDog 账号。这里的工具独立运行，不改动工作区表格或本地模板。</p></div>
        </div>
        <p v-if="loading" class="mcp-workbench-notice" role="status">正在读取工具清单…</p>
        <div v-else-if="loadError" class="mcp-workbench-notice" role="alert"><p>{{ loadError }}</p><t-button size="small" variant="outline" @click="load">重新加载</t-button></div>
        <div v-else-if="manifest.length" class="mcp-workbench-layout">
          <nav class="mcp-workbench-nav" aria-label="PerfDog 工具目录">
            <label for="mcp-tool-search">查找工具 · {{ manifest.length }} 项</label>
            <input id="mcp-tool-search" v-model="query" type="search" placeholder="例如：指标、时序、快照" />
            <div class="mcp-workbench-tools">
              <div v-for="group in groups" :key="group.title" class="mcp-workbench-group">
                <strong>{{ group.title }}</strong>
                <button v-for="tool in group.tools" :key="tool.id" type="button" :aria-pressed="activeId === tool.id"
                        :disabled="running && !!active?.confirmation" @click="choose(tool)">{{ tool.title }}</button>
              </div>
              <p v-if="!groups.length" class="mcp-workbench-notice">没有匹配的工具。可搜索中文名称、用途或接口名。</p>
            </div>
          </nav>
          <section v-if="active" class="mcp-workbench-main" aria-labelledby="mcp-tool-title">
            <div class="mcp-workbench-heading">
              <div><span class="mcp-workbench-category">{{ categoryOf(active) }}</span><h3 id="mcp-tool-title">{{ active.title }}</h3></div>
              <span class="mcp-workbench-kind" :class="{ 'is-write': active.confirmation }">{{ active.confirmation ? '需确认' : '只读' }}</span>
              <p>{{ active.description }}</p>
            </div>
            <form class="mcp-workbench-form" @submit.prevent="run">
              <fieldset :disabled="running" class="mcp-workbench-fields">
                <div v-if="accounts.length" class="mcp-workbench-field">
                  <label for="mcp-tool-account">执行账号 <span aria-hidden="true">*</span></label>
                  <select id="mcp-tool-account" v-model="accountId" required>
                    <option value="" disabled>请选择账号</option><option v-for="option in accounts" :key="option.value" :value="option.value">{{ option.label }}</option>
                  </select>
                </div>
                <div v-for="field in activeFields" :key="activeId + '/' + field.name" class="mcp-workbench-field"
                     :class="{ 'is-wide': field.type === 'json' || isReportRows(field.name) || isSequence(field.name) || field.type === 'textarea' }">
                  <label :for="'mcp-field-' + field.name">{{ field.label || field.name }} <span v-if="field.required" aria-hidden="true">*</span></label>
                  <div v-if="isReportRows(field.name)" class="mcp-workbench-report-list">
                    <div v-for="(row, index) in inputs[field.name]" :key="index" class="mcp-workbench-report-row">
                      <input v-model="row.report_id" type="text" maxlength="512" required autocomplete="off" :aria-label="'第 ' + (index + 1) + ' 行报告 ID'" placeholder="报告 UUID 或详情链接" />
                      <input v-if="field.name === 'password_reports'" v-model="row.pwd" type="password" required maxlength="256" autocomplete="new-password" :aria-label="'第 ' + (index + 1) + ' 行分享密码'" placeholder="报告分享密码" />
                      <input v-else v-model="row.name" type="text" required maxlength="120" :aria-label="'第 ' + (index + 1) + ' 行对比名称'" placeholder="对比名称" />
                      <button type="button" class="mcp-workbench-mini" :aria-label="'移除第 ' + (index + 1) + ' 行'" @click="inputs[field.name].splice(index, 1)">移除</button>
                    </div>
                    <button :id="'mcp-field-' + field.name" type="button" class="mcp-workbench-mini" :disabled="inputs[field.name].length >= reportRowLimit(field.name)" @click="addReportRow(field.name)">＋ 添加{{ field.name === 'password_reports' ? '密码报告' : '报告' }}</button>
                  </div>
                  <select v-else-if="field.type === 'boolean'" :id="'mcp-field-' + field.name" v-model="inputs[field.name]" :required="field.required">
                    <option value="">使用默认</option><option :value="true">是</option><option :value="false">否</option>
                  </select>
                  <select v-else-if="field.choices?.length" :id="'mcp-field-' + field.name" v-model="inputs[field.name]" :required="field.required">
                    <option value="">请选择</option><option v-for="choice in field.choices" :key="choice.value ?? choice" :value="choice.value ?? choice">{{ choice.label ?? choice }}</option>
                  </select>
                  <textarea v-else-if="!field.secret && (field.type === 'json' || isSequence(field.name) || field.type === 'textarea')"
                            :id="'mcp-field-' + field.name" v-model="inputs[field.name]" rows="3" spellcheck="false"
                            :placeholder="isSequence(field.name) ? '每行一个，或用逗号分隔' : (field.placeholder || field.example || '输入 JSON')"
                            :required="field.required" :maxlength="field.maxLength || 20000"></textarea>
                  <input v-else :id="'mcp-field-' + field.name" v-model="inputs[field.name]"
                         :type="field.type === 'password' || field.secret ? 'password' : (field.type === 'integer' || field.type === 'number' ? 'number' : 'text')"
                         :required="field.required" :min="field.min" :max="field.max" :maxlength="field.type === 'uuid' ? 512 : field.maxLength"
                         :step="field.type === 'number' ? 'any' : '1'" :autocomplete="field.type === 'password' || field.secret ? 'new-password' : 'off'"
                         :placeholder="field.placeholder || (field.type === 'uuid' ? '报告 UUID 或官网详情链接' : '')" />
                  <small v-if="field.help || field.description">{{ field.help || field.description }}</small>
                </div>
              </fieldset>
              <label v-if="active.confirmation" class="mcp-workbench-confirm">
                <input v-model="confirmed" type="checkbox" :disabled="running" />
                <span><strong>确认操作影响</strong><br />{{ typeof active.confirmation === 'string' ? active.confirmation : '此服务端操作可能修改设置或生成分享链接。' }}</span>
              </label>
              <div class="mcp-workbench-actions">
                <t-button type="submit" theme="primary" :loading="running" :disabled="running || (!!active.confirmation && !confirmed)">{{ active.confirmation ? '确认并执行' : '执行查询' }}</t-button>
                <t-button v-if="running && !active.confirmation" type="button" variant="outline" @click="cancel">停止等待</t-button>
                <span v-if="running" role="status">{{ active.confirmation ? '正在等待 PerfDog 确认。关闭窗口不会撤销请求。' : '正在从 PerfDog 取数…' }}</span>
              </div>
            </form>
            <p v-if="runError" class="mcp-workbench-error" role="alert">{{ runError }}</p>
            <p v-if="feedback" class="mcp-workbench-feedback" role="status">{{ feedback }}</p>
            <section v-if="hasResult" class="mcp-workbench-result" aria-label="工具结果">
              <div class="mcp-workbench-result-head">
                <strong>工具结果</strong>
                <t-button v-if="!active.confirmation" size="small" variant="outline" @click="download">下载脱敏 JSON</t-button>
              </div>
              <div v-if="shareLinks.length" class="mcp-workbench-share">
                <label v-for="link in shareLinks" :key="link"><span>官网链接</span><input :value="link" readonly /><a :href="link" target="_blank" rel="noopener noreferrer">打开官网</a></label>
              </div>
              <div v-if="revealableSecret" class="mcp-workbench-secret">
                <t-button size="small" variant="outline" :aria-expanded="revealSecret" @click="revealSecret = !revealSecret">{{ revealSecret ? '隐藏新生成的对比密码' : '查看新生成的对比密码' }}</t-button>
                <input v-if="revealSecret" :value="revealableSecret" aria-label="新生成的对比密码" readonly autocomplete="off" />
              </div>
              <dl v-if="facts.length" class="mcp-workbench-facts"><div v-for="([key, value]) in facts" :key="key"><dt>{{ key }}</dt><dd>{{ cellText(value) }}</dd></div></dl>
              <div v-if="tables.length" class="mcp-workbench-data">
                <label v-if="tables.length > 1" for="mcp-result-table">数据组</label>
                <select v-if="tables.length > 1" id="mcp-result-table" v-model.number="activeTable"><option v-for="(table, index) in tables" :key="index" :value="index">{{ table.title }}（{{ table.total }} 条）</option></select>
                <p class="mcp-workbench-feedback">{{ tables[activeTable].title }} · {{ tables[activeTable].total }} 条<span v-if="tables[activeTable].total > 60"> · 预览前 60 条</span><span v-if="tables[activeTable].toon"> · 从 TOON 文本识别；其余字段见结构化结果</span></p>
                <div class="mcp-workbench-table" tabindex="0" aria-label="工具结果数据表">
                  <table><thead><tr><th v-for="key in tables[activeTable].columns" :key="key" scope="col">{{ key }}</th></tr></thead>
                    <tbody><tr v-for="(row, index) in tables[activeTable].rows" :key="index"><td v-for="key in tables[activeTable].columns" :key="key">{{ cellText(row[key]) }}</td></tr></tbody></table>
                </div>
              </div>
              <p v-else-if="!facts.length" class="mcp-workbench-feedback">该工具没有返回行数据，可展开结构化结果查看。</p>
              <div v-if="screenshots.length" class="mcp-workbench-screenshots" aria-label="PerfDog 返回的截图">
                <figure v-for="(src, index) in screenshots" :key="index"><img :src="src" :alt="'PerfDog 截图 ' + (index + 1)" loading="lazy" /><figcaption>截图 {{ index + 1 }}</figcaption></figure>
              </div>
              <p v-if="screenshots.length" class="mcp-workbench-feedback">截图只在当前页面预览，不随 JSON 下载。</p>
              <details class="mcp-workbench-raw" @toggle="showJson = $event.currentTarget.open">
                <summary>查看结构化结果（已脱敏）</summary><pre v-if="showJson" tabindex="0" aria-label="脱敏 JSON 结果">{{ jsonText }}</pre>
              </details>
            </section>
          </section>
        </div>
        <p v-else class="mcp-workbench-notice">当前服务没有可用的 MCP 工具。</p>
      </div>`,
  };
})();
