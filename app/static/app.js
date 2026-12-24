const { createApp } = Vue;

const APP_VERSION = '1.7.0'; // 与 app/__init__.py 的 VERSION 保持一致
const TYPE_NAMES = { notice: '通知单', plan: '专项计划' };
const IMAGE_RE = /\.(jpe?g|png|webp|gif|bmp)$/i;

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch (e) { /* 非 JSON */ }
    throw new Error(msg);
  }
  return res.json();
}

const RowTable = {
  template: '#row-table',
  props: { rows: Array, cols: Array },
  methods: {
    blank() { return Object.fromEntries(this.cols.map(c => [c.key, ''])); },
    insert(i) {
      const row = this.blank();
      // 新行沿用上一行的序号/阶段/部门，便于连续录入同一计划内容
      const prev = this.rows[i - 1];
      if (prev) for (const k of ['seq', 'phase', 'product', 'dept', 'start', 'end', 'quantity']) {
        if (k in row && prev[k]) row[k] = prev[k];
      }
      this.rows.splice(i, 0, row);
    },
    move(i, d) {
      const j = i + d;
      if (j < 0 || j >= this.rows.length) return;
      const [r] = this.rows.splice(i, 1);
      this.rows.splice(j, 0, r);
    },
    autosize(e) { const t = e.target || e; t.style.height = 'auto'; t.style.height = t.scrollHeight + 'px'; },
    autosizeRef(el) { if (el) requestAnimationFrame(() => this.autosize(el)); },
  },
};

const TrackingList = {
  template: '#tracking-list',
  props: { items: Array, today: String, showDate: Boolean },
  emits: ['toggle', 'note', 'open'],
};

function ymd(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

createApp({
  components: { RowTable, TrackingList },
  data() {
    return {
      view: 'list',
      status: { recognition: false },
      appVersion: APP_VERSION,
      statusLoaded: false,
      docs: [],
      listTab: 'all',
      ledgerRows: [],
      filters: { q: '', doc_type: '', date_from: '', date_to: '', sort: 'no_desc' },
      today: ymd(new Date()),
      cal: { month: ymd(new Date()).slice(0, 7), selected: ymd(new Date()), type: '', onlyOpen: false, items: [] },
      // 编辑
      editingId: null,
      doc: null,
      files: [],
      activeFile: 0,
      zoom: false,
      dragOver: false,
      recognizing: false,
      pending: [],
      recogType: 'auto',
      recogOverwrite: true,
      duplicates: [],
      message: null,
      saving: false,
      // 批量录入
      batchItems: [],
      batchAutoSave: true,
      batchDragOver: false,
      batchSavingAll: false,
      batchActive: 0,
      batchSeq: 0,
      printDoc: null,
      toast: '',
      cols: {
        changes: [
          { key: 'product', label: '产品系列', w: '18%' },
          { key: 'parameter', label: '变更项', w: '12%' },
          { key: 'before', label: '变更前', w: '20%' },
          { key: 'after', label: '变更后', w: '20%' },
          { key: 'quantity', label: '数量/范围' },
        ],
        noticeSteps: [
          { key: 'seq', label: '序号', w: '7%' },
          { key: 'content', label: '过程内容', w: '48%' },
          { key: 'dept', label: '负责部门', w: '15%' },
          { key: 'start', label: '时间节点', w: '15%' },
          { key: 'note', label: '说明' },
        ],
        planSteps: [
          { key: 'seq', label: '序号', w: '6%' },
          { key: 'phase', label: '计划内容', w: '12%' },
          { key: 'content', label: '具体开展工作', w: '38%' },
          { key: 'dept', label: '责任人', w: '10%' },
          { key: 'start', label: '开始', w: '11%' },
          { key: 'end', label: '完成', w: '11%' },
          { key: 'note', label: '说明' },
        ],
        risks: [
          { key: 'category', label: '分类', w: '15%' },
          { key: 'change', label: '有无新增变化点', w: '30%' },
          { key: 'severity', label: '严重程度', w: '12%' },
          { key: 'measure', label: '临时预防措施' },
        ],
        signoffs: [
          { key: 'dept', label: '部门', w: '40%' },
          { key: 'person', label: '签字人' },
        ],
      },
    };
  },
  watch: {
    'doc.doc_type'(t, old) {
      if (!this.doc || !old) return;
      // 记录 Z 是否是切换类型时自动加的，切回通知单时才去掉
      if (t === 'plan') { this._autoZ = !/^[zZ]/.test((this.doc.doc_no || '').trim()); this.fmtNo(); }
      else { this.fmtNo(); this._autoZ = false; }
    },
  },
  computed: {
    backendNewer() {
      const v = s => (s || '0').split('.').map(Number);
      const [a, b] = [v(this.status.version), v(this.appVersion)];
      for (let i = 0; i < 3; i++) if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0);
      return false;
    },
    calItems() { return this.cal.items.filter(i => !this.cal.onlyOpen || !i.checked); },
    calDays() {
      // 当月日历格：从当月第一天所在周的周一开始，补满整周
      const [y, m] = this.cal.month.split('-').map(Number);
      const first = new Date(y, m - 1, 1);
      const start = new Date(first); start.setDate(1 - ((first.getDay() + 6) % 7));
      const last = new Date(y, m, 0);
      const end = new Date(last); end.setDate(last.getDate() + (7 - ((last.getDay() + 6) % 7) - 1));
      const byDate = {};
      for (const it of this.calItems) if (it.date) (byDate[it.date] = byDate[it.date] || []).push(it);
      const days = [];
      for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
        const key = ymd(d);
        days.push({ date: key, inMonth: d.getMonth() === m - 1, items: byDate[key] || [] });
      }
      return days;
    },
    calStats() {
      const inMonth = this.cal.items.filter(i => i.date && i.date.startsWith(this.cal.month));
      return { total: inMonth.length, done: inMonth.filter(i => i.checked).length };
    },
    calOverdue() { return this.cal.items.filter(i => !i.checked && i.date && i.date < this.today); },
    calUndated() { return this.calItems.filter(i => !i.date); },
    selectedItems() { return this.calItems.filter(i => i.date === this.cal.selected); },
    currentFile() { return this.files[this.activeFile] || null; },
    batchRunning() { return this.batchItems.some(i => i.status === 'queued' || i.status === 'recognizing'); },
    batchReadyCount() { return this.batchItems.filter(i => i.status === 'ready' || i.status === 'duplicate').length; },
    batchStats() {
      const s = { total: this.batchItems.length, queued: 0, recognizing: 0, saved: 0, pending: 0, error: 0 };
      for (const it of this.batchItems) {
        if (it.status === 'queued') s.queued++;
        else if (it.status === 'recognizing') s.recognizing++;
        else if (it.status === 'saved') s.saved++;
        else if (it.status === 'ready' || it.status === 'duplicate') s.pending++;
        else if (it.status === 'error') s.error++;
      }
      return s;
    },
    exportUrl() {
      const p = this.queryParams();
      if (this.listTab === 'all') return '/api/export?' + p;
      p.set('doc_type', this.listTab);
      return '/api/ledger/export?' + p;
    },
  },
  async mounted() {
    try { this.status = await api('/api/status'); this.statusLoaded = true; } catch (e) { /* 忽略 */ }
    try {
      const t = localStorage.getItem('listTab'); if (['all', 'notice', 'plan', 'calendar'].includes(t)) this.listTab = t;
      const s = localStorage.getItem('sort'); if (s) this.filters.sort = s;
    } catch (e) { /* 忽略 */ }
    window.addEventListener('hashchange', this.route);
    window.addEventListener('beforeunload', e => {
      if ((this.view === 'edit' && this.dirty()) || (this.view === 'batch' && (this.batchRunning || this.batchReadyCount > 0))) {
        e.preventDefault(); e.returnValue = '';
      }
    });
    this.route();
  },
  methods: {
    typeName(t) { return TYPE_NAMES[t] || t; },
    notify(text) { this.toast = text; clearTimeout(this._t); this._t = setTimeout(() => (this.toast = ''), 2500); },
    summary(d) {
      if (d.changes.length) return d.changes.map(c => `${c.parameter} ${c.before || '—'}→${c.after}`).join('；');
      return d.purpose || d.steps.map(s => s.phase || s.content).filter(Boolean).slice(0, 4).join('、');
    },
    isImage(f) { return IMAGE_RE.test(f.name) || IMAGE_RE.test(f.id); },
    isPdf(f) { return /\.pdf$/i.test(f.id); },
    fileUrl(f, download) {
      return `/api/files/${f.id}` + (download ? `?download=1&name=${encodeURIComponent(f.name)}` : '');
    },

    // ---------- 路由 ----------
    async route() {
      const h = location.hash.slice(1);
      let m;
      if ((m = h.match(/^edit\/(\d+)$/))) return this.loadEdit(+m[1]);
      if ((m = h.match(/^view\/(\d+)$/))) return this.loadPrint(+m[1]);
      if (h === 'new') return this.startNew();
      if (h === 'batch') { this.view = 'batch'; return; }
      this.view = 'list';
      this.load();
    },
    confirmLeave() {
      if (this.view === 'edit' && this.dirty()) return confirm('当前录入内容尚未保存，确定离开？');
      if (this.view === 'batch' && this.batchRunning) return confirm('还有文件正在识别中，确定离开当前页面？');
      if (this.view === 'batch' && this.batchReadyCount > 0) return confirm(`还有 ${this.batchReadyCount} 份已识别单据未保存，确定离开？`);
      return true;
    },
    goList() { if (this.confirmLeave()) { this._snapshot = null; location.hash = ''; } },
    newDoc() { location.hash = 'new'; },
    openBatch() { location.hash = 'batch'; },
    openDoc(id) { if ((this.view !== 'edit' && this.view !== 'batch') || this.confirmLeave()) { this._snapshot = null; location.hash = 'edit/' + id; } },
    viewDoc(id) { if (this.confirmLeave()) { this._snapshot = null; location.hash = 'view/' + id; } },

    // ---------- 列表 ----------
    queryParams() {
      const f = { ...this.filters };
      if (this.listTab !== 'all') delete f.doc_type;
      return new URLSearchParams(Object.entries(f).filter(([, v]) => v));
    },
    setTab(tab) {
      this.listTab = tab;
      try { localStorage.setItem('listTab', tab); } catch (e) { /* 忽略 */ }
      this.load();
    },
    saveSort() { try { localStorage.setItem('sort', this.filters.sort); } catch (e) { /* 忽略 */ } },

    // ---------- 跟踪点检日历 ----------
    async loadCalendar() {
      const p = new URLSearchParams();
      if (this.cal.type) p.set('doc_type', this.cal.type);
      try { this.cal.items = await api('/api/tracking?' + p); } catch (e) { this.notify('加载失败：' + e.message); }
    },
    shiftMonth(n) {
      const [y, m] = this.cal.month.split('-').map(Number);
      const d = new Date(y, m - 1 + n, 1);
      this.cal.month = ymd(d).slice(0, 7);
      this.cal.selected = this.today.startsWith(this.cal.month) ? this.today : ymd(d);
    },
    goToday() { this.cal.month = this.today.slice(0, 7); this.cal.selected = this.today; },
    isLate(it) { return !it.checked && it.date && it.date < this.today; },
    chipTitle(it) { return `${it.doc_no} ${it.title}\n${it.category}：${it.content}` + (it.checked ? `\n已点检 ${it.checked_at}` : ''); },
    async postCheck(it, checked, note) {
      try {
        const r = await api('/api/tracking/check', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ doc_id: it.doc_id, key: it.key, checked, note }) });
        Object.assign(it, r);
      } catch (e) { this.notify('点检保存失败：' + e.message); }
    },
    toggleCheck(it, checked) { this.postCheck(it, checked, it.note); },
    saveNote(it, note) { this.postCheck(it, it.checked, note).then(() => this.notify('已保存点检记录')); },

    async load() {
      if (this.listTab === 'calendar') return this.loadCalendar();
      const p = this.queryParams();
      try {
        if (this.listTab === 'all') this.docs = await api('/api/documents?' + p);
        else { p.set('doc_type', this.listTab); this.ledgerRows = await api('/api/ledger?' + p); }
      } catch (e) { this.notify('加载失败：' + e.message); }
    },
    async removeDoc(d) {
      if (!confirm(`确定删除“${d.title || d.doc_no}”？原件附件也会一并删除。`)) return;
      await api('/api/documents/' + d.id, { method: 'DELETE' });
      this.notify('已删除');
      this.load();
    },

    // ---------- 编辑 ----------
    resetEditor() {
      this.files = []; this.activeFile = 0; this.duplicates = []; this.message = null; this.zoom = false;
    },
    async startNew() {
      this.resetEditor();
      this.editingId = null;
      this.doc = await api('/api/template?doc_type=notice');
      this.recogOverwrite = true;
      this.snapshot();
      this.view = 'edit';
    },
    async loadEdit(id) {
      this.resetEditor();
      try {
        const rec = await api('/api/documents/' + id);
        this.editingId = id;
        this.doc = rec.data;
        this.files = rec.files;
        this.recogOverwrite = false;
        this.snapshot();
        this.view = 'edit';
      } catch (e) { this.notify(e.message); location.hash = ''; }
    },
    async loadPrint(id) {
      try { this.printDoc = await api('/api/documents/' + id); this.view = 'print'; }
      catch (e) { this.notify(e.message); location.hash = ''; }
    },
    snapshot() { this._snapshot = JSON.stringify([this.doc, this.files]); },
    dirty() { return this._snapshot && this._snapshot !== JSON.stringify([this.doc, this.files]); },

    onPick(e) { this.handleFiles([...e.target.files]); e.target.value = ''; },
    onDrop(e) { this.dragOver = false; this.handleFiles([...e.dataTransfer.files]); },
    onPaste(e) {
      const items = [...(e.clipboardData?.files || [])];
      if (items.length) this.handleFiles(items.map((f, i) =>
        new File([f], f.name && f.name !== 'image.png' ? f.name : `粘贴图片_${Date.now()}_${i}.png`, { type: f.type })));
    },
    async handleFiles(list) {
      if (!list.length || this.recognizing) return;
      const fd = new FormData();
      list.forEach(f => fd.append('files', f));
      this.message = null;

      if (!this.status.recognition) {
        const saved = await api('/api/files', { method: 'POST', body: fd });
        this.files.push(...saved);
        this.activeFile = this.files.length - saved.length;
        return;
      }

      fd.append('doc_type', this.recogType);
      this.recognizing = true;
      this.pending = list;
      try {
        const res = await api('/api/recognize', { method: 'POST', body: fd });
        this.files.push(...res.files);
        this.activeFile = this.files.length - res.files.length;
        if (res.error) {
          this.message = { kind: 'error', text: '识别失败：' + res.error + '。原件已附上，可对照手工录入。' };
          return;
        }
        this.mergeResult(res.data);
        this.duplicates = res.duplicates.filter(d => d.id !== this.editingId);
        this.message = { kind: 'ok', text: '识别完成，请对照左侧原件逐项核对后保存。' };
      } catch (e) {
        this.message = { kind: 'error', text: '识别失败：' + e.message };
      } finally {
        this.recognizing = false;
        this.pending = [];
      }
    },
    mergeResult(data) {
      if (this.recogOverwrite) { this.doc = data; return; }
      // 只填充当前为空的字段，避免覆盖已人工修改的内容
      for (const [k, v] of Object.entries(data)) {
        const cur = this.doc[k];
        if (Array.isArray(cur)) { if (!cur.length) this.doc[k] = v; else if (k === 'uncertain') cur.push(...v); }
        else if (!cur && v) this.doc[k] = v;
      }
    },
    // 专项计划编号默认加前缀 Z（与服务端 format_doc_no 规则一致）
    fmtNo() {
      const no = (this.doc.doc_no || '').trim();
      if (this.doc.doc_type === 'plan' && no) this.doc.doc_no = 'Z' + no.replace(/^[zZ]/, '');
      else if (this.doc.doc_type === 'notice' && /^Z/.test(no) && this._autoZ) this.doc.doc_no = no.slice(1);
    },
    async checkNo() {
      this.fmtNo();
      if (!this.doc.doc_no) { this.duplicates = []; return; }
      const p = new URLSearchParams({ doc_no: this.doc.doc_no, doc_type: this.doc.doc_type });
      if (this.editingId) p.set('exclude_id', this.editingId);
      this.duplicates = await api('/api/check-no?' + p);
    },
    async save() {
      if (!this.doc.doc_no.trim() && !this.doc.title.trim()) { this.message = { kind: 'error', text: '编号和名称至少填写一项' }; return; }
      if (this.doc.uncertain.length && !confirm(`还有 ${this.doc.uncertain.length} 项识别不确定的内容未核对，确定保存？`)) return;
      this.saving = true;
      try {
        const body = JSON.stringify({ data: this.doc, files: this.files });
        const opts = { method: this.editingId ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body };
        const rec = await api(this.editingId ? '/api/documents/' + this.editingId : '/api/documents', opts);
        this.doc = rec.data;
        this.files = rec.files;
        this._snapshot = null;
        this.message = null;
        this.notify('已保存');
        location.hash = '';
      } catch (e) {
        this.message = { kind: 'error', text: '保存失败：' + e.message };
      } finally { this.saving = false; }
    },

    // ---------- 批量录入 ----------
    batchStatusLabel(s) {
      return { queued: '排队中', recognizing: '识别中…', ready: '待保存', duplicate: '编号重复', saved: '已保存', error: '失败' }[s] || s;
    },
    onBatchPick(e) { this.enqueueBatch([...e.target.files]); e.target.value = ''; },
    onBatchDrop(e) { this.batchDragOver = false; this.enqueueBatch([...e.dataTransfer.files]); },
    onBatchPaste(e) {
      const items = [...(e.clipboardData?.files || [])];
      if (items.length) this.enqueueBatch(items.map((f, i) =>
        new File([f], f.name && f.name !== 'image.png' ? f.name : `粘贴图片_${Date.now()}_${i}.png`, { type: f.type })));
    },
    enqueueBatch(list) {
      if (!list.length) return;
      if (!this.status.recognition) { this.notify('未配置识别服务，无法批量自动识别'); return; }
      for (const file of list) {
        this.batchItems.push({
          uid: ++this.batchSeq,
          file,
          name: file.name,
          status: 'queued',
          data: null,
          files: [],
          duplicates: [],
          error: '',
          docId: null,
          saving: false,
        });
      }
      this.runBatchQueue();
    },
    runBatchQueue() {
      const MAX_CONCURRENT = 2;
      while (this.batchActive < MAX_CONCURRENT) {
        const next = this.batchItems.find(i => i.status === 'queued');
        if (!next) break;
        this.processBatchItem(next);
      }
    },
    async processBatchItem(it) {
      it.status = 'recognizing';
      it.error = '';
      this.batchActive++;
      try {
        const fd = new FormData();
        fd.append('files', it.file);
        fd.append('doc_type', 'auto');
        const res = await api('/api/recognize', { method: 'POST', body: fd });
        it.files = res.files || [];
        if (res.error) {
          it.status = 'error';
          it.error = res.error;
          return;
        }
        it.data = res.data;
        it.duplicates = res.duplicates || [];
        const hasKey = (it.data.doc_no || '').trim() || (it.data.title || '').trim();
        if (it.duplicates.length) {
          it.status = 'duplicate';
        } else if (!hasKey) {
          it.status = 'ready';
          it.error = '未识别到编号和名称，请补充后保存';
        } else if (this.batchAutoSave) {
          await this.saveBatchItem(it, true);
        } else {
          it.status = 'ready';
        }
      } catch (e) {
        it.status = 'error';
        it.error = e.message;
      } finally {
        this.batchActive--;
        this.runBatchQueue();
      }
    },
    onBatchTypeChange(it) {
      if (!it.data) return;
      const no = (it.data.doc_no || '').trim();
      if (it.data.doc_type === 'plan' && no) it.data.doc_no = 'Z' + no.replace(/^[zZ]/, '');
      this.checkBatchNo(it);
    },
    async checkBatchNo(it) {
      if (!it.data) return;
      const no = (it.data.doc_no || '').trim();
      if (!no) { it.duplicates = []; if (it.status === 'duplicate') it.status = 'ready'; return; }
      try {
        const p = new URLSearchParams({ doc_no: no, doc_type: it.data.doc_type });
        it.duplicates = await api('/api/check-no?' + p);
        if (it.status === 'ready' && it.duplicates.length) it.status = 'duplicate';
        else if (it.status === 'duplicate' && !it.duplicates.length) it.status = 'ready';
      } catch (e) { /* 忽略 */ }
    },
    async saveBatchItem(it, silent = false) {
      if (!it.data || it.saving) return false;
      if (!(it.data.doc_no || '').trim() && !(it.data.title || '').trim()) {
        it.error = '编号和名称至少填写一项';
        return false;
      }
      it.saving = true;
      it.error = '';
      try {
        const rec = await api('/api/documents', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ data: it.data, files: it.files }),
        });
        it.docId = rec.id;
        it.data = rec.data;
        it.files = rec.files;
        it.duplicates = [];
        it.status = 'saved';
        if (!silent) this.notify(`已保存：${rec.doc_no || rec.title}`);
        return true;
      } catch (e) {
        it.error = '保存失败：' + e.message;
        if (it.status === 'recognizing') it.status = 'ready';
        return false;
      } finally {
        it.saving = false;
      }
    },
    async saveAllBatch() {
      const targets = this.batchItems.filter(i => i.status === 'ready' || i.status === 'duplicate');
      if (!targets.length) return;
      this.batchSavingAll = true;
      let ok = 0;
      for (const it of targets) {
        if (await this.saveBatchItem(it, true)) ok++;
      }
      this.batchSavingAll = false;
      this.notify(`已保存 ${ok} / ${targets.length} 份单据`);
    },
    retryBatchItem(it) {
      it.status = 'queued';
      it.error = '';
      this.runBatchQueue();
    },
    removeBatchItem(it) {
      const idx = this.batchItems.indexOf(it);
      if (idx >= 0) this.batchItems.splice(idx, 1);
    },
    clearBatchSaved() {
      this.batchItems = this.batchItems.filter(i => i.status !== 'saved');
    },
  },
}).mount('#app');
