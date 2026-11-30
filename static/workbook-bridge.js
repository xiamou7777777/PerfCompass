/* 父页面与同源工作簿的消息桥。工作簿可能拒绝切换（例如本机存储已满），
 * 因此“想打开的表”和“确实打开的表”各有一份状态，不能共用导出范围。 */
const WorkbookBridge = {
  data() {
    return { univerMounted:false, univerReady:false, univerBusy:false, univerHasBook:false,
      univerDirty:false, univerBlocked:false, univerStatus:'' };
  },
  methods: {
    postWorkbook(type, fields = {}) {
      this.$refs.univerFrame?.contentWindow?.postMessage({channel:'perfdog-univer-v1', type, ...fields}, location.origin);
    },
    resetWorkbookFrame() {
      clearTimeout(this._univerSyncTimer);
      this.univerMounted = this.univerReady = this.univerBusy = this.univerBlocked = this.univerHasBook = this.univerDirty = false;
      this.univerStatus = ''; this._univerSentKey = this._univerPending = this._univerBody = null;
      this._univerActiveId = null; this._univerResync = false;
    },
    scheduleUniver() {
      clearTimeout(this._univerSyncTimer);
      if (this.resultRenderer === 'univer') this._univerSyncTimer = setTimeout(() => this.syncUniver(),180);
    },
    async syncUniver() {
      if (!this.user || this.resultRenderer !== 'univer' || !this.univerData || this._univerLeave) return;
      if (!this.univerMounted) { this.univerMounted = true; await this.$nextTick(); }
      if (!this.$refs.univerFrame?.contentWindow || !this.univerReady) return;
      // 一次只传一个投影。用户连续筛选时只记“还需一次”，而不是积压多份大工作簿快照。
      if (this.univerBusy) { this._univerResync = true; return; }
      const key = JSON.stringify(this.univerData);
      if (key === this._univerSentKey) return;
      const requestId = this._univerSeq = (this._univerSeq || 0) + 1;
      this._univerSentKey = key;
      this._univerPending = { requestId, body: JSON.parse(JSON.stringify(this.excelExportBody('filtered'))) };
      this.univerBusy = true; this.univerStatus = '正在打开工作簿…';
      this.postWorkbook('load',{requestId,payload:JSON.parse(key)});
    },
    requestWorkbookExport() {
      if (!this.univerHasBook || this.univerBusy || this.exporting) return;
      this.postWorkbook('request-export',{requestId:this._univerActiveId});
    },
    prepareWorkbookLeave() {
      if (!this.univerReady || !this.$refs.univerFrame?.contentWindow) return Promise.resolve(true);
      if (this._univerLeave) return Promise.resolve(false);
      const requestId = this._univerSeq = (this._univerSeq || 0) + 1;
      return new Promise(resolve => {
        this._univerLeave = {requestId,resolve};
        this.postWorkbook('prepare-leave',{requestId});
      });
    },
    onUniverMessage(event) {
      const frame = this.$refs.univerFrame;
      if (event.origin !== location.origin || !frame || event.source !== frame.contentWindow || event.data?.channel !== 'perfdog-univer-v1') return;
      const d = event.data;
      if (d.type === 'ready') {
        this.univerReady = true; this.univerHasBook = this.univerBusy = this.univerBlocked = this.univerDirty = false;
        this._univerActiveId = this._univerBody = this._univerSentKey = this._univerPending = null;
        this.syncUniver(); return;
      }
      if (d.type === 'leave-blocked' || d.type === 'leave-result') {
        const leave = this._univerLeave;
        if (!leave || d.requestId !== leave.requestId) return;
        if (d.type === 'leave-blocked') {
          // 不让账号弹窗遮住草稿恢复按钮，也绝不因为超时而替用户放弃数据。
          this.tokenDlg = this.accountDlg = false; this.resultRenderer = 'univer'; this.univerBlocked = true;
          this.univerStatus = d.message || '请先处理工作簿中未保存的修改';
          this.openWorkspaceView('results'); return;
        }
        this._univerLeave = null;
        if (d.ok) this.resetWorkbookFrame();
        leave.resolve(d.ok === true); return;
      }
      const pending = this._univerPending;
      // 只有带待处理编号的 error 才是载入失败。旧簿的保存、备份、导出错误不结束新载入。
      const loadError = d.type === 'error' && pending && d.requestId === pending.requestId;
      if (loadError || ['loaded','load-blocked','load-cancelled'].includes(d.type)) {
        if (!pending || d.requestId !== pending.requestId) return;
        this.univerBusy = false;
        if (d.type === 'loaded') {
          this._univerBody = pending.body; this._univerActiveId = d.requestId;
          this._univerPending = null; this.univerHasBook = true; this.univerBlocked = this.univerDirty = false;
          this.univerStatus = '原始值保护 · 本机工作簿';
        } else if (d.type === 'load-blocked') {
          // 子端仍保留这次切换，之后可以同一编号重试。
          this.univerBlocked = true;
          this.univerStatus = d.message || '仍显示上一次的工作簿；请先备份或处理未保存的修改';
        } else {
          // 取消或载入失败的请求不再有后续 loaded。保留最后一个仍存在的活动簿及其导出范围。
          this._univerPending = this._univerSentKey = null; this.univerBlocked = false;
          if (loadError && d.activeRequestId !== undefined && d.activeRequestId !== this._univerActiveId) {
            this._univerActiveId = this._univerBody = null; this.univerHasBook = this.univerDirty = false;
          }
          this.univerStatus = d.message || '仍显示上一次的工作簿';
          if (d.type === 'load-cancelled' && d.reason === 'stay') {
            clearTimeout(this._univerSyncTimer); this._univerResync = false;
            this.univerStatus = '已留在当前工作簿；重新打开工作簿可载入最新结果';
            return;
          }
        }
        if (this._univerResync) { this._univerResync = false; this.scheduleUniver(); }
        return;
      }
      if (d.type === 'export') {
        if (this.univerHasBook && !this.univerBusy && d.requestId === this._univerActiveId) this.exportUniver(d.snapshot);
      } else if (d.type === 'error' || d.type === 'save-error') {
        if (!this.univerBusy && !this.univerBlocked && (d.requestId == null || d.requestId === this._univerActiveId)) {
          this.univerStatus = d.message || '工作簿操作失败';
        }
      } else if ((d.type === 'dirty' || d.type === 'saved') && this.univerHasBook && d.requestId === this._univerActiveId) {
        // 即使正在准备下一投影，这个编辑/保存结果仍属于当前活动簿；只是不覆盖切换提示。
        this.univerDirty = d.type === 'dirty';
        if (!this.univerBlocked && !this.univerBusy) this.univerStatus = this.univerDirty ? '工作簿未保存（将自动保存到本机）' : '工作簿已保存到本机';
      }
    },
  },
};
