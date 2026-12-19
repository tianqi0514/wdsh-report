/* ============================================================================
 * 1212zz-可研智写工作台 — Live REST API Frontend Controller
 * Relative API paths (`api/...`) for seamless mounting under `/apps/1212zz-writing/`
 * ============================================================================ */
(() => {
  'use strict';

  const STORAGE_PROJ_KEY = 'w1212zz_active_project_id';
  let outlineScrollSpyLockUntil = 0;
  let outlineScrollRaf = 0;
  let outlineScrollBound = false;

  const STATE = {
    health: null,
    packs: [],
    projects: [],
    projectId: null,
    project: null,

    view: 'editor',          // editor | params | refs | progress
    leftTab: 'outline',      // outline | files
    rightTab: 'assistant',   // assistant | inspector | audit | blind

    chapters: [],
    chapterOutlineOpen: {},
    activeChapterId: null,
    activeChapter: null,
    blocks: [],
    activeBlockId: null,
    dirtySnapshots: {},
    userEditedBlocks: new Set(),

    slots: [],
    slotMap: {},
    vitals: {},
    sensitivity: [],
    lastCostYi: null,
    changedSlotKeys: new Set(),

    files: [],
    fileGroups: [],
    folderOpen: {},

    refs: [],
    allRefsMap: {},
    refCat: 'all',
    refQuery: '',
    refElapsedMs: null,
    webSearchBanner: null,
    refPrecedence: null,
    refGraphData: null,
    refGraphChapterId: null,
    refGraphSelectedCode: null,
    inspectReqToken: 0,
    exportSettings: null,
    provenance: null,
    provActiveCat: null,     // fact | formula | constraint | other
    provHistoryStack: [],
    stdLensBlocks: null,     // Set<block_id> when highlighting affected_blocks from 约束
    scopeOptions: null,
    uploadDraft: null,
    isBatchLocking: false,

    lint: { findings: [], summary: { total: 0, open: 0, fixed: 0, pass: true }, elapsed_ms: 0 },
    rubrics: [],
    interfaces: [],
    blindReview: null,
    qualityMetrics: null,
    metamorphicResult: null,
    waveJob: null,
    wavePollTimer: null,
    chatMessages: [],

    stageFilter: 'all',      // all | pending | ready
    stdLens: 'all',
    draftMode: 'full',       // 统一智能分层深度模式（核心专章自动深化）
    paramsSubTab: 'slots',   // slots | tables | schemes
    standardTables: [],
    standardCharts: [],
    schemesData: null,
    schemeBuilderOpen: false,
    editingSchemeId: null,
    exportMode: 'clean',     // clean (送审清洁版) | review (内部校审版)
    snapshots: [],
    snapshotDiffCache: {},
    confirmRestoreId: null,
    importedComments: [],
    revisionMode: true,
    factStripOpen: false,
    ribbonOpen: false,
    plateToolbarOpen: true,
    lensOpen: false,
    sourceLensEnabled: false,
    sourceLensFilter: 'all',
    reusableModulesCache: null,
    focusMode: false,
    railsBeforeFocus: null,
    rightCollapsedBeforeParams: null,
    auditExpandedOverride: {},
    refsPacksExpanded: false,
    refsPrecExpanded: false,

    inspectedItem: null,
    modalDiffState: null,
    refSearchTimer: null,
    isWritingChapter: false,
    isSendingChat: false,
    chatAbortController: null,
    isExporting: false,
    isRunningBlind: false,
    isWebSearching: false,
    isImportingComments: false,
    isRunningMetamorphic: false,
    isUploadingBatch: false,
    isSavingExportSettings: false,
    isSavingScheme: false,
    isInsertingScheme: false,
    isImportingJsonlZip: false,
    isImportingMock: false,
    savedRange: null,
    slashActiveIdx: 0,
    slashFilteredCmds: [],
    nativeExpertsAcked: false,
    confirmDeleteKey: null,
    confirmDeleteTimer: null,
    slotClickTimer: null,
    preWriteChecklistOpen: false,
    pendingWriteContinuation: null,
    pendingExportGate: null,
    // M1 F1: anti-loss drafts, failed-save retry, 409 merge, soft presence lock, security mode
    failedSaves: new Map(),
    dismissedDrafts: new Set(),
    draftTimers: {},
    conflictModalState: null,
    presenceHolderId: '',
    presenceHolderName: '本机编辑者',
    presenceBlockId: null,
    presenceProjectId: null,
    presenceHeartbeatTimer: null,
    presenceLocks: {},
    securityMode: 'cloud_sanitized',
    systemSecurityFloor: 'cloud_sanitized',
    outboundAuditsCount: 0,
    recentOutboundAudits: [],
    settingsPendingSecurityMode: null,
    // M2 F2: BlastRadiusModal, norm freshness watch
    pendingBlastRadius: null,
    normWatch: null,
    normWatchByCode: {},
    normWatchAlertOnly: false,
    // M3+M4 F3: WordRoundtripModal, ExcelIngestModal, Requirements, UnmappedNotes, ArgumentSpine
    requirements: [],
    unmappedNotes: [],
    roundtripState: null,
    excelIngestState: null,
    argumentSpine: null,
    argumentSpineTakeaways: {},
    reqFormOpen: false,
    unmappedFormOpen: false,
    isImportingExcel: false,
  };

  /* ==================== UTILITIES & API CLIENT ==================== */

  const $ = (id) => document.getElementById(id);

  function escHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function escAttr(str) {
    return escHtml(str);
  }

  function escJsArg(str) {
    return escHtml(String(str ?? '').replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/\r?\n/g, ' '));
  }

  const UI_ICO_PATHS = {
    lock: '<rect x="3.5" y="7" width="9" height="6.5" rx="1.5"/><path d="M5.5 7V5.2a2.5 2.5 0 015 0V7"/>',
    unlock: '<rect x="3.5" y="7" width="9" height="6.5" rx="1.5"/><path d="M5.5 7V5.2a2.5 2.5 0 014.6-1.3"/>',
    shield: '<path d="M8 2.2l4.8 1.8v3.7c0 3-2 5.2-4.8 6.1-2.8-.9-4.8-3.1-4.8-6.1V4L8 2.2z"/>',
    alert: '<path d="M8 2.4L14 13.2H2L8 2.4z"/><path d="M8 6.4v3.2M8 11.4h.01"/>',
    sparkle: '<path d="M8 2l1.4 4.1L13.5 7.5 9.4 8.9 8 13l-1.4-4.1L2.5 7.5l4.1-1.4L8 2z"/>',
    file: '<path d="M4 2h5l3 3v9H4V2z"/><path d="M9 2v3h3"/><path d="M6 8h4M6 10.5h4"/>',
    formula: '<path d="M3.5 3.5h9l-4.5 4.5 4.5 4.5h-9"/>',
    ruler: '<path d="M2.5 5.5h11v5h-11zM5.5 5.5v2M8 5.5v3M10.5 5.5v2"/>',
    note: '<rect x="3" y="2.5" width="10" height="11" rx="1.5"/><path d="M5.5 6h5M5.5 8.5h5M5.5 11h3"/>',
    chart: '<rect x="2.5" y="2.5" width="11" height="11" rx="1.5"/><path d="M5.5 10.5V8M8 10.5V5.5M10.5 10.5V7"/>',
    compass: '<circle cx="8" cy="8" r="5.5"/><path d="M10.2 5.8L7.2 7.2 5.8 10.2 8.8 8.8z"/>',
    folder: '<path d="M2.5 4.5h4l1.5 1.5h5.5v6.5h-11V4.5z"/>',
    'folder-open': '<path d="M2.5 4.5h4l1.5 1.5h5.5v2H3.8l-1.3 4.5V4.5z"/><path d="M3.8 8h9.7l-1.2 4.5H2.5L3.8 8z"/>',
    trash: '<path d="M3.5 4.5h9M6 4.5V3h4v1.5M5 4.5l.6 8.5h4.8l.6-8.5"/>',
    search: '<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5L14 14"/>',
    box: '<path d="M3 4.5l5-2 5 2v7l-5 2-5-2v-7z"/><path d="M3 4.5l5 2 5-2M8 6.5v7"/>',
    stop: '<rect x="4" y="4" width="8" height="8" rx="1.2" fill="currentColor"/>',
    camera: '<rect x="2.5" y="4.5" width="11" height="8" rx="1.5"/><circle cx="8" cy="8.5" r="2"/><path d="M5.5 4.5l1-1.5h3l1 1.5"/>',
    bolt: '<path d="M9 2L4 9h4l-1 5 5-7H8l1-5z"/>',
    clock: '<circle cx="8" cy="8" r="5.5"/><path d="M8 5v3.2l2.2 1.3"/>',
    edit: '<path d="M11 2.8l2.2 2.2-7.2 7.2-2.8.6.6-2.8L11 2.8z"/>',
    check: '<path d="M3.5 8.2l3 3 6-6.2"/>',
    globe: '<circle cx="8" cy="8" r="5.5"/><path d="M2.8 8h10.4M8 2.5c1.6 1.5 1.6 9.5 0 11M8 2.5c-1.6 1.5-1.6 9.5 0 11"/>',
    target: '<circle cx="8" cy="8" r="5.5"/><circle cx="8" cy="8" r="2.2"/>',
    scale: '<path d="M8 3v10M4 5.5h8M4 5.5l-1.5 3.5h3L4 5.5zM12 5.5l-1.5 3.5h3L12 5.5zM5.5 13h5"/>',
    star: '<path d="M8 2.5l1.7 3.5 3.8.5-2.8 2.7.7 3.8L8 11.2 4.6 13l.7-3.8-2.8-2.7 3.8-.5L8 2.5z"/>',
    'star-fill': '<path d="M8 2.5l1.7 3.5 3.8.5-2.8 2.7.7 3.8L8 11.2 4.6 13l.7-3.8-2.8-2.7 3.8-.5L8 2.5z" fill="currentColor"/>',
    link: '<path d="M6.8 9.2l2.4-2.4M5.6 10.4a2.5 2.5 0 010-3.5l1.2-1.2a2.5 2.5 0 013.5 0M10.4 5.6a2.5 2.5 0 010 3.5l-1.2 1.2a2.5 2.5 0 01-3.5 0"/>',
    book: '<path d="M3 3.2h4.2A1.8 1.8 0 019 5v8.2a1.4 1.4 0 00-1.4-1.2H3V3.2zM13 3.2H8.8A1.8 1.8 0 007 5v8.2a1.4 1.4 0 011.4-1.2H13V3.2z"/>',
    download: '<path d="M8 2.5v7.5m0 0L5.2 7.2M8 10l2.8-2.8M3 12.5h10"/>',
  };

  function uiIco(name, cls = '') {
    const body = UI_ICO_PATHS[name] || UI_ICO_PATHS.file;
    const extra = cls ? ` ${cls}` : '';
    return `<svg class="ui-ico${extra}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
  }

  function statusDot(cls = 'ready') {
    return `<span class="status-dot ${escAttr(cls)}" aria-hidden="true"></span>`;
  }

  function formatNum(val) {
    if (val === null || val === undefined || val === '') return '待补充';
    const num = Number(val);
    if (!Number.isNaN(num) && Number.isFinite(num)) {
      return Math.abs(num) >= 1000
        ? num.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
        : String(Math.round(num * 100) / 100);
    }
    return String(val);
  }

  function cleanUnit(unit) {
    const s = String(unit ?? '').trim();
    const low = s.toLowerCase();
    if (!s || s === '无' || s === '—' || s === '-' || s === '–' || s === '/' || s === '无量纲' || low === 'none' || low === 'null' || low === 'n/a') return '';
    return s;
  }

  function formatValWithUnit(val, unit) {
    if (val === null || val === undefined || val === '') return '待补充';
    const u = cleanUnit(unit);
    if (u === '%') {
      const n = Number(val);
      if (Number.isFinite(n) && Math.abs(n) > 0 && Math.abs(n) < 1) {
        return `${formatNum(Math.round(n * 10000) / 100)} %`;
      }
    }
    const fmt = formatNum(val);
    if (!u || String(fmt).endsWith(u)) return fmt;
    return `${fmt} ${u}`;
  }

  function resolveFriendlyBlockRef(blockId) {
    const id = String(blockId || '').trim();
    if (!id) return '当前段落';
    const b = Array.isArray(STATE.blocks) ? STATE.blocks.find((x) => x.id === id) : null;
    if (b && b.title) return `「${b.title}」`;
    return '当前段落';
  }

  function scrubInternalBlockIds(text) {
    if (!text) return '';
    let out = String(text);
    // Strip redundant parenthetical raw IDs like "1.1 项目概况（blk_ch01_1）"
    out = out.replace(/(\S)\s*[（(]\s*[`\[]?blk_ch\d+_\d+[`\]]?\s*[）)]/gi, '$1');
    // Replace any remaining standalone raw block IDs with friendly Chinese title
    out = out.replace(/[`\[]?\b(blk_ch\d+_\d+)\b[`\]]?/gi, (_, id) => resolveFriendlyBlockRef(id));
    return out;
  }

  function formatInlineMarkdownLite(raw) {
    let s = escHtml(raw);
    s = s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
    return s;
  }

  function parseMdTableRow(line) {
    const trimmed = String(line || '').trim();
    const stripped = trimmed.replace(/^\|/, '').replace(/\|$/, '');
    return stripped.split('|').map((c) => c.trim());
  }

  function isMdTableSepLine(line) {
    const trimmed = String(line || '').trim();
    if (!trimmed.includes('|') || !trimmed.includes('-')) return false;
    const cells = parseMdTableRow(trimmed);
    return cells.length >= 2 && cells.every((c) => /^:?-{2,}:?$/.test(c));
  }

  function formatMarkdownLite(text) {
    if (!text) return '';
    const cleaned = scrubInternalBlockIds(String(text)).replace(/\r\n/g, '\n');
    const lines = cleaned.split('\n');
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (line.includes('|') && i + 1 < lines.length && isMdTableSepLine(lines[i + 1])) {
        const headers = parseMdTableRow(line);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
          bodyRows.push(parseMdTableRow(lines[i]));
          i += 1;
        }
        const theadHtml = `<thead><tr>${headers.map((h) => `<th>${formatInlineMarkdownLite(h)}</th>`).join('')}</tr></thead>`;
        const tbodyHtml = bodyRows.length
          ? `<tbody>${bodyRows.map((row) => {
              const cols = headers.map((_, ci) => `<td>${formatInlineMarkdownLite(row[ci] ?? '')}</td>`).join('');
              return `<tr>${cols}</tr>`;
            }).join('')}</tbody>`
          : '';
        out.push(`<div class="chat-md-table-wrap"><table class="chat-md-table">${theadHtml}${tbodyHtml}</table></div>`);
        continue;
      }
      const trimmed = line.trim();
      if (/^###\s+(.+)$/.test(trimmed)) {
        out.push(`<h5>${formatInlineMarkdownLite(trimmed.replace(/^###\s+/, ''))}</h5>`);
      } else if (/^##\s+(.+)$/.test(trimmed)) {
        out.push(`<h5>${formatInlineMarkdownLite(trimmed.replace(/^##\s+/, ''))}</h5>`);
      } else if (/^[•\-*]\s+(.+)$/.test(trimmed)) {
        out.push(`• ${formatInlineMarkdownLite(trimmed.replace(/^[•\-*]\s+/, ''))}`);
      } else {
        out.push(formatInlineMarkdownLite(line));
      }
      i += 1;
    }
    let html = '';
    for (let idx = 0; idx < out.length; idx++) {
      const cur = out[idx];
      if (idx > 0) {
        const prev = out[idx - 1];
        const prevBlock = prev.startsWith('<div class="chat-md-table-wrap">') || prev.startsWith('<h5>');
        const curBlock = cur.startsWith('<div class="chat-md-table-wrap">') || cur.startsWith('<h5>');
        if (!prevBlock && !curBlock) html += '<br/>';
      }
      html += cur;
    }
    return html;
  }

  function toast(msg, duration = 2600) {
    const el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(window.__w1212_toast_timer);
    window.__w1212_toast_timer = setTimeout(() => el.classList.remove('show'), duration);
  }

  function handleAuthExpired() {
    if (STATE.authExpiredRedirecting) return;
    STATE.authExpiredRedirecting = true;
    toast('登录会话已过期，正在跳转登录页…', 4000);
    let nextPath = '/';
    try {
      const topLoc = (window.top && window.top.location) ? window.top.location : window.location;
      const cand = `${topLoc.pathname || '/'}${topLoc.search || ''}`;
      if (cand.startsWith('/') && !cand.startsWith('//')) nextPath = cand;
    } catch (_) {
      const cand = `${window.location.pathname || '/'}${window.location.search || ''}`;
      if (cand.startsWith('/') && !cand.startsWith('//')) nextPath = cand;
    }
    const loginUrl = `/login?next=${encodeURIComponent(nextPath)}`;
    setTimeout(() => {
      try {
        if (window.top && window.top.location) {
          window.top.location.href = loginUrl;
          return;
        }
      } catch (_) {}
      window.location.href = loginUrl;
    }, 600);
  }

  async function apiFetch(path, options = {}) {
    const cleanPath = String(path).replace(/^\/+/, '');
    const opts = { credentials: 'same-origin', ...options };
    if (opts.body && !(opts.body instanceof FormData) && typeof opts.body === 'object') {
      opts.headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
      opts.body = JSON.stringify(opts.body);
    }
    const resp = await fetch(cleanPath, opts);
    if (resp.status === 401) {
      handleAuthExpired();
    }
    const ct = (resp.headers.get('content-type') || '').toLowerCase();
    let payload = null;
    if (ct.includes('application/json')) {
      payload = await resp.json().catch(() => null);
    } else {
      const txt = await resp.text().catch(() => '');
      payload = { text: txt };
    }
    if (!resp.ok) {
      const errMsg = (payload && (payload.error || payload.message)) || `请求失败 (HTTP ${resp.status})`;
      const err = new Error(errMsg);
      err.status = resp.status;
      err.payload = payload;
      throw err;
    }
    return payload;
  }

  async function downloadBinary(path, fallbackFilename, startToast = '正在生成并下载文件...') {
    const cleanPath = String(path).replace(/^\/+/, '');
    try {
      if (startToast) toast(startToast, 3500);
      const resp = await fetch(cleanPath, { credentials: 'same-origin' });
      if (resp.status === 401) {
        handleAuthExpired();
        throw new Error('登录会话已过期，请重新登录');
      }
      if (!resp.ok) {
        let msg = `导出失败 (HTTP ${resp.status})`;
        try {
          const j = await resp.json();
          if (j && j.error) msg = j.error;
        } catch (_) {}
        throw new Error(msg);
      }
      const blob = await resp.blob();
      let filename = fallbackFilename;
      const cd = resp.headers.get('content-disposition') || '';
      const utf8Match = cd.match(/filename\*=UTF-8''([^;]+)/i);
      const plainMatch = cd.match(/filename="?([^";]+)"?/i);
      if (utf8Match && utf8Match[1]) {
        try { filename = decodeURIComponent(utf8Match[1]); } catch (_) {}
      } else if (plainMatch && plainMatch[1]) {
        filename = plainMatch[1];
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
      toast(`已开始下载：${filename}`);
    } catch (err) {
      toast(`下载失败：${err.message}`, 3500);
    }
  }

  function projApi(subpath) {
    if (!STATE.projectId) throw new Error('尚未选择项目');
    const clean = subpath.replace(/^\/+/, '');
    return `api/projects/${encodeURIComponent(STATE.projectId)}/${clean}`;
  }

  function getFastModelName() {
    return (STATE.health && STATE.health.ai && STATE.health.ai.fast_model) || 'deepseek-flash';
  }

  function getStrongModelName() {
    return (STATE.health && STATE.health.ai && STATE.health.ai.strong_model) || 'deepseek-v4-pro';
  }

  function formatModelBadge(modelId) {
    const raw = String(modelId || getFastModelName());
    const low = raw.toLowerCase();
    const strongId = getStrongModelName().toLowerCase();
    const isStrong = low.includes('v4-pro') || low.includes('reasoner') || low.includes('pro') || (strongId && low === strongId);
    const label = low.includes('v4-pro')
      ? 'V4 Pro'
      : (low.includes('reasoner')
        ? 'Reasoner'
        : (low.includes('flash')
          ? 'Flash'
          : (low.includes('deterministic') ? '确定性引擎' : raw)));
    return { label, isStrong, cls: isStrong ? 'err' : 'ok', raw };
  }

  /* ==================== BOOTSTRAP & PROJECT LOADING ==================== */

  function detectIframeSafeZone() {
    let inIframe = false;
    try { inIframe = window.self !== window.top; } catch (_) { inIframe = true; }
    if (!inIframe) {
      try {
        if (new URLSearchParams(window.location.search).get('embed') === '1') inIframe = true;
      } catch (_) {}
    }
    document.body.classList.toggle('in-iframe', inIframe);
  }

  function applyInitialViewportDefaults() {
    if (window.innerWidth <= 1120) {
      $('body-grid')?.classList.add('right-collapsed');
      STATE.plateToolbarOpen = false;
      $('plate-fixed-toolbar-slot')?.classList.add('plate-toolbar-hidden');
      $('btn-ribbon-toggle')?.classList.remove('active-toggle');
    } else {
      STATE.plateToolbarOpen = true;
    }
  }

  /* ==================== M1 F1: ANTI-LOSS DRAFTS, 409 MERGE, PRESENCE & SECURITY ==================== */

  const DRAFT_KEY_PREFIX = 'w1212_draft:';
  const SECURITY_MODE_RANK = { cloud_sanitized: 0, private_vpc: 1, air_gapped: 2 };
  const SECURITY_MODE_META = {
    cloud_sanitized: {
      label: '脱敏联网',
      shortLabel: '脱敏联网',
      pillCls: 'ok',
      desc: '公网检索自动剥离项目名/地块/投资额并留存审计日志',
    },
    private_vpc: {
      label: '政企专网',
      shortLabel: '政企专网',
      pillCls: 'warn',
      desc: '私有化大模型 + 仅限政府与标准官方白名单域名脱敏查询',
    },
    air_gapped: {
      label: '涉密内网',
      shortLabel: '涉密内网',
      pillCls: 'green',
      desc: '100% 物理禁用外网检索，仅使用本地三源标准包与私有端点',
    },
  };

  function effectiveSecurityMode() {
    const sys = SECURITY_MODE_META[STATE.systemSecurityFloor] ? STATE.systemSecurityFloor : 'cloud_sanitized';
    const proj = SECURITY_MODE_META[STATE.securityMode] ? STATE.securityMode : 'cloud_sanitized';
    return (SECURITY_MODE_RANK[proj] >= SECURITY_MODE_RANK[sys]) ? proj : sys;
  }

  function draftStorageKey(projectId, blockId) {
    return `${DRAFT_KEY_PREFIX}${projectId}:${blockId}`;
  }

  function saveLocalBlockDraft(projectId, blockId, html, baseVersion, title) {
    if (!projectId || !blockId || typeof html !== 'string') return;
    try {
      localStorage.setItem(draftStorageKey(projectId, blockId), JSON.stringify({
        html,
        base_version: typeof baseVersion === 'number' ? baseVersion : null,
        title: title || '',
        saved_at: new Date().toISOString(),
      }));
    } catch (_) {}
  }

  function getLocalBlockDraft(projectId, blockId) {
    if (!projectId || !blockId) return null;
    try {
      const raw = localStorage.getItem(draftStorageKey(projectId, blockId));
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return (parsed && typeof parsed.html === 'string') ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function clearLocalBlockDraft(projectId, blockId) {
    if (!projectId || !blockId) return;
    try { localStorage.removeItem(draftStorageKey(projectId, blockId)); } catch (_) {}
    if (STATE.draftTimers[blockId]) {
      clearTimeout(STATE.draftTimers[blockId]);
      delete STATE.draftTimers[blockId];
    }
  }

  function getCurrentBlockLiveHtml(blockId) {
    if (isPlateModeEnabled() && window.PlateBlockBridge && typeof window.PlateBlockBridge.getHtml === 'function') {
      try {
        const h = window.PlateBlockBridge.getHtml(blockId);
        if (typeof h === 'string') return h;
      } catch (_) {}
    }
    const el = $(`block-body-${blockId}`);
    if (el && el.getAttribute('contenteditable') === 'true') {
      return sanitizeBlockHtmlForSave(el.innerHTML);
    }
    return null;
  }

  function scheduleLocalBlockDraft(projectId, blockId) {
    const pid = projectId || STATE.projectId;
    if (!pid || !blockId) return;
    if (STATE.draftTimers[blockId]) clearTimeout(STATE.draftTimers[blockId]);
    STATE.draftTimers[blockId] = setTimeout(() => {
      delete STATE.draftTimers[blockId];
      const liveHtml = getCurrentBlockLiveHtml(blockId);
      if (typeof liveHtml !== 'string') return;
      const blk = STATE.blocks.find((b) => b.id === blockId);
      const serverHtml = (blk && blk.html_content) || '';
      if (liveHtml === serverHtml) return;
      saveLocalBlockDraft(pid, blockId, liveHtml, blk ? blk.version : null, blk ? blk.title : '');
    }, 500);
  }

  function getRecoverableLocalDraft(projectId, block) {
    if (!projectId || !block || !block.id || block.is_collapsed) return null;
    const dk = `${projectId}:${block.id}`;
    if (STATE.dismissedDrafts.has(dk)) return null;
    const draft = getLocalBlockDraft(projectId, block.id);
    if (!draft || !draft.html) return null;
    const serverHtml = String(block.html_content || '').trim();
    if (String(draft.html).trim() === serverHtml) {
      clearLocalBlockDraft(projectId, block.id);
      return null;
    }
    return draft;
  }

  function formatShortTime(isoStr) {
    if (!isoStr) return '';
    try {
      const d = new Date(isoStr);
      if (Number.isNaN(d.getTime())) return '';
      const hh = String(d.getHours()).padStart(2, '0');
      const mm = String(d.getMinutes()).padStart(2, '0');
      return `${hh}:${mm}`;
    } catch (_) {
      return '';
    }
  }

  function renderLocalDraftBanner(block) {
    const draft = getRecoverableLocalDraft(STATE.projectId, block);
    if (!draft) return '';
    const t = formatShortTime(draft.saved_at);
    return `
      <div class="local-draft-banner" id="draft-banner-${escAttr(block.id)}" contenteditable="false" onclick="event.stopPropagation()">
        <span>检测到上次未同步的本地草稿${t ? `（${escHtml(t)}）` : ''}，可一键恢复并保存</span>
        <span class="local-draft-banner-actions">
          <button type="button" class="btn btn-xs btn-slate" onclick="restoreLocalBlockDraft('${escJsArg(block.id)}')">恢复草稿</button>
          <button type="button" class="btn btn-xs" onclick="dismissLocalBlockDraft('${escJsArg(block.id)}')">丢弃</button>
        </span>
      </div>`;
  }

  async function restoreLocalBlockDraft(blockId) {
    const pid = STATE.projectId;
    const draft = getLocalBlockDraft(pid, blockId);
    const blk = STATE.blocks.find((b) => b.id === blockId);
    if (!draft || !blk) {
      toast('未找到可恢复的本地草稿');
      return;
    }
    const body = { html_content: draft.html, locked: Boolean(blk.locked) };
    if (typeof blk.version === 'number') body.base_version = blk.version;
    try {
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}`), {
        method: 'PATCH',
        body,
      });
      if (res && res.block) replaceLocalBlock(res.block);
      clearLocalBlockDraft(pid, blockId);
      STATE.failedSaves.delete(blockId);
      STATE.userEditedBlocks.delete(blockId);
      STATE.dirtySnapshots[blockId] = draft.html;
      renderSaveRetryBar();
      renderEditor();
      toast('已恢复本地草稿并同步保存');
    } catch (err) {
      if (isVersionConflictError(err)) {
        openConflictMergeModal({
          kind: 'block',
          projectId: pid,
          blockId,
          blockTitle: blk.title || '正文段落',
          myHtml: draft.html,
          locked: Boolean(blk.locked),
          payload: err.payload || {},
        });
      } else {
        toast(`恢复草稿保存失败：${err.message}`, 3800);
      }
    }
  }

  function dismissLocalBlockDraft(blockId) {
    const pid = STATE.projectId;
    clearLocalBlockDraft(pid, blockId);
    STATE.dismissedDrafts.add(`${pid}:${blockId}`);
    $(`draft-banner-${blockId}`)?.remove();
    toast('已清除该段本地草稿');
  }

  function renderSaveRetryBar() {
    const bar = $('save-retry-bar');
    if (!bar) return;
    const entries = Array.from(STATE.failedSaves.entries()).filter(([, item]) => item.projectId === STATE.projectId);
    if (!entries.length) {
      bar.style.display = 'none';
      bar.innerHTML = '';
      return;
    }
    const names = entries.slice(0, 2).map(([, it]) => it.title || '正文段落').join('、');
    bar.style.display = 'flex';
    bar.innerHTML = `
      <span>有 <strong>${entries.length}</strong> 个段落尚未同步到服务器（${escHtml(names)}${entries.length > 2 ? ' 等' : ''}，已暂存本地防丢）</span>
      <span class="save-retry-bar-actions">
        <button type="button" class="btn btn-xs btn-terra" id="btn-retry-failed-saves" onclick="retryFailedSaves()">↻ 立即重试保存</button>
      </span>`;
  }

  async function retryFailedSaves() {
    const entries = Array.from(STATE.failedSaves.entries()).filter(([, item]) => item.projectId === STATE.projectId);
    if (!entries.length) {
      renderSaveRetryBar();
      return;
    }
    const btn = $('btn-retry-failed-saves');
    if (btn) { btn.disabled = true; btn.textContent = '重试中…'; }
    let okCnt = 0;
    for (const [bid, item] of entries) {
      const blk = STATE.blocks.find((b) => b.id === bid);
      const body = { html_content: item.cleanHtml, locked: Boolean(item.locked) };
      if (blk && typeof blk.version === 'number') body.base_version = blk.version;
      try {
        const res = await apiFetch(
          `api/projects/${encodeURIComponent(item.projectId)}/blocks/${encodeURIComponent(bid)}`,
          { method: 'PATCH', body }
        );
        STATE.failedSaves.delete(bid);
        STATE.userEditedBlocks.delete(bid);
        clearLocalBlockDraft(item.projectId, bid);
        if (res && res.block) replaceLocalBlock(res.block);
        okCnt += 1;
      } catch (err) {
        if (isVersionConflictError(err)) {
          STATE.failedSaves.delete(bid);
          openConflictMergeModal({
            kind: 'block',
            projectId: item.projectId,
            blockId: bid,
            blockTitle: (blk && blk.title) || item.title || '正文段落',
            myHtml: item.cleanHtml,
            locked: Boolean(item.locked),
            payload: err.payload || {},
          });
          break;
        }
      }
    }
    renderSaveRetryBar();
    if (okCnt > 0) toast(`已成功重试保存 ${okCnt} 个段落`);
    if (STATE.failedSaves.size > 0 && btn) {
      btn.disabled = false;
      btn.textContent = '↻ 立即重试保存';
    }
  }

  function flushDirtyKeepaliveOnUnload() {
    const pid = STATE.projectId;
    if (!pid) return;
    const dirtyIds = new Set([...Array.from(STATE.userEditedBlocks || []), ...Array.from(STATE.failedSaves.keys())]);
    dirtyIds.forEach((bid) => {
      const liveHtml = getCurrentBlockLiveHtml(bid) || (STATE.failedSaves.get(bid) && STATE.failedSaves.get(bid).cleanHtml);
      if (typeof liveHtml !== 'string') return;
      const blk = STATE.blocks.find((b) => b.id === bid);
      saveLocalBlockDraft(pid, bid, liveHtml, blk ? blk.version : null, blk ? blk.title : '');
      const body = { html_content: liveHtml, locked: Boolean(blk && blk.locked) };
      if (blk && typeof blk.version === 'number') body.base_version = blk.version;
      try {
        fetch(`api/projects/${encodeURIComponent(pid)}/blocks/${encodeURIComponent(bid)}`, {
          method: 'PATCH',
          credentials: 'same-origin',
          keepalive: true,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }).catch(() => {});
      } catch (_) {}
    });
  }

  function isVersionConflictError(err) {
    if (!err || err.status !== 409) return false;
    const p = err.payload || {};
    return p.code === 'VERSION_CONFLICT' || Boolean(p.server_block || p.server_slot);
  }

  function isJobAlreadyRunningError(err) {
    if (!err || err.status !== 409) return false;
    const p = err.payload || {};
    return p.code === 'JOB_ALREADY_RUNNING' || /运行中|ALREADY_RUNNING/i.test(String(p.error || p.message || err.message || ''));
  }

  function stripHtmlToReadable(html) {
    const tmp = document.createElement('div');
    tmp.innerHTML = String(html || '');
    return (tmp.innerText || tmp.textContent || '').trim();
  }

  function openConflictMergeModal(opts) {
    const p = (opts && opts.payload) || {};
    const isSlot = opts.kind === 'slot';
    const curVer = p.current_version ?? (isSlot ? p.server_slot?.version : p.server_block?.version) ?? '?';
    const baseVer = p.base_version ?? '?';
    STATE.conflictModalState = { ...opts, serverVersion: curVer };

    const targetLabel = isSlot
      ? `工程参数「${opts.slotLabel || opts.slotKey}」`
      : `正文段落「${opts.blockTitle || '当前段落'}」`;
    const myDisplay = isSlot
      ? `${opts.myValue ?? ''}${opts.unit ? ` ${opts.unit}` : ''}`
      : stripHtmlToReadable(opts.myHtml || '');
    const serverVal = isSlot
      ? `${p.server_slot?.value ?? ''}${opts.unit ? ` ${opts.unit}` : ''}`
      : stripHtmlToReadable((p.server_block && p.server_block.html_content) || '');
    const serverTime = formatShortTime((p.server_block && p.server_block.updated_at) || (p.server_slot && p.server_slot.updated_at));
    const diffLines = Array.isArray(p.diff_lines) ? p.diff_lines : [];

    $('modal-title').textContent = `版本冲突合并 · ${targetLabel}`;
    $('modal-body').innerHTML = `
      <div class="conflict-merge-banner" id="conflict-merge-banner">
        <strong>检测到协同编辑冲突：</strong>在您编辑期间，服务器上的${escHtml(targetLabel)}已更新为较新版本（版本 v${escHtml(baseVer)} → v${escHtml(curVer)}${serverTime ? ` · ${escHtml(serverTime)}` : ''}）。系统已为您安全保留本地修改，请选择合并方式：
      </div>
      <div class="conflict-merge-grid">
        <div class="conflict-pane is-mine">
          <div class="conflict-pane-head">
            <span>我的本地修改</span>
            <span class="pill ok">基于 v${escHtml(baseVer)}</span>
          </div>
          <div class="conflict-pane-body" id="conflict-mine-body">${escHtml(myDisplay || '（空内容）')}</div>
        </div>
        <div class="conflict-pane is-server">
          <div class="conflict-pane-head">
            <span>服务器最新版本</span>
            <span class="pill warn">最新 v${escHtml(curVer)}</span>
          </div>
          <div class="conflict-pane-body" id="conflict-server-body">${escHtml(serverVal || '（空内容）')}</div>
        </div>
      </div>
      ${diffLines.length ? `
        <div class="conflict-diff-box" id="conflict-diff-box">
          ${diffLines.slice(0, 60).map((ln) => {
            const s = String(ln || '');
            const c = s.startsWith('+') ? 'is-add' : (s.startsWith('-') ? 'is-del' : '');
            return `<span class="conflict-diff-line ${c}">${escHtml(s)}</span>`;
          }).join('')}
        </div>` : ''}`;

    $('modal-foot').innerHTML = `
      <button type="button" class="btn" id="btn-conflict-copy" onclick="copyConflictToClipboard()">复制我的修改后关闭</button>
      <button type="button" class="btn btn-slate" id="btn-conflict-adopt" onclick="adoptServerConflict()">采纳同事最新版本</button>
      <button type="button" class="btn btn-terra" id="btn-conflict-overwrite" onclick="forceOverwriteConflict()">以我的版本覆盖保存</button>`;
    openModal({ wide: true });
  }

  async function forceOverwriteConflict() {
    const st = STATE.conflictModalState;
    if (!st) return;
    const btn = $('btn-conflict-overwrite');
    if (btn) { btn.disabled = true; btn.textContent = '覆盖保存中…'; }
    try {
      if (st.kind === 'slot') {
        closeModal();
        STATE.conflictModalState = null;
        await updateSlotValue(st.slotKey, st.myValue, { ...(st.extra || {}), base_version: st.serverVersion });
        return;
      }
      const body = { html_content: st.myHtml, locked: Boolean(st.locked) };
      if (typeof st.serverVersion === 'number') body.base_version = st.serverVersion;
      const res = await apiFetch(
        `api/projects/${encodeURIComponent(st.projectId)}/blocks/${encodeURIComponent(st.blockId)}`,
        { method: 'PATCH', body }
      );
      if (res && res.block) replaceLocalBlock(res.block);
      STATE.dirtySnapshots[st.blockId] = st.myHtml;
      STATE.userEditedBlocks.delete(st.blockId);
      STATE.failedSaves.delete(st.blockId);
      clearLocalBlockDraft(st.projectId, st.blockId);
      STATE.conflictModalState = null;
      closeModal();
      renderSaveRetryBar();
      renderEditor();
      toast('已按最新版本号覆盖保存您的修改');
    } catch (err) {
      if (isVersionConflictError(err)) {
        openConflictMergeModal({ ...st, payload: err.payload || {} });
      } else {
        toast(`覆盖保存失败：${err.message}`, 3600);
        if (btn) { btn.disabled = false; btn.textContent = '以我的版本覆盖保存'; }
      }
    }
  }

  function adoptServerConflict() {
    const st = STATE.conflictModalState;
    if (!st) return;
    const p = st.payload || {};
    if (st.kind === 'slot') {
      if (p.server_slot) {
        STATE.slotMap[st.slotKey] = { ...(STATE.slotMap[st.slotKey] || {}), ...p.server_slot };
        renderParamsTable();
        renderFactStrip();
        renderVitals();
      }
    } else if (p.server_block) {
      replaceLocalBlock(p.server_block);
      STATE.dirtySnapshots[st.blockId] = p.server_block.html_content || '';
      STATE.userEditedBlocks.delete(st.blockId);
      STATE.failedSaves.delete(st.blockId);
      clearLocalBlockDraft(st.projectId, st.blockId);
      renderSaveRetryBar();
      renderEditor();
    }
    STATE.conflictModalState = null;
    closeModal();
    toast('已采纳服务器最新版本');
  }

  async function copyConflictToClipboard() {
    const st = STATE.conflictModalState;
    if (!st) { closeModal(); return; }
    const txt = st.kind === 'slot' ? String(st.myValue ?? '') : stripHtmlToReadable(st.myHtml || '');
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(txt);
      }
    } catch (_) {}
    STATE.conflictModalState = null;
    closeModal();
    toast('已复制您的本地修改（原草稿已暂存，可对照手动合并）', 3600);
  }

  /* ---- 5-Minute Soft Presence Lock ---- */
  function initPresenceIdentity() {
    let hid = '';
    try {
      hid = sessionStorage.getItem('w1212_presence_holder_id') || '';
      if (!hid) {
        hid = `ed_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
        sessionStorage.setItem('w1212_presence_holder_id', hid);
      }
    } catch (_) {
      hid = `ed_${Date.now().toString(36)}`;
    }
    STATE.presenceHolderId = hid;
    fetch('/auth/me', { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        const u = data && data.user;
        if (u && (u.display_name || u.username)) {
          STATE.presenceHolderName = String(u.display_name || u.username).trim();
        }
      })
      .catch(() => {});
  }

  function applyPresenceLocksList(activeLocks) {
    const next = {};
    if (Array.isArray(activeLocks)) {
      activeLocks.forEach((lk) => {
        if (!lk || !lk.block_id) return;
        if (lk.holder_id && lk.holder_id === STATE.presenceHolderId) return;
        if (!next[lk.block_id]) next[lk.block_id] = [];
        next[lk.block_id].push(lk);
      });
    }
    STATE.presenceLocks = next;
    renderPresencePills();
  }

  function renderPresencePills() {
    (STATE.blocks || []).forEach((b) => {
      const slot = $(`presence-slot-${b.id}`);
      if (!slot) return;
      const others = STATE.presenceLocks[b.id] || [];
      if (!others.length) {
        slot.innerHTML = '';
        return;
      }
      const names = others.map((o) => o.holder_name || '同事').slice(0, 2).join('、');
      const exp = others[0] && others[0].expires_at ? `（锁定至 ${formatShortTime(others[0].expires_at)}）` : '';
      slot.innerHTML = `<span class="presence-pill" title="${escAttr(`${names} 正在编辑本段${exp}，保存时将自动启用版本合并保护`)}"><span class="presence-dot"></span>${escHtml(names)}正在编辑</span>`;
    });
  }

  async function acquireBlockPresence(blockId) {
    const pid = STATE.projectId;
    if (!pid || !blockId || !STATE.presenceHolderId) return;
    if (STATE.presenceBlockId && (STATE.presenceBlockId !== blockId || STATE.presenceProjectId !== pid)) {
      releaseBlockPresence(STATE.presenceProjectId, STATE.presenceBlockId);
    }
    STATE.presenceBlockId = blockId;
    STATE.presenceProjectId = pid;
    try {
      const resp = await fetch(
        `api/projects/${encodeURIComponent(pid)}/blocks/${encodeURIComponent(blockId)}/presence`,
        {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            holder_id: STATE.presenceHolderId,
            holder_name: STATE.presenceHolderName || '本机编辑者',
          }),
        }
      );
      if (resp.ok) {
        const data = await resp.json().catch(() => null);
        if (data && Array.isArray(data.active_locks)) {
          applyPresenceLocksList(data.active_locks);
        }
      }
    } catch (_) {}
  }

  function releaseBlockPresence(projectId, blockId, useKeepalive = false) {
    const pid = projectId || STATE.presenceProjectId;
    const bid = blockId || STATE.presenceBlockId;
    if (!pid || !bid || !STATE.presenceHolderId) return;
    if (STATE.presenceProjectId === pid && STATE.presenceBlockId === bid) {
      STATE.presenceBlockId = null;
      STATE.presenceProjectId = null;
    }
    try {
      fetch(
        `api/projects/${encodeURIComponent(pid)}/blocks/${encodeURIComponent(bid)}/presence?holder_id=${encodeURIComponent(STATE.presenceHolderId)}`,
        {
          method: 'DELETE',
          credentials: 'same-origin',
          keepalive: Boolean(useKeepalive),
        }
      ).catch(() => {});
    } catch (_) {}
  }

  function startPresenceHeartbeat() {
    if (STATE.presenceHeartbeatTimer) clearInterval(STATE.presenceHeartbeatTimer);
    STATE.presenceHeartbeatTimer = setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      if (STATE.view !== 'editor') return;
      if (STATE.projectId && STATE.presenceBlockId) {
        acquireBlockPresence(STATE.presenceBlockId);
      }
    }, 90000);
  }

  /* ---- SECURITY_MODE & Outbound Sanitizer Audit Drawer ---- */
  async function fetchSecurityMode() {
    if (!STATE.projectId) return null;
    try {
      const data = await apiFetch(projApi('security-mode'));
      if (data) {
        if (data.security_mode && SECURITY_MODE_META[data.security_mode]) {
          STATE.securityMode = data.security_mode;
        }
        if (data.system_floor && SECURITY_MODE_META[data.system_floor]) {
          STATE.systemSecurityFloor = data.system_floor;
        }
        STATE.outboundAuditsCount = Number(data.audit_logs_count || 0);
        STATE.recentOutboundAudits = Array.isArray(data.recent_audits) ? data.recent_audits : [];
        syncSecurityModeUi();
      }
      return data;
    } catch (_) {
      syncSecurityModeUi();
      return null;
    }
  }

  function syncSecurityModeUi() {
    const mode = effectiveSecurityMode();
    const meta = SECURITY_MODE_META[mode] || SECURITY_MODE_META.cloud_sanitized;
    const airBadge = $('btn-top-airgap-badge');
    if (airBadge) {
      airBadge.style.display = mode === 'air_gapped' ? 'inline-flex' : 'none';
    }
    const morePill = $('more-sec-mode-pill');
    if (morePill) {
      morePill.className = `pill ${meta.pillCls}`;
      morePill.innerHTML = `${uiIco('shield', 'ui-ico-sm')}<span>${escHtml(meta.label)}</span>`;
    }
    const auditSub = $('more-sec-audit-sub');
    if (auditSub) {
      auditSub.textContent = STATE.outboundAuditsCount > 0
        ? `已留痕 ${STATE.outboundAuditsCount} 条出网脱敏记录 · 点击核查`
        : '自动脱敏项目名/地块/投资额 · 点击核查记录';
    }
    const webBtn = $('btn-web-search');
    if (webBtn && !STATE.isWebSearching) {
      if (mode === 'air_gapped') {
        webBtn.disabled = true;
        webBtn.textContent = '内网离线（禁外网）';
        webBtn.title = '当前为涉密纯内网模式，100% 物理禁用外网检索，仅使用本地三源标准包';
      } else {
        webBtn.disabled = false;
        webBtn.textContent = '联网政策检索';
        webBtn.title = mode === 'private_vpc'
          ? '政企专网模式：仅向官方政府/标准白名单域名发起脱敏查询'
          : '脱敏联网模式：出网前自动剥离项目名/地块号/精确投资额';
      }
    }
    if (STATE.view === 'refs') {
      renderRefsList();
    }
  }

  function selectSecurityModeInSettings(mode) {
    if (!SECURITY_MODE_META[mode]) return;
    const floorRank = SECURITY_MODE_RANK[STATE.systemSecurityFloor] ?? 0;
    if ((SECURITY_MODE_RANK[mode] ?? 0) < floorRank) {
      const floorLabel = (SECURITY_MODE_META[STATE.systemSecurityFloor] || {}).label || '更高级别';
      toast(`受系统安全地板（${floorLabel}）约束，不可降级`, 3400);
      return;
    }
    STATE.settingsPendingSecurityMode = mode;
    Object.keys(SECURITY_MODE_META).forEach((k) => {
      $(`sec-card-${k}`)?.classList.toggle('active', k === mode);
    });
  }

  async function openSecurityAuditModal() {
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    $('modal-title').textContent = '安全策略与出网脱敏审计日志';
    $('modal-body').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在加载安全模式与审计记录...</div>`;
    $('modal-foot').innerHTML = `
      <button type="button" class="btn" onclick="closeModal();openExportSettingsModal()">配置安全策略</button>
      <button type="button" class="btn btn-dark" onclick="closeModal()">关闭</button>`;
    openModal({ wide: true });

    await fetchSecurityMode();
    const mode = effectiveSecurityMode();
    const meta = SECURITY_MODE_META[mode] || SECURITY_MODE_META.cloud_sanitized;
    const floorMeta = SECURITY_MODE_META[STATE.systemSecurityFloor] || SECURITY_MODE_META.cloud_sanitized;
    const rows = STATE.recentOutboundAudits || [];

    $('modal-body').innerHTML = `
      <div class="exp-gate-banner" style="background:rgba(100,134,149,0.09);border-color:rgba(100,134,149,0.24);color:var(--ink);">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <strong>当前生效安全模式：${escHtml(meta.label)}</strong>
          <span class="pill ${meta.pillCls}">系统安全地板：${escHtml(floorMeta.label)} · 累计审计 ${STATE.outboundAuditsCount} 条</span>
        </div>
        <div style="margin-top:4px;font-size:12px;color:var(--ink-2);">${escHtml(meta.desc)}。审计台账仅记录脱敏后的出网摘要，绝不留存未脱敏涉密明文。</div>
      </div>
      ${rows.length ? `
        <div class="sec-audit-table-wrap">
          <table class="sec-audit-table">
            <thead>
              <tr>
                <th style="width:120px;">时间</th>
                <th style="width:110px;">目标服务</th>
                <th>脱敏后查询内容</th>
                <th style="width:86px;">剥离词数</th>
                <th style="width:92px;">拦截结果</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map((r) => {
                const allowed = r.allowed !== false && r.allowed !== 0;
                const ts = r.created_at || r.timestamp || '';
                const svc = r.target_service || r.service || '联网检索';
                const sq = r.sanitized_query || r.query || '—';
                const sc = Number(r.stripped_count || 0);
                return `
                  <tr>
                    <td>${escHtml(String(ts).replace('T', ' ').slice(0, 19))}</td>
                    <td>${escHtml(svc)}</td>
                    <td>${escHtml(sq)}</td>
                    <td>${sc > 0 ? `<span class="pill ok">剥离 ${sc} 处</span>` : '0'}</td>
                    <td>${allowed ? '<span class="pill green">脱敏放行</span>' : '<span class="pill err">已阻断</span>'}</td>
                  </tr>`;
              }).join('')}
            </tbody>
          </table>
        </div>` : `<div class="info-card empty-hint">当前项目尚无出网请求记录（本地离线写稿与本地三源标准检索不产生外部流量）。</div>`}`;
  }

  /* ==================== M2 F2: BLAST RADIUS MODAL, CLAIM INVALIDATED, NORM WATCH & PACK RELOAD ==================== */

  const FRIENDLY_SLOT_FALLBACKS = {
    site_area: '项目总用地面积',
    gross_floor_area: '总建筑面积',
    total_area: '总建筑面积',
    above_ground_area: '地上建筑面积',
    underground_area: '地下建筑面积',
    far: '容积率',
    building_density: '建筑密度',
    green_rate: '绿地率',
    building_height: '建筑控制高度',
    class_count: '办学规模',
    student_count: '在校生人数',
    total_students: '在校生总人数',
    total_investment: '估算总投资',
    total_inv: '估算总投资',
    eng_cost: '工程费用',
    other_cost: '工程建设其他费',
    reserve_cost: '基本预备费',
    renewable_ratio: '可再生能源占比',
    parking_spaces: '机动车停车位',
    civil_defense_area: '配建人防面积',
    researcher_count: '科研人员规模',
  };

  function resolveFriendlySlotLabel(key, fallbackLabel) {
    const k = String(key || '').trim();
    if (fallbackLabel && /[\u4e00-\u9fa5]/.test(String(fallbackLabel))) return String(fallbackLabel);
    const s = STATE.slotMap && STATE.slotMap[k];
    if (s && s.label) return s.label;
    if (FRIENDLY_SLOT_FALLBACKS[k]) return FRIENDLY_SLOT_FALLBACKS[k];
    if (/[\u4e00-\u9fa5]/.test(k)) return k;
    return '联动工程指标';
  }

  function resolveFriendlyTableLabel(tblName) {
    const t = String(tblName || '').trim();
    const loaded = (STATE.standardTables || []).find((tb) => tb && (tb.id === t || tb.table_id === t || tb.code === t));
    if (loaded && loaded.title) return loaded.title;
    const map = {
      tbl_ch01_summary: '第1章 主要技术经济指标表',
      tbl_ch05_buildings: '第5章 建筑工程明细表',
      tbl_ch07_investment: '第7章 投资估算汇总表',
      buildings: '建构筑物工程明细表',
      cost_items: '投资估算费用明细表',
      t1_summary: 'T1 主要指标表',
      t1_metrics: 'T1 核心技术经济指标表',
      t2_area: 'T2 建筑面积分配表',
      t3_investment: 'T3 投资估算表',
      t4_investment: 'T4 总投资估算汇总表',
      t4_cashflow: 'T4 财务现金流量表',
      t5_sensitivity: 'T5 敏感性分析表',
    };
    if (map[t]) return map[t];
    if (/[\u4e00-\u9fa5]/.test(t)) return t;
    return '关联专业附表';
  }

  function resolveFriendlyBlockLabel(item) {
    if (!item) return '相关正文段落';
    const bid = typeof item === 'string' ? item : String(item.block_id || item.id || '');
    const chId = typeof item === 'object' ? String(item.chapter_id || '') : '';
    const title = typeof item === 'object' ? String(item.title || item.block_title || '') : '';
    const localBlk = (STATE.blocks || []).find((b) => b.id === bid);
    const resolvedChId = chId || (localBlk && localBlk.chapter_id) || '';
    const localCh = (STATE.chapters || []).find((c) => c.id === resolvedChId);
    const chPrefix = localCh && localCh.num ? `第${localCh.num}章` : '';
    const blkTitle = title || (localBlk && localBlk.title) || '关联论证段落';
    return chPrefix ? `${chPrefix} · ${blkTitle}` : blkTitle;
  }

  function isHighImpactBlastRadius(br) {
    if (!br || typeof br !== 'object') return false;
    const flipped = Array.isArray(br.flipped_assertions) ? br.flipped_assertions : [];
    const invClaims = Array.isArray(br.invalidated_claims) ? br.invalidated_claims : [];
    const lockedSugs = Array.isArray(br.locked_block_suggestions) ? br.locked_block_suggestions : [];
    const changed = Array.isArray(br.changed_scalars) ? br.changed_scalars : [];
    return flipped.length > 0 || invClaims.length > 0 || lockedSugs.length > 0 || changed.length > 2;
  }

  async function simulateDagPatch(patch) {
    if (!STATE.projectId || !patch) return { ok: false };
    try {
      const res = await apiFetch(projApi('dag/simulate'), {
        method: 'POST',
        body: { patch },
      });
      if (res && res.blast_radius) return { ok: true, data: res };
      return { ok: false };
    } catch (_) {
      return { ok: false };
    }
  }

  function openBlastRadiusModal(simRes, commitCtx) {
    const br = (simRes && simRes.blast_radius) || {};
    const changedScalars = Array.isArray(br.changed_scalars) ? br.changed_scalars : [];
    const changedTables = Array.isArray(br.changed_tables) ? br.changed_tables : [];
    const flipped = Array.isArray(br.flipped_assertions) ? br.flipped_assertions : [];
    const invClaims = Array.isArray(br.invalidated_claims) ? br.invalidated_claims : [];
    const lockedSugs = Array.isArray(br.locked_block_suggestions) ? br.locked_block_suggestions : [];
    const trigIfaces = Array.isArray(br.triggered_interfaces) ? br.triggered_interfaces : [];
    const hasDanger = flipped.length > 0 || invClaims.length > 0;
    const evalMs = br.eval_time_ms !== undefined ? `${Math.round(Number(br.eval_time_ms) * 10) / 10} ms` : '';

    STATE.pendingBlastRadius = { simRes, commitCtx };

    const assertionsHtml = flipped.length ? `
      <div class="br-sec">
        <div class="br-sec-title">
          <span>规范强条与硬断言翻红（${flipped.length} 项）</span>
          <span class="pill err">将阻断送审清洁版导出</span>
        </div>
        <div class="br-assertions-box">
          ${flipped.map((a) => {
            const isWarn = String(a.severity || 'error').toLowerCase() === 'warn';
            const stdTag = a.std_ref ? `<span class="pill neutral">${escHtml(a.std_ref)}</span>` : '';
            const msg = a.message || a.title || '指标超出规范允许阈值';
            const stateTransition = (a.old === true && a.new === false)
              ? '达标 → 翻红不达标'
              : ((a.old === false && a.new === true) ? '不达标 → 恢复达标' : '断言状态变化');
            return `
              <div class="br-assertion-card ${isWarn ? 'is-warn' : ''}">
                <div class="br-assertion-head">
                  <span>${escHtml(msg)}</span>
                  <span style="display:inline-flex;gap:5px;align-items:center;">
                    ${stdTag}
                    <span class="pill ${isWarn ? 'warn' : 'err'}">${isWarn ? '风险提示' : '报批阻断'} · ${stateTransition}</span>
                  </span>
                </div>
              </div>`;
          }).join('')}
        </div>
      </div>` : '';

    const scalarsHtml = changedScalars.length ? `
      <div class="br-sec">
        <div class="br-sec-title">
          <span>联动指标重算明细（${changedScalars.length} 项）</span>
          ${changedTables.length ? `<span class="pill ok">涉及 ${changedTables.length} 张附表</span>` : ''}
        </div>
        <div class="br-delta-wrap">
          <table class="br-delta-table">
            <thead>
              <tr>
                <th>工程指标</th>
                <th>变更前</th>
                <th>试算新值</th>
                <th>差额 / 变化幅度</th>
              </tr>
            </thead>
            <tbody>
              ${changedScalars.map((item) => {
                const key = item.key || item.slot_key || '';
                const slot = STATE.slotMap && STATE.slotMap[key];
                const unit = cleanUnit(item.unit || (slot && slot.unit) || '');
                const label = resolveFriendlySlotLabel(key, item.label);
                const oldTxt = formatValWithUnit(item.old, unit);
                const newTxt = formatValWithUnit(item.new, unit);
                const dNum = Number(item.delta);
                const dCls = !Number.isNaN(dNum) && dNum !== 0 ? (dNum > 0 ? 'br-delta-pos' : 'br-delta-neg') : '';
                const pct = (item.delta_pct !== null && item.delta_pct !== undefined && !Number.isNaN(Number(item.delta_pct)))
                  ? ` (${Number(item.delta_pct) > 0 ? '+' : ''}${Number(item.delta_pct).toFixed(2)}%)`
                  : '';
                const dTxt = (!Number.isNaN(dNum) && item.delta !== null && item.delta !== undefined)
                  ? `${dNum > 0 ? '+' : ''}${formatNum(dNum)}${unit ? ' ' + unit : ''}${pct}`
                  : '已更新';
                return `
                  <tr>
                    <td><strong>${escHtml(label)}</strong></td>
                    <td>${escHtml(oldTxt)}</td>
                    <td><strong>${escHtml(newTxt)}</strong></td>
                    <td class="${dCls}">${escHtml(dTxt)}</td>
                  </tr>`;
              }).join('')}
            </tbody>
          </table>
        </div>
        ${changedTables.length ? `
          <div class="br-chip-strip">
            ${changedTables.map((tb) => `<span class="pill ok">${escHtml(resolveFriendlyTableLabel(tb))}</span>`).join('')}
          </div>` : ''}
      </div>` : '';

    const claimsHtml = (invClaims.length || lockedSugs.length || trigIfaces.length) ? `
      <div class="br-sec">
        <div class="br-sec-title"><span>受影响正文段落与跨专业接口</span></div>
        <div class="br-impact-list">
          ${invClaims.map((ic) => `
            <div class="br-impact-row is-invalid">
              <div>
                <strong>${escHtml(resolveFriendlyBlockLabel(ic))}</strong>
                <div style="color:var(--tone-terra-deep);margin-top:2px;">提交后将标记「论断已失效」并阻断送审导出，需按新口径重审定性结论。</div>
              </div>
              <span class="pill err">论断将失效</span>
            </div>`).join('')}
          ${lockedSugs.map((ls) => `
            <div class="br-impact-row">
              <div>
                <strong>${escHtml(resolveFriendlyBlockLabel(ls))}</strong>
                <div style="color:var(--ink-2);margin-top:2px;">${escHtml(ls.reason || '人工锁定段原文零覆盖，系统将自动挂载非破坏性红绿修订建议卡。')}</div>
              </div>
              <span class="pill ok">锁定保护</span>
            </div>`).join('')}
          ${trigIfaces.map((ifc) => `
            <div class="br-impact-row">
              <div>
                <strong>跨专业接口条件单：${escHtml(ifc.title || ifc.summary || '上下游专业口径复核')}</strong>
                <div style="color:var(--ink-2);margin-top:2px;">提交后将在统一审校台置顶提醒相关专业复核签认。</div>
              </div>
              <span class="pill warn">待专业签认</span>
            </div>`).join('')}
        </div>
      </div>` : '';

    $('modal-title').textContent = hasDanger
      ? '变更影响半径预警（检出强条翻红 / 论证失效）'
      : '变更影响半径试算预览';
    $('modal-body').innerHTML = `
      <div class="br-summary-strip ${hasDanger ? 'has-danger' : ''}" id="blast-radius-summary">
        <span>本次变更将联动重算 <strong>${changedScalars.length}</strong> 项指标 / <strong>${changedTables.length}</strong> 张附表${flipped.length ? ` · <strong>${flipped.length}</strong> 处强条翻红` : ''}${invClaims.length ? ` · <strong>${invClaims.length}</strong> 个论证段失效` : ''}${lockedSugs.length ? ` · <strong>${lockedSugs.length}</strong> 个锁定段生成建议卡` : ''}</span>
        ${evalMs ? `<span class="pill neutral">试算 ${escHtml(evalMs)}</span>` : ''}
      </div>
      ${assertionsHtml}
      ${scalarsHtml}
      ${claimsHtml}`;

    $('modal-foot').innerHTML = `
      <button type="button" class="btn" id="btn-br-cancel" onclick="cancelBlastRadiusModal()">取消（不落盘）</button>
      <button type="button" class="btn ${hasDanger ? 'btn-terra' : 'btn-dark'}" id="btn-br-confirm" onclick="confirmBlastRadiusCommit()">
        ${hasDanger ? '确认变更并标记失效段' : '确认提交并同步全篇'}
      </button>`;
    openModal({ wide: true });
  }

  function cancelBlastRadiusModal() {
    const ctx = STATE.pendingBlastRadius && STATE.pendingBlastRadius.commitCtx;
    STATE.pendingBlastRadius = null;
    closeModal();
    if (ctx && ctx.kind === 'slot') {
      renderParamsTable();
      renderFactStrip();
    }
    toast('已取消变更，原指标未改动');
  }

  async function confirmBlastRadiusCommit() {
    const pending = STATE.pendingBlastRadius;
    if (!pending) { closeModal(); return; }
    const { commitCtx } = pending;
    const btn = $('btn-br-confirm');
    if (btn) { btn.disabled = true; btn.textContent = '提交同步中…'; }

    if (commitCtx.kind === 'diffs_single') {
      STATE.pendingBlastRadius = null;
      await submitFileDiffDecisions({ skipSimulate: true });
      return;
    }
    if (commitCtx.kind === 'diffs_batch') {
      STATE.pendingBlastRadius = null;
      await submitAllPendingFileDiffs({ skipSimulate: true });
      return;
    }

    // Slot / scalar DAG commit via POST /dag/commit with base_versions
    try {
      const res = await apiFetch(projApi('dag/commit'), {
        method: 'POST',
        body: {
          patch: commitCtx.patch,
          base_versions: commitCtx.baseVersions || {},
          reason: commitCtx.reason || '前端参数调整提交',
        },
      });
      STATE.pendingBlastRadius = null;
      closeModal();
      const updatedKeys = Array.isArray(res.updated_slots)
        ? res.updated_slots.map((x) => (typeof x === 'string' ? x : (x.slot_key || x.key))).filter(Boolean)
        : Object.keys((commitCtx.patch && commitCtx.patch.scalars) || {});
      STATE.changedSlotKeys = new Set(updatedKeys);
      await Promise.all([
        fetchSlots(),
        refreshChaptersSummary(),
        refreshInterfaces(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
      ]);
      renderVitals();
      renderLeftRail();
      renderFactStrip();
      renderParamsTable();
      renderProgressView();
      fetchStandardTables();
      fetchProvenance();
      fetchSchemes();
      const invCnt = Array.isArray(res.invalidated_claims) ? res.invalidated_claims.length : 0;
      const sugCnt = Array.isArray(res.suggestions) ? res.suggestions.length : 0;
      toast(`变更已原子落盘并重算全篇${invCnt ? `（${invCnt} 个论证段已标橙待重审）` : ''}${sugCnt ? `（锁定段生成 ${sugCnt} 条建议卡）` : ''}`, 4200);
    } catch (err) {
      if (isVersionConflictError(err)) {
        STATE.pendingBlastRadius = null;
        const rawPayload = err.payload || {};
        const firstConflict = Array.isArray(rawPayload.conflicts) && rawPayload.conflicts[0] ? rawPayload.conflicts[0] : null;
        const sk = (firstConflict && firstConflict.slot_key)
          || commitCtx.slotKey
          || Object.keys((commitCtx.patch && commitCtx.patch.scalars) || {})[0];
        const curSlot = sk ? STATE.slotMap[sk] : null;
        const normalizedPayload = (firstConflict && !rawPayload.server_slot)
          ? {
              ...rawPayload,
              current_version: firstConflict.current_version ?? rawPayload.current_version,
              base_version: firstConflict.base_version ?? rawPayload.base_version,
              server_slot: {
                slot_key: firstConflict.slot_key || sk,
                value: firstConflict.server_value ?? firstConflict.current_value,
                version: firstConflict.current_version,
                updated_at: firstConflict.updated_at || '',
              },
            }
          : rawPayload;
        openConflictMergeModal({
          kind: 'slot',
          projectId: STATE.projectId,
          slotKey: sk,
          slotLabel: (curSlot && curSlot.label) || resolveFriendlySlotLabel(sk),
          unit: (curSlot && curSlot.unit) || '',
          myValue: commitCtx.value,
          extra: { ...(commitCtx.extra || {}), skipSimulate: true },
          payload: normalizedPayload,
        });
      } else {
        toast(`提交变更失败：${err.message}`, 3800);
        if (btn) { btn.disabled = false; btn.textContent = '确认提交并同步全篇'; }
      }
    }
  }

  /* ---- claim_invalidated Banner & AI Reverify ---- */
  function safeParseJsonObj(raw, fallback = {}) {
    if (raw && typeof raw === 'object') return raw;
    if (typeof raw === 'string' && raw.trim()) {
      try {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') return parsed;
      } catch (_) {}
    }
    return fallback;
  }

  function formatAssertionDescForBanner(a) {
    if (!a) return '';
    if (typeof a === 'string') return a.trim();
    const ref = a.std_ref ? `[${a.std_ref}] ` : '';
    const msg = a.message || a.title || a.reason || a.description || '';
    if (msg) return `${ref}${msg}`;
    return a.std_ref || '';
  }

  function renderClaimInvalidBanner(block) {
    if (!block || block.claim_status !== 'claim_invalidated') return '';
    const cb = block.claim_binding || {};
    const evalInfo = safeParseJsonObj(cb.last_eval || cb.last_eval_json, {});
    const rawAssertions = Array.isArray(block.invalidated_assertions) && block.invalidated_assertions.length
      ? block.invalidated_assertions
      : (Array.isArray(evalInfo.assertions) && evalInfo.assertions.length
        ? evalInfo.assertions
        : (Array.isArray(evalInfo.flipped_assertions) ? evalInfo.flipped_assertions : []));
    const assertionTexts = rawAssertions.map(formatAssertionDescForBanner).filter(Boolean).slice(0, 2);
    const reasonText = String(evalInfo.reason || evalInfo.message || cb.reason || '').trim();
    const summaryText = assertionTexts.length
      ? assertionTexts.join('；')
      : (reasonText || '上游关键工程指标变更导致所依赖规范强条翻红，本段原有定性合规结论已失效。');
    return `
      <div class="claim-invalid-banner" id="claim-invalid-banner-${escAttr(block.id)}" contenteditable="false" onclick="event.stopPropagation()">
        <div class="claim-invalid-banner-text">
          <strong>论断已失效（阻断送审导出）：</strong>${escHtml(summaryText)}
        </div>
        <button type="button" class="btn btn-xs btn-terra" id="btn-reverify-${escAttr(block.id)}" onclick="reverifyInvalidatedBlock('${escJsArg(block.id)}')">AI 按新口径重审本段</button>
      </div>`;
  }

  async function reverifyInvalidatedBlock(blockId) {
    if (!STATE.projectId || !blockId) return;
    const btn = $(`btn-reverify-${blockId}`);
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 重审中…'; }
    toast('正在按最新核定参数与翻红强条重审本段论证…', 4500);
    try {
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}/reverify`), {
        method: 'POST',
        body: {},
      });
      await Promise.all([
        refreshChaptersSummary(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
        runLintScan({ silent: true }),
        fetchProvenance(),
      ]);
      renderLeftRail();
      renderVitals();
      if (res && res.suggestion_created) {
        toast('本段已锁定，已按新口径生成红绿修订建议卡，采纳后将自动解除失效告警', 4500);
      } else {
        toast('已按新口径重审更新本段论证并解除失效告警', 3800);
      }
    } catch (err) {
      toast(`按新口径重审失败：${err.message}`, 3800);
      if (btn) { btn.disabled = false; btn.textContent = 'AI 按新口径重审本段'; }
    }
  }

  /* ---- 90-Day Norm Watch Freshness & Soft-Constraint Trace ---- */
  function normalizeRefCodeKey(code) {
    return String(code || '').replace(/[\s\-_/—·()（）【】〔〕]/g, '').toUpperCase();
  }

  function lookupNormWatchItem(refObj) {
    if (!refObj || !STATE.normWatchByCode) return null;
    const cands = [
      normalizeRefCodeKey(refObj.code),
      normalizeRefCodeKey(refObj.id),
      normalizeRefCodeKey(refObj.norm_id),
    ].filter(Boolean);
    for (const k of cands) {
      if (STATE.normWatchByCode[k]) return STATE.normWatchByCode[k];
    }
    return null;
  }

  function isNormWatchAlertItem(w, refObj) {
    if (refObj && refObj.status === 'superseded') return true;
    if (!w) return false;
    const st = String(w.status || '');
    return Boolean(w.stale) || st === 'stale' || st === 'superseded' || st === 'repealed' || st === 'in_use_unverified' || st === 'unknown';
  }

  function syncNormWatchAlertChip() {
    const btn = $('btn-ref-watch-alerts');
    if (!btn) return;
    const summary = (STATE.normWatch && STATE.normWatch.summary) || {};
    const totalAlerts = Number(summary.stale || 0) + Number(summary.superseded || 0) + Number(summary.unverified || 0);
    if (totalAlerts > 0) {
      btn.style.display = 'inline-flex';
      btn.innerHTML = `${uiIco('alert', 'ui-ico-sm')}<span>待保鲜核查 (${totalAlerts})</span>`;
      btn.classList.toggle('active-toggle', Boolean(STATE.normWatchAlertOnly));
    } else {
      STATE.normWatchAlertOnly = false;
      btn.style.display = 'none';
      btn.classList.remove('active-toggle');
    }
  }

  async function fetchNormWatch() {
    const packId = (STATE.project && STATE.project.pack_id) || '';
    const qs = packId ? `?pack_id=${encodeURIComponent(packId)}` : '';
    try {
      const data = await apiFetch(`api/norms/watch${qs}`);
      if (data && typeof data === 'object') {
        STATE.normWatch = data;
        const idx = {};
        (Array.isArray(data.items) ? data.items : []).forEach((it) => {
          const k1 = normalizeRefCodeKey(it.code);
          const k2 = normalizeRefCodeKey(it.norm_id);
          if (k1) idx[k1] = it;
          if (k2) idx[k2] = it;
        });
        STATE.normWatchByCode = idx;
        syncNormWatchAlertChip();
        if (STATE.view === 'refs') renderRefsList();
      }
      return data;
    } catch (_) {
      syncNormWatchAlertChip();
      return null;
    }
  }

  function toggleNormWatchAlertFilter(btn) {
    STATE.normWatchAlertOnly = !STATE.normWatchAlertOnly;
    if (btn) btn.classList.toggle('active-toggle', STATE.normWatchAlertOnly);
    renderRefsList();
  }

  async function triggerNormWatchRecheck(normId, code, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (effectiveSecurityMode() === 'air_gapped') {
      toast('当前为涉密内网离线模式，已禁用联网核验，请对照本地离线标准包人工核对', 3800);
      return;
    }
    const packId = (STATE.project && STATE.project.pack_id) || undefined;
    toast(`正在核验「${code || normId}」现行有效状态…`, 3200);
    try {
      const data = await apiFetch('api/norms/watch', {
        method: 'POST',
        body: { pack_id: packId, norm_ids: normId ? [normId] : undefined },
      });
      if (data) {
        STATE.normWatch = data;
        const idx = {};
        (Array.isArray(data.items) ? data.items : []).forEach((it) => {
          const k1 = normalizeRefCodeKey(it.code);
          const k2 = normalizeRefCodeKey(it.norm_id);
          if (k1) idx[k1] = it;
          if (k2) idx[k2] = it;
        });
        STATE.normWatchByCode = idx;
        syncNormWatchAlertChip();
        renderRefsList();
      }
      toast(`已完成「${code || normId}」保鲜核查`);
    } catch (err) {
      toast(`核验现行失败：${err.message}`, 3600);
    }
  }

  /* ---- Hot-Pluggable Vertical Pack Reload ---- */
  function buildNewProjectPackOptionsHtml(packs, selectedId) {
    return (packs || []).map((pk) => {
      const pid = pk.pack_id || pk.id || '';
      const pm = getPackMeta(pid);
      const extra = [
        pk.standards_count ? `${pk.standards_count}条规范` : '',
        pk.rubrics_count ? `${pk.rubrics_count}项审校` : '',
        pk.architecture === 'thin-vertical-plugin' ? '热插拔垂类' : '',
      ].filter(Boolean).join(' · ');
      return `<option value="${escAttr(pid)}" ${pid === selectedId ? 'selected' : ''}>${pm.icon} ${escHtml(pk.display_name || pm.displayName)}${extra ? `（${escHtml(extra)}）` : ''}</option>`;
    }).join('');
  }

  async function reloadPacksInNewProjectModal() {
    const btn = $('btn-reload-packs');
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    try {
      const res = await apiFetch('api/packs/reload', { method: 'POST', body: {} });
      const discovered = Array.isArray(res) ? res : ((res && Array.isArray(res.packs)) ? res.packs : []);
      if (discovered.length) STATE.packs = discovered;
      const sel = $('new-proj-pack');
      if (sel && STATE.packs.length) {
        const cur = sel.value;
        sel.innerHTML = buildNewProjectPackOptionsHtml(STATE.packs, cur);
        handleNewProjPackChange(sel.value);
      }
      toast(`已刷新行业包（当前可用 ${STATE.packs.length} 个垂类）`, 3200);
    } catch (err) {
      toast(`刷新行业包失败：${err.message}`, 3500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '↻ 刷新行业包'; }
    }
  }

  async function initApp() {
    initPresenceIdentity();
    startPresenceHeartbeat();
    detectIframeSafeZone();
    applyInitialViewportDefaults();
    bindGlobalEvents();
    bindDropzone();
    try {
      const [healthRes, packsRes, projRes] = await Promise.all([
        apiFetch('api/health').catch(() => null),
        apiFetch('api/packs').catch(() => null),
        apiFetch('api/projects'),
      ]);
      STATE.health = healthRes;
      STATE.packs = Array.isArray(packsRes) ? packsRes : ((packsRes && Array.isArray(packsRes.packs)) ? packsRes.packs : []);
      if ($('blind-model-pill')) {
        $('blind-model-pill').textContent = getStrongModelName();
      }
      STATE.projects = (projRes && projRes.projects) || [];
      renderProjectMenu();

      if (!STATE.projects.length) {
        $('current-proj-name').textContent = '暂无项目';
        $('editor-root').innerHTML = `
          <div class="loading-card">
            <p style="margin-bottom:12px;">当前工作台尚无项目，请新建空白项目或载入示范项目。</p>
            <button class="btn btn-dark" onclick="openNewProjectModal()">＋ 新建空白项目</button>
          </div>`;
        return;
      }

      // [LIFE-P1-4] Honor ?project=<id> URL deep-link directly without booting default demo first!
      const urlProjId = (() => {
        try {
          return (new URLSearchParams(window.location.search).get('project') || '').trim();
        } catch (_) {
          return '';
        }
      })();
      const savedId = localStorage.getItem(STORAGE_PROJ_KEY);
      const chosen = (urlProjId && STATE.projects.find((p) => p.id === urlProjId))
        || STATE.projects.find((p) => p.id === savedId)
        || STATE.projects.find((p) => p.is_demo)
        || STATE.projects[0];

      await selectProject(chosen.id, { silent: true });
    } catch (err) {
      $('editor-root').innerHTML = `<div class="loading-card">初始化失败：${escHtml(err.message)}</div>`;
      toast(`加载失败：${err.message}`, 4000);
    }
  }

  async function refreshProjectList() {
    try {
      const res = await apiFetch('api/projects');
      STATE.projects = (res && res.projects) || [];
      STATE.project = STATE.projects.find((p) => p.id === STATE.projectId) || STATE.project;
      renderProjectMenu();
    } catch (_) {}
  }

  async function flushPlateDirtyBeforeNav() {
    if (
      isPlateModeEnabled() &&
      window.PlateBlockBridge &&
      typeof window.PlateBlockBridge.flushAllDirty === 'function'
    ) {
      try {
        return await window.PlateBlockBridge.flushAllDirty();
      } catch (_) {
        return false;
      }
    }
    return true;
  }

  async function selectProject(projectId, opts = {}) {
    // [RACE-01] Flush any dirty Plate edits on the previous project before switching
    if (STATE.projectId && STATE.projectId !== projectId) {
      await flushPlateDirtyBeforeNav();
    }
    STATE.stage2Token = (STATE.stage2Token || 0) + 1;
    releaseBlockPresence(STATE.presenceProjectId, STATE.presenceBlockId);
    STATE.presenceLocks = {};
    STATE.failedSaves = new Map();
    renderSaveRetryBar();
    STATE.securityMode = 'cloud_sanitized';
    STATE.outboundAuditsCount = 0;
    STATE.recentOutboundAudits = [];
    STATE.pendingBlastRadius = null;
    STATE.normWatch = null;
    STATE.normWatchByCode = {};
    STATE.normWatchAlertOnly = false;
    STATE.requirements = [];
    STATE.unmappedNotes = [];
    STATE.roundtripState = null;
    STATE.excelIngestState = null;
    STATE.argumentSpine = null;
    STATE.argumentSpineTakeaways = {};
    STATE.reqFormOpen = false;
    STATE.unmappedFormOpen = false;
    syncSecurityModeUi();
    syncNormWatchAlertChip();
    STATE.projectId = projectId;
    STATE.project = STATE.projects.find((p) => p.id === projectId) || null;
    localStorage.setItem(STORAGE_PROJ_KEY, projectId);
    stopWavePolling();
    if (STATE.chatAbortController) {
      try { STATE.chatAbortController.abort(); } catch (_) {}
      STATE.chatAbortController = null;
    }
    STATE.isSendingChat = false;
    setChatStreamingUi(false);

    STATE.activeChapterId = null;
    STATE.activeBlockId = null;
    STATE.chapterOutlineOpen = {};
    STATE.chatMessages = [];
    renderChatStream();
    STATE.stdLens = 'all';
    STATE.stageFilter = 'all';
    STATE.webSearchBanner = null;
    STATE.lastCostYi = null;
    STATE.changedSlotKeys = new Set();
    STATE.standardTables = [];
    STATE.standardCharts = [];
    STATE.schemesData = null;
    STATE.schemeBuilderOpen = false;
    STATE.editingSchemeId = null;
    STATE.exportMode = 'clean';
    STATE.snapshots = [];
    STATE.snapshotDiffCache = {};
    STATE.confirmRestoreId = null;
    STATE.qualityMetrics = null;
    STATE.metamorphicResult = null;
    STATE.refPrecedence = null;
    STATE.refGraphData = null;
    STATE.refGraphChapterId = null;
    STATE.refGraphSelectedCode = null;
    STATE.exportSettings = null;
    STATE.provenance = null;
    STATE.provActiveCat = null;
    STATE.provHistoryStack = [];
    STATE.stdLensBlocks = null;
    STATE.scopeOptions = null;
    STATE.uploadDraft = null;
    STATE.mediaAssets = [];
    STATE.importedComments = loadCachedComments(projectId);

    const pname = STATE.project ? STATE.project.name : projectId;
    $('current-proj-name').textContent = pname;
    $('current-proj-name').title = pname;
    document.title = `1212zz-可研智写 · ${pname}`;
    renderProjectMenu();

    $('editor-root').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在加载「${escHtml(pname)}」...</div>`;

    await loadProjectWorkspace();
    fetchMediaAssets().catch(() => {});
    if (!opts.silent) toast(`已切换项目：${pname}`);
  }

  async function loadProjectWorkspace() {
    const myToken = (STATE.stage2Token = (STATE.stage2Token || 0) + 1);
    const myProjId = STATE.projectId;

    // [LIFE-P1-3] Stage 1: Critical-path 4 APIs ONLY so editor becomes interactive 60%+ faster!
    const stage1 = await Promise.allSettled([
      apiFetch(projApi('slots')),
      apiFetch(projApi('chapters')),
      apiFetch(projApi('files')),
      apiFetch(projApi('refs')),
    ]);
    if (myToken !== STATE.stage2Token || STATE.projectId !== myProjId) return;

    const v1 = (i) => (stage1[i].status === 'fulfilled' ? stage1[i].value : null);

    const slotsData = v1(0);
    if (slotsData) applySlotsPayload(slotsData);

    const chData = v1(1);
    STATE.chapters = (chData && chData.chapters) || [];

    const filesData = v1(2);
    applyFilesPayload(filesData);

    const refsData = v1(3);
    if (refsData) {
      STATE.refs = refsData.refs || [];
      STATE.refElapsedMs = refsData.elapsed_ms ?? null;
      indexRefs(STATE.refs);
    }

    // Choose initial chapter (prefer ch05 for Liangma-J demo, else first chapter)
    const defaultCh = STATE.chapters.find((c) => c.id === 'ch05' && STATE.project && STATE.project.is_demo)
      || STATE.chapters[0];
    if (defaultCh) {
      await loadChapter(defaultCh.id, { skipViewSwitch: true, skipFlush: true });
    } else {
      STATE.activeChapter = null;
      STATE.blocks = [];
      renderLeftRail();
      renderVitals();
      renderEditor();
    }
    // Render lightweight Stage 1 chrome (avoid redundant 2nd renderEditor!)
    renderLensBar();
    renderFactStrip();
    renderParamsTable();
    renderRefsList();
    renderCopilotQuickChips();
    syncDraftModeUi();
    syncRibbonLockButton();

    // [LIFE-P1-3] Stage 2: Deferred non-critical workspace hydration in 2 smooth background batches (+80ms)
    setTimeout(async () => {
      if (myToken !== STATE.stage2Token || STATE.projectId !== myProjId) return;
      const batchA = await Promise.allSettled([
        apiFetch(projApi('audit/lint')),
        apiFetch(projApi('audit/rubrics')),
        apiFetch(projApi('interfaces')),
        apiFetch(projApi('ai/chat')),
        apiFetch(projApi('charts')),
        apiFetch(projApi('refs/precedence')),
        apiFetch(projApi('settings/export')),
        apiFetch(projApi('security-mode')),
      ]);
      if (myToken !== STATE.stage2Token || STATE.projectId !== myProjId) return;
      const va = (i) => (batchA[i].status === 'fulfilled' ? batchA[i].value : null);

      const lintData = va(0);
      if (lintData) STATE.lint = lintData;
      const rubData = va(1);
      if (rubData) STATE.rubrics = rubData.rubrics || [];
      const ifaceData = va(2);
      if (ifaceData) STATE.interfaces = ifaceData.interfaces || [];
      const chatData = va(3);
      if (chatData && !STATE.chatMessages.length) STATE.chatMessages = chatData.messages || [];
      const chartsData = va(4);
      if (chartsData && Array.isArray(chartsData.charts)) {
        STATE.standardCharts = chartsData.charts;
        updateInlineChapterChartsStrip();
        if (STATE.view === 'params') renderStandardCharts();
      }
      const precData = va(5);
      if (precData) STATE.refPrecedence = precData;
      const expSetData = va(6);
      if (expSetData) {
        STATE.exportSettings = expSetData.settings || expSetData;
        if (STATE.exportSettings && (STATE.exportSettings.default_export_mode === 'review' || STATE.exportSettings.default_export_mode === 'clean')) {
          STATE.exportMode = STATE.exportSettings.default_export_mode;
        }
      }
      const secData = va(7);
      if (secData) {
        if (secData.security_mode && SECURITY_MODE_META[secData.security_mode]) STATE.securityMode = secData.security_mode;
        if (secData.system_floor && SECURITY_MODE_META[secData.system_floor]) STATE.systemSecurityFloor = secData.system_floor;
        STATE.outboundAuditsCount = Number(secData.audit_logs_count || 0);
        STATE.recentOutboundAudits = Array.isArray(secData.recent_audits) ? secData.recent_audits : [];
      }
      renderAuditPanel();
      renderChatStream();
      syncExportModeUi();
      syncSecurityModeUi();
      if (STATE.view === 'refs') renderRefsPrecedenceBar();

      const batchB = await Promise.allSettled([
        apiFetch(projApi('audit/blind-review')),
        apiFetch(projApi('ai/waves/status')),
        apiFetch(projApi('tables')),
        apiFetch(projApi('metrics/quality')),
        apiFetch(projApi('provenance')),
        apiFetch(projApi('scope-options')),
        apiFetch(projApi('schemes')),
        apiFetch(projApi('import-docx-comments')),
        fetchNormWatch(),
        apiFetch(projApi('requirements')).catch(() => null),
        apiFetch(projApi('unmapped-notes')).catch(() => null),
      ]);
      if (myToken !== STATE.stage2Token || STATE.projectId !== myProjId) return;
      const vb = (i) => (batchB[i].status === 'fulfilled' ? batchB[i].value : null);

      const blindData = vb(0);
      if (blindData) STATE.blindReview = blindData.review || null;
      const waveData = vb(1);
      if (waveData) {
        STATE.waveJob = waveData.job || null;
        if (STATE.waveJob && (STATE.waveJob.status === 'running' || STATE.waveJob.status === 'queued')) {
          startWavePolling();
        }
      }
      const tablesData = vb(2);
      if (tablesData && Array.isArray(tablesData.tables)) STATE.standardTables = tablesData.tables;
      const qualData = vb(3);
      if (qualData) STATE.qualityMetrics = qualData;
      const provData = vb(4);
      if (provData) STATE.provenance = provData;
      const scopeData = vb(5);
      if (scopeData) STATE.scopeOptions = scopeData;
      const schemesRes = vb(6);
      if (schemesRes) STATE.schemesData = schemesRes;
      const commentsRes = vb(7);
      if (commentsRes && Array.isArray(commentsRes.comments)) {
        STATE.importedComments = commentsRes.comments;
        saveCachedComments(myProjId, STATE.importedComments);
      }
      const reqRes = vb(9);
      if (reqRes && Array.isArray(reqRes.requirements)) {
        STATE.requirements = reqRes.requirements;
      }
      const unmappedRes = vb(10);
      if (unmappedRes && Array.isArray(unmappedRes.notes)) {
        STATE.unmappedNotes = unmappedRes.notes;
      }

      renderVitals();
      renderBlindReview();
      renderQualityMetrics();
      renderAuditPanel();
      updateProvenanceCounts();
      if (STATE.view === 'params') {
        renderStandardTables();
        renderSchemesView();
      }
      if (STATE.view === 'progress') renderProgressView();
      if (STATE.rightTab === 'inspector' && STATE.provActiveCat === 'other') renderOtherProvenance();
    }, 80);
  }

  function applySlotsPayload(data) {
    if (!data || typeof data !== 'object') return;
    if (Array.isArray(data.slots)) {
      STATE.slots = data.slots;
      STATE.slotMap = {};
      data.slots.forEach((s) => { STATE.slotMap[s.slot_key] = s; });
    }
    if (data.vitals) STATE.vitals = { ...STATE.vitals, ...data.vitals };
    if (Array.isArray(data.sensitivity)) STATE.sensitivity = data.sensitivity;
    if (isPlateModeEnabled()) {
      window.PlateBlockBridge.updateSlots(STATE.slotMap, Array.from(STATE.changedSlotKeys || []));
    }
  }

  function isPlateModeEnabled() {
    try {
      const sp = new URLSearchParams(window.location.search);
      if (sp.get('editor') === 'native') return false;
    } catch (_) {}
    return Boolean(
      window.PlateBlockBridge &&
      typeof window.PlateBlockBridge.isReady === 'function' &&
      window.PlateBlockBridge.isReady()
    );
  }

  function syncPlateChapter() {
    if (!isPlateModeEnabled()) return;
    const isEditorView = STATE.view === 'editor';
    const toolbarSlot = $('plate-fixed-toolbar-slot');
    const findSlot = $('plate-find-bar-slot');
    const showToolbar = isEditorView && STATE.plateToolbarOpen !== false;
    if (toolbarSlot) toolbarSlot.classList.toggle('plate-toolbar-hidden', !showToolbar);
    if (findSlot) findSlot.classList.toggle('plate-toolbar-hidden', !isEditorView);
    $('btn-ribbon-toggle')?.classList.toggle('active-toggle', showToolbar);
    // Keep legacy word-ribbon hidden while Plate fixed toolbar is active
    $('word-ribbon')?.classList.remove('open');

    const plateBlocks = (STATE.blocks || []).map((b) => {
      if (isInitialSkeletonBlock(b) && computePendingCounts().uploadedFilesCount > 0) {
        return { ...b, html_content: getDisplayBlockHtml(b) };
      }
      return b;
    });

    window.PlateBlockBridge.syncChapter({
      projectId: STATE.projectId || '',
      chapterId: STATE.activeChapterId || '',
      blocks: plateBlocks,
      slotMap: STATE.slotMap || {},
      changedSlotKeys: Array.from(STATE.changedSlotKeys || []),
      activeBlockId: STATE.activeBlockId || (STATE.blocks[0] && STATE.blocks[0].id) || null,
      callbacks: {
        projectId: STATE.projectId || '',
        onFocusBlock: (bid) => {
          setActiveBlock(bid);
        },
        onDirtyChange: (bid, isDirty) => {
          if (isDirty) {
            STATE.userEditedBlocks.add(bid);
            scheduleLocalBlockDraft(STATE.projectId, bid);
          } else {
            STATE.userEditedBlocks.delete(bid);
          }
        },
        onSaveBlock: async (bid, cleanHtml, meta) => {
          const targetProjectId = (meta && meta.projectId) || STATE.projectId;
          if (!targetProjectId) return false;
          const isCurrentProject = targetProjectId === STATE.projectId;
          const blk = isCurrentProject ? STATE.blocks.find((b) => b.id === bid) : null;
          if (blk && blk.is_collapsed) return true;
          const explicitLocked = (meta && typeof meta.locked === 'boolean')
            ? meta.locked
            : Boolean(blk && blk.locked);
          try {
            // [RACE-01 / RACE-02 / M1] Capture projectId, locked & base_version; never silently drop edits!
            const body = { html_content: cleanHtml, locked: explicitLocked };
            if (blk && typeof blk.version === 'number') body.base_version = blk.version;
            if (meta && Array.isArray(meta.slotKeys)) body.slot_keys = meta.slotKeys;
            if (meta && Array.isArray(meta.refIds)) body.ref_ids = meta.refIds;
            const res = await apiFetch(
              `api/projects/${encodeURIComponent(targetProjectId)}/blocks/${encodeURIComponent(bid)}`,
              { method: 'PATCH', body }
            );
            clearLocalBlockDraft(targetProjectId, bid);
            STATE.failedSaves.delete(bid);
            if (isCurrentProject) {
              STATE.dirtySnapshots[bid] = cleanHtml;
              STATE.userEditedBlocks.delete(bid);
              if (res && res.block && STATE.blocks.some((b) => b.id === res.block.id)) {
                replaceLocalBlock(res.block);
              }
              if (res && res.vitals) STATE.vitals = { ...STATE.vitals, ...res.vitals };
              renderSaveRetryBar();
              renderVitals();
              syncRibbonLockButton();
              fetchQualityMetrics(false);
              fetchProvenance();
            }
            toast('已实时保存正文编辑（点击 可锁定防 AI 覆盖）');
            return true;
          } catch (err) {
            saveLocalBlockDraft(targetProjectId, bid, cleanHtml, blk ? blk.version : null, blk ? blk.title : '');
            if (isVersionConflictError(err)) {
              STATE.failedSaves.delete(bid);
              renderSaveRetryBar();
              openConflictMergeModal({
                kind: 'block',
                projectId: targetProjectId,
                blockId: bid,
                blockTitle: (blk && blk.title) || '正文段落',
                myHtml: cleanHtml,
                locked: explicitLocked,
                payload: err.payload || {},
              });
              return false;
            }
            STATE.failedSaves.set(bid, {
              projectId: targetProjectId,
              cleanHtml,
              locked: explicitLocked,
              title: (blk && blk.title) || '正文段落',
              error: err && err.message,
              failedAt: Date.now(),
            });
            renderSaveRetryBar();
            toast(`保存段落失败（已暂存本地草稿，可点击顶部重试）：${err.message}`, 4000);
            return false;
          }
        },
        onAuthExpired: () => {
          handleAuthExpired();
        },
        onSlotClick: (slotKey, anchorElOrRect) => {
          if (slotKey) openSlotPopoverFromPlate(slotKey, anchorElOrRect);
        },
        onSlotDblClick: (slotKey, anchorElOrRect) => {
          if (slotKey) openSlotPopoverFromPlate(slotKey, anchorElOrRect);
        },
        onCiteClick: ({ refId, refCode, clauseNo, rawText }) => {
          const key = refId || refCode || rawText;
          if (key) inspectRef(key, { code: refCode || undefined, clause: clauseNo || undefined, rawText });
        },
        onSlashTrigger: (bid, rect) => {
          if (bid) STATE.activeBlockId = bid;
          openSlashMenuAtRect(rect || { left: 360, top: 180, bottom: 204, width: 40 });
        },
        onOpenSlotPicker: (bid, anchorEl) => {
          if (bid) STATE.activeBlockId = bid;
          openSlotPickerPopover({ currentTarget: anchorEl || $('btn-plate-insert-slot'), stopPropagation: () => {} });
        },
        onOpenQuickRef: (bid) => {
          if (bid) STATE.activeBlockId = bid;
          openQuickRefModal();
        },
        onToggleBlockLock: (bid) => {
          if (bid) toggleBlockLock(bid);
        },
        onAskCopilot: (selTxt, bid) => {
          if (bid) STATE.activeBlockId = bid;
          if (selTxt) sendQuick(`请结合现行规范与项目参数核对这段表述是否准确：「${String(selTxt).slice(0, 120)}」`);
        },
        onNotify: (msg, ms) => {
          toast(msg, ms || 3200);
        },
        onAttachLockedSuggestion: async (bid) => {
          STATE.revisionMode = true;
          $('btn-rev-mode')?.classList.add('active');
          await loadChapter(STATE.activeChapterId, { skipViewSwitch: true });
          if (bid) await jumpToPatchCard(STATE.activeChapterId, bid);
        },
      },
    });
  }

  async function fetchSlots() {
    if (!STATE.projectId) return null;
    try {
      const res = await apiFetch(projApi('slots'));
      if (res) applySlotsPayload(res);
      return res;
    } catch (_) {
      return null;
    }
  }

  async function fetchImportedComments() {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('import-docx-comments'));
      if (res && Array.isArray(res.comments)) {
        STATE.importedComments = res.comments;
        saveCachedComments(STATE.projectId, STATE.importedComments);
        renderDocxCommentsList();
      }
    } catch (_) {}
  }

  function applyFilesPayload(data) {
    if (!data) {
      STATE.files = [];
      STATE.fileGroups = [];
      return;
    }
    STATE.files = data.files || [];
    if (Array.isArray(data.groups) && data.groups.length) {
      STATE.fileGroups = data.groups;
    } else {
      const grouped = {};
      STATE.files.forEach((f) => {
        const cat = f.folder_cat || '未分类提资';
        if (!grouped[cat]) grouped[cat] = [];
        grouped[cat].push(f);
      });
      STATE.fileGroups = Object.keys(grouped).map((folder) => ({ folder, files: grouped[folder] }));
    }
    STATE.fileGroups.forEach((g) => {
      if (typeof STATE.folderOpen[g.folder] === 'undefined') {
        STATE.folderOpen[g.folder] = !String(g.folder).includes('历史');
      }
    });
  }

  function indexRefs(list) {
    (list || []).forEach((r) => {
      if (r.id) STATE.allRefsMap[r.id] = r;
      if (r.code) STATE.allRefsMap[r.code] = r;
    });
  }

  async function loadChapter(chapterId, opts = {}) {
    if (!chapterId) return;
    // [RACE-01] Flush any unsaved Plate edits BEFORE switching/reloading chapters!
    if (!opts.skipFlush && STATE.activeChapterId) {
      await flushPlateDirtyBeforeNav();
    }
    const prevChapterId = STATE.activeChapterId;
    const isChapterChange = Boolean(prevChapterId && prevChapterId !== chapterId);
    if (isChapterChange) {
      releaseBlockPresence(STATE.presenceProjectId, STATE.presenceBlockId);
      STATE.activeBlockId = null;
      if (STATE.chapterOutlineOpen[chapterId] === false) {
        delete STATE.chapterOutlineOpen[chapterId];
      }
    }
    STATE.activeChapterId = chapterId;
    if (!opts.skipViewSwitch && STATE.view !== 'editor') {
      switchView('editor', { skipReload: true });
    }
    try {
      const data = await apiFetch(projApi(`chapters/${encodeURIComponent(chapterId)}`));
      STATE.activeChapter = data.chapter || STATE.chapters.find((c) => c.id === chapterId) || { id: chapterId, title: chapterId };
      STATE.blocks = data.blocks || [];
      syncActiveChapterSectionsCache();
      if (data.vitals) STATE.vitals = { ...STATE.vitals, ...data.vitals };
      if (Array.isArray(data.interfaces)) {
        // Merge chapter interfaces into global if global empty
        if (!STATE.interfaces.length && data.interfaces.length) STATE.interfaces = data.interfaces;
      }
      STATE.dirtySnapshots = {};
      STATE.userEditedBlocks = new Set();
      STATE.blocks.forEach((b) => { STATE.dirtySnapshots[b.id] = b.html_content || ''; });
      if (opts.targetBlockId && STATE.blocks.some((b) => b.id === opts.targetBlockId)) {
        STATE.activeBlockId = opts.targetBlockId;
      } else if (!STATE.blocks.some((b) => b.id === STATE.activeBlockId)) {
        STATE.activeBlockId = STATE.blocks[0] ? STATE.blocks[0].id : null;
      }
      renderLeftRail();
      renderVitals();
      renderEditor();
      if (isChapterChange && !opts.targetBlockId) {
        const scroller = $('view-editor');
        if (scroller) scroller.scrollTop = 0;
      }
      applyPresenceLocksList(Array.isArray(data.active_locks) ? data.active_locks : []);
      updateContextPill();
      if (isChapterChange && STATE.chatMessages.some((m) => m.role === 'user' || m.role === 'assistant')) {
        const chNum = STATE.activeChapter && STATE.activeChapter.num ? `第${STATE.activeChapter.num}章 ` : '';
        const chTitle = (STATE.activeChapter && STATE.activeChapter.title) || chapterId;
        const dividerLabel = `已切换至 ${chNum}${chTitle}`;
        const lastMsg = STATE.chatMessages[STATE.chatMessages.length - 1];
        if (lastMsg && lastMsg.role === 'divider') {
          lastMsg.chapter_id = chapterId;
          lastMsg.label = dividerLabel;
        } else {
          STATE.chatMessages.push({
            role: 'divider',
            chapter_id: chapterId,
            label: dividerLabel,
          });
        }
        renderChatStream();
      }
      if (!STATE.refGraphChapterId || STATE.view !== 'refs') {
        STATE.refGraphChapterId = chapterId;
      }
      if (STATE.view === 'refs') {
        renderRefsPrecedenceBar();
        fetchRefsGraphPreview();
      }
    } catch (err) {
      toast(`加载章节失败：${err.message}`, 3500);
    }
  }

  async function refreshChaptersSummary() {
    try {
      const res = await apiFetch(projApi('chapters'));
      STATE.chapters = (res && res.chapters) || [];
      renderLeftRail();
      if (STATE.view === 'progress') renderProgressView();
    } catch (_) {}
  }

  async function refreshFilesAndDiffs() {
    try {
      const res = await apiFetch(projApi('files'));
      applyFilesPayload(res);
      renderLeftRail();
      renderVitals();
    } catch (_) {}
  }

  async function refreshInterfaces() {
    try {
      const res = await apiFetch(projApi('interfaces'));
      STATE.interfaces = (res && res.interfaces) || [];
      renderAuditPanel();
      renderEditor();
    } catch (_) {}
  }

  function renderAllViews() {
    renderVitals();
    renderLeftRail();
    renderLensBar();
    renderFactStrip();
    renderEditor();
    renderParamsTable();
    renderStandardCharts();
    renderStandardTables();
    renderSchemesView();
    renderRefsPacksBar();
    renderRefsPrecedenceBar();
    renderRefsGraphPreview();
    renderRefsList();
    renderProgressView();
    renderCopilotQuickChips();
    renderChatStream();
    renderAuditPanel();
    renderDocxCommentsList();
    renderMetamorphicResult();
    renderQualityMetrics();
    renderBlindReview();
    updateProvenanceCounts();
    syncExportModeUi();
    syncDraftModeUi();
    syncRibbonLockButton();
    updateContextPill();
  }

  /* ==================== TOP BAR & PROJECT SWITCHER ==================== */

  function getPackMeta(packId) {
    const pid = String(packId || 'edu-school');
    const found = (STATE.packs || []).find((x) => x.pack_id === pid || x.id === pid);
    const isHosp = pid.includes('hospital') || pid.includes('med');
    const isPark = pid.includes('industrial') || pid.includes('park');
    const isResearch = pid.includes('research') || pid.includes('lab');
    const icon = '';
    const fallbackShort = isResearch ? '高校科研' : (isPark ? '产业园' : (isHosp ? '医院' : '学校'));
    return {
      packId: pid,
      icon,
      shortLabel: (found && found.short_label) || fallbackShort,
      displayName: (found && found.display_name)
        || (isResearch ? '高校教学科研用房新建项目可研' : (isPark ? '产业园区及标准厂房基础设施可研' : (isHosp ? '综合医院及医疗卫生建筑可研' : '中小学/高校教育建筑可研'))),
      primarySlot: (found && found.vitals_primary_slot) || (isResearch ? 'researcher_count' : (isPark ? 'site_area_mu' : (isHosp ? 'bed_count' : 'class_count'))),
      primaryUnit: (found && found.vitals_primary_unit) || (isResearch ? '人' : (isPark ? '亩' : (isHosp ? '床' : '班'))),
      standardsCount: found && found.standards_count,
      rubricsCount: found && found.rubrics_count,
    };
  }

  function armOrExecuteDelete(key, label, onConfirm, rerender) {
    if (STATE.confirmDeleteKey === key) {
      STATE.confirmDeleteKey = null;
      clearTimeout(STATE.confirmDeleteTimer);
      STATE.confirmDeleteTimer = null;
      onConfirm();
      return;
    }
    STATE.confirmDeleteKey = key;
    clearTimeout(STATE.confirmDeleteTimer);
    STATE.confirmDeleteTimer = setTimeout(() => {
      if (STATE.confirmDeleteKey === key) {
        STATE.confirmDeleteKey = null;
        if (typeof rerender === 'function') rerender();
      }
    }, 4200);
    if (typeof rerender === 'function') rerender();
    toast(`再次点击「确认删?」即可永久删除「${label}」`, 3200);
  }

  function renderProjectMenu() {
    const listEl = $('proj-menu-list');
    if (!listEl) return;
    if (!STATE.projects.length) {
      listEl.innerHTML = `<div class="empty-hint" style="padding:10px;">暂无项目</div>`;
      return;
    }
    listEl.innerHTML = STATE.projects.map((p) => {
      const active = p.id === STATE.projectId;
      const stats = p.stats || {};
      const pend = (stats.pending_blocks || 0) + (stats.pending_diffs || 0);
      const pm = getPackMeta(p.pack_id);
      const delKey = `proj:${p.id}`;
      const isArmed = STATE.confirmDeleteKey === delKey;
      const canDelete = !p.is_demo && STATE.projects.length > 1;
      return `
        <div class="proj-menu-row">
          <button class="proj-menu-item ${active ? 'active' : ''}" onclick="closeProjectMenu();selectProject('${escAttr(p.id)}')">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;display:inline-flex;align-items:center;gap:6px;">
              ${active ? statusDot('ready') : ''}<span style="overflow:hidden;text-overflow:ellipsis;">${escHtml(p.name)}</span>
            </span>
            <span style="display:inline-flex;gap:4px;flex-shrink:0;">
              ${p.is_demo ? '<span class="pill ok">示范</span>' : `<span class="pill neutral">${escHtml(pm.shortLabel)}</span>`}
              ${pend > 0 ? `<span class="pill warn">${pend}待办</span>` : '<span class="pill green">就绪</span>'}
            </span>
          </button>
          ${canDelete ? `<button class="proj-del-btn ${isArmed ? 'btn-del-confirm' : ''}" onclick="deleteProjectItem('${escAttr(p.id)}','${escJsArg(p.name)}',event)" title="删除此项目">${isArmed ? '确认删?' : uiIco('trash', 'ui-ico-xs')}</button>` : ''}
        </div>`;
    }).join('');
  }

  function deleteProjectItem(projId, projName, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    armOrExecuteDelete(`proj:${projId}`, projName || projId, async () => {
      try {
        await apiFetch(`api/projects/${encodeURIComponent(projId)}`, { method: 'DELETE' });
        toast(`已删除项目「${projName || projId}」`);
        await refreshProjectList();
        if (STATE.projectId === projId) {
          const next = STATE.projects[0];
          if (next) await selectProject(next.id, { silent: true });
        }
      } catch (err) {
        toast(`删除项目失败：${err.message}`, 3500);
      }
    }, renderProjectMenu);
  }

  function toggleProjectMenu(ev) {
    ev.stopPropagation();
    closeExportMenu();
    closeMoreActionsMenu();
    $('proj-menu').classList.toggle('open');
  }

  function closeProjectMenu() {
    $('proj-menu')?.classList.remove('open');
  }

  function toggleExportMenu(ev) {
    ev.stopPropagation();
    closeProjectMenu();
    closeMoreActionsMenu();
    $('export-menu')?.classList.toggle('open');
  }

  function closeExportMenu() {
    $('export-menu')?.classList.remove('open');
  }

  function setExportMode(mode, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    STATE.exportMode = mode === 'review' ? 'review' : 'clean';
    syncExportModeUi();
    const sel = $('exp-set-default-mode');
    if (sel) sel.value = STATE.exportMode;
    $('expmode-modal-clean')?.classList.toggle('active', STATE.exportMode === 'clean');
    $('expmode-modal-review')?.classList.toggle('active', STATE.exportMode === 'review');
    toast(STATE.exportMode === 'review'
      ? '已切换为「内部校审版」（保留留白高亮 + 附《三级校审质量追溯表》）'
      : '已切换为「送审清洁版」（隐藏内部留白标记 + 含图表目录）', 2400);
  }

  function syncExportModeUi() {
    const isReview = STATE.exportMode === 'review';
    $('expmode-menu-clean')?.classList.toggle('active', !isReview);
    $('expmode-menu-review')?.classList.toggle('active', isReview);
    const hint = $('export-mode-hint');
    if (hint) {
      hint.textContent = isReview
        ? '内部校审版：保留留白高亮，末尾附《编制与三级校审质量追溯表》'
        : '送审清洁版：含图表目录，自动隐藏内部留白标记';
    }
    const docxTitle = $('export-docx-menu-title');
    if (docxTitle) {
      docxTitle.textContent = isReview
        ? '报批 Word 详稿 · 内部校审版 (.docx)'
        : '报批 Word 详稿 · 送审清洁版 (.docx)';
    }
  }

  function buildLocalExportReadinessFallback() {
    const counts = computePendingCounts();
    const undrafted = (STATE.chapters || [])
      .filter((c) => {
        const total = Number(c.total_blocks || 0);
        const ready = Number(c.ready_blocks || 0);
        const pend = Number(c.pending_blocks || 0);
        return total === 0 || (ready === 0 && pend > 0);
      })
      .map((c) => ({
        chapter_id: c.id,
        title: c.num ? `第${c.num}章 ${c.title || c.id}` : (c.title || c.id),
      }));
    const invalidatedClaims = (STATE.blocks || [])
      .filter((b) => b && b.claim_status === 'claim_invalidated')
      .map((b) => ({
        block_id: b.id,
        chapter_id: b.chapter_id || STATE.activeChapterId || '',
        title: b.title || resolveFriendlyBlockLabel(b),
        assertions: Array.isArray(b.invalidated_assertions) ? b.invalidated_assertions : [],
      }));
    const openLintErrors = ((STATE.lint && STATE.lint.findings) || [])
      .filter((f) => f.status !== 'fixed' && String(f.severity || 'error').toLowerCase() === 'error').length;
    const pendingInterfaces = Number(counts.pendingInterfaces || 0);
    const pendingDiffs = Number(counts.pendingDiffs || 0);
    const missingSlots = Array.isArray(counts.missingSlots) ? counts.missingSlots.length : 0;
    const openBlockerReqs = 0;
    const blockerCount = invalidatedClaims.length + openBlockerReqs + undrafted.length + openLintErrors + pendingInterfaces + pendingDiffs + missingSlots;
    return {
      ready: blockerCount === 0,
      invalidated_claims: invalidatedClaims,
      open_blocker_requirements: openBlockerReqs,
      undrafted_chapters: undrafted,
      open_lint_errors: openLintErrors,
      pending_interfaces: pendingInterfaces,
      pending_diffs: pendingDiffs,
      missing_slots: missingSlots,
      blocker_count: blockerCount,
      _source: 'local',
    };
  }

  function normalizeExportReadiness(res) {
    if (!res || typeof res !== 'object') return buildLocalExportReadinessFallback();
    const invalidatedClaims = Array.isArray(res.invalidated_claims) ? res.invalidated_claims : [];
    const openBlockerReqs = Math.max(0, Number(res.open_blocker_requirements || 0));
    const undrafted = Array.isArray(res.undrafted_chapters) ? res.undrafted_chapters : [];
    const openLintErrors = Math.max(0, Number(res.open_lint_errors || 0));
    const pendingInterfaces = Math.max(0, Number(res.pending_interfaces || 0));
    const pendingDiffs = Math.max(0, Number(res.pending_diffs || 0));
    const missingSlots = Math.max(0, Number(res.missing_slots || 0));
    const sum = invalidatedClaims.length + openBlockerReqs + undrafted.length + openLintErrors + pendingInterfaces + pendingDiffs + missingSlots;
    const rawBlocker = Number(res.blocker_count);
    const blockerCount = Number.isFinite(rawBlocker) ? Math.max(rawBlocker, sum) : sum;
    return {
      ready: Boolean(res.ready) && blockerCount === 0,
      invalidated_claims: invalidatedClaims,
      open_blocker_requirements: openBlockerReqs,
      undrafted_chapters: undrafted,
      open_lint_errors: openLintErrors,
      pending_interfaces: pendingInterfaces,
      pending_diffs: pendingDiffs,
      missing_slots: missingSlots,
      blocker_count: blockerCount,
      _source: 'api',
    };
  }

  async function fetchExportReadiness() {
    if (!STATE.projectId) return buildLocalExportReadinessFallback();
    try {
      const res = await apiFetch(projApi('export-readiness'));
      return normalizeExportReadiness(res);
    } catch (_) {
      return buildLocalExportReadinessFallback();
    }
  }

  function formatChapterLabelForGate(chObj) {
    if (!chObj) return '';
    const cid = String(chObj.chapter_id || chObj.id || '').trim();
    const rawTitle = String(chObj.title || '').trim();
    const localCh = (STATE.chapters || []).find((c) => c.id === cid);
    if (rawTitle && /^第\d+章/.test(rawTitle)) return rawTitle;
    if (localCh && localCh.num) {
      return `第${localCh.num}章 ${rawTitle || localCh.title || cid}`;
    }
    return rawTitle || cid;
  }

  function openExportReadinessGateModal(kind, readiness) {
    const r = readiness || buildLocalExportReadinessFallback();
    STATE.pendingExportGate = { kind, readiness: r };
    const isZip = kind === 'zip';
    const deliverableLabel = isZip ? '完整报批归档包 (.zip)' : '报批 Word 详稿 · 送审清洁版 (.docx)';
    const invalidatedClaims = Array.isArray(r.invalidated_claims) ? r.invalidated_claims : [];
    const openBlockerReqs = Math.max(0, Number(r.open_blocker_requirements || 0));
    const undrafted = Array.isArray(r.undrafted_chapters) ? r.undrafted_chapters : [];
    const firstUndraftedId = undrafted[0] ? String(undrafted[0].chapter_id || undrafted[0].id || '') : '';

    const items = [];
    if (invalidatedClaims.length > 0) {
      const firstInv = invalidatedClaims[0] || {};
      const firstInvCid = String(firstInv.chapter_id || STATE.activeChapterId || '');
      const firstInvBid = String(firstInv.block_id || firstInv.id || '');
      const invChips = invalidatedClaims.map((ic) => {
        const cid = String(ic.chapter_id || STATE.activeChapterId || '');
        const bid = String(ic.block_id || ic.id || '');
        const lbl = resolveFriendlyBlockLabel(ic);
        return `<button type="button" class="exp-gate-ch-chip" onclick="closeModal();jumpToBlock('${escJsArg(cid)}','${escJsArg(bid)}')">${escHtml(lbl)} →</button>`;
      }).join('');
      items.push(`
        <div class="exp-gate-item is-err" id="exp-gate-invalidated-claims">
          <div class="exp-gate-item-head">
            <div class="exp-gate-item-title">
              <strong>定性论证已失效（上游指标 / 强条翻红）</strong>
              <span class="pill err">${invalidatedClaims.length} 段待重审</span>
            </div>
            <button type="button" class="btn btn-xs btn-terra" id="btn-gate-fix-invalidated" onclick="goFixExportBlocker('invalidated','${escJsArg(firstInvCid)}','${escJsArg(firstInvBid)}')">去重审失效段 →</button>
          </div>
          <div class="exp-gate-item-desc">上游工程参数变更导致所依赖强条翻红，以下段落原有定性合规结论已失效，请逐段点击「AI 按新口径重审」后再导出正式送审稿：</div>
          <div class="exp-gate-ch-list">${invChips}</div>
        </div>`);
    }

    if (openBlockerReqs > 0) {
      items.push(`
        <div class="exp-gate-item is-err" id="exp-gate-blocker-reqs">
          <div class="exp-gate-item-head">
            <div class="exp-gate-item-title">
              <strong>高优定性评审意见未核销</strong>
              <span class="pill err">${openBlockerReqs} 项阻断</span>
            </div>
            <button type="button" class="btn btn-xs btn-terra" id="btn-gate-fix-reqs" onclick="goFixExportBlocker('requirements')">去审校台核销 →</button>
          </div>
          <div class="exp-gate-item-desc">存在标记为阻断级的专家/甲方定性评审意见尚未回应核销，请先在审校台「定性意见与批注台账」闭环处理。</div>
        </div>`);
    }

    if (undrafted.length > 0) {
      const chChips = undrafted.map((ch) => {
        const cid = String(ch.chapter_id || ch.id || '');
        const lbl = formatChapterLabelForGate(ch);
        return `<button type="button" class="exp-gate-ch-chip" onclick="closeModal();loadChapter('${escJsArg(cid)}')">${escHtml(lbl)} →</button>`;
      }).join('');
      items.push(`
        <div class="exp-gate-item">
          <div class="exp-gate-item-head">
            <div class="exp-gate-item-title">
              <strong>未完成写稿章节</strong>
              <span class="pill warn">${undrafted.length} 章待写</span>
            </div>
            <div class="exp-gate-item-actions">
              ${firstUndraftedId ? `<button type="button" class="btn btn-xs btn-slate" id="btn-gate-fix-chapters" onclick="goFixExportBlocker('chapters','${escJsArg(firstUndraftedId)}')">去补写章节 →</button>` : ''}
              <button type="button" class="btn btn-xs" onclick="goFixExportBlocker('progress')">批量生成</button>
            </div>
          </div>
          <div class="exp-gate-item-desc">以下章节仍处于未成稿骨架态，建议先由 AI 生成并审校后再导出正式送审稿：</div>
          <div class="exp-gate-ch-list">${chChips}</div>
        </div>`);
    }

    if (r.open_lint_errors > 0) {
      items.push(`
        <div class="exp-gate-item is-err">
          <div class="exp-gate-item-head">
            <div class="exp-gate-item-title">
              <strong>V1–V11 合规硬伤未清零</strong>
              <span class="pill err">${r.open_lint_errors} 处硬伤</span>
            </div>
            <button type="button" class="btn btn-xs btn-terra" id="btn-gate-fix-lint" onclick="goFixExportBlocker('lint')">去审校台修复 →</button>
          </div>
          <div class="exp-gate-item-desc">检测到废止规范、口径冲突、串行业脏词或缺失占位等报批硬伤，建议先在统一审校台一键清零。</div>
        </div>`);
    }

    if (r.pending_interfaces > 0) {
      items.push(`
        <div class="exp-gate-item">
          <div class="exp-gate-item-head">
            <div class="exp-gate-item-title">
              <strong>跨专业接口条件单待签认</strong>
              <span class="pill warn">${r.pending_interfaces} 项待签认</span>
            </div>
            <button type="button" class="btn btn-xs btn-terra" id="btn-gate-fix-interfaces" onclick="goFixExportBlocker('interfaces')">去审校台签认 →</button>
          </div>
          <div class="exp-gate-item-desc">存在上下游专业参数变更尚未复核签认，可能引起机电/建筑/造价章节口径不一致。</div>
        </div>`);
    }

    if (r.pending_diffs > 0) {
      items.push(`
        <div class="exp-gate-item is-err">
          <div class="exp-gate-item-head">
            <div class="exp-gate-item-title">
              <strong>提资文件差异未裁决</strong>
              <span class="pill err">${r.pending_diffs} 处待裁决</span>
            </div>
            <button type="button" class="btn btn-xs btn-terra" id="btn-gate-fix-diffs" onclick="goFixExportBlocker('diffs')">去裁决差异 →</button>
          </div>
          <div class="exp-gate-item-desc">已上传提资文件检出新旧指标冲突尚未人工裁决，当前导出版本可能未纳入最新正式批复口径。</div>
        </div>`);
    }

    if (r.missing_slots > 0) {
      items.push(`
        <div class="exp-gate-item">
          <div class="exp-gate-item-head">
            <div class="exp-gate-item-title">
              <strong>关键工程与投资参数缺失</strong>
              <span class="pill warn">${r.missing_slots} 项缺失</span>
            </div>
            <button type="button" class="btn btn-xs btn-slate" id="btn-gate-fix-slots" onclick="goFixExportBlocker('slots')">去补齐参数 →</button>
          </div>
          <div class="exp-gate-item-desc">部分核心工程指标尚未填报，正文中对应位置及报批附表将显示「待补充」。</div>
        </div>`);
    }

    const okSummary = [
      invalidatedClaims.length === 0 ? '全部定性论断有效' : '',
      undrafted.length === 0 ? '全部章节已成稿' : '',
      r.open_lint_errors === 0 ? 'V1–V11 硬伤清零' : '',
      r.pending_interfaces === 0 ? '接口已签认' : '',
      r.pending_diffs === 0 ? '差异已裁决' : '',
      r.missing_slots === 0 ? '核心参数齐备' : '',
    ].filter(Boolean);

    $('modal-title').textContent = `交付前质量体检门禁（检出 ${r.blocker_count} 项待完善）`;
    $('modal-body').innerHTML = `
      <div class="exp-gate-banner" id="export-readiness-gate-banner">
        <div><strong>即将导出：${escHtml(deliverableLabel)}</strong></div>
        <div style="margin-top:4px;">系统检出 <strong>${r.blocker_count}</strong> 项交付前未完成项。为防止半成品误送审，请先按下方清单逐项修复，或确认后仅导出当前阶段预览稿。</div>
      </div>
      ${okSummary.length ? `
        <div class="exp-gate-ok-strip">
          ${okSummary.map((txt) => `<span class="pill green">✓ ${escHtml(txt)}</span>`).join('')}
        </div>` : ''}
      <div class="exp-gate-list" id="export-readiness-gate-list">
        ${items.join('')}
      </div>
      <label class="exp-gate-ack-box" for="exp-gate-ack-chk">
        <input type="checkbox" id="exp-gate-ack-chk" onchange="toggleExportGateProceedBtn(this.checked)" />
        <span>我已知晓尚有未完成项，仍需导出当前阶段预览稿（系统操作提示已自动过滤）</span>
      </label>`;

    $('modal-foot').innerHTML = `
      <button type="button" class="btn btn-dark" onclick="closeModal()">返回继续完善</button>
      ${!isZip ? `<button type="button" class="btn" id="btn-exp-gate-review" onclick="exportAsReviewFromGate()">改导内部校审版</button>` : ''}
      <button type="button" class="btn btn-terra" id="btn-exp-gate-proceed" disabled onclick="proceedExportFromGate()">仍要导出预览稿</button>`;
    openModal({ wide: true });
  }

  function toggleExportGateProceedBtn(checked) {
    const btn = $('btn-exp-gate-proceed');
    if (btn) btn.disabled = !checked;
  }

  function proceedExportFromGate() {
    const chk = $('exp-gate-ack-chk');
    if (!chk || !chk.checked) {
      toast('请先勾选确认框后再导出当前阶段预览稿');
      return;
    }
    const kind = (STATE.pendingExportGate && STATE.pendingExportGate.kind) || 'docx';
    STATE.pendingExportGate = null;
    closeModal();
    exportDeliverable(kind, { bypassGate: true });
  }

  function exportAsReviewFromGate() {
    STATE.pendingExportGate = null;
    closeModal();
    setExportMode('review');
    exportDeliverable('docx', { bypassGate: true });
  }

  function goFixExportBlocker(target, extraId = '', extraBlockId = '') {
    STATE.pendingExportGate = null;
    closeModal();
    if (target === 'invalidated') {
      if (extraId && extraBlockId) jumpToBlock(extraId, extraBlockId);
      else jumpToNextPending();
    } else if (target === 'requirements') {
      switchRightTab('audit');
      setTimeout(() => scrollToAuditCard('audit-comments-card', 'comments'), 60);
    } else if (target === 'chapters') {
      if (extraId) loadChapter(extraId);
      else switchView('progress');
    } else if (target === 'progress') {
      switchView('progress');
    } else if (target === 'lint') {
      switchRightTab('audit');
      setTimeout(() => scrollToAuditCard('audit-lint-card', 'lint'), 60);
    } else if (target === 'interfaces') {
      switchRightTab('audit');
      setTimeout(() => scrollToAuditCard('audit-interfaces-card', 'interfaces'), 60);
    } else if (target === 'diffs') {
      openNextPendingDiff();
    } else if (target === 'slots') {
      openPreWriteChecklistModal({ clearContinuation: true });
    }
  }

  async function exportDeliverable(kind, opts = {}) {
    closeExportMenu();
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    if (STATE.isExporting) {
      toast('正在生成交付件，请稍候...');
      return;
    }
    const expMode = STATE.exportMode === 'review' ? 'review' : 'clean';
    const requiresCleanGate = !opts.bypassGate && (kind === 'zip' || (kind === 'docx' && expMode === 'clean'));
    if (requiresCleanGate) {
      const topBtn = $('btn-export-word');
      const prevTopHtml = topBtn ? topBtn.innerHTML : '';
      if (topBtn) { topBtn.disabled = true; topBtn.innerHTML = '<span class="spinner"></span> 体检中...'; }
      let readiness = null;
      try {
        readiness = await fetchExportReadiness();
      } finally {
        if (topBtn) { topBtn.disabled = false; if (prevTopHtml) topBtn.innerHTML = prevTopHtml; }
      }
      if (readiness && !readiness.ready) {
        openExportReadinessGateModal(kind, readiness);
        return;
      }
    }

    const pname = STATE.project ? STATE.project.name : '可研报告';
    const modeSuffix = expMode === 'review' ? '内部校审版' : '送审清洁版';
    const specs = {
      docx: {
        path: projApi(`export/docx?mode=${encodeURIComponent(expMode)}`),
        filename: `${pname}_可研报批详稿_${modeSuffix}.docx`,
        loading: `正在生成 Word 详稿（${modeSuffix} · 含图表目录与 3 幅高清图表）...`,
      },
      xlsx: {
        path: projApi('export/xlsx'),
        filename: `${pname}_投资估算与财务评价底稿_公式版.xlsx`,
        loading: '正在生成真公式财务与工程底稿 (.xlsx)...',
      },
      zip: {
        path: projApi(`export/archive-zip?mode=${encodeURIComponent(expMode)}`),
        filename: `${pname}_一键报批归档包_${modeSuffix}.zip`,
        loading: `正在打包一键报批归档包（${modeSuffix} · Word + Excel + 提资单 + 简报 + 原图）...`,
      },
      'data-request': {
        path: projApi('export/data-request?format=docx'),
        filename: `${pname}_客户补充提资单.docx`,
        loading: '正在生成客户补充提资单 (.docx)...',
      },
      'review-brief': {
        path: projApi('export/review-brief?format=md'),
        filename: `${pname}_风险分级审校简报.md`,
        loading: '正在生成风险分级审校简报 (.md)...',
      },
    };
    const spec = specs[kind];
    if (!spec) return;

    STATE.isExporting = true;
    const topBtn = $('btn-export-word');
    const xlsxBtn = $('btn-export-xlsx-inline');
    const prevTopHtml = topBtn ? topBtn.innerHTML : '';
    const prevXlsxText = xlsxBtn ? xlsxBtn.textContent : '';
    if (topBtn) { topBtn.disabled = true; topBtn.innerHTML = '<span class="spinner"></span> 导出中...'; }
    if (kind === 'xlsx' && xlsxBtn) { xlsxBtn.disabled = true; xlsxBtn.innerHTML = '<span class="spinner"></span> 生成中...'; }

    try {
      await downloadBinary(spec.path, spec.filename, spec.loading);
    } finally {
      STATE.isExporting = false;
      if (topBtn) { topBtn.disabled = false; if (prevTopHtml) topBtn.innerHTML = prevTopHtml; }
      if (xlsxBtn) { xlsxBtn.disabled = false; if (prevXlsxText) xlsxBtn.textContent = prevXlsxText; }
    }
  }

  async function openNewProjectModal() {
    try {
      const res = await apiFetch('api/packs');
      const discovered = Array.isArray(res) ? res : ((res && Array.isArray(res.packs)) ? res.packs : []);
      if (discovered.length) STATE.packs = discovered;
    } catch (_) {}
    const packs = STATE.packs.length ? STATE.packs : [
      { pack_id: 'edu-school', display_name: '中小学/高校教育建筑可研', outline_standard: '发改投资规〔2023〕304号' },
      { pack_id: 'hospital', display_name: '综合医院及医疗卫生建筑可研', outline_standard: '发改投资规〔2023〕304号' },
      { pack_id: 'industrial-park', display_name: '产业园区及标准厂房基础设施可研', outline_standard: '发改投资规〔2023〕304号' },
    ];
    const packOptions = buildNewProjectPackOptionsHtml(packs, packs[0] ? (packs[0].pack_id || packs[0].id) : 'edu-school');

    $('modal-title').textContent = '＋ 新建多行业可研项目';
    $('modal-body').innerHTML = `
      <div class="form-field">
        <div class="new-proj-pack-head">
          <label for="new-proj-pack">行业知识包（决定 304 章节约束、规范库、计算模型与断言规则）</label>
          <button type="button" class="btn btn-xs" id="btn-reload-packs" onclick="reloadPacksInNewProjectModal()" title="热扫描最新投放的垂类行业包（零重启发现）">↻ 刷新行业包</button>
        </div>
        <select id="new-proj-pack" onchange="handleNewProjPackChange(this.value)">
          ${packOptions}
        </select>
      </div>
      <div class="form-field">
        <label>项目名称 *</label>
        <input id="new-proj-name" placeholder="例如：海淀区中关村新建九年一贯制学校项目" />
      </div>
      <div class="form-field">
        <label>建设地点</label>
        <input id="new-proj-location" value="" placeholder="如：北京市丰台区 / 上海市浦东新区" />
      </div>
      <div class="new-proj-modes-grid">
        <div class="form-field">
          <label>建设性质</label>
          <input type="hidden" id="new-proj-construction-mode" value="new" />
          <div class="mode-pill-group" role="radiogroup" aria-label="建设性质">
            <button type="button" class="mode-pill-btn active" data-mode-group="construction" data-mode-val="new" onclick="selectNewProjMode('construction','new')">新建</button>
            <button type="button" class="mode-pill-btn" data-mode-group="construction" data-mode-val="expansion" onclick="selectNewProjMode('construction','expansion')">改扩建</button>
          </div>
        </div>
        <div class="form-field">
          <label>资金模式</label>
          <input type="hidden" id="new-proj-funding-mode" value="gov_direct" />
          <div class="mode-pill-group" role="radiogroup" aria-label="资金模式">
            <button type="button" class="mode-pill-btn active" data-mode-group="funding" data-mode-val="gov_direct" onclick="selectNewProjMode('funding','gov_direct')">政府直投</button>
            <button type="button" class="mode-pill-btn" data-mode-group="funding" data-mode-val="special_bond" onclick="selectNewProjMode('funding','special_bond')">专项债 / 经营性</button>
          </div>
        </div>
      </div>
      <div class="info-card" style="font-size:12px;color:var(--ink-2);" id="new-proj-pack-hint">
        新建项目将自动预置：发改 304 号文 10 章大纲、对应行业核心工程参数、强条规范底库、V8 行业防串词门禁与团队常驻审校清单（团队审校规范模板）。
      </div>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-dark" id="btn-create-proj-submit" onclick="submitNewProject()">创建项目</button>`;
    openModal();
    setTimeout(() => $('new-proj-name')?.focus(), 40);
  }

  function handleNewProjPackChange(packId) {
    const inp = $('new-proj-name');
    if (inp && !inp.value.trim()) {
      const pid = String(packId || '');
      if (pid.includes('research') || pid.includes('lab')) {
        inp.placeholder = '例如：某大学前沿交叉教学科研楼新建工程';
      } else if (pid.includes('industrial') || pid.includes('park')) {
        inp.placeholder = '例如：北京市大兴区智能制造产业园标准厂房工程（80亩专项债）';
      } else if (pid.includes('hospital')) {
        inp.placeholder = '例如：北京市海淀区综合医院新建工程（600床三级医院）';
      } else {
        inp.placeholder = '例如：海淀区中关村新建九年一贯制学校项目';
      }
    }
  }

  function selectNewProjMode(group, val) {
    const isConstruction = group === 'construction';
    const hiddenEl = $(isConstruction ? 'new-proj-construction-mode' : 'new-proj-funding-mode');
    if (hiddenEl) hiddenEl.value = val;
    document.querySelectorAll(`.mode-pill-btn[data-mode-group="${group}"]`).forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-mode-val') === val);
    });
  }

  async function submitNewProject() {
    const name = ($('new-proj-name')?.value || '').trim();
    const location = ($('new-proj-location')?.value || '').trim() || '北京市';
    const pack_id = $('new-proj-pack')?.value || 'edu-school';
    const construction_mode = ($('new-proj-construction-mode')?.value || 'new').trim();
    const funding_mode = ($('new-proj-funding-mode')?.value || 'gov_direct').trim();
    if (!name) {
      toast('请输入项目名称');
      return;
    }
    const btn = $('btn-create-proj-submit');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 创建中...'; }
    try {
      const res = await apiFetch('api/projects', {
        method: 'POST',
        body: { name, location, pack_id, construction_mode, funding_mode, copy_demo: false },
      });
      closeModal();
      await refreshProjectList();
      if (res && res.project && res.project.id) {
        await selectProject(res.project.id, { silent: true });
        toast(`已创建新项目：${res.project.name}`);
      }
    } catch (err) {
      toast(`创建失败：${err.message}`, 3500);
      if (btn) { btn.disabled = false; btn.textContent = '创建项目'; }
    }
  }

  async function cloneDemoProject() {
    if (!STATE.projectId) return;
    try {
      toast('正在克隆示范项目副本...');
      const res = await apiFetch(projApi('clone-demo'), { method: 'POST', body: { as_new: true } });
      await refreshProjectList();
      if (res && res.project && res.project.id) {
        await selectProject(res.project.id, { silent: true });
        toast(`已创建示范副本：${res.project.name}`);
      }
    } catch (err) {
      toast(`克隆示范项目失败：${err.message}`, 3500);
    }
  }

  async function importMockMaterials() {
    if (!STATE.projectId || STATE.isImportingMock) return;
    const packId = (STATE.project && STATE.project.pack_id) || 'edu-school';
    if (packId !== 'edu-school') {
      toast('当前行业暂无预置示例提资包，请使用「＋ 上传提资」上传真实文件', 4000);
      openUploadScopeModal();
      return;
    }
    STATE.isImportingMock = true;
    try {
      toast('正在载入学校全真模拟提资包（5份）并执行解析抽取...', 5000);
      const res = await apiFetch(projApi('import-mock-materials'), { method: 'POST', body: {} });
      await Promise.all([refreshFilesAndDiffs(), refreshChaptersSummary(), fetchProvenance()]);
      renderVitals();
      const imported = (res && res.imported) || [];
      switchLeftTab('files');
      toast(`已载入 ${res.count || imported.length} 份学校全真模拟提资文件`);
      const withDiff = imported.find((x) => x.diffs && x.diffs.length);
      if (withDiff && withDiff.file && withDiff.file.id) {
        openFileDiffModal(withDiff.file.id);
      } else if (imported[0] && imported[0].file && imported[0].file.id) {
        openFileDiffModal(imported[0].file.id);
      }
    } catch (err) {
      toast(`载入示例提资包失败：${err.message}`, 4000);
    } finally {
      STATE.isImportingMock = false;
    }
  }

  function openNativeExperts() {
    STATE.nativeExpertsAcked = false;
    let posted = false;
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ type: '1212zz:navigate-experts' }, '*');
        posted = true;
      }
    } catch (_) {}

    setTimeout(() => {
      if (STATE.nativeExpertsAcked) return;
      openNativeExpertsModal(posted);
    }, posted ? 300 : 10);
  }

  function openNativeExpertsModal(inIframe = false) {
    $('modal-title').textContent = '1212zz 原生专家协作入口（WorkDSH）';
    $('modal-body').innerHTML = `
      <p style="font-size:12.5px;color:var(--ink-2);margin-bottom:10px;line-height:1.6;">
        ${inIframe
          ? '请在左侧 <strong>WorkDSH 导航栏 → 专家（Experts）</strong> 中直接点击以下 4 个已部署的原生 <code>1212zz-*</code> 专家会话，或继续在本工作台右侧「AI 副驾 / 统一审校台 / 双核复核」中一站式调用：'
          : '当前已部署以下 4 个 WorkDSH 原生 <code>1212zz-*</code> 专家，可在 WorkDSH 宿主侧栏切换对话，或直接在本工作台内一站式协同：'}
      </p>
      <div class="expert-guide-grid">
        <div class="expert-guide-card">
          <strong>1212zz-extract · 提资抽取专家</strong>
          <span>解析 PDF/DOCX/XLSX 规划批复与方案说明，抽取项目统一基准参数参数并比对历史差异。</span>
        </div>
        <div class="expert-guide-card">
          <strong>1212zz-writing-team · 可研写作专家团</strong>
          <span>按发改投资规〔2023〕304 号大纲与三波次协同，产出强条合规的报批正文。</span>
        </div>
        <div class="expert-guide-card">
          <strong>1212zz-audit · 双核独立盲审专家</strong>
          <span>脱离写作历史独立审计全文强条、数值闭合与逻辑缺口，输出 V7 安全红绿建议卡。</span>
        </div>
        <div class="expert-guide-card">
          <strong>1212zz-shape-maker · 图表与结构化建模</strong>
          <span>生成 5 大工程/财务附表、3 幅高清统计图与 8-Sheet 真公式财务底稿。</span>
        </div>
      </div>
      <div class="prov-check ok" style="margin-bottom:0;">
        提示：工作台内置「AI 副驾 + 全链路溯源 + 统一审校台 + 双核复核」已直连同一底层模型、规范图谱与项目数据库，无需切换页面即可完成全流程编审。
      </div>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal();switchRightTab('blind')">打开工作台双核盲审</button>
      <button class="btn btn-slate" onclick="closeModal();focusCopilotTab()">打开工作台 AI 副驾</button>
      <button class="btn btn-dark" onclick="closeModal()">知道了</button>`;
    openModal();
  }

  /* ==================== DYNAMIC ISLAND VITALS & PRE-WRITE GATE ==================== */

  function isSlotMissingOrWaived(s) {
    return Boolean(s && (s.status === 'missing' || s.status === 'waived'));
  }

  function isTextSlot(slot) {
    if (!slot) return false;
    const tp = String(slot.type || slot.value_type || slot.data_type || '').toLowerCase();
    if (tp === 'text' || tp === 'string' || tp === 'str') return true;
    if (tp === 'number' || tp === 'float' || tp === 'int' || tp === 'integer') return false;
    const key = String(slot.slot_key || '').toLowerCase();
    return /(?:_name|_nature|_star|_type|_level|_desc|_address|_location|_owner|_mode|_source|_grade|_category)$/.test(key);
  }

  function getSlotInputPlaceholder(slot) {
    if (!slot) return '请输入参数值';
    const key = String(slot.slot_key || '');
    const examples = {
      project_unit_name: '例：北京市朝阳区教育委员会',
      project_unit_nature: '例：区级政府教育行政主管部门（机关法人），负责规划建设与运维移交',
      green_star: '例：三星 / 二星',
    };
    if (examples[key]) return examples[key];
    if (isTextSlot(slot)) return `请输入${slot.label || '真实文字内容'}`;
    const u = cleanUnit(slot.unit);
    return `输入数值${u ? ` (${u})` : ''}`;
  }

  function parseSlotInputValue(slot, raw) {
    const trimmed = String(raw ?? '').trim();
    if (!trimmed) return null;
    if (isTextSlot(slot)) return trimmed;
    const num = Number(trimmed);
    return !Number.isNaN(num) ? num : trimmed;
  }

  function computePendingCounts() {
    const uploadedFilesCount = (STATE.files || []).filter((f) => f && f.status !== 'missing').length;
    const pendingDiffs = (STATE.files || []).reduce((sum, f) => sum + (f.pending_diffs_count || 0), 0);
    // Strict pre-write gate: treat any legacy status==='waived' identically to missing
    const missingSlots = (STATE.slots || []).filter((s) => isSlotMissingOrWaived(s) && !s.formula);
    const pendingInterfacesList = (STATE.interfaces || []).filter((x) => x && x.status !== 'signed');
    const pendingInterfaces = pendingInterfacesList.length;
    const undraftedBlocks = (STATE.chapters || []).reduce((sum, c) => sum + (c.pending_blocks || 0), 0);
    const chaptersInvalidated = (STATE.chapters || []).reduce(
      (sum, c) => sum + Number(c.invalidated_claims_count || c.invalidated_blocks || 0),
      0,
    );
    const activeInvalidated = (STATE.blocks || []).filter((b) => b && b.claim_status === 'claim_invalidated').length;
    const invalidatedClaimsCount = Math.max(chaptersInvalidated, activeInvalidated);
    const openLints = (STATE.lint && STATE.lint.summary && typeof STATE.lint.summary.open === 'number')
      ? STATE.lint.summary.open
      : ((STATE.lint && STATE.lint.findings) || []).filter((x) => x.status !== 'fixed').length;
    const needsInitialUpload = uploadedFilesCount === 0 && missingSlots.length > 0;
    const preWriteBlockers = pendingDiffs + missingSlots.length + pendingInterfaces;
    return {
      uploadedFilesCount,
      pendingDiffs,
      missingSlots,
      pendingInterfacesList,
      pendingInterfaces,
      undraftedBlocks,
      invalidatedClaimsCount,
      pendingBlocks: undraftedBlocks + invalidatedClaimsCount,
      openLints,
      needsInitialUpload,
      preWriteBlockers,
    };
  }

  function isInitialSkeletonBlock(block) {
    if (!block || block.stage !== 'pending') return false;
    const html = String(block.html_content || '');
    const title = String(block.title || '');
    return html.includes('尚未导入项目基础提资文件')
      || html.includes('骨架留白')
      || title.includes('骨架留白');
  }

  function formatPreWriteBlockerSummary(counts) {
    const c = counts || computePendingCounts();
    const parts = [];
    if (c.pendingDiffs > 0) parts.push(`${c.pendingDiffs} 处提资差异待裁决`);
    if (c.missingSlots.length > 0) {
      const names = c.missingSlots.slice(0, 3).map((s) => s.label || s.slot_key).join('、');
      const more = c.missingSlots.length > 3 ? ` 等 ${c.missingSlots.length} 项` : '';
      parts.push(`${c.missingSlots.length} 项参数待补齐（${names}${more}）`);
    }
    if (c.pendingInterfaces > 0) parts.push(`${c.pendingInterfaces} 项跨专业接口待签认`);
    return parts.join(' · ');
  }

  function getDisplayBlockHtml(block) {
    if (!block) return '';
    const counts = computePendingCounts();
    if (isInitialSkeletonBlock(block) && counts.uploadedFilesCount > 0) {
      const cleanTitle = String(block.title || '本节正文').replace(/[（(](?:骨架留白|待提资与生成)[）)]/g, '').trim() || '本节正文';
      if (counts.preWriteBlockers === 0) {
        return `<p><strong>${escHtml(cleanTitle)}：</strong>已导入 ${counts.uploadedFilesCount} 份核心提资文件且写前参数已全部核定齐备，可立即点击「AI 写本章」或下方按钮生成符合 304 号文与强条规范的正文。</p>`;
      }
      const summary = formatPreWriteBlockerSummary(counts);
      return `<p><strong>${escHtml(cleanTitle)}：</strong>已导入 ${counts.uploadedFilesCount} 份提资文件，尚有 ${counts.preWriteBlockers} 项写前待处理项（${escHtml(summary)}），请上传补充材料或补齐全部真实参数后再启动 AI 写稿。</p>`;
    }
    return block.html_content || '';
  }

  function syncPreWriteGateButtons() {
    const { preWriteBlockers } = computePendingCounts();
    const baseLabel = 'AI 写本章';
    const lockedLabel = `待处理 (${preWriteBlockers}) 后开写`;
    const lockedTitle = `尚有 ${preWriteBlockers} 项写前待处理项，点击打开清单处理完成后即可开写`;

    const writeBtn = $('btn-ai-write-ch');
    if (writeBtn && !STATE.isWritingChapter) {
      writeBtn.textContent = preWriteBlockers > 0 ? lockedLabel : baseLabel;
      writeBtn.classList.toggle('btn-gate-locked', preWriteBlockers > 0);
      writeBtn.classList.toggle('btn-slate', preWriteBlockers === 0);
      writeBtn.title = preWriteBlockers > 0 ? lockedTitle : '结合现行强条与基准参数智能生成/补全本章（核心专章自动深化）';
    }
    const editorWriteBtn = $('btn-editor-write-ch');
    if (editorWriteBtn && !STATE.isWritingChapter) {
      editorWriteBtn.textContent = preWriteBlockers > 0 ? lockedLabel : baseLabel;
      editorWriteBtn.classList.toggle('btn-gate-locked', preWriteBlockers > 0);
      editorWriteBtn.classList.toggle('btn-slate', preWriteBlockers === 0);
      editorWriteBtn.title = preWriteBlockers > 0 ? lockedTitle : '结合现行强条与基准参数智能生成/补全本章（核心专章自动深化）';
    }
    const startWavesBtn = $('btn-start-waves');
    if (startWavesBtn && !startWavesBtn.disabled) {
      startWavesBtn.textContent = preWriteBlockers > 0
        ? `待处理 (${preWriteBlockers}) 后启动全篇生成`
        : '启动三波次全篇生成';
      startWavesBtn.classList.toggle('btn-gate-locked', preWriteBlockers > 0);
      startWavesBtn.classList.toggle('btn-dark', preWriteBlockers === 0);
      startWavesBtn.title = preWriteBlockers > 0 ? lockedTitle : '启动第一→二→三波次全篇生成';
    }
  }

  function ensurePreWriteReady(onReadyCallback, opts = {}) {
    const counts = computePendingCounts();
    if (counts.preWriteBlockers === 0) {
      if (typeof onReadyCallback === 'function') onReadyCallback();
      return true;
    }
    STATE.pendingWriteContinuation = {
      fn: typeof onReadyCallback === 'function' ? onReadyCallback : null,
      label: opts.label || '立即开始写作',
    };
    openPreWriteChecklistModal();
    return false;
  }

  function openPreWriteChecklistModal(opts = {}) {
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    if (opts.clearContinuation) {
      STATE.pendingWriteContinuation = null;
    }
    STATE.preWriteChecklistOpen = true;
    renderPreWriteChecklistModal();
    openModal({ wide: true });
  }

  function renderPreWriteChecklistModal() {
    if (!STATE.preWriteChecklistOpen) return;
    const c = computePendingCounts();
    const diffFiles = (STATE.files || []).filter((f) => (f.pending_diffs_count || 0) > 0);
    const cont = STATE.pendingWriteContinuation;

    if (c.preWriteBlockers === 0) {
      $('modal-title').textContent = '写前待处理已全部清零';
      $('modal-body').innerHTML = `
        <div class="pw-all-clear-banner">
          <div class="pw-clear-icon">✓</div>
          <div>
            <div style="font-size:14px;font-weight:700;color:#1E6B42;">写前待处理已全部清零，可以开始写作</div>
            <div style="font-size:12px;color:var(--ink-2);margin-top:3px;">
              0 处未裁决差异 · 0 项缺失参数 · 0 项待签跨专业接口${c.undraftedBlocks > 0 ? ` · 当前还有 ${c.undraftedBlocks} 章待 AI 写稿` : ''}。
            </div>
          </div>
        </div>`;
      $('modal-foot').innerHTML = `
        <button class="btn" onclick="closeModal()">稍后写稿</button>
        <button class="btn btn-slate" id="btn-pw-continue-write" onclick="continuePendingWriteFromChecklist()">${escHtml((cont && cont.label) || '立即开始写作')}</button>`;
      return;
    }

    const totalEditableSlots = (STATE.slots || []).filter((s) => s.status !== 'derived' && !s.formula).length;
    const readySlotsCount = Math.max(0, totalEditableSlots - c.missingSlots.length);
    const totalChecks = Math.max(1, totalEditableSlots + c.pendingDiffs + (STATE.interfaces || []).length);
    const doneChecks = Math.max(0, totalChecks - c.preWriteBlockers);
    const pct = Math.min(100, Math.round((doneChecks / totalChecks) * 100));

    const diffSection = diffFiles.length ? `
      <div class="pw-section">
        <div class="pw-sec-head">
          <span>一、未裁决提资差异</span>
          <span class="pill err">${c.pendingDiffs} 处待裁决</span>
        </div>
        ${diffFiles.map((fl) => `
          <div class="pw-row is-compact">
            <div class="pw-row-main">
              <strong>${escHtml(fl.filename)}</strong>
              <span class="pw-row-sub">检出 ${fl.pending_diffs_count} 处与现有指标不一致的参数差异，需人工裁决采纳或保留</span>
            </div>
            <button type="button" class="btn btn-xs btn-terra" onclick="closeModal();openFileDiffModal('${escAttr(fl.id)}')">去裁决差异 →</button>
          </div>`).join('')}
      </div>` : '';

    const uploadSection = c.needsInitialUpload ? `
      <div class="pw-section">
        <div class="pw-sec-head">
          <span>尚未上传基础提资文件</span>
          <span class="pill warn">建议先传提资</span>
        </div>
        <div class="pw-row is-compact">
          <div class="pw-row-main">
            <strong>上传立项批复、方案说明或投资估算可自动批量抽取参数</strong>
            <span class="pw-row-sub">也可直接在下方逐项手工填入真实参数值保存</span>
          </div>
          <button type="button" class="btn btn-xs btn-terra" onclick="closeModal();triggerProjectFileUpload()">＋ 上传提资</button>
        </div>
      </div>` : '';

    // Group missing slots cleanly (Basic/Text info first) and hide raw DB slot_key behind title tooltip
    const groupedMissing = [];
    const grpMap = new Map();
    c.missingSlots.forEach((s) => {
      const isTxt = isTextSlot(s);
      const gName = s.group_name || s.group || (isTxt ? '项目基础信息' : '核心工程参数');
      if (!grpMap.has(gName)) {
        const entry = { name: gName, priority: (isTxt || /基本|基础|概况/.test(gName)) ? 0 : 1, items: [] };
        grpMap.set(gName, entry);
        groupedMissing.push(entry);
      }
      grpMap.get(gName).items.push(s);
    });
    groupedMissing.sort((a, b) => a.priority - b.priority);

    const slotsSection = c.missingSlots.length ? `
      <div class="pw-section">
        <div class="pw-sec-head">
          <div>
            <span>${diffFiles.length ? '二、' : ''}待补齐关键参数</span>
            <span style="font-size:11.5px;font-weight:400;color:var(--ink-3);margin-left:6px;">请上传补充材料或填入真实值保存</span>
          </div>
          <span style="display:inline-flex;align-items:center;gap:6px;">
            <button type="button" class="btn btn-xs" onclick="closeModal();triggerProjectFileUpload()">上传补充材料</button>
            <span class="pill warn">${c.missingSlots.length} 项待补齐</span>
          </span>
        </div>
        ${groupedMissing.map((grp) => `
          <div class="pw-group-block">
            <div class="pw-group-title">${escHtml(grp.name)}（${grp.items.length}）</div>
            ${grp.items.map((s) => {
              const isTxt = isTextSlot(s);
              const u = cleanUnit(s.unit);
              const ph = getSlotInputPlaceholder(s);
              const btnLbl = isTxt ? '填入保存' : '填入重算';
              return `
                <div class="pw-row is-compact pw-slot-row ${isTxt ? 'is-text-slot' : ''}" data-pw-slot="${escAttr(s.slot_key)}">
                  <div class="pw-row-main">
                    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                      <strong title="${escAttr(s.slot_key)}">${escHtml(s.label || s.slot_key)}</strong>
                      ${u ? `<span class="pill ok" style="padding:1px 6px;">${escHtml(u)}</span>` : ''}
                    </div>
                  </div>
                  <div class="pw-slot-controls ${isTxt ? 'is-text-controls' : ''}">
                    <input type="text" class="pw-slot-input ${isTxt ? 'pw-slot-input-text' : ''}" id="pw-slot-inp-${escAttr(s.slot_key)}" placeholder="${escAttr(ph)}" onkeydown="if(event.key==='Enter'){resolvePreWriteSlot('${escJsArg(s.slot_key)}');}" />
                    <button type="button" class="btn btn-xs btn-dark" id="pw-fill-btn-${escAttr(s.slot_key)}" onclick="resolvePreWriteSlot('${escJsArg(s.slot_key)}')">${btnLbl}</button>
                  </div>
                </div>`;
            }).join('')}
          </div>`).join('')}
      </div>` : '';

    const ifcSection = c.pendingInterfaces > 0 ? `
      <div class="pw-section">
        <div class="pw-sec-head">
          <span>待签认跨专业接口条件单</span>
          <span class="pill warn">${c.pendingInterfaces} 项待签认</span>
        </div>
        ${c.pendingInterfacesList.map((ifc) => `
          <div class="pw-row is-compact">
            <div class="pw-row-main">
              <strong>${escHtml(ifc.from_discipline)}(${escHtml(ifc.from_chapter)}) → ${escHtml(ifc.to_discipline)}(${escHtml(ifc.to_chapter)})</strong>
              <span class="pw-row-sub">${escHtml((STATE.slotMap[ifc.param_key] && STATE.slotMap[ifc.param_key].label) || ifc.param_key)}：${escHtml(ifc.old_val)} → ${escHtml(ifc.new_val)} · ${escHtml(ifc.impact_note || '')}</span>
            </div>
            <button type="button" class="btn btn-xs btn-terra" id="pw-ifc-btn-${escAttr(ifc.id)}" onclick="resolvePreWriteInterface('${escJsArg(ifc.id)}')">✓ 立即签认</button>
          </div>`).join('')}
      </div>` : '';

    $('modal-title').textContent = `写前待处理清单（剩 ${c.preWriteBlockers} 项）`;
    $('modal-body').innerHTML = `
      <div class="pw-progress-wrap">
        <div class="pw-progress-head">
          <span><strong>写前门禁进度：</strong>已就绪 ${readySlotsCount}/${totalEditableSlots} 项参数 · 尚余 <strong>${c.preWriteBlockers}</strong> 项待办（清零后自动放行写作）</span>
          <span class="pill warn">${pct}%</span>
        </div>
        <div class="pw-progress-track"><div class="pw-progress-fill" style="width:${pct}%;"></div></div>
      </div>
      ${uploadSection}
      ${diffSection}
      ${slotsSection}
      ${ifcSection}`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">稍后处理</button>
      <button class="btn btn-sm" disabled style="opacity:0.65;">还剩 ${c.preWriteBlockers} 项待处理，清零后解锁写作</button>`;
  }

  async function refreshAllAfterPreWriteChange() {
    await Promise.all([
      fetchSlots(),
      refreshFilesAndDiffs(),
      refreshChaptersSummary(),
      refreshInterfaces(),
    ]).catch(() => {});
    renderVitals();
    renderLeftRail();
    renderParamsTable();
    renderFactStrip();
    renderEditor();
    renderProgressView();
    syncPreWriteGateButtons();
    if (STATE.preWriteChecklistOpen) {
      renderPreWriteChecklistModal();
    }
  }

  async function resolvePreWriteSlot(slotKey) {
    const slot = STATE.slotMap[slotKey];
    const isTxt = isTextSlot(slot);
    const inp = $(`pw-slot-inp-${slotKey}`);
    const raw = (inp ? inp.value : '').trim();
    if (!raw) {
      toast(isTxt ? '请输入真实文字内容后再保存' : '请输入真实参数数值后再保存');
      if (inp) inp.focus();
      return;
    }
    const val = parseSlotInputValue(slot, raw);
    const btn = $(`pw-fill-btn-${slotKey}`);
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>'; }
    try {
      await updateSlotValue(slotKey, val, { status: 'confirmed', source_file: '写前清单补录' });
      await refreshAllAfterPreWriteChange();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = isTxt ? '填入保存' : '填入重算'; }
    }
  }

  async function resolvePreWriteInterface(interfaceId) {
    const btn = $(`pw-ifc-btn-${interfaceId}`);
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>'; }
    try {
      await signInterfaceContract(interfaceId);
      await refreshAllAfterPreWriteChange();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '✓ 立即签认'; }
    }
  }

  function continuePendingWriteFromChecklist() {
    const cont = STATE.pendingWriteContinuation;
    STATE.pendingWriteContinuation = null;
    closeModal();
    if (cont && typeof cont.fn === 'function') {
      cont.fn();
    } else {
      triggerWriteCurrentChapter();
    }
  }

  function animateRollingNumber(from, to, el, formatter) {
    if (!el || from === null || from === undefined || Number.isNaN(from)) {
      if (el) el.textContent = formatter(to);
      return;
    }
    const start = performance.now();
    const dur = 480;
    function frame(now) {
      const t = Math.min(1, (now - start) / dur);
      const ease = 1 - Math.pow(1 - t, 3);
      el.textContent = formatter(from + (to - from) * ease);
      if (t < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }

  function renderVitals() {
    const v = STATE.vitals || {};
    const sm = STATE.slotMap || {};
    const pm = getPackMeta(STATE.project && STATE.project.pack_id);
    const totalArea = v.total_area ?? (sm.total_area ? sm.total_area.value : null);
    const totalInv = v.total_investment ?? (sm.total_investment ? sm.total_investment.value : null);

    // Pack-aware primary scale (e.g. "30 班" for edu-school, "600 床" for hospital)
    const primaryLabel = v.primary_scale_label ? String(v.primary_scale_label).trim() : '';
    const unitEl = $('kpi-primary-unit');
    if (primaryLabel && !/^(待补充|--|MISSING)/i.test(primaryLabel)) {
      const m = primaryLabel.match(/^([\d,.\-]+)\s*(.*)$/);
      if (m) {
        $('kpi-class').textContent = m[1];
        if (unitEl) unitEl.textContent = m[2] ? ` ${m[2]}` : '';
      } else {
        $('kpi-class').textContent = primaryLabel;
        if (unitEl) unitEl.textContent = '';
      }
    } else {
      const primaryVal = v[pm.primarySlot] ?? (sm[pm.primarySlot] ? sm[pm.primarySlot].value : null);
      $('kpi-class').textContent = primaryVal !== null && primaryVal !== undefined ? formatNum(primaryVal) : '--';
      if (unitEl) unitEl.textContent = pm.primaryUnit ? ` ${pm.primaryUnit}` : '';
    }

    if (totalArea !== null && totalArea !== undefined && !Number.isNaN(Number(totalArea))) {
      const areaNum = Number(totalArea);
      $('kpi-area').textContent = areaNum >= 10000 ? `${(areaNum / 10000).toFixed(2)}万` : formatNum(areaNum);
    } else {
      $('kpi-area').textContent = '--';
    }

    const costEl = $('kpi-cost');
    if (totalInv !== null && totalInv !== undefined && !Number.isNaN(Number(totalInv))) {
      const invNum = Number(totalInv);
      const newCostYi = +(invNum / 10000).toFixed(2);
      const fmt = (valYi) => (invNum >= 10000 ? `${valYi.toFixed(2)}亿` : `${formatNum(valYi * 10000)}万`);
      if (STATE.lastCostYi !== null && Math.abs(newCostYi - STATE.lastCostYi) > 0.004) {
        animateRollingNumber(STATE.lastCostYi, newCostYi, costEl, fmt);
        const island = $('vitals-island');
        if (island) {
          island.classList.remove('island-pulse');
          void island.offsetWidth;
          island.classList.add('island-pulse');
        }
        setTimeout(() => {
          document.querySelectorAll('.slot-chip').forEach((chip) => {
            chip.classList.remove('ripple-pulse');
            void chip.offsetWidth;
            chip.classList.add('ripple-pulse');
          });
        }, 50);
      } else {
        costEl.textContent = fmt(newCostYi);
      }
      STATE.lastCostYi = newCostYi;
    } else {
      costEl.textContent = '待测算';
      STATE.lastCostYi = null;
    }

    const {
      uploadedFilesCount,
      pendingDiffs,
      missingSlots,
      undraftedBlocks,
      invalidatedClaimsCount,
      openLints,
      pendingInterfaces,
      preWriteBlockers,
    } = computePendingCounts();
    const realPending = missingSlots.length + pendingInterfaces + (invalidatedClaimsCount || 0);

    const blankEl = $('kpi-blank');
    if (blankEl) {
      if (realPending > 0) {
        blankEl.textContent = `${realPending} 项待处理`;
        blankEl.className = 'vital-item kpi-warn';
        const tipParts = [
          missingSlots.length ? `缺 ${missingSlots.length} 项参数` : '',
          pendingInterfaces ? `${pendingInterfaces} 项待签接口` : '',
          invalidatedClaimsCount ? `${invalidatedClaimsCount} 段失效论断待重审` : '',
        ].filter(Boolean);
        blankEl.title = `待处理：${tipParts.join(' · ')}（点击定位处理）`;
      } else if (undraftedBlocks > 0) {
        blankEl.textContent = `0 待处理 · 待写 ${undraftedBlocks} 章`;
        blankEl.className = 'vital-item kpi-ok';
        blankEl.title = `写前待处理已全部清零，尚有 ${undraftedBlocks} 章待 AI 写稿`;
      } else {
        blankEl.textContent = '0 待处理';
        blankEl.className = 'vital-item kpi-ok';
        blankEl.title = '写前待处理与正文均已就绪';
      }
    }

    const confEl = $('kpi-conflict');
    if (confEl) {
      confEl.textContent = pendingDiffs > 0 ? `${pendingDiffs} 处差异` : '0 差异';
      confEl.className = `vital-item ${pendingDiffs > 0 ? 'kpi-err' : 'kpi-ok'}`;
    }

    // Left rail & toolbar badges
    const diffBadge = $('file-diff-badge');
    if (diffBadge) {
      diffBadge.textContent = String(pendingDiffs);
      diffBadge.style.display = pendingDiffs > 0 ? 'inline-block' : 'none';
    }
    const chBadge = $('chapter-pending-badge');
    if (chBadge) {
      chBadge.textContent = String(undraftedBlocks);
      chBadge.style.display = undraftedBlocks > 0 ? 'inline-block' : 'none';
      chBadge.style.background = (preWriteBlockers === 0 && uploadedFilesCount > 0) ? 'var(--tone-slate)' : '';
    }
    const auditBadge = $('audit-badge');
    const auditTotal = openLints + pendingInterfaces;
    if (auditBadge) {
      auditBadge.textContent = String(auditTotal);
      auditBadge.style.display = auditTotal > 0 ? 'inline-block' : 'none';
    }
    const railDiffBtn = $('btn-rail-diffs');
    const railDiffCnt = $('btn-rail-diffs-cnt');
    if (railDiffBtn) {
      railDiffBtn.classList.toggle('has-diffs', pendingDiffs > 0);
      railDiffBtn.classList.toggle('is-idle', pendingDiffs === 0);
      railDiffBtn.title = pendingDiffs > 0
        ? `尚有 ${pendingDiffs} 处提资差异待裁决`
        : '当前 0 处待裁决差异，点击查看差异记录';
    }
    if (railDiffCnt) {
      railDiffCnt.textContent = String(pendingDiffs);
      railDiffCnt.style.display = pendingDiffs > 0 ? 'inline-block' : 'none';
    }
    const diffBtn = $('btn-diff-entry');
    if (diffBtn) {
      diffBtn.textContent = `裁决差异 (${pendingDiffs})`;
      diffBtn.className = 'btn btn-sm btn-terra';
      diffBtn.style.display = pendingDiffs > 0 ? 'inline-flex' : 'none';
    }
    syncPreWriteGateButtons();
  }

  /* ==================== LEFT RAIL (CHAPTERS & PROJECT FILES) ==================== */

  function switchLeftTab(tab) {
    STATE.leftTab = tab;
    ['outline', 'files'].forEach((k) => {
      $(`lsw-${k}`)?.classList.toggle('active', k === tab);
      $(`lpane-${k}`)?.classList.toggle('active', k === tab);
    });
  }

  function mapBlockToOutlineSection(b) {
    return {
      id: String(b.id || ''),
      title: String(b.title || ''),
      stage: b.stage === 'pending' ? 'pending' : 'ready',
      locked: Boolean(b.locked),
      is_claim_invalid: b.claim_status === 'claim_invalidated'
        || Boolean(b.is_claim_invalid)
        || Boolean(b.claim_binding && b.claim_binding.status === 'claim_invalidated'),
    };
  }

  function syncActiveChapterSectionsCache() {
    if (!STATE.activeChapterId || !Array.isArray(STATE.chapters)) return;
    const ch = STATE.chapters.find((c) => c.id === STATE.activeChapterId);
    if (!ch || !Array.isArray(STATE.blocks)) return;
    ch.sections = STATE.blocks.map(mapBlockToOutlineSection);
  }

  function getChapterOutlineSections(ch) {
    if (!ch) return [];
    if (
      ch.id === STATE.activeChapterId
      && STATE.activeChapter
      && STATE.activeChapter.id === ch.id
      && Array.isArray(STATE.blocks)
    ) {
      return STATE.blocks.map(mapBlockToOutlineSection);
    }
    return Array.isArray(ch.sections) ? ch.sections : [];
  }

  function isChapterOutlineOpen(chapterId) {
    const active = chapterId === STATE.activeChapterId;
    if (active) return STATE.chapterOutlineOpen[chapterId] !== false;
    return STATE.chapterOutlineOpen[chapterId] === true;
  }

  function renderChapterOutline() {
    const chRoot = $('chapter-list');
    if (!chRoot) return;
    const { uploadedFilesCount, preWriteBlockers } = computePendingCounts();
    const readyToWrite = uploadedFilesCount > 0 && preWriteBlockers === 0;
    chRoot.innerHTML = STATE.chapters.map((c) => {
      const active = c.id === STATE.activeChapterId;
      const pend = c.pending_blocks || 0;
      const dotCls = pend > 0 ? (readyToWrite ? 'ready' : 'pending') : ((c.total_blocks || 0) > 0 ? 'ready' : 'empty');
      const pillHtml = pend > 0
        ? (readyToWrite
          ? `<span class="ch-pending-pill ch-draft-pill" title="写前待办已清零，点击可 AI 写稿">待写</span>`
          : `<span class="ch-pending-pill">${statusDot('pending')} ${pend}</span>`)
        : `<span class="dot ${dotCls}"></span>`;
      const sections = getChapterOutlineSections(c);
      const hasSections = sections.length > 0;
      const isOpen = hasSections && isChapterOutlineOpen(c.id);
      const toggleHtml = hasSections
        ? `<button type="button" class="ch-toggle" aria-expanded="${isOpen ? 'true' : 'false'}" aria-label="${isOpen ? '收起本章二级标题' : '展开本章二级标题'}" onclick="toggleChapterOutline('${escJsArg(c.id)}', event)" title="${isOpen ? '收起二级标题' : '展开二级标题'}"><span class="ch-toggle-ico" aria-hidden="true">▸</span></button>`
        : `<span class="ch-toggle-placeholder" aria-hidden="true"></span>`;
      const subListHtml = hasSections
        ? `<div class="ch-sub-list" role="list" aria-label="第${escAttr(c.num)}章小节目录">
            <div class="ch-sub-list-inner">
              ${sections.map((s) => {
                const isSubActive = active && s.id === STATE.activeBlockId;
                const subDotCls = s.is_claim_invalid ? 'invalid' : (s.stage === 'pending' ? 'pending' : 'ready');
                const subTitle = String(s.title || '').trim() || '未命名小节';
                const statusText = s.is_claim_invalid ? '论断已失效' : (s.stage === 'pending' ? '待处理' : '已成稿');
                const subTip = `${subTitle} · ${statusText}${s.locked ? ' · 人工已锁定' : ''}`;
                const lockHtml = s.locked
                  ? `<span class="ch-sub-lock" aria-hidden="true" title="人工已锁定"><svg viewBox="0 0 12 12" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="5.5" width="7" height="5" rx="1.2"/><path d="M4.2 5.5V4a1.8 1.8 0 013.6 0v1.5"/></svg></span>`
                  : '';
                return `
                  <button type="button"
                          class="ch-sub-item ${isSubActive ? 'active' : ''} ${s.is_claim_invalid ? 'is-invalid' : ''} ${s.stage === 'pending' ? 'is-pending' : ''}"
                          data-chapter-id="${escAttr(c.id)}"
                          data-block-id="${escAttr(s.id)}"
                          onclick="jumpToOutlineBlock('${escJsArg(c.id)}','${escJsArg(s.id)}', event)"
                          title="${escAttr(subTip)}">
                    <span class="ch-sub-dot ${subDotCls}" aria-hidden="true"></span>
                    <span class="ch-sub-title">${escHtml(subTitle)}</span>
                    ${lockHtml}
                  </button>`;
              }).join('')}
            </div>
          </div>`
        : '';
      return `
        <div class="ch-group ${active ? 'is-active' : ''} ${isOpen ? 'is-open' : ''}" data-chapter-id="${escAttr(c.id)}">
          <div class="ch-item ${active ? 'active' : ''}" onclick="loadChapter('${escAttr(c.id)}')" title="${escAttr(c.stage_label || '')} · 波次 ${c.wave || '-'}">
            ${toggleHtml}
            <span class="ch-title">${escHtml(c.num)}. ${escHtml(c.title)}</span>
            <span class="ch-right">${pillHtml}</span>
          </div>
          ${subListHtml}
        </div>`;
    }).join('') || `<div class="empty-hint">暂无章节目录</div>`;
  }

  function toggleChapterOutline(chapterId, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (!chapterId) return;
    const currentlyOpen = isChapterOutlineOpen(chapterId);
    const nextOpen = !currentlyOpen;
    if (chapterId === STATE.activeChapterId) {
      if (nextOpen) delete STATE.chapterOutlineOpen[chapterId];
      else STATE.chapterOutlineOpen[chapterId] = false;
    } else {
      STATE.chapterOutlineOpen[chapterId] = nextOpen;
    }
    const chRoot = $('chapter-list');
    const escId = (window.CSS && typeof window.CSS.escape === 'function') ? window.CSS.escape(chapterId) : chapterId;
    const groupEl = chRoot ? chRoot.querySelector(`.ch-group[data-chapter-id="${escId}"]`) : null;
    if (groupEl) {
      groupEl.classList.toggle('is-open', nextOpen);
      const btn = groupEl.querySelector('.ch-toggle');
      if (btn) {
        btn.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
        btn.title = nextOpen ? '收起二级标题' : '展开二级标题';
        btn.setAttribute('aria-label', nextOpen ? '收起本章二级标题' : '展开本章二级标题');
      }
    } else {
      renderChapterOutline();
    }
  }

  function syncOutlineActiveBlock(blockId, opts = {}) {
    const chRoot = $('chapter-list');
    if (!chRoot) return;
    const activeChId = STATE.activeChapterId;
    let activeEl = null;
    chRoot.querySelectorAll('.ch-sub-item').forEach((item) => {
      const match = Boolean(
        blockId
        && item.getAttribute('data-chapter-id') === activeChId
        && item.getAttribute('data-block-id') === blockId
      );
      item.classList.toggle('active', match);
      if (match) activeEl = item;
    });
    if (activeEl && opts.scrollOutline !== false) {
      const group = activeEl.closest('.ch-group');
      if (group && group.classList.contains('is-open')) {
        try {
          activeEl.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        } catch (_) {
          activeEl.scrollIntoView({ block: 'nearest' });
        }
      }
    }
  }

  function findBlockCardEl(blockId) {
    if (!blockId) return null;
    const escId = (window.CSS && typeof window.CSS.escape === 'function') ? window.CSS.escape(blockId) : blockId;
    return document.querySelector(`#editor-root .block[data-block-id="${escId}"]`)
      || document.querySelector(`#editor-root .block-card[data-block-id="${escId}"]`)
      || $(`block-${blockId}`);
  }

  function scrollBlockIntoViewSmooth(blockId, opts = {}) {
    const el = findBlockCardEl(blockId);
    if (!el) return;
    const scroller = $('view-editor');
    outlineScrollSpyLockUntil = Date.now() + (opts.lockMs || 550);
    if (scroller) {
      const scRect = scroller.getBoundingClientRect();
      const elRect = el.getBoundingClientRect();
      const targetTop = Math.max(0, scroller.scrollTop + (elRect.top - scRect.top) - 16);
      scroller.scrollTo({ top: targetTop, behavior: 'smooth' });
    } else {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
    if (opts.pulse !== false) {
      el.classList.remove('block-jump-pulse');
      void el.offsetWidth;
      el.classList.add('block-jump-pulse');
      clearTimeout(el._jumpPulseTimer);
      el._jumpPulseTimer = setTimeout(() => {
        el.classList.remove('block-jump-pulse');
      }, 1250);
    }
  }

  async function jumpToOutlineBlock(chapterId, blockId, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (!chapterId || !blockId) return;
    if (STATE.view !== 'editor') {
      switchView('editor', { skipReload: true });
    }
    if (chapterId === STATE.activeChapterId) {
      syncOutlineActiveBlock(blockId, { scrollOutline: false });
      setActiveBlock(blockId);
      scrollBlockIntoViewSmooth(blockId, { lockMs: 550, pulse: true });
      return;
    }
    if (STATE.chapterOutlineOpen[chapterId] === false) {
      delete STATE.chapterOutlineOpen[chapterId];
    }
    outlineScrollSpyLockUntil = Date.now() + 850;
    await loadChapter(chapterId, { targetBlockId: blockId });
    setActiveBlock(blockId);
    syncOutlineActiveBlock(blockId, { scrollOutline: true });
    requestAnimationFrame(() => {
      scrollBlockIntoViewSmooth(blockId, { lockMs: 650, pulse: true });
      // Fine-tune alignment once Plate editors finish initial height layout
      setTimeout(() => {
        if (STATE.activeChapterId !== chapterId || STATE.activeBlockId !== blockId) return;
        const el = findBlockCardEl(blockId);
        const scroller = $('view-editor');
        if (!el || !scroller) return;
        const scRect = scroller.getBoundingClientRect();
        const elRect = el.getBoundingClientRect();
        if (Math.abs((elRect.top - scRect.top) - 16) > 36) {
          scrollBlockIntoViewSmooth(blockId, { lockMs: 550, pulse: false });
        }
      }, 220);
    });
  }

  function handleEditorOutlineScrollSpy() {
    if (STATE.view !== 'editor') return;
    if (Date.now() < outlineScrollSpyLockUntil) return;
    if (!STATE.activeChapterId || !Array.isArray(STATE.blocks) || !STATE.blocks.length) return;
    const scroller = $('view-editor');
    const root = $('editor-root');
    if (!scroller || !root) return;
    const cards = Array.from(root.querySelectorAll('.block[data-block-id]'));
    if (!cards.length) return;
    const scRect = scroller.getBoundingClientRect();
    const refY = scRect.top + 64;
    let chosenId = cards[0].getAttribute('data-block-id');
    const atBottom = scroller.scrollHeight > scroller.clientHeight + 24
      && (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 12);
    if (atBottom) {
      chosenId = cards[cards.length - 1].getAttribute('data-block-id');
    } else {
      for (let i = 0; i < cards.length; i += 1) {
        const rect = cards[i].getBoundingClientRect();
        if (rect.top <= refY) {
          chosenId = cards[i].getAttribute('data-block-id');
        } else {
          break;
        }
      }
    }
    if (chosenId && chosenId !== STATE.activeBlockId) {
      STATE.activeBlockId = chosenId;
      syncOutlineActiveBlock(chosenId, { scrollOutline: true });
      updateContextPill();
      syncRibbonLockButton();
    }
  }

  function bindOutlineScrollSpy() {
    if (outlineScrollBound) return;
    const scroller = $('view-editor');
    if (!scroller) return;
    outlineScrollBound = true;
    scroller.addEventListener('scroll', () => {
      if (outlineScrollRaf) return;
      outlineScrollRaf = requestAnimationFrame(() => {
        outlineScrollRaf = 0;
        handleEditorOutlineScrollSpy();
      });
    }, { passive: true });
  }

  function renderLeftRail() {
    // 1. Chapters outline (10 chapters of 304 + expandable L2 section titles)
    renderChapterOutline();

    // 2. Project files tree (grouped by 4 categories)
    const fileRoot = $('file-tree-root');
    const totalUploadedFiles = STATE.fileGroups.reduce((acc, g) => acc + (Array.isArray(g.files) ? g.files.length : 0), 0);
    const dzEl = $('file-dropzone');
    if (dzEl) {
      dzEl.classList.toggle('is-compact', totalUploadedFiles > 0);
    }
    if (fileRoot) {
      if (!STATE.fileGroups.length) {
        fileRoot.innerHTML = `<div class="empty-hint">尚未上传提资文件，请点击上方上传按钮或直接拖拽文件至此处。</div>`;
      } else {
        fileRoot.innerHTML = STATE.fileGroups.map((grp) => {
          const isOpen = STATE.folderOpen[grp.folder] !== false;
          const files = grp.files || [];
          return `
            <div class="folder-block ${isOpen ? '' : 'collapsed'}">
              <div class="folder-head" onclick="toggleFolder('${escJsArg(grp.folder)}')">
                <span class="inline-ico-wrap">${uiIco(isOpen ? 'folder-open' : 'folder', 'ui-ico-sm')}<span>${escHtml(grp.folder)}</span></span>
                <span style="font-size:11.5px;color:var(--ink-3);">${files.length}</span>
              </div>
              <div class="folder-files">
                ${files.length ? files.map((fl) => {
                  const ext = String(fl.ext || fl.filename.split('.').pop() || 'file').replace(/^\./, '').toLowerCase();
                  const hasDiff = (fl.pending_diffs_count || 0) > 0;
                  const isSup = fl.status === 'superseded';
                  const statusLabel = hasDiff
                    ? `<span class="inline-ico-wrap">${statusDot('pending')}<span>${fl.pending_diffs_count} 处待裁决</span></span>`
                    : (isSup ? '已替代' : (fl.status === 'missing' ? '缺失' : '最新'));
                  const statusColor = hasDiff ? 'var(--tone-terra-deep);font-weight:700;' : 'var(--ink-3);';
                  const scopeInfo = formatFileScopeBadge(fl);
                  const fDelKey = `file:${fl.id}`;
                  const fArmed = STATE.confirmDeleteKey === fDelKey;
                  return `
                    <div class="file-node ${hasDiff ? 'has-diff' : ''} ${isSup ? 'superseded' : ''}" onclick="openFileDiffModal('${escAttr(fl.id)}')">
                      <div class="file-node-top">
                        <span class="ext-tag ${escAttr(ext)}">${escHtml(ext)}</span>
                        <span class="file-node-name" title="${escAttr(fl.filename)}">${escHtml(fl.filename)}</span>
                        ${fl.status !== 'missing' ? `<button class="proj-del-btn ${fArmed ? 'btn-del-confirm' : ''}" style="padding:1px 5px;font-size:11.5px;" onclick="deleteFileItem('${escAttr(fl.id)}','${escJsArg(fl.filename)}',event)" title="删除该提资文件及抽取差异">${fArmed ? '确认删?' : uiIco('trash', 'ui-ico-xs')}</button>` : ''}
                      </div>
                      <div class="file-node-sub">
                        <span style="color:${statusColor}">${statusLabel}${fl.page_count ? ` · ${fl.page_count}页` : ''}</span>
                        <span>${fl.diffs_count ? `裁决(${fl.diffs_count}) →` : '查看 →'}</span>
                      </div>
                      ${scopeInfo ? `<div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap;align-items:center;"><span class="scope-pill-tag ${scopeInfo.targeted ? 'targeted' : ''}" title="${escAttr(scopeInfo.title)}">${escHtml(scopeInfo.text)}</span>${fl.is_scanned_pdf ? '<span class="pill warn" style="font-size:11.5px;padding:1px 6px;">扫描件</span>' : ''}</div>` : ''}
                    </div>`;
                }).join('') : `<div style="font-size:11.5px;color:var(--ink-3);padding:4px 8px;">暂无文件</div>`}
              </div>
            </div>`;
        }).join('');
      }
    }
  }

  function toggleFolder(folderName) {
    STATE.folderOpen[folderName] = STATE.folderOpen[folderName] === false;
    renderLeftRail();
  }

  function deleteFileItem(fileId, filename, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    armOrExecuteDelete(`file:${fileId}`, filename || fileId, async () => {
      try {
        await apiFetch(projApi(`files/${encodeURIComponent(fileId)}`), { method: 'DELETE' });
        await Promise.all([refreshFilesAndDiffs(), fetchProvenance()]);
        renderVitals();
        toast(`已删除提资文件「${filename || fileId}」`);
      } catch (err) {
        toast(`删除文件失败：${err.message}`, 3500);
      }
    }, renderLeftRail);
  }

  /* ==================== REAL FILE UPLOAD (TARGET SCOPE) & DIFF RESOLUTION MODAL ==================== */

  function parseTargetScopeObj(raw) {
    if (!raw) return null;
    if (typeof raw === 'string') {
      try { return JSON.parse(raw); } catch (_) { return null; }
    }
    return typeof raw === 'object' ? raw : null;
  }

  function formatFileScopeBadge(fileObj) {
    if (!fileObj) return null;
    const sc = parseTargetScopeObj(fileObj.target_scope || fileObj.target_scope_json);
    if (!sc || sc.mode !== 'scoped') {
      return { text: '全文', targeted: false, title: '全文通用输入（扫描项目全部参数）' };
    }
    const chs = Array.isArray(sc.chapters) ? sc.chapters : [];
    const subs = Array.isArray(sc.subsections) ? sc.subsections : [];
    if (!chs.length && !subs.length) {
      return { text: '全文', targeted: false, title: '全文通用输入' };
    }
    const label = chs.length
      ? `${chs.slice(0, 3).join(', ')}${chs.length > 3 ? ` 等${chs.length}章` : ''}`
      : `${subs.slice(0, 2).join(', ')}${subs.length > 2 ? ` 等${subs.length}处` : ''}`;
    const title = `定向作用域：${chs.join('、')}${subs.length ? `（子节：${subs.join('、')}）` : ''}`;
    return { text: label, targeted: true, title };
  }

  function triggerProjectFileUpload() {
    if (!STATE.projectId) {
      toast('请先选择或创建项目');
      return;
    }
    const inp = $('project-file-input');
    if (inp) {
      inp.value = '';
      inp.click();
    } else {
      openUploadScopeModal();
    }
  }

  function bindDropzone() {
    const dz = $('file-dropzone');
    if (dz) {
      ['dragenter', 'dragover'].forEach((ev) => {
        dz.addEventListener(ev, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dz.classList.add('dragover');
        });
      });
      ['dragleave', 'drop'].forEach((ev) => {
        dz.addEventListener(ev, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dz.classList.remove('dragover');
        });
      });
      dz.addEventListener('drop', (e) => {
        const files = e.dataTransfer && e.dataTransfer.files;
        if (files && files.length) openUploadScopeModal(Array.from(files));
      });
    }
    const refsView = $('view-refs');
    if (refsView) {
      ['dragenter', 'dragover'].forEach((ev) => {
        refsView.addEventListener(ev, (e) => {
          if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
            e.preventDefault();
          }
        });
      });
      refsView.addEventListener('drop', (e) => {
        const files = e.dataTransfer && e.dataTransfer.files;
        if (files && files.length) {
          e.preventDefault();
          e.stopPropagation();
          routeUnifiedRefFile(files[0]);
        }
      });
    }
  }

  /* Pure offline <2ms client-side ZIP sniffer for STANDARD_JSONL_RUNTIME_V1 packs */
  async function sniffStandardZipPack(file) {
    if (!file || !/\.zip$/i.test(String(file.name || ''))) {
      return { isZip: false, isStandardPack: false, matched: [] };
    }
    try {
      const headLen = Math.min(file.size || 0, 65536);
      const tailStart = Math.max(0, (file.size || 0) - 65536);
      const [headBuf, tailBuf] = await Promise.all([
        file.slice(0, headLen).arrayBuffer(),
        tailStart > 0 ? file.slice(tailStart).arrayBuffer() : Promise.resolve(new ArrayBuffer(0)),
      ]);
      const headBytes = new Uint8Array(headBuf);
      const hasPkMagic = headBytes.length >= 4
        && headBytes[0] === 0x50
        && headBytes[1] === 0x4b
        && (headBytes[2] === 0x03 || headBytes[2] === 0x05);
      if (!hasPkMagic) return { isZip: false, isStandardPack: false, matched: [] };

      const dec = new TextDecoder('latin1');
      const combined = dec.decode(headBuf) + '\n' + dec.decode(tailBuf);
      const markers = ['standard.json', 'rules.jsonl', 'sources.jsonl', 'mind_map.jsonl', 'formulas.jsonl'];
      const matched = markers.filter((m) => combined.includes(m));
      return { isZip: true, isStandardPack: matched.length > 0, matched };
    } catch (_) {
      return { isZip: true, isStandardPack: false, matched: [] };
    }
  }

  async function partitionStandardZipFiles(fileList) {
    const arr = Array.from(fileList || []).filter(Boolean);
    const projectFiles = [];
    const standardZips = [];
    const results = await Promise.all(arr.map((f) => sniffStandardZipPack(f)));
    arr.forEach((f, i) => {
      if (results[i] && results[i].isStandardPack) {
        standardZips.push({ file: f, matched: results[i].matched });
      } else {
        projectFiles.push(f);
      }
    });
    return { projectFiles, standardZips };
  }

  function openDetectedStandardZipModal(stdZips) {
    const first = Array.isArray(stdZips) && stdZips[0] ? stdZips[0] : null;
    if (!first || !first.file) return;
    STATE.pendingRefUpload = { kind: 'zip', file: first.file, matched: first.matched || [] };
    $('modal-title').textContent = '检测到标准知识图谱包 (.zip)';
    $('modal-body').innerHTML = `
      <div class="sg-zip-callout" style="margin-bottom:12px;">
        <div class="sg-zip-callout-text">
          <strong>已自动识别标准图谱包《${escHtml(first.file.name)}》</strong><br/>
          包内检测到结构化图谱文件（<code>${escHtml((first.matched || ['standard.json']).slice(0, 3).join(' / '))}</code>）。<br/>
          该压缩包属于<strong>「规范与政策库」</strong>而非项目提资文件，点击下方按钮即可一键热导入规范库并展开全景知识图谱！
        </div>
      </div>
      <label class="sg-scope-check">
        <input type="checkbox" id="sg-zip-global-scope" />
        <span><strong>设为同行业全局共享</strong>（勾选后同行业所有新建与既有项目自动继承该标准图谱）</span>
      </label>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-terra" id="btn-confirm-sniffed-zip" onclick="confirmJsonlImportWithScope()">一键热导入规范库 →</button>`;
    openModal();
  }

  async function redirectStagedStandardZipToRefs() {
    const draft = STATE.uploadDraft;
    const zips = (draft && Array.isArray(draft.detectedStandardZips)) ? [...draft.detectedStandardZips] : [];
    if (!zips.length) return;
    openDetectedStandardZipModal(zips);
  }

  function handleProjectFilesSelected(input) {
    const files = input && input.files ? Array.from(input.files) : [];
    if (files.length) openUploadScopeModal(files);
  }

  async function fetchScopeOptions() {
    if (!STATE.projectId) return null;
    try {
      const res = await apiFetch(projApi('scope-options'));
      if (res && Array.isArray(res.chapters)) {
        STATE.scopeOptions = res;
      }
      return STATE.scopeOptions;
    } catch (_) {
      return STATE.scopeOptions;
    }
  }

  function getNormalizedScopeOptions() {
    if (STATE.scopeOptions && Array.isArray(STATE.scopeOptions.chapters) && STATE.scopeOptions.chapters.length) {
      return STATE.scopeOptions;
    }
    // Fallback synthesized from loaded chapters if endpoint unavailable
    return {
      pack_id: (STATE.project && STATE.project.pack_id) || 'edu-school',
      total_slots: STATE.slots.length,
      chapters: STATE.chapters.map((c) => ({
        chapter_id: c.id,
        seq: c.num,
        title: c.title,
        subsections: [],
        slot_keys: [],
        slot_count: 0,
      })),
    };
  }

  async function openUploadScopeModal(initialFiles = []) {
    if (!STATE.projectId) {
      toast('请先选择或创建项目');
      return;
    }
    const { projectFiles, standardZips } = await partitionStandardZipFiles(initialFiles);
    if (standardZips.length > 0 && projectFiles.length === 0) {
      openDetectedStandardZipModal(standardZips);
      return;
    }
    STATE.uploadDraft = {
      files: projectFiles,
      detectedStandardZips: standardZips,
      folderCat: 'auto',
      importMode: 'extract', // 'extract' | 'verbatim'
      mode: 'all', // 'all' | 'scoped'
      chapters: new Set(),
      subsections: new Set(),
    };
    $('modal-title').textContent = '上传提资文件与输入作用域';
    $('modal-body').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在加载章节作用域与参数绑定...</div>`;
    $('modal-foot').innerHTML = `<button class="btn" onclick="closeModal()">取消</button>`;
    openModal();

    if (!STATE.scopeOptions || !Array.isArray(STATE.scopeOptions.chapters) || !STATE.scopeOptions.chapters.length) {
      await fetchScopeOptions();
    }
    renderUploadScopeModal();
  }

  function computeSelectedScopeStats() {
    const draft = STATE.uploadDraft;
    const opts = getNormalizedScopeOptions();
    if (!draft) return { chCount: 0, subCount: 0, slotCount: opts.total_slots || 0, totalSlots: opts.total_slots || 0 };
    const slotSet = new Set();
    (opts.chapters || []).forEach((ch) => {
      if (draft.chapters.has(ch.chapter_id)) {
        (ch.slot_keys || []).forEach((k) => slotSet.add(k));
      }
    });
    return {
      chCount: draft.chapters.size,
      subCount: draft.subsections.size,
      slotCount: slotSet.size,
      totalSlots: opts.total_slots || STATE.slots.length || 0,
    };
  }

  function renderUploadScopeModal() {
    const draft = STATE.uploadDraft;
    if (!draft) return;
    const opts = getNormalizedScopeOptions();
    const chapters = opts.chapters || [];
    const stats = computeSelectedScopeStats();

    const filesHtml = draft.files.length ? `
      <div class="upload-file-list">
        ${draft.files.map((f, idx) => `
          <span class="upload-file-chip">
            <span>${escHtml(f.name)}</span>
            <span style="font-size:11.5px;color:var(--ink-3);font-weight:500;">${f.size ? `${Math.max(1, Math.round(f.size / 1024))}KB` : ''}</span>
            <button type="button" title="移除" onclick="removeUploadDraftFile(${idx})">✕</button>
          </span>`).join('')}
      </div>` : '';

    const treeHtml = chapters.map((ch) => {
      const cid = ch.chapter_id;
      const checked = draft.chapters.has(cid);
      const subs = Array.isArray(ch.subsections) ? ch.subsections : [];
      const seqLabel = ch.seq ? `第${ch.seq}章 ` : '';
      return `
        <div class="scope-ch">
          <label class="scope-ch-head">
            <span class="scope-ch-head-left">
              <input type="checkbox" ${checked ? 'checked' : ''} onchange="toggleScopeChapter('${escAttr(cid)}')" />
              <span>${escHtml(seqLabel + (ch.title || cid))}</span>
            </span>
            <span class="pill ${checked ? 'warn' : 'neutral'}" style="font-size:11.5px;">${escHtml(ch.slot_count ?? (ch.slot_keys ? ch.slot_keys.length : 0))} 项参数</span>
          </label>
          ${subs.length ? `
            <div class="scope-subs">
              ${subs.map((sub) => {
                const sid = typeof sub === 'string' ? sub : (sub.id || sub.title);
                const stitle = typeof sub === 'string' ? sub : (sub.title || sub.id);
                const sChecked = draft.subsections.has(sid);
                return `<span class="scope-sub-chip ${sChecked ? 'checked' : ''}" onclick="toggleScopeSubsection('${escJsArg(cid)}','${escJsArg(sid)}')">${sChecked ? '✓ ' : ''}${escHtml(stitle)}</span>`;
              }).join('')}
            </div>` : ''}
        </div>`;
    }).join('');

    const isVerbatim = draft.importMode === 'verbatim';
    const isScopedEmpty = !isVerbatim && draft.mode === 'scoped' && stats.chCount === 0;
    const summaryBanner = isVerbatim
      ? '设计院方案直嵌：完整保留七大专业原文、合并单元格详表与内嵌工程图至对应章节；同名数值冲突表同时保留不选边，缺试验处诚实标记待补'
      : (draft.mode === 'all'
        ? `✓ 全文通用输入：将扫描项目全部 ${stats.totalSlots} 项参数（适合立项批复、总方案与投资估算）`
        : (stats.chCount > 0
          ? `已选 ${stats.chCount} 章${stats.subCount ? `（${stats.subCount} 处子章节）` : ''} · 定向抽取 ${stats.slotCount} 个相关参数（杜绝跨章串数）`
          : '请至少勾选 1 个章节或子章节，或切换为「全文（ALL）」'));

    const sniffedZips = Array.isArray(draft.detectedStandardZips) ? draft.detectedStandardZips : [];
    const zipCalloutHtml = sniffedZips.length ? `
      <div class="sg-zip-callout">
        <div class="sg-zip-callout-text">
          <strong>检测到标准知识图谱包</strong>（${escHtml(sniffedZips.map((z) => z.file.name).join('、'))}），已自动分流避免误传提资库！
        </div>
        <button type="button" class="btn btn-xs btn-terra" onclick="redirectStagedStandardZipToRefs()">一键热导入规范库 →</button>
      </div>` : '';

    $('modal-title').textContent = '上传提资文件与输入作用域';
    $('modal-body').innerHTML = `
      ${zipCalloutHtml}
      <div class="prov-section" style="margin-bottom:11px;">
        <div class="prov-label">
          <span>1. 选择提资文件（支持单文件 / 多文件批量）与归档目录</span>
          <span class="pill neutral">已选 ${draft.files.length} 份</span>
        </div>
        <div class="upload-modal-drop" id="upload-modal-drop" onclick="triggerUploadModalFilePicker()">
          <div><strong>点击选择或拖拽提资文件至此</strong></div>
          <div style="font-size:11.5px;color:var(--ink-3);margin-top:2px;">支持 PDF / DOCX / XLSX / MD / TXT，拖入标准图谱包 (.zip) 将自动引导热导入规范库</div>
        </div>
        <input type="file" id="upload-scope-file-input" multiple accept=".pdf,.docx,.xlsx,.md,.txt,.zip" style="display:none;" onchange="handleUploadModalFilesAdded(this)" />
        ${filesHtml}
        <div style="display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap;">
          <label for="upload-scope-folder" style="font-size:11.5px;font-weight:600;color:var(--ink-2);">归档目录：</label>
          <select id="upload-scope-folder" class="wselect" style="flex:1;min-width:190px;" onchange="setUploadDraftFolder(this.value)">
            <option value="auto" ${draft.folderCat === 'auto' ? 'selected' : ''}>智能自动归类（4 大目录）</option>
            <option value="立项与规划批复" ${draft.folderCat === '立项与规划批复' ? 'selected' : ''}>立项与规划批复</option>
            <option value="方案设计提资" ${draft.folderCat === '方案设计提资' ? 'selected' : ''}>方案设计提资</option>
            <option value="地勘与专项评估" ${draft.folderCat === '地勘与专项评估' ? 'selected' : ''}>地勘与专项评估</option>
            <option value="专家评审纪要" ${draft.folderCat === '专家评审纪要' ? 'selected' : ''}>专家评审纪要</option>
          </select>
        </div>
      </div>

      <div class="prov-label" style="margin-bottom:6px;">2. 导入方式</div>
      <div class="scope-mode-bar" style="margin-bottom:10px;">
        <button type="button" class="scope-mode-btn ${!isVerbatim ? 'active' : ''}" id="import-mode-extract" onclick="setUploadImportMode('extract')">
          <div style="font-size:12.5px;font-weight:700;">参数抽取（默认）</div>
          <div class="sm-sub">抽取数值、文号与指标进差异裁决台（适合立项/估算/纪要）</div>
        </button>
        <button type="button" class="scope-mode-btn ${isVerbatim ? 'active' : ''}" id="import-mode-verbatim" onclick="setUploadImportMode('verbatim')">
          <div style="font-size:12.5px;font-weight:700;">设计院方案直嵌 (.docx)</div>
          <div class="sm-sub">无损保留专业原文、复杂表格与内嵌图纸，不覆写细节</div>
        </button>
      </div>

      ${!isVerbatim ? `
      <div class="prov-label" style="margin-bottom:6px;">3. 输入作用域（按章节限定抽取范围，防止跨章串数）</div>
      <div class="scope-mode-bar">
        <button type="button" class="scope-mode-btn ${draft.mode === 'all' ? 'active' : ''}" id="scope-mode-all" onclick="setUploadScopeMode('all')">
          <div style="font-size:12.5px;font-weight:700;">全文（ALL · 默认）</div>
          <div class="sm-sub">扫描项目全部参数，适合立项批复、总方案与投资估算</div>
        </button>
        <button type="button" class="scope-mode-btn ${draft.mode === 'scoped' ? 'active' : ''}" id="scope-mode-scoped" onclick="setUploadScopeMode('scoped')">
          <div style="font-size:12.5px;font-weight:700;">定向章节 / 子章节</div>
          <div class="sm-sub">精准勾选目标章节与子节，仅抽取相关参数防误串</div>
        </button>
      </div>

      ${draft.mode === 'scoped' ? `<div class="scope-tree" id="upload-scope-tree">${treeHtml}</div>` : ''}` : ''}

      <div class="prov-check ${isScopedEmpty ? 'warn' : 'ok'}" id="upload-scope-summary" style="margin-top:10px;margin-bottom:0;">
        ${escHtml(summaryBanner)}
      </div>`;

    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-terra" id="btn-confirm-scoped-upload" onclick="confirmUploadWithScope()" ${isScopedEmpty ? 'disabled' : ''}>
        ${isVerbatim ? '开始直嵌设计方案' : `✓ 上传并按作用域解析抽取${draft.files.length > 1 ? ` (${draft.files.length} 份)` : ''}`}
      </button>`;

    // Bind drag-drop inside modal dropbox
    const md = $('upload-modal-drop');
    if (md) {
      ['dragenter', 'dragover'].forEach((ev) => md.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); md.classList.add('dragover'); }));
      ['dragleave', 'drop'].forEach((ev) => md.addEventListener(ev, (e) => { e.preventDefault(); e.stopPropagation(); md.classList.remove('dragover'); }));
      md.addEventListener('drop', async (e) => {
        const fs = e.dataTransfer && e.dataTransfer.files ? Array.from(e.dataTransfer.files) : [];
        if (fs.length && STATE.uploadDraft) {
          const { projectFiles, standardZips } = await partitionStandardZipFiles(fs);
          if (standardZips.length > 0 && projectFiles.length === 0 && STATE.uploadDraft.files.length === 0) {
            openDetectedStandardZipModal(standardZips);
            return;
          }
          if (projectFiles.length) STATE.uploadDraft.files.push(...projectFiles);
          if (standardZips.length) {
            STATE.uploadDraft.detectedStandardZips = [...(STATE.uploadDraft.detectedStandardZips || []), ...standardZips];
          }
          renderUploadScopeModal();
        }
      });
    }
  }

  function triggerUploadModalFilePicker() {
    const inp = $('upload-scope-file-input');
    if (inp) { inp.value = ''; inp.click(); }
  }

  async function handleUploadModalFilesAdded(input) {
    const fs = input && input.files ? Array.from(input.files) : [];
    if (fs.length && STATE.uploadDraft) {
      const { projectFiles, standardZips } = await partitionStandardZipFiles(fs);
      if (standardZips.length > 0 && projectFiles.length === 0 && STATE.uploadDraft.files.length === 0) {
        openDetectedStandardZipModal(standardZips);
        return;
      }
      if (projectFiles.length) STATE.uploadDraft.files.push(...projectFiles);
      if (standardZips.length) {
        STATE.uploadDraft.detectedStandardZips = [...(STATE.uploadDraft.detectedStandardZips || []), ...standardZips];
      }
      renderUploadScopeModal();
    }
  }

  function removeUploadDraftFile(idx) {
    if (!STATE.uploadDraft) return;
    STATE.uploadDraft.files.splice(idx, 1);
    renderUploadScopeModal();
  }

  function setUploadDraftFolder(cat) {
    if (!STATE.uploadDraft) return;
    STATE.uploadDraft.folderCat = cat || 'auto';
  }

  function setUploadScopeMode(mode) {
    if (!STATE.uploadDraft) return;
    STATE.uploadDraft.mode = mode === 'scoped' ? 'scoped' : 'all';
    renderUploadScopeModal();
  }

  function toggleScopeChapter(chapterId) {
    const draft = STATE.uploadDraft;
    if (!draft) return;
    const opts = getNormalizedScopeOptions();
    const ch = (opts.chapters || []).find((c) => c.chapter_id === chapterId);
    const subs = (ch && Array.isArray(ch.subsections)) ? ch.subsections.map((s) => (typeof s === 'string' ? s : (s.id || s.title))) : [];
    if (draft.chapters.has(chapterId)) {
      draft.chapters.delete(chapterId);
      subs.forEach((sid) => draft.subsections.delete(sid));
    } else {
      draft.chapters.add(chapterId);
      subs.forEach((sid) => draft.subsections.add(sid));
    }
    renderUploadScopeModal();
  }

  function toggleScopeSubsection(chapterId, subId) {
    const draft = STATE.uploadDraft;
    if (!draft) return;
    if (draft.subsections.has(subId)) {
      draft.subsections.delete(subId);
      const opts = getNormalizedScopeOptions();
      const ch = (opts.chapters || []).find((c) => c.chapter_id === chapterId);
      const subs = (ch && Array.isArray(ch.subsections)) ? ch.subsections.map((s) => (typeof s === 'string' ? s : (s.id || s.title))) : [];
      if (!subs.some((sid) => draft.subsections.has(sid))) {
        draft.chapters.delete(chapterId);
      }
    } else {
      draft.subsections.add(subId);
      draft.chapters.add(chapterId);
    }
    renderUploadScopeModal();
  }

  function setUploadImportMode(mode) {
    if (!STATE.uploadDraft) return;
    STATE.uploadDraft.importMode = mode === 'verbatim' ? 'verbatim' : 'extract';
    renderUploadScopeModal();
  }

  async function confirmUploadWithScope() {
    const draft = STATE.uploadDraft;
    if (!draft) return;
    if (!draft.files.length) {
      toast('请先选择至少 1 份提资文件');
      $('upload-scope-file-input')?.click();
      return;
    }
    const filesToUpload = [...draft.files];
    const folderCat = draft.folderCat || 'auto';
    if (draft.importMode === 'verbatim') {
      const docxFiles = filesToUpload.filter((f) => /\.docx$/i.test(f.name));
      if (!docxFiles.length) {
        toast('设计院方案直嵌当前仅支持 .docx 文件');
        return;
      }
      closeModal();
      await uploadVerbatimDesignFiles(docxFiles, { folderCat });
      return;
    }
    if (draft.mode === 'scoped' && draft.chapters.size === 0) {
      toast('请至少勾选 1 个章节或子章节，或切换为「全文」');
      return;
    }
    const targetScope = draft.mode === 'scoped'
      ? { mode: 'scoped', chapters: Array.from(draft.chapters), subsections: Array.from(draft.subsections) }
      : { mode: 'all', chapters: [], subsections: [] };

    closeModal();
    await uploadProjectFiles(filesToUpload, { targetScope, folderCat });
  }

  async function uploadVerbatimDesignFiles(fileList, opts = {}) {
    if (!STATE.projectId || !fileList.length) return;
    const results = [];
    const errs = [];
    openUploadProgressModal({
      title: '正在直嵌设计院方案原文与附图',
      files: fileList,
      steps: ['校验文档结构', '拆分专业与保留详表', '抽取图件入库', '冲突与缺口核查'],
      hint: '正在无损保留专业原文、合并单元格详表与内嵌图纸...',
    });
    updateUploadProgress({ pct: 22, step: 2, stageDesc: '解析专业章节树与原始表格...' });
    for (let i = 0; i < fileList.length; i++) {
      const f = fileList[i];
      setUploadFileStatus(i, 'parsing', `正在直嵌 ${f.name}...`);
      try {
        const fd = new FormData();
        fd.append('file', f);
        fd.append('folder_cat', opts.folderCat && opts.folderCat !== 'auto' ? opts.folderCat : '方案设计提资');
        const res = await fetch(projApi('files/upload-verbatim'), { method: 'POST', body: fd });
        const payload = await res.json();
        if (!res.ok) throw new Error((payload && (payload.error || payload.message)) || `HTTP ${res.status}`);
        results.push(payload);
        setUploadFileStatus(i, 'done', `直嵌 ${payload.sections_assembled} 节 · ${payload.total_tables} 表 · ${payload.total_images} 图`);
      } catch (err) {
        errs.push({ filename: f.name, error: err.message });
        setUploadFileStatus(i, 'error', err.message);
      }
    }
    updateUploadProgress({ pct: 100, step: 4, stageDesc: errs.length ? `完成（${errs.length} 份失败）` : '直嵌完成' });
    setTimeout(() => closeUploadProgressModal(), 450);

    await Promise.all([refreshFilesAndDiffs(), fetchMediaAssets()]);
    if (results.length) {
      const firstCh = (results[0].chapters_touched && results[0].chapters_touched[0]) || 'ch05';
      await loadChapter(firstCh);
      renderVerbatimReceiptModal(results, errs);
    } else if (errs.length) {
      toast(`直嵌失败：${errs[0].error}`, 4000);
    }
  }

  function renderVerbatimReceiptModal(results, errs) {
    const sumSec = results.reduce((a, r) => a + (r.sections_assembled || 0), 0);
    const sumChars = results.reduce((a, r) => a + (r.total_chars || 0), 0);
    const sumTbl = results.reduce((a, r) => a + (r.total_tables || 0), 0);
    const sumImg = results.reduce((a, r) => a + (r.total_images || 0), 0);
    const conflicts = results.flatMap((r) => r.table_conflicts || []);
    const gaps = results.flatMap((r) => r.missing_gaps || []);
    const sup = results.flatMap((r) => r.superseded_standards || []);
    $('modal-title').textContent = '设计院方案直嵌完成';
    $('modal-body').innerHTML = `
      <div class="prov-check ok" style="margin-bottom:10px;">
        已无损直嵌 <strong>${sumSec}</strong> 个专业小节（约 <strong>${sumChars.toLocaleString()}</strong> 字）、保留 <strong>${sumTbl}</strong> 张原始详表、入库 <strong>${sumImg}</strong> 张工程图件。
      </div>
      ${conflicts.length ? `<div class="prov-check warn" style="margin-bottom:10px;"><strong>检出 ${conflicts.length} 处同名原表数值冲突（已同时保留双表，未自动选边）</strong><ul style="margin:6px 0 0 18px;">${conflicts.map((c) => `<li>${escHtml(c.caption)}：${escHtml((c.differences || []).slice(0, 2).join('；') || c.resolution_rule)}</li>`).join('')}</ul></div>` : ''}
      ${gaps.length ? `<div class="prov-check warn" style="margin-bottom:10px;"><strong>检出 ${gaps.length} 处原件未决/待补试验项（严禁编造）</strong><ul style="margin:6px 0 0 18px;">${gaps.slice(0, 6).map((g) => `<li>${escHtml(g.gap_type)}：${escHtml(g.excerpt)}</li>`).join('')}</ul></div>` : ''}
      ${sup.length ? `<div class="prov-check warn" style="margin-bottom:10px;"><strong>检出 ${sup.length} 处废止旧标准引用提醒</strong><ul style="margin:6px 0 0 18px;">${sup.slice(0, 6).map((s) => `<li>${escHtml(s.old_std)} → 建议升级为现行 ${escHtml(s.new_std)}</li>`).join('')}</ul></div>` : ''}
      ${errs.length ? `<div class="prov-check err">失败文件：${errs.map((e) => `${escHtml(e.filename)}（${escHtml(e.error)}）`).join('；')}</div>` : ''}
    `;
    $('modal-foot').innerHTML = `<button class="btn btn-dark" onclick="closeModal()">查看正文</button>`;
    openModal();
  }

  /* ==================== PROJECT MEDIA ASSET LIBRARY (v1.2.0) ==================== */

  async function fetchMediaAssets() {
    if (!STATE.projectId) return [];
    try {
      const res = await apiFetch(projApi('media'));
      STATE.mediaAssets = (res && Array.isArray(res.assets)) ? res.assets : [];
      renderMediaAssetsPanel();
      return STATE.mediaAssets;
    } catch (_) {
      STATE.mediaAssets = [];
      renderMediaAssetsPanel();
      return [];
    }
  }

  function renderMediaAssetsPanel() {
    const cntEl = $('media-assets-count');
    const root = $('media-assets-root');
    const assets = Array.isArray(STATE.mediaAssets) ? STATE.mediaAssets : [];
    if (cntEl) cntEl.textContent = String(assets.length);
    if (!root) return;
    if (!assets.length) {
      root.innerHTML = `<div class="media-empty">暂无图件。上传设计院方案 (.docx) 可自动抽取附图，或点右上角手动上传图纸。</div>`;
      return;
    }
    root.innerHTML = assets.map((a) => {
      const label = a.fig_no ? `${a.fig_no} ${a.caption || ''}` : (a.caption || '工程附图');
      return `
        <div class="media-card" title="${escAttr(label)}">
          <img class="media-thumb" src="${escAttr(a.url || '')}" alt="${escAttr(label)}" loading="lazy" onclick="previewMediaAsset('${escAttr(a.id)}')" />
          <div class="media-card-meta">
            <div class="media-card-name">${escHtml(a.fig_no || '附图')}</div>
            <div class="media-card-cap">${escHtml(a.caption || '未命名图件')}</div>
          </div>
          <div class="media-card-actions">
            <button type="button" class="btn btn-xs" onclick="insertMediaAssetToChapter('${escAttr(a.id)}')">插图</button>
            <button type="button" class="btn btn-xs" onclick="deleteMediaAssetItem('${escAttr(a.id)}','${escJsArg(label)}',event)" title="删除图件">${uiIco('trash', 'ui-ico-xs')}</button>
          </div>
        </div>`;
    }).join('');
  }

  function triggerMediaUpload() {
    const inp = $('media-file-input');
    if (inp) { inp.value = ''; inp.click(); }
  }

  async function handleMediaFileSelected(input) {
    const file = input && input.files && input.files[0];
    if (!file || !STATE.projectId) return;
    try {
      const fd = new FormData();
      fd.append('file', file);
      fd.append('target_chapter', STATE.activeChapterId || 'ch05');
      fd.append('caption', file.name.replace(/\.[^.]+$/, ''));
      const res = await fetch(projApi('media/upload'), { method: 'POST', body: fd });
      const payload = await res.json();
      if (!res.ok) throw new Error((payload && (payload.error || payload.message)) || `HTTP ${res.status}`);
      await fetchMediaAssets();
      toast('已上传图件至项目图件资产库');
    } catch (err) {
      toast(`上传图件失败：${err.message}`, 3500);
    }
  }

  function previewMediaAsset(assetId) {
    const a = (STATE.mediaAssets || []).find((x) => x.id === assetId);
    if (!a) return;
    const label = a.fig_no ? `${a.fig_no} ${a.caption || ''}` : (a.caption || '工程附图');
    $('modal-title').textContent = label;
    $('modal-body').innerHTML = `
      <div style="text-align:center;">
        <img src="${escAttr(a.url || '')}" alt="${escAttr(label)}" style="max-width:100%;max-height:62vh;border-radius:8px;border:1px solid var(--glass-border-strong);" />
        <div style="margin-top:8px;font-size:12px;color:var(--ink-3);">归属章节：${escHtml(a.target_chapter || 'ch05')} · 尺寸：${a.width || '-'} × ${a.height || '-'} px</div>
      </div>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">关闭</button>
      <button class="btn btn-dark" onclick="closeModal();insertMediaAssetToChapter('${escAttr(a.id)}')">插入当前章节</button>`;
    openModal();
  }

  async function insertMediaAssetToChapter(assetId) {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi(`media/${encodeURIComponent(assetId)}/insert`), {
        method: 'POST',
        body: { chapter_id: STATE.activeChapterId || 'ch05', block_id: STATE.activeBlockId || '' },
      });
      await loadChapter(res.chapter_id || STATE.activeChapterId || 'ch05');
      toast(res.locked_protected ? '目标段已锁定，已生成插图修订建议卡' : '已将工程附图插入当前章节');
    } catch (err) {
      toast(`插图失败：${err.message}`, 3500);
    }
  }

  async function deleteMediaAssetItem(assetId, label, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    armOrExecuteDelete(`media:${assetId}`, label || assetId, async () => {
      try {
        await apiFetch(projApi(`media/${encodeURIComponent(assetId)}`), { method: 'DELETE' });
        await fetchMediaAssets();
        toast('已删除图件');
      } catch (err) {
        toast(`删除图件失败：${err.message}`, 3500);
      }
    }, renderMediaAssetsPanel);
  }

  /* ==================== APPLE GLASS UPLOAD & PARSE PROGRESS MODAL ==================== */

  const UPLOAD_PROGRESS_STATE = {
    open: false,
    startedAt: 0,
    uploadDoneAt: 0,
    pct: 0,
    step: 1,
    steps: [],
    files: [],
    timer: null,
    error: null,
    hint: '',
    title: '',
    stageDesc: '',
  };

  function formatBytesShort(bytes) {
    const n = Number(bytes || 0);
    if (!Number.isFinite(n) || n <= 0) return '0 B';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function ensureUploadProgressOverlay() {
    let overlay = $('upload-progress-overlay');
    if (overlay) return overlay;
    overlay = document.createElement('div');
    overlay.id = 'upload-progress-overlay';
    overlay.className = 'upload-progress-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-labelledby', 'upm-title');
    overlay.innerHTML = `
      <div class="upload-progress-card" id="upload-progress-card">
        <div class="upm-head">
          <div class="upm-title-wrap">
            <span class="upm-icon-badge" id="upm-icon-badge" aria-hidden="true">${uiIco('file')}</span>
            <div>
              <div class="upm-title" id="upm-title">正在上传并解析提资文件</div>
              <div class="upm-stage-desc" id="upm-stage-desc">正在建立安全传输通道…</div>
            </div>
          </div>
          <span class="upm-elapsed-pill" id="upm-elapsed">已用时 0.0s</span>
        </div>

        <div class="upm-meter-row">
          <div class="upm-pct-num" id="upm-pct">0%</div>
          <div class="upm-bar-track">
            <div class="upm-bar-fill" id="upm-bar-fill" style="width:0%;"></div>
          </div>
        </div>

        <div class="upm-steps" id="upm-steps"></div>
        <div class="upm-file-list" id="upm-file-list"></div>

        <div class="upm-hint" id="upm-hint"></div>
        <div class="upm-error-box" id="upm-error" style="display:none;"></div>
        <div class="upm-foot" id="upm-foot" style="display:none;">
          <button type="button" class="btn btn-dark" id="btn-upload-progress-close" onclick="closeUploadProgressModal()">关闭</button>
        </div>
      </div>`;
    // Block backdrop clicks while upload/parse is actively running
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay && UPLOAD_PROGRESS_STATE.error) {
        closeUploadProgressModal();
      }
    });
    document.body.appendChild(overlay);
    return overlay;
  }

  function renderUploadProgressModal() {
    const overlay = ensureUploadProgressOverlay();
    const st = UPLOAD_PROGRESS_STATE;
    const pctClamped = Math.max(0, Math.min(100, Math.round(st.pct)));
    const elapsedSec = st.startedAt ? ((Date.now() - st.startedAt) / 1000).toFixed(1) : '0.0';

    const titleEl = $('upm-title');
    if (titleEl) titleEl.textContent = st.title || '正在上传并解析文件';
    const descEl = $('upm-stage-desc');
    if (descEl) descEl.textContent = st.stageDesc || '';
    const elapsedEl = $('upm-elapsed');
    if (elapsedEl) elapsedEl.textContent = `已用时 ${elapsedSec}s`;

    const pctEl = $('upm-pct');
    if (pctEl) {
      pctEl.textContent = `${pctClamped}%`;
      pctEl.classList.toggle('is-done', pctClamped >= 100 && !st.error);
      pctEl.classList.toggle('is-err', Boolean(st.error));
    }
    const barEl = $('upm-bar-fill');
    if (barEl) {
      barEl.style.width = `${pctClamped}%`;
      barEl.classList.toggle('is-done', pctClamped >= 100 && !st.error);
      barEl.classList.toggle('is-err', Boolean(st.error));
    }

    const stepsEl = $('upm-steps');
    if (stepsEl) {
      stepsEl.innerHTML = st.steps.map((label, idx) => {
        const num = idx + 1;
        const isDone = !st.error && (pctClamped >= 100 || num < st.step);
        const isActive = !st.error && pctClamped < 100 && num === st.step;
        const cls = isDone ? 'is-done' : (isActive ? 'is-active' : '');
        return `
          <div class="upm-step ${cls}">
            <span class="upm-step-dot">${isDone ? '✓' : (isActive ? '<span class="spinner"></span>' : num)}</span>
            <span class="upm-step-label">${escHtml(label)}</span>
          </div>`;
      }).join('');
    }

    const listEl = $('upm-file-list');
    if (listEl) {
      const badgeMap = {
        pending: ['neutral', '排队中'],
        uploading: ['warn', '上传中'],
        parsing: ['ok', '解析抽取中'],
        done: ['green', '✓ 完成'],
        error: ['err', '✕ 失败'],
      };
      listEl.innerHTML = st.files.map((f) => {
        const [bCls, bTxt] = badgeMap[f.status] || badgeMap.uploading;
        return `
          <div class="upm-file-row">
            <div class="upm-file-main">
              <span class="upm-file-name" title="${escAttr(f.name)}">${escHtml(f.name)}</span>
              <span class="upm-file-size">${escHtml(formatBytesShort(f.size))}</span>
            </div>
            <span class="pill ${bCls}">${escHtml(bTxt)}</span>
          </div>`;
      }).join('');
    }

    const hintEl = $('upm-hint');
    if (hintEl) {
      hintEl.textContent = st.hint || '';
      hintEl.style.display = (st.hint && !st.error) ? 'block' : 'none';
    }

    const errEl = $('upm-error');
    const footEl = $('upm-foot');
    if (errEl && footEl) {
      if (st.error) {
        errEl.style.display = 'block';
        errEl.innerHTML = `<strong>处理未完成：</strong><span>${escHtml(st.error)}</span>`;
        footEl.style.display = 'flex';
      } else {
        errEl.style.display = 'none';
        errEl.innerHTML = '';
        footEl.style.display = 'none';
      }
    }

    overlay.classList.toggle('open', st.open);
  }

  function showUploadProgressModal(opts = {}) {
    if (UPLOAD_PROGRESS_STATE.timer) {
      clearInterval(UPLOAD_PROGRESS_STATE.timer);
      UPLOAD_PROGRESS_STATE.timer = null;
    }
    const files = Array.from(opts.files || []).filter(Boolean).map((f) => ({
      name: String(f.name || '未命名文件'),
      size: Number(f.size || 0),
      status: 'uploading',
    }));
    UPLOAD_PROGRESS_STATE.open = true;
    UPLOAD_PROGRESS_STATE.startedAt = Date.now();
    UPLOAD_PROGRESS_STATE.uploadDoneAt = 0;
    UPLOAD_PROGRESS_STATE.pct = 4;
    UPLOAD_PROGRESS_STATE.step = 1;
    UPLOAD_PROGRESS_STATE.steps = Array.isArray(opts.steps) && opts.steps.length === 4
      ? opts.steps
      : ['1. 上传传输', '2. 文档解析与扫描检测', '3. 抽取参数与冲突比对', '4. 同步进入差异裁决'];
    UPLOAD_PROGRESS_STATE.files = files;
    UPLOAD_PROGRESS_STATE.error = null;
    UPLOAD_PROGRESS_STATE.title = opts.title || `正在上传并解析提资文件（${files.length} 份）`;
    UPLOAD_PROGRESS_STATE.stageDesc = opts.stageDesc || '正在上传文件至工作台引擎…';
    UPLOAD_PROGRESS_STATE.hint = opts.hint || '正在解析提资并比对项目指标，完成后将自动打开「差异裁决台」，请稍候勿切换页面…';

    const iconEl = $('upm-icon-badge') || ensureUploadProgressOverlay().querySelector('#upm-icon-badge');
    if (iconEl) iconEl.innerHTML = uiIco(opts.iconName || 'file');

    renderUploadProgressModal();

    // Tick elapsed stopwatch + smooth asymptotic parse progression after upload finishes
    UPLOAD_PROGRESS_STATE.timer = setInterval(() => {
      if (!UPLOAD_PROGRESS_STATE.open || UPLOAD_PROGRESS_STATE.error) return;
      if (UPLOAD_PROGRESS_STATE.uploadDoneAt > 0 && UPLOAD_PROGRESS_STATE.pct < 90) {
        const parseSec = (Date.now() - UPLOAD_PROGRESS_STATE.uploadDoneAt) / 1000;
        const smoothPct = 32 + 58 * (1 - Math.exp(-parseSec / 7.5));
        UPLOAD_PROGRESS_STATE.pct = Math.max(UPLOAD_PROGRESS_STATE.pct, Math.min(89.5, smoothPct));
        if (UPLOAD_PROGRESS_STATE.pct >= 58 && UPLOAD_PROGRESS_STATE.step < 3) {
          UPLOAD_PROGRESS_STATE.step = 3;
          UPLOAD_PROGRESS_STATE.stageDesc = opts.step3Desc || '正在抽取关键工程指标并与既有参数比对差异…';
        }
      }
      renderUploadProgressModal();
    }, 200);
  }

  function updateUploadProgress(patch = {}) {
    if (!UPLOAD_PROGRESS_STATE.open) return;
    if (typeof patch.pct === 'number') {
      UPLOAD_PROGRESS_STATE.pct = Math.max(UPLOAD_PROGRESS_STATE.pct, Math.min(100, patch.pct));
    }
    if (typeof patch.step === 'number') UPLOAD_PROGRESS_STATE.step = patch.step;
    if (typeof patch.stageDesc === 'string') UPLOAD_PROGRESS_STATE.stageDesc = patch.stageDesc;
    if (typeof patch.hint === 'string') UPLOAD_PROGRESS_STATE.hint = patch.hint;
    if (patch.uploadDone && !UPLOAD_PROGRESS_STATE.uploadDoneAt) {
      UPLOAD_PROGRESS_STATE.uploadDoneAt = Date.now();
    }
    if (patch.fileStatus) {
      UPLOAD_PROGRESS_STATE.files.forEach((f) => { f.status = patch.fileStatus; });
    }
    if (patch.error) {
      UPLOAD_PROGRESS_STATE.error = String(patch.error);
      UPLOAD_PROGRESS_STATE.stageDesc = '处理中断，请查看下方错误详情';
      UPLOAD_PROGRESS_STATE.files.forEach((f) => {
        if (f.status !== 'done') f.status = 'error';
      });
      if (UPLOAD_PROGRESS_STATE.timer) {
        clearInterval(UPLOAD_PROGRESS_STATE.timer);
        UPLOAD_PROGRESS_STATE.timer = null;
      }
    }
    renderUploadProgressModal();
  }

  function closeUploadProgressModal() {
    if (UPLOAD_PROGRESS_STATE.timer) {
      clearInterval(UPLOAD_PROGRESS_STATE.timer);
      UPLOAD_PROGRESS_STATE.timer = null;
    }
    UPLOAD_PROGRESS_STATE.open = false;
    UPLOAD_PROGRESS_STATE.error = null;
    const overlay = $('upload-progress-overlay');
    if (overlay) overlay.classList.remove('open');
  }

  function xhrUploadFormData(path, formData, opts = {}) {
    const cleanPath = String(path).replace(/^\/+/, '');
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open(opts.method || 'POST', cleanPath, true);
      xhr.withCredentials = true;

      if (xhr.upload) {
        xhr.upload.onprogress = (ev) => {
          if (typeof opts.onUploadProgress === 'function') {
            const total = ev.lengthComputable && ev.total > 0 ? ev.total : (opts.fallbackTotalBytes || 0);
            const loaded = ev.loaded || 0;
            const ratio = total > 0 ? Math.min(1, loaded / total) : 0.5;
            opts.onUploadProgress({ loaded, total, ratio, lengthComputable: ev.lengthComputable });
          }
        };
        xhr.upload.onload = () => {
          if (typeof opts.onUploadDone === 'function') {
            opts.onUploadDone();
          }
        };
      }

      xhr.onload = () => {
        if (xhr.status === 401) {
          handleAuthExpired();
          const authErr = new Error('登录会话已过期，正在跳转登录页…');
          authErr.status = 401;
          reject(authErr);
          return;
        }
        const ct = String(xhr.getResponseHeader('content-type') || '').toLowerCase();
        let payload = null;
        if (ct.includes('application/json')) {
          try { payload = JSON.parse(xhr.responseText || 'null'); } catch (_) { payload = null; }
        } else {
          try { payload = JSON.parse(xhr.responseText || 'null'); } catch (_) { payload = { text: xhr.responseText || '' }; }
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(payload);
        } else {
          const msg = (payload && (payload.error || payload.message)) || `上传或解析失败 (HTTP ${xhr.status})`;
          const err = new Error(msg);
          err.status = xhr.status;
          err.payload = payload;
          reject(err);
        }
      };

      xhr.onerror = () => {
        reject(new Error('网络连接中断或服务暂时不可达，请检查网络后重试'));
      };
      xhr.ontimeout = () => {
        reject(new Error('文件解析超时，请拆分过大文件或稍后重试'));
      };
      xhr.onabort = () => {
        reject(new Error('上传已被中止'));
      };

      xhr.send(formData);
    });
  }

  async function runUploadWithProgressModal(config) {
    const files = Array.from(config.files || []).filter(Boolean);
    const totalBytes = files.reduce((acc, f) => acc + Number(f.size || 0), 0);
    showUploadProgressModal({
      title: config.title,
      icon: config.icon,
      files,
      steps: config.steps,
      stageDesc: config.step1Desc || '正在上传文件至工作台引擎…',
      step3Desc: config.step3Desc,
      hint: config.hint,
    });

    try {
      const res = await xhrUploadFormData(config.url, config.formData, {
        fallbackTotalBytes: totalBytes,
        onUploadProgress: ({ loaded, total, ratio }) => {
          const pct = Math.round(4 + ratio * 28); // 4% -> 32%
          const bytesInfo = total > 0
            ? `（${formatBytesShort(Math.min(loaded, total))} / ${formatBytesShort(total)}）`
            : '';
          updateUploadProgress({
            pct,
            step: 1,
            stageDesc: `${config.step1Desc || '正在传输文件'}${bytesInfo}`,
            fileStatus: 'uploading',
          });
        },
        onUploadDone: () => {
          updateUploadProgress({
            pct: 34,
            step: 2,
            uploadDone: true,
            stageDesc: config.step2Desc || '文件传输完成，正在解析文档内容与扫描件检测…',
            fileStatus: 'parsing',
          });
        },
      });

      updateUploadProgress({
        pct: 92,
        step: 4,
        stageDesc: config.step4Desc || '解析完成，正在同步项目文件库与全链路溯源…',
      });

      if (typeof config.afterUpload === 'function') {
        await config.afterUpload(res);
      }

      updateUploadProgress({
        pct: 100,
        step: 4,
        stageDesc: config.doneDesc || '✓ 全部处理完成！',
        fileStatus: 'done',
      });

      await new Promise((r) => setTimeout(r, 260));
      closeUploadProgressModal();
      return res;
    } catch (err) {
      updateUploadProgress({ error: err && err.message ? err.message : '上传或解析失败' });
      throw err;
    }
  }

  async function uploadProjectFiles(fileList, opts = {}) {
    if (!STATE.projectId) {
      toast('请先选择或创建项目');
      return;
    }
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length) return;
    switchLeftTab('files');

    const targetScope = opts.targetScope || { mode: 'all', chapters: [], subsections: [] };
    const scopeJson = JSON.stringify(targetScope);
    const folderCat = opts.folderCat || 'auto';
    const scopeTag = targetScope.mode === 'scoped' && targetScope.chapters && targetScope.chapters.length
      ? `（定向：${targetScope.chapters.join(', ')}）` : '';

    // Multi-file batch upload via POST api/projects/:id/files/upload-batch
    if (files.length > 1) {
      if (STATE.isUploadingBatch) {
        toast('正在批量解析提资文件，请稍候...');
        return;
      }
      STATE.isUploadingBatch = true;
      const fd = new FormData();
      files.forEach((file) => fd.append('files', file));
      fd.append('folder_cat', folderCat);
      fd.append('target_scope', scopeJson);
      try {
        const res = await runUploadWithProgressModal({
          url: projApi('files/upload-batch'),
          formData: fd,
          files,
          iconName: 'file',
          title: `批量上传并解析提资文件（${files.length} 份）${scopeTag}`,
          steps: ['1. 上传传输', '2. 文档解析与扫描检测', '3. 抽取参数与冲突比对', '4. 同步进入差异裁决'],
          step1Desc: '正在上传提资文件包',
          step2Desc: `正在解析 ${files.length} 份文档正文、表格与扫描件检测…`,
          step3Desc: '正在抽取核心工程参数并与项目现有指标比对冲突…',
          step4Desc: '正在同步文件树与全链路溯源，即将打开差异裁决台…',
          hint: '正在解析提资并比对项目指标，完成后将自动打开「差异裁决台」，请稍候勿切换页面…',
          afterUpload: async () => {
            await Promise.all([fetchSlots(), refreshFilesAndDiffs(), fetchProvenance()]);
            STATE.fileGroups.forEach((g) => { STATE.folderOpen[g.folder] = true; });
            renderLeftRail();
            renderVitals();
            renderParamsTable();
            renderEditor();
            renderProgressView();
          },
        });

        const upCnt = (res && res.uploaded_count !== undefined) ? res.uploaded_count : files.length;
        const totDiffs = (res && res.total_diffs !== undefined) ? res.total_diffs : ((res && Array.isArray(res.combined_diffs)) ? res.combined_diffs.length : 0);
        const confCnt = (res && res.conflict_count) || 0;
        const fillCnt = (res && res.fill_count) || 0;
        const scannedFiles = (res && Array.isArray(res.files))
          ? res.files.filter((x) => x && (x.is_scanned_pdf || (x.file && x.file.is_scanned_pdf)))
          : [];
        if (scannedFiles.length) {
          notifyScannedPdfIfNeeded(scannedFiles[0]);
        } else {
          toast(`批量解析完成：${upCnt} 份文件${scopeTag}，抽取 ${totDiffs} 项指标（冲突 ${confCnt} · 补白 ${fillCnt}）`, 4500);
        }
        openBatchFileDiffModal(res);
      } catch (err) {
        toast(`批量上传失败：${err.message}`, 4500);
      } finally {
        STATE.isUploadingBatch = false;
      }
      return;
    }

    // Single-file upload (supports target_scope seamlessly)
    const file = files[0];
    let lastUploaded = null;
    const fd = new FormData();
    fd.append('file', file);
    fd.append('folder_cat', folderCat === 'auto' ? inferFolderCat(file.name) : folderCat);
    fd.append('target_scope', scopeJson);
    try {
      const res = await runUploadWithProgressModal({
        url: projApi('files/upload'),
        formData: fd,
        files: [file],
        iconName: 'file',
        title: `上传并解析提资文件${scopeTag}`,
        steps: ['1. 上传传输', '2. 文档解析与扫描检测', '3. 抽取参数与冲突比对', '4. 同步进入差异裁决'],
        step1Desc: `正在上传《${file.name}》`,
        step2Desc: `正在解析《${file.name}》页码、文本与扫描件检测…`,
        step3Desc: '正在抽取工程指标并与项目现有参数比对差异…',
        step4Desc: '正在刷新文件库与溯源并打开差异裁决台…',
        hint: '正在解析提资并比对项目指标，完成后将自动打开「差异裁决台」，请稍候勿切换页面…',
        afterUpload: async () => {
          await Promise.all([fetchSlots(), refreshFilesAndDiffs(), fetchProvenance()]);
          renderLeftRail();
          renderVitals();
          renderParamsTable();
          renderEditor();
          renderProgressView();
        },
      });
      lastUploaded = res;
      const diffCnt = (res && res.diffs) ? res.diffs.length : 0;
      const scopedSlotsNote = (res && res.scoped_slot_count && targetScope.mode === 'scoped')
        ? `（定向扫描 ${res.scoped_slot_count} 项参数）` : '';
      if (res && res.is_scanned_pdf) {
        notifyScannedPdfIfNeeded(res, file.name);
      } else {
        toast(`已解析《${file.name}》（${res.pages_count || 1}页）${scopedSlotsNote}，抽取 ${diffCnt} 项指标`);
      }
    } catch (err) {
      toast(`上传《${file.name}》失败：${err.message}`, 4000);
      return;
    }
    if (lastUploaded && lastUploaded.file && lastUploaded.file.id) {
      openFileDiffModal(lastUploaded.file.id, lastUploaded);
    }
  }

  function openBatchFileDiffModal(batchRes) {
    if (!batchRes) return;
    const combined = Array.isArray(batchRes.combined_diffs) ? batchRes.combined_diffs : [];
    const rawFiles = Array.isArray(batchRes.files) ? batchRes.files : [];
    const batchFiles = rawFiles.map((entry, idx) => {
      const fObj = (entry && entry.file && typeof entry.file === 'object') ? entry.file : (entry || {});
      const fid = fObj.id || entry.file_id || `batch_${idx}`;
      const fname = fObj.filename || entry.filename || fObj.name || `文件 ${idx + 1}`;
      const fcat = fObj.folder_cat || entry.folder_cat || '方案设计提资';
      const entryDiffs = Array.isArray(entry.diffs)
        ? entry.diffs
        : combined.filter((d) => d.file_id === fid);
      const pendingCnt = entryDiffs.filter((d) => !d.decision || d.decision === 'pending').length;
      return {
        fileId: fid,
        file: { ...fObj, id: fid, filename: fname, folder_cat: fcat },
        diffs: entryDiffs,
        pagesCount: entry.pages_count || fObj.page_count || 1,
        error: entry.error || null,
        pendingCount: pendingCnt,
        resolved: false,
      };
    });

    if (!batchFiles.length) return;
    const summary = {
      uploadedCount: batchRes.uploaded_count ?? batchFiles.filter((x) => !x.error).length,
      totalDiffs: batchRes.total_diffs ?? combined.length,
      conflictCount: batchRes.conflict_count ?? combined.filter((d) => String(d.diff_kind || '').toUpperCase() === 'CONFLICT').length,
      fillCount: batchRes.fill_count ?? combined.filter((d) => String(d.diff_kind || '').toUpperCase() === 'FILL_BLANK').length,
    };
    const firstTarget = batchFiles.find((x) => !x.error && x.diffs.length > 0)
      || batchFiles.find((x) => !x.error)
      || batchFiles[0];

    openFileDiffModal(firstTarget.fileId, {
      file: firstTarget.file,
      diffs: firstTarget.diffs,
      batchFiles,
      batchSummary: summary,
    });
  }

  async function switchBatchDiffFile(fileId) {
    const st = STATE.modalDiffState;
    if (!st || !Array.isArray(st.batchFiles)) return;
    const target = st.batchFiles.find((bf) => bf.fileId === fileId);
    if (!target) return;
    await openFileDiffModal(target.fileId, {
      file: target.file,
      diffs: target.error ? [] : (Array.isArray(target.diffs) && target.diffs.length ? target.diffs : undefined),
      batchFiles: st.batchFiles,
      batchSummary: st.batchSummary,
      fileError: target.error || null,
    });
  }

  function inferFolderCat(filename) {
    const n = String(filename || '');
    if (/规划|立项|测字|批复|用地/.test(n)) return '立项与规划批复';
    if (/地勘|地质|环评|能评|热响应|专项/.test(n)) return '地勘与专项评估';
    if (/评审|纪要|专家|审查|意见/.test(n)) return '专家评审纪要';
    return '方案设计提资';
  }

  function openNextPendingDiff() {
    const pendingFile = STATE.files.find((f) => (f.pending_diffs_count || 0) > 0)
      || STATE.files.find((f) => (f.diffs_count || 0) > 0)
      || STATE.files[0];
    if (!pendingFile) {
      toast('当前项目暂无可核对的提资文件，请先上传提资文件');
      switchLeftTab('files');
      return;
    }
    openFileDiffModal(pendingFile.id);
  }

  function formatScannedPdfBanner(meta) {
    if (!meta || !meta.is_scanned_pdf) return '';
    const pages = Array.isArray(meta.scanned_pages) && meta.scanned_pages.length
      ? `第 ${meta.scanned_pages.join('、')} 页`
      : '部分页面';
    const ocrStatus = String(meta.ocr_status || 'needs_ocr');
    const ocrDetail = ocrStatus === 'tesseract'
      ? '已自动启用 Tesseract OCR 识别文字层。'
      : (ocrStatus === 'ai_ocr'
        ? '已自动启用视觉 OCR 辅助解析。'
        : '未检测到可提取文字层且当前容器未内置本地 OCR 引擎，请核对已抽结果、手工补录关键指标，或补传带文字层的电子版 PDF。');
    return `
      <div class="scanned-pdf-banner">
        <span>${uiIco('camera')}</span>
        <div>
          <strong>检测到扫描件 / 纯图片 PDF（${escHtml(pages)}无文字层）</strong>
          <div style="margin-top:2px;">${escHtml(ocrDetail)}</div>
        </div>
      </div>`;
  }

  function notifyScannedPdfIfNeeded(meta, fallbackName = '') {
    if (!meta) return;
    const isScanned = Boolean(meta.is_scanned_pdf || (meta.file && meta.file.is_scanned_pdf));
    if (!isScanned) return;
    const pagesArr = meta.scanned_pages || (meta.file && meta.file.scanned_pages) || [];
    const pagesTxt = Array.isArray(pagesArr) && pagesArr.length ? `第 ${pagesArr.join('、')} 页` : '部分页面';
    const ocrStatus = String(meta.ocr_status || (meta.file && meta.file.ocr_status) || 'needs_ocr');
    const ocrHint = ocrStatus === 'tesseract' || ocrStatus === 'ai_ocr'
      ? '已启用 OCR 解析'
      : '已启用扫描件解析提示（建议补传文字版或手动核对）';
    const fname = fallbackName || (meta.file && meta.file.filename) || meta.filename || '';
    toast(`检测到扫描件 PDF${fname ? `《${fname}》` : ''}（${pagesTxt}无文字层），${ocrHint}`, 6000);
  }

  async function openFileDiffModal(fileId, preloaded = null) {
    $('modal-title').textContent = '抽取清单与历史差异裁决台';
    $('modal-body').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在加载抽取差异...</div>`;
    $('modal-foot').innerHTML = `<button class="btn" onclick="closeModal()">关闭</button>`;
    openModal();

    const batchFiles = (preloaded && Array.isArray(preloaded.batchFiles)) ? preloaded.batchFiles : null;
    const batchSummary = (preloaded && preloaded.batchSummary) ? preloaded.batchSummary : null;
    const fileError = (preloaded && preloaded.fileError) ? preloaded.fileError : null;
    const scannedMeta = preloaded && (preloaded.is_scanned_pdf || (preloaded.file && preloaded.file.is_scanned_pdf))
      ? {
          is_scanned_pdf: true,
          scanned_pages: preloaded.scanned_pages || (preloaded.file && preloaded.file.scanned_pages) || [],
          ocr_status: preloaded.ocr_status || (preloaded.file && preloaded.file.ocr_status) || 'needs_ocr',
        }
      : null;

    try {
      const data = (preloaded && Array.isArray(preloaded.diffs))
        ? { file: preloaded.file, diffs: preloaded.diffs }
        : (fileError
          ? { file: preloaded.file || { id: fileId, filename: fileId }, diffs: [] }
          : await apiFetch(projApi(`files/${encodeURIComponent(fileId)}/diffs`)));

      const file = data.file || STATE.files.find((f) => f.id === fileId) || { id: fileId, filename: fileId };
      const finalScanned = scannedMeta || (file.is_scanned_pdf ? {
        is_scanned_pdf: true,
        scanned_pages: file.scanned_pages || [],
        ocr_status: file.ocr_status || 'needs_ocr',
      } : null);
      const diffs = data.diffs || [];
      const decisions = {};
      diffs.forEach((d) => {
        if (d.decision && d.decision !== 'pending') {
          decisions[d.id] = d.decision;
        } else {
          decisions[d.id] = (d.diff_kind === 'CONFLICT' || d.diff_kind === 'FILL_BLANK') ? 'adopt' : 'keep';
        }
      });

      const conflictCnt = diffs.filter((d) => String(d.diff_kind || '').toUpperCase() === 'CONFLICT').length;
      const fillCnt = diffs.filter((d) => String(d.diff_kind || '').toUpperCase() === 'FILL_BLANK').length;
      const defaultFilter = conflictCnt > 0 ? 'conflict' : (fillCnt > 0 ? 'changed' : 'all');

      STATE.modalDiffState = {
        fileId: file.id,
        file,
        diffs,
        decisions,
        filterMode: defaultFilter,
        batchFiles,
        batchSummary,
        fileError,
        scannedMeta: finalScanned,
      };
      openModal({ wide: true });
      renderFileDiffModal();
    } catch (err) {
      $('modal-body').innerHTML = `<div class="info-card">加载文件差异失败：${escHtml(err.message)}</div>`;
    }
  }

  function renderBatchModalHeader(st) {
    if (!st || !Array.isArray(st.batchFiles) || st.batchFiles.length <= 1) return '';
    const sum = st.batchSummary || {};
    const banner = `
      <div class="batch-summary-banner">
        <div>
          <strong>批量解析 ${escHtml(sum.uploadedCount ?? st.batchFiles.length)} 份提资文件</strong>
          <span style="color:var(--ink-2);margin-left:6px;">已自动归类至 4 大目录，点击下方文件标签逐份裁决差异：</span>
        </div>
        <div style="display:inline-flex;gap:5px;flex-wrap:wrap;">
          ${sum.conflictCount ? `<span class="pill err">冲突 ${escHtml(sum.conflictCount)}</span>` : ''}
          ${sum.fillCount ? `<span class="pill green">补白 ${escHtml(sum.fillCount)}</span>` : ''}
          <span class="pill ok">合计 ${escHtml(sum.totalDiffs ?? 0)} 项</span>
        </div>
      </div>`;
    const tabs = `
      <div class="batch-file-tabs">
        ${st.batchFiles.map((bf) => {
          const active = bf.fileId === st.fileId;
          const cnt = Array.isArray(bf.diffs) ? bf.diffs.length : 0;
          const statusTag = bf.error ? '失败' : (bf.resolved ? '✓ 已裁决' : `${cnt} 差异`);
          return `
            <button class="batch-file-tab ${active ? 'active' : ''} ${bf.error ? 'has-error' : ''}" onclick="switchBatchDiffFile('${escAttr(bf.fileId)}')">
              <span>${escHtml(bf.file.filename || bf.fileId)}</span>
              <span class="pill ${active ? 'warn' : (bf.error ? 'err' : (bf.resolved ? 'green' : 'neutral'))}" style="font-size:11.5px;padding:1px 6px;">${escHtml(bf.file.folder_cat || '')} · ${escHtml(statusTag)}</span>
            </button>`;
        }).join('')}
      </div>`;
    return banner + tabs;
  }

  function renderFileDiffModal() {
    const st = STATE.modalDiffState;
    if (!st) return;
    const { file, diffs, decisions } = st;
    const batchHeaderHtml = renderBatchModalHeader(st);
    $('modal-title').textContent = `抽取清单与历史差异裁决台 · ${file.filename || file.id}`;

    if (st.fileError) {
      $('modal-body').innerHTML = `
        ${batchHeaderHtml}
        <div class="info-card">
          <p><strong>文件解析失败：</strong>${escHtml(file.filename || file.id)}</p>
          <p style="margin-top:6px;color:var(--err-ink);">${escHtml(st.fileError)}</p>
        </div>`;
      $('modal-foot').innerHTML = `<button class="btn btn-dark" onclick="closeModal()">关闭</button>`;
      return;
    }

    if (file.status === 'missing') {
      $('modal-body').innerHTML = `
        ${batchHeaderHtml}
        <div class="info-card">
          该提资文件尚未由甲方/专项单位提供，系统已将受影响段落保持为诚实留白（绝不编造数值）并自动写入《客户提资单》。您可直接上传正式原件触发解析抽取。
        </div>`;
      $('modal-foot').innerHTML = `
        <button class="btn" onclick="closeModal()">关闭</button>
        <button class="btn btn-terra" onclick="closeModal();triggerProjectFileUpload()">立即上传正式文件</button>`;
      return;
    }

    if (!diffs.length) {
      const scopeInfo = formatFileScopeBadge(file);
      const scannedBanner = formatScannedPdfBanner(st.scannedMeta);
      $('modal-body').innerHTML = `
        ${batchHeaderHtml}
        ${scannedBanner}
        ${scopeInfo ? `<div style="margin-bottom:10px;"><span class="scope-pill-tag ${scopeInfo.targeted ? 'targeted' : ''}" title="${escAttr(scopeInfo.title)}">生效作用域：${escHtml(scopeInfo.text)}</span></div>` : ''}
        <div class="info-card">
          <p><strong>文件信息：</strong>${escHtml(file.filename)} ${file.folder_cat ? `<span class="pill neutral" style="margin-left:5px;">${escHtml(file.folder_cat)}</span>` : ''} ${file.page_count ? `（${file.page_count} 页）` : ''}</p>
          <p style="margin-top:6px;color:var(--ink-2);">${escHtml(file.note || '本文件未产生待裁决的工程参数差异，或已处于数值隔离状态。')}</p>
        </div>`;
      $('modal-foot').innerHTML = `<button class="btn btn-dark" onclick="closeModal()">知道了</button>`;
      return;
    }

    const pendingDiffs = diffs.filter((d) => d.decision === 'pending' || d.diff_kind !== 'UNCHANGED');
    const hasActionable = diffs.some((d) => d.decision === 'pending');
    const conflictDiffs = diffs.filter((d) => String(d.diff_kind || '').toUpperCase() === 'CONFLICT');
    const fillDiffs = diffs.filter((d) => String(d.diff_kind || '').toUpperCase() === 'FILL_BLANK');
    const changedDiffs = diffs.filter((d) => {
      const k = String(d.diff_kind || '').toUpperCase();
      return k === 'CONFLICT' || k === 'FILL_BLANK';
    });

    const filterMode = st.filterMode || (conflictDiffs.length > 0 ? 'conflict' : (changedDiffs.length > 0 ? 'changed' : 'all'));
    st.filterMode = filterMode;
    const visibleDiffs = filterMode === 'conflict'
      ? conflictDiffs
      : (filterMode === 'changed' ? changedDiffs : diffs);

    const toolbarHtml = `
      <div class="diff-toolbar" id="diff-toolbar">
        <div class="diff-filter-pills">
          ${conflictDiffs.length > 0 ? `<button type="button" class="btn btn-xs ${filterMode === 'conflict' ? 'btn-terra' : ''}" id="btn-diff-filter-conflict" onclick="setDiffFilterMode('conflict')">仅看冲突项 (${conflictDiffs.length})</button>` : ''}
          ${fillDiffs.length > 0 ? `<button type="button" class="btn btn-xs ${filterMode === 'changed' ? 'btn-slate' : ''}" id="btn-diff-filter-changed" onclick="setDiffFilterMode('changed')">冲突+补白 (${changedDiffs.length})</button>` : ''}
          <button type="button" class="btn btn-xs ${filterMode === 'all' ? 'btn-dark' : ''}" id="btn-diff-filter-all" onclick="setDiffFilterMode('all')">全部 (${diffs.length})</button>
        </div>
        ${changedDiffs.length > 0 ? `
          <div class="diff-batch-actions">
            <button type="button" class="btn btn-xs" id="btn-diff-batch-adopt" onclick="batchSetDiffDecisions('adopt')">✓ 全部采纳新值</button>
            <button type="button" class="btn btn-xs" id="btn-diff-batch-keep" onclick="batchSetDiffDecisions('keep')">全部保留原值</button>
          </div>` : ''}
      </div>`;

    const itemsHtml = visibleDiffs.map((d) => {
      const kind = String(d.diff_kind || 'UNCHANGED').toUpperCase();
      const cls = kind === 'CONFLICT' ? 'conflict' : (kind === 'FILL_BLANK' ? 'fill' : '');
      const badge = kind === 'CONFLICT'
        ? '<span class="pill err">与历史文件冲突 · 需裁决</span>'
        : (kind === 'FILL_BLANK' ? '<span class="pill green">补齐缺失参数</span>' : '<span class="pill neutral">与现有口径一致</span>');
      const curDec = decisions[d.id] || 'adopt';
      const decidedNote = d.decision && d.decision !== 'pending'
        ? `<span class="pill ok">已裁决：${d.decision === 'adopt' ? '采纳新值' : (d.decision === 'keep' ? '保留原值' : '转交甲方')}</span>`
        : '';

      const oldText = (d.old_val === null || d.old_val === undefined || d.old_val === '')
        ? '缺失（留白）'
        : escHtml(formatValWithUnit(d.old_val, d.unit));
      const newText = escHtml(formatValWithUnit(d.new_val, d.unit));

      const cmpHtml = (kind === 'CONFLICT' || kind === 'FILL_BLANK') ? `
        <div class="compare-row">
          <div class="cmp-box">
            <div style="font-size:11.5px;color:var(--ink-3);">当前/历史口径（${escHtml(d.old_file || '现有参数')}）</div>
            <strong>${oldText}</strong>
          </div>
          <div style="text-align:center;color:var(--ink-3);">→</div>
          <div class="cmp-box" style="border-color:var(--tone-terra-bd);">
            <div style="font-size:11.5px;color:var(--tone-terra-deep);">本文件新抽取（${escHtml(d.page || 'P1')}）</div>
            <strong>${newText}</strong>
          </div>
        </div>
        <div class="diff-btn-group" style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap;align-items:center;">
          <button type="button" data-diff-btn="adopt" class="btn btn-sm ${curDec === 'adopt' ? 'btn-dark' : ''}" onclick="setDiffDecision('${escAttr(d.id)}','adopt')">✓ 采纳新值</button>
          <button type="button" data-diff-btn="keep" class="btn btn-sm ${curDec === 'keep' ? 'btn-dark' : ''}" onclick="setDiffDecision('${escAttr(d.id)}','keep')">保留原值</button>
          <button type="button" data-diff-btn="ask_client" class="btn btn-sm ${curDec === 'ask_client' ? 'btn-terra' : ''}" onclick="setDiffDecision('${escAttr(d.id)}','ask_client')">转交甲方确认</button>
          ${decidedNote}
        </div>` : `<div style="margin-top:6px;">${decidedNote}</div>`;

      return `
        <div class="extract-item ${cls}" data-diff-id="${escAttr(d.id)}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:5px;flex-wrap:wrap;">
            <strong>${escHtml(d.slot_label || d.slot_key)}：${newText}</strong>
            ${badge}
          </div>
          ${d.quote ? `<div style="font-size:12px;color:var(--ink-2);">原文摘录（${escHtml(d.page || '原文')}）：「${escHtml(d.quote)}」</div>` : ''}
          ${cmpHtml}
        </div>`;
    }).join('') || `<div class="info-card empty-hint">当前筛选条件下无匹配项，可点击上方「全部 (${diffs.length})」查看全部抽取记录。</div>`;

    const scopeInfo = formatFileScopeBadge(file);
    const scannedBanner = formatScannedPdfBanner(st.scannedMeta);
    const modalBody = $('modal-body');
    const prevScrollTop = modalBody ? modalBody.scrollTop : 0;

    modalBody.innerHTML = `
      ${batchHeaderHtml}
      ${toolbarHtml}
      ${scannedBanner}
      ${scopeInfo ? `<div style="margin-bottom:10px;display:flex;align-items:center;gap:8px;flex-wrap:wrap;"><span class="scope-pill-tag ${scopeInfo.targeted ? 'targeted' : ''}" title="${escAttr(scopeInfo.title)}">生效作用域：${escHtml(scopeInfo.text)}</span><span style="font-size:11.5px;color:var(--ink-3);">${scopeInfo.targeted ? '已按定向作用域过滤非关联章节参数' : '全文扫描第 1–10 章全部参数'}</span></div>` : ''}
      <p style="font-size:12px;color:var(--ink-2);margin-bottom:12px;">
        新上传文件抽取结果进入暂存表，<strong>绝不静默覆盖正文</strong>。请逐项选择裁决后提交，系统将 0.1s 重算全篇指标，并在人工锁定段生成红绿修订建议卡：
      </p>
      ${itemsHtml}`;
    if (modalBody && prevScrollTop > 0) modalBody.scrollTop = prevScrollTop;

    const multiPendingFiles = getPendingFilesForBatchCommit(st);
    const commitAllBtn = multiPendingFiles.length > 1
      ? `<button type="button" class="btn btn-dark" id="btn-apply-all-files" onclick="submitAllPendingFileDiffs()">一键提交全部文件 (${multiPendingFiles.length}份)</button>`
      : '';

    $('modal-foot').innerHTML = (hasActionable || pendingDiffs.length > 0)
      ? `<button class="btn" onclick="closeModal()">稍后处理</button>
         ${commitAllBtn}
         <button class="btn btn-terra" id="btn-apply-diffs" onclick="submitFileDiffDecisions()">✓ 确认裁决并 0.1s 重算全篇</button>`
      : `<button class="btn btn-dark" onclick="closeModal()">关闭</button>`;
  }

  function getPendingFilesForBatchCommit(st) {
    if (st && Array.isArray(st.batchFiles) && st.batchFiles.length > 1) {
      return st.batchFiles.filter((bf) => !bf.resolved && !bf.error && Array.isArray(bf.diffs) && bf.diffs.length > 0);
    }
    return (STATE.files || []).filter((f) => (f.pending_diffs_count || 0) > 0);
  }

  function setDiffFilterMode(mode) {
    if (!STATE.modalDiffState) return;
    STATE.modalDiffState.filterMode = mode || 'all';
    renderFileDiffModal();
    const modalBody = $('modal-body');
    if (modalBody) modalBody.scrollTop = 0;
  }

  function syncDiffRowButtonsInPlace(diffId, decision) {
    const row = document.querySelector(`#modal-body .extract-item[data-diff-id="${CSS.escape(String(diffId))}"]`);
    if (!row) return false;
    row.querySelectorAll('[data-diff-btn]').forEach((btn) => {
      const act = btn.getAttribute('data-diff-btn');
      btn.classList.remove('btn-dark', 'btn-terra');
      if (act === decision) {
        btn.classList.add(act === 'ask_client' ? 'btn-terra' : 'btn-dark');
      }
    });
    return true;
  }

  function setDiffDecision(diffId, decision) {
    if (!STATE.modalDiffState) return;
    STATE.modalDiffState.decisions[diffId] = decision;
    // Local in-place DOM update preserves scrollTop with 0 jump!
    if (!syncDiffRowButtonsInPlace(diffId, decision)) {
      renderFileDiffModal();
    }
  }

  function batchSetDiffDecisions(decision) {
    const st = STATE.modalDiffState;
    if (!st || !Array.isArray(st.diffs)) return;
    const filterMode = st.filterMode || 'all';
    let count = 0;
    st.diffs.forEach((d) => {
      const k = String(d.diff_kind || '').toUpperCase();
      if (k !== 'CONFLICT' && k !== 'FILL_BLANK') return;
      if (filterMode === 'conflict' && k !== 'CONFLICT') return;
      st.decisions[d.id] = decision;
      syncDiffRowButtonsInPlace(d.id, decision);
      count++;
    });
    toast(`已将当前列表 ${count} 项设为「${decision === 'adopt' ? '采纳新值' : '保留原值'}」`);
  }

  async function submitAllPendingFileDiffs(opts = {}) {
    const st = STATE.modalDiffState;
    if (!st) return;
    const btn = $('btn-apply-all-files');
    const targets = getPendingFilesForBatchCommit(st);

    // M2 F2: Pre-flight DAG blast-radius simulation before batch diff commit
    if (!(opts && opts.skipSimulate)) {
      if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 影响半径试算中...'; }
      try {
        const adoptedScalars = {};
        for (const entry of targets) {
          const fid = entry.fileId || entry.id;
          let diffsList = (fid === st.fileId)
            ? st.diffs
            : (Array.isArray(entry.diffs) ? entry.diffs : null);
          if (!diffsList) {
            const data = await apiFetch(projApi(`files/${encodeURIComponent(fid)}/diffs`));
            diffsList = (data && data.diffs) || [];
            if (entry && typeof entry === 'object') entry.diffs = diffsList;
          }
          diffsList.forEach((d) => {
            const override = (fid === st.fileId && st.decisions && st.decisions[d.id]) ? st.decisions[d.id] : null;
            const defDec = (d.decision && d.decision !== 'pending')
              ? d.decision
              : ((d.diff_kind === 'CONFLICT' || d.diff_kind === 'FILL_BLANK') ? 'adopt' : 'keep');
            if ((override || defDec) === 'adopt' && d.slot_key) {
              adoptedScalars[d.slot_key] = parseSlotInputValue(STATE.slotMap[d.slot_key], d.new_val ?? d.new_value ?? d.extracted_value);
            }
          });
        }
        if (Object.keys(adoptedScalars).length > 0) {
          const sim = await simulateDagPatch({ scalars: adoptedScalars });
          if (sim.ok && sim.data && isHighImpactBlastRadius(sim.data.blast_radius)) {
            if (btn) { btn.disabled = false; btn.textContent = `一键提交全部文件 (${targets.length}份)`; }
            openBlastRadiusModal(sim.data, {
              kind: 'diffs_batch',
              patch: { scalars: adoptedScalars },
              reason: `批量裁决 ${targets.length} 份提资文件`,
            });
            return;
          }
        }
      } catch (_) {
        // Fallback smoothly to direct batch commit
      }
    }

    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 批量提交中...'; }
    let totalApplied = 0;
    let committedFiles = 0;
    try {
      for (const entry of targets) {
        const fid = entry.fileId || entry.id;
        let diffsList = (fid === st.fileId)
          ? st.diffs
          : (Array.isArray(entry.diffs) ? entry.diffs : null);
        if (!diffsList) {
          const data = await apiFetch(projApi(`files/${encodeURIComponent(fid)}/diffs`));
          diffsList = (data && data.diffs) || [];
        }
        const decisions = diffsList.map((d) => {
          const override = (fid === st.fileId && st.decisions && st.decisions[d.id]) ? st.decisions[d.id] : null;
          const defDec = (d.decision && d.decision !== 'pending')
            ? d.decision
            : ((d.diff_kind === 'CONFLICT' || d.diff_kind === 'FILL_BLANK') ? 'adopt' : 'keep');
          return { diff_id: d.id, decision: override || defDec };
        });
        const res = await apiFetch(projApi(`files/${encodeURIComponent(fid)}/apply-diffs`), {
          method: 'POST',
          body: { decisions },
        });
        totalApplied += (res && res.applied_count) || 0;
        committedFiles += 1;
        if (entry && typeof entry === 'object') entry.resolved = true;
        applySlotsPayload(res);
        if (res && res.recalc && Array.isArray(res.recalc.sensitivity)) {
          STATE.sensitivity = res.recalc.sensitivity;
        }
      }
      closeModal();
      await Promise.all([
        fetchSlots(),
        refreshFilesAndDiffs(),
        refreshChaptersSummary(),
        refreshInterfaces(),
        fetchStandardTables(),
        fetchProvenance(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
      ]);
      renderParamsTable();
      renderLeftRail();
      renderVitals();
      renderProgressView();
      syncPreWriteGateButtons();
      toast(`已一键提交 ${committedFiles} 份文件（采纳 ${totalApplied} 项），全篇 0.1s 重算完成`, 3800);
    } catch (err) {
      toast(`批量提交裁决失败：${err.message}`, 3800);
      if (btn) { btn.disabled = false; btn.textContent = `一键提交全部文件 (${targets.length}份)`; }
    }
  }

  async function submitFileDiffDecisions(opts = {}) {
    const st = STATE.modalDiffState;
    if (!st) return;
    const btn = $('btn-apply-diffs');

    // M2 F2: Pre-flight DAG blast-radius simulation before applying adopted diffs
    if (!(opts && opts.skipSimulate)) {
      const adoptedScalars = {};
      (st.diffs || []).forEach((d) => {
        const dec = st.decisions[d.id] || 'keep';
        if (dec === 'adopt' && d.slot_key) {
          adoptedScalars[d.slot_key] = parseSlotInputValue(STATE.slotMap[d.slot_key], d.new_val ?? d.new_value ?? d.extracted_value);
        }
      });
      if (Object.keys(adoptedScalars).length > 0) {
        if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 影响半径试算中...'; }
        const sim = await simulateDagPatch({ scalars: adoptedScalars });
        if (sim.ok && sim.data && isHighImpactBlastRadius(sim.data.blast_radius)) {
          if (btn) { btn.disabled = false; btn.textContent = '✓ 确认裁决并 0.1s 重算全篇'; }
          openBlastRadiusModal(sim.data, {
            kind: 'diffs_single',
            patch: { scalars: adoptedScalars },
            reason: `提资差异裁决（${(st.file && st.file.filename) || '当前文件'}）`,
          });
          return;
        }
      }
    }

    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 正在裁决并重算...'; }

    const decisions = st.diffs.map((d) => ({
      diff_id: d.id,
      decision: st.decisions[d.id] || 'keep',
    }));

    try {
      const res = await apiFetch(projApi(`files/${encodeURIComponent(st.fileId)}/apply-diffs`), {
        method: 'POST',
        body: { decisions },
      });

      const changedKeys = (res.recalc && res.recalc.changed_slots) ? res.recalc.changed_slots.map((x) => x.slot_key || x) : [];
      STATE.changedSlotKeys = new Set(changedKeys);
      applySlotsPayload(res);
      if (res.recalc && Array.isArray(res.recalc.sensitivity)) {
        STATE.sensitivity = res.recalc.sensitivity;
      }

      let nextPendingBatchFile = null;
      if (Array.isArray(st.batchFiles)) {
        const curEntry = st.batchFiles.find((bf) => bf.fileId === st.fileId);
        if (curEntry) curEntry.resolved = true;
        nextPendingBatchFile = st.batchFiles.find((bf) => !bf.resolved && !bf.error && Array.isArray(bf.diffs) && bf.diffs.length > 0);
      }

      if (!nextPendingBatchFile) closeModal();
      await Promise.all([
        fetchSlots(),
        refreshFilesAndDiffs(),
        refreshChaptersSummary(),
        refreshInterfaces(),
        fetchStandardTables(),
        fetchProvenance(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
      ]);
      renderParamsTable();
      renderLeftRail();
      renderVitals();
      renderProgressView();
      syncPreWriteGateButtons();

      const invTxt = STATE.vitals.total_investment ? `（总投资 ${formatNum(STATE.vitals.total_investment)} 万元）` : '';
      if (nextPendingBatchFile) {
        toast(`已裁决采纳 ${res.applied_count || 0} 项${invTxt}，切换至下一份文件：${nextPendingBatchFile.file.filename}`);
        await switchBatchDiffFile(nextPendingBatchFile.fileId);
      } else {
        toast(`已裁决采纳 ${res.applied_count || 0} 项${res.ask_client_count ? `、转甲方确认 ${res.ask_client_count} 项` : ''}，0.1s 重算完成${invTxt}`);
      }
    } catch (err) {
      toast(`提交裁决失败：${err.message}`, 3500);
      if (btn) { btn.disabled = false; btn.textContent = '✓ 确认裁决并 0.1s 重算全篇'; }
    }
  }

  /* ==================== CENTER VIEW 1: EDITOR & RICH BLOCKS ==================== */

  function renderNbaCapsule() {
    const counts = computePendingCounts();
    const {
      pendingDiffs,
      missingSlots,
      pendingInterfaces,
      undraftedBlocks,
      invalidatedClaimsCount,
      openLints,
      needsInitialUpload,
      preWriteBlockers,
    } = counts;

    if (pendingDiffs > 0) {
      return `
        <div class="nba-capsule">
          <div>
            <span class="nba-step">写前待办</span>
            <strong style="margin-left:6px;">裁决 ${pendingDiffs} 处提资差异</strong>
            <span style="color:var(--ink-2);">（逐项确认采纳新值 / 保留原值 / 转甲方，提交后 0.1s 全篇重算）</span>
          </div>
          <button class="btn btn-sm btn-terra" onclick="openNextPendingDiff()">立即裁决 →</button>
        </div>`;
    }
    if (needsInitialUpload) {
      return `
        <div class="nba-capsule">
          <div>
            <span class="nba-step">写前待办</span>
            <strong style="margin-left:6px;">请先上传项目基础提资文件</strong>
            <span style="color:var(--ink-2);">（上传立项批复、方案说明或估算书自动抽取参数，或打开清单逐项填入真实值）</span>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn btn-sm" onclick="openPreWriteChecklistModal({ clearContinuation: true })">逐项手填补齐</button>
            <button class="btn btn-sm btn-terra" onclick="openUploadScopeModal()">＋ 上传提资 →</button>
          </div>
        </div>`;
    }
    if (missingSlots.length > 0 || pendingInterfaces > 0) {
      const desc = [
        missingSlots.length > 0 ? `缺 ${missingSlots.length} 项参数` : '',
        pendingInterfaces > 0 ? `${pendingInterfaces} 项待签接口` : '',
      ].filter(Boolean).join(' · ');
      return `
        <div class="nba-capsule">
          <div>
            <span class="nba-step">写前门禁</span>
            <strong style="margin-left:6px;">写前待处理（${escHtml(desc)}）· 处理完成后方可开始 AI 写作</strong>
          </div>
          <button class="btn btn-sm btn-terra" onclick="openPreWriteChecklistModal({ clearContinuation: true })">立即逐项处理 →</button>
        </div>`;
    }
    if (invalidatedClaimsCount > 0) {
      return `
        <div class="nba-capsule">
          <div>
            <span class="nba-step">${uiIco('alert', 'ui-ico-xs')} 论断失效</span>
            <strong style="margin-left:6px;">${invalidatedClaimsCount} 个定性论证段因上游指标翻红失效</strong>
            <span style="color:var(--ink-2);">（将阻断正式送审 Word 导出，请定位段落并由 AI 按新口径重审）</span>
          </div>
          <button class="btn btn-sm btn-terra" onclick="jumpToNextPending()">定位失效段 →</button>
        </div>`;
    }
    if (preWriteBlockers === 0 && undraftedBlocks > 0) {
      return '';
    }
    if (openLints > 0) {
      return `
        <div class="nba-capsule">
          <div>
            <span class="nba-step">审校门禁</span>
            <strong style="margin-left:6px;">一键清零 ${openLints} 处 V1–V11 报批硬伤</strong>
            <span style="color:var(--ink-2);">（串行业脏词 / XXXX 占位符 / 废止旧标准 / 口径冲突）</span>
          </div>
          <button class="btn btn-sm btn-terra" onclick="switchRightTab('audit');fixAllLintIssues()">一键清零 →</button>
        </div>`;
    }
    return '';
  }

  function sanitizeUntrustedHtml(rawHtml) {
    const raw = String(rawHtml || '');
    if (!raw) return '';
    try {
      const parser = new DOMParser();
      const doc = parser.parseFromString(`<div>${raw}</div>`, 'text/html');
      const root = doc.body.firstElementChild;
      if (!root) return '';
      const stripTags = 'script,style,iframe,object,embed,applet,svg,math,form,noscript,template,link,meta,base';
      root.querySelectorAll(stripTags).forEach((el) => el.remove());
      const safeLinkRe = /^(?:https?:\/\/|mailto:|tel:|#|\/(?!\/))/i;
      const safeImgRe = /^(?:https?:\/\/[^\s"'<>]+|\/(?!\/)[^\s"'<>]*|data:image\/(?:png|jpeg|jpg|gif|webp);base64,[A-Za-z0-9+/=\s]+)$/i;
      root.querySelectorAll('*').forEach((el) => {
        Array.from(el.attributes).forEach((attr) => {
          const name = attr.name.toLowerCase();
          const val = String(attr.value || '').replace(/[\u0000-\u001F\u007F]/g, '').trim();
          if (name.startsWith('on') || name === 'srcdoc' || name === 'formaction') {
            el.removeAttribute(attr.name);
            return;
          }
          if (name === 'href' || name === 'xlink:href' || name === 'action') {
            if (!safeLinkRe.test(val)) el.removeAttribute(attr.name);
            return;
          }
          if (name === 'src') {
            if (!safeImgRe.test(val)) el.removeAttribute(attr.name);
            return;
          }
          if (name === 'style') {
            if (/url\s*\(|expression\s*\(|javascript:|@import|-moz-binding/i.test(val)) {
              el.removeAttribute(attr.name);
            }
          }
        });
      });
      return root.innerHTML;
    } catch (_) {
      return escHtml(raw);
    }
  }

  function hydrateBlockHtml(rawHtml, blockId = '') {
    const parser = new DOMParser();
    const doc = parser.parseFromString(`<div>${sanitizeUntrustedHtml(rawHtml || '')}</div>`, 'text/html');
    const wrap = doc.body.firstElementChild || doc.createElement('div');

    wrap.querySelectorAll('.slot-chip').forEach((el) => {
      el.setAttribute('contenteditable', 'false');
      const key = el.getAttribute('data-slot-key') || el.getAttribute('data-slot');
      if (key && STATE.slotMap[key]) {
        const s = STATE.slotMap[key];
        const isMissing = s.value === null || s.value === undefined || isSlotMissingOrWaived(s);
        el.classList.toggle('missing', isMissing);
        el.classList.toggle('updated', STATE.changedSlotKeys.has(key));
        if (isMissing) {
          el.textContent = `待补充(${s.label || key})`;
        } else {
          el.textContent = formatValWithUnit(s.value, s.unit);
        }
        el.title = `${s.label || key} · 来源：${s.source_file || '计算派生'}（单击查全链路溯源 / 双击就地微编辑）`;
      }
    });

    wrap.querySelectorAll('.cite-pill').forEach((el) => {
      el.setAttribute('contenteditable', 'false');
      el.title = '点击在右侧展开标准条款图谱与受影响段落透镜';
    });

    // Enable inline cell editing + subtle hover row-management toolbar for HTML tables
    if (blockId) {
      const tables = Array.from(wrap.querySelectorAll('table'));
      tables.forEach((tbl, tIdx) => {
        if (tbl.closest('.inline-table-wrap')) return;
        tbl.setAttribute('data-inline-table-idx', String(tIdx));
        tbl.querySelectorAll('td, th').forEach((cell) => {
          cell.classList.add('editable-cell');
          cell.setAttribute('contenteditable', 'true');
        });
        const holder = doc.createElement('div');
        holder.className = 'inline-table-wrap';
        holder.setAttribute('data-editor-table-wrap', '1');
        const toolbar = doc.createElement('div');
        toolbar.className = 'inline-table-toolbar';
        toolbar.setAttribute('contenteditable', 'false');
        toolbar.setAttribute('data-editor-chrome', '1');
        toolbar.innerHTML = `
          <span>可点击单元格就地编辑（失焦自动保存并加保护锁）</span>
          <span style="display:inline-flex;gap:5px;align-items:center;">
            <button type="button" class="btn btn-xs" onmousedown="event.preventDefault()" onclick="event.stopPropagation();inlineTableAddRow('${escAttr(blockId)}', ${tIdx})">＋ 加一行</button>
            <button type="button" class="btn btn-xs" onmousedown="event.preventDefault()" onclick="event.stopPropagation();inlineTableDelRow('${escAttr(blockId)}', ${tIdx})">－ 删末行</button>
            <button type="button" class="btn btn-xs btn-slate" onmousedown="event.preventDefault()" onclick="event.stopPropagation();saveInlineTableNow('${escAttr(blockId)}')">保存</button>
          </span>`;
        tbl.parentNode.insertBefore(holder, tbl);
        holder.appendChild(toolbar);
        holder.appendChild(tbl);
      });
    }

    return wrap.innerHTML;
  }

  function renderChapterInterfacesBanner() {
    const chId = STATE.activeChapterId;
    const list = STATE.interfaces.filter((x) => x.from_chapter === chId || x.to_chapter === chId);
    if (!list.length) return '';
    return list.map((ifc) => {
      const signed = ifc.status === 'signed';
      return `
        <div class="blank-card ${signed ? 'signed' : ''}" id="ifc-card-${escAttr(ifc.id)}" style="${signed ? '' : 'border-style:solid;'}">
          <div class="blank-head">
            <div class="blank-title">
              ${signed
                ? `✓ 跨专业接口已签认：${escHtml(ifc.from_discipline)}(${escHtml(ifc.from_chapter)}) → ${escHtml(ifc.to_discipline)}(${escHtml(ifc.to_chapter)})`
                : `跨专业接口条件单：${escHtml(ifc.from_discipline)}(${escHtml(ifc.from_chapter)}) → 待 ${escHtml(ifc.to_discipline)}(${escHtml(ifc.to_chapter)}) 复核`}
            </div>
            ${signed
              ? `<div style="display:flex;gap:6px;align-items:center;"><span class="pill ok">已签认${ifc.signed_by ? ` · ${escHtml(ifc.signed_by)}` : ''}</span><button class="btn btn-xs" onclick="switchProvenanceTab('other')">溯源</button></div>`
              : `<div style="display:flex;gap:6px;align-items:center;"><button class="btn btn-xs" onclick="switchProvenanceTab('other')">溯源</button><button class="btn btn-sm btn-terra" onclick="signInterfaceContract('${escAttr(ifc.id)}')">✓ ${escHtml(ifc.to_discipline)}专业复核签认</button></div>`}
          </div>
          <div class="blank-desc">
            <strong title="${escAttr(ifc.param_key)}">${escHtml((STATE.slotMap[ifc.param_key] && STATE.slotMap[ifc.param_key].label) || ifc.param_key)}</strong>：${escHtml(ifc.old_val)} → <strong>${escHtml(ifc.new_val)}</strong> · ${escHtml(ifc.impact_note || '')}
          </div>
        </div>`;
    }).join('');
  }

  function renderSuggestionCard(block) {
    if (!STATE.revisionMode || !block.suggestion) return '';
    const sug = block.suggestion;
    const oldEx = sug.old_excerpt || '原正文段落（已受人工锁或历史版本保护）';
    const rawNewEx = sug.new_excerpt || sug.proposed_html || '';
    const newEx = /<[a-z][\s\S]*>/i.test(String(rawNewEx)) ? sanitizeUntrustedHtml(rawNewEx) : escHtml(rawNewEx);
    const headline = sug.title || sug.reason || 'AI 联动 / 审校修订建议';
    const subReason = (sug.diff_summary || (sug.title && sug.reason && sug.reason !== sug.title ? sug.reason : '')) || '';
    const verdictTxt = sug.verdict || (sug.source === 'blind_review' ? '双核盲审补强' : '修订建议');
    const stdRefHtml = sug.standard_ref
      ? `<span class="cite-pill" data-ref-code="${escAttr(sug.standard_ref)}" contenteditable="false" onclick="event.stopPropagation();inspectRef('${escJsArg(sug.standard_ref)}')">§ ${escHtml(sug.standard_ref)}</span>`
      : '';
    return `
      <div class="patch-card" id="patch-${escAttr(block.id)}" contenteditable="false">
        <div class="patch-head">
          <div style="display:flex;align-items:center;gap:7px;font-weight:700;font-size:12.5px;flex-wrap:wrap;">
            <span>${escHtml(headline)}</span>
            <span class="pill ${sug.source === 'blind_review' ? 'warn' : 'ok'}">${escHtml(verdictTxt)}</span>
            ${stdRefHtml}
          </div>
          <span style="font-size:11.5px;color:var(--ink-3);">${block.locked ? '人工锁定段保护：不自动覆盖' : '待人工确认'}</span>
        </div>
        ${subReason ? `<div style="font-size:11.5px;color:var(--ink-2);margin-bottom:7px;line-height:1.5;">${escHtml(subReason)}</div>` : ''}
        <span class="diff-del">${escHtml(oldEx)}</span>
        <div class="diff-add">${newEx}</div>
        <div class="patch-foot">
          <span style="font-size:11.5px;color:var(--ink-2);">接受后将更新本段正文并同步刷新校验状态</span>
          <div style="display:flex;gap:7px;">
            <button class="btn btn-sm" onclick="dismissSuggestion('${escAttr(block.id)}')">忽略</button>
            <button class="btn btn-sm btn-slate" onclick="acceptSuggestion('${escAttr(block.id)}')">✓ 接受修订</button>
          </div>
        </div>
      </div>`;
  }

  function renderBlankFillCard(block) {
    if (block.stage !== 'pending') return '';
    const counts = computePendingCounts();
    const isSkel = isInitialSkeletonBlock(block);

    // Upgrade initial skeleton block cards dynamically based on live uploaded files & pre-write blockers
    if (isSkel && counts.uploadedFilesCount > 0) {
      if (counts.preWriteBlockers === 0) {
        return `
          <div class="blank-card ready-card" contenteditable="false">
            <div class="blank-head">
              <div class="blank-title">核心提资与参数已齐备 · 待生成本节正文</div>
              <span class="pill green">写前 0 阻塞</span>
            </div>
            <div class="blank-desc">已载入 ${counts.uploadedFilesCount} 份提资文件且关键指标与接口已全部核定，点击下方按钮立即生成符合 304 号文与强条规范的正式内容。</div>
            <div class="blank-fill-row">
              <button class="btn btn-sm btn-slate" onclick="triggerWriteCurrentChapter()">立即 AI 写本章</button>
              <button class="btn btn-sm" onclick="switchView('progress')">去批量生成全篇</button>
            </div>
          </div>`;
      }
      const summary = formatPreWriteBlockerSummary(counts);
      return `
        <div class="blank-card" contenteditable="false">
          <div class="blank-head">
            <div class="blank-title">已导入 ${counts.uploadedFilesCount} 份提资 · 尚有 ${counts.preWriteBlockers} 项写前待处理</div>
            <button class="btn btn-sm btn-terra" onclick="openPreWriteChecklistModal({ clearContinuation: true })">处理写前待办（${counts.preWriteBlockers} 项）</button>
          </div>
          <div class="blank-desc">尚需处理：${escHtml(summary)}。处理完成后即可立即解锁 AI 写稿（绝不基于残缺口径编造数据）。</div>
        </div>`;
    }

    const meta = block.blank_meta || {};

    // M3 F3: Honest stop-loss friendly Chinese guidance (zero raw proof_stop_loss / P-id / slot_key codes)
    if (meta.proof_stop_loss || meta.stop_loss || meta.kind === 'proof_stop_loss') {
      const rawPoints = [];
      if (Array.isArray(meta.missing_slots)) {
        meta.missing_slots.forEach((sk) => rawPoints.push(`补充核心指标「${resolveFriendlySlotLabel(sk)}」`));
      }
      if (Array.isArray(meta.missing_items)) {
        meta.missing_items.forEach((it) => {
          const txt = sanitizeStopLossHintText(typeof it === 'string' ? it : (it.label || it.message || it.reason || ''));
          if (txt) rawPoints.push(txt);
        });
      }
      if (Array.isArray(meta.reasons)) {
        meta.reasons.forEach((r) => {
          const txt = sanitizeStopLossHintText(r);
          if (txt) rawPoints.push(txt);
        });
      }
      const friendlyReason = sanitizeStopLossHintText(meta.friendly_message || meta.reason || meta.message || '')
        || '因当前缺少部分实测参数或规范支撑依据，系统已按诚实留白原则自动止损，绝不杜撰数据。';
      const pointsHtml = rawPoints.length
        ? `<ul class="stop-loss-list">${rawPoints.slice(0, 4).map((p) => `<li>${escHtml(p)}</li>`).join('')}</ul>`
        : '';
      return `
        <div class="blank-card stop-loss-card" id="stop-loss-card-${escAttr(block.id)}" contenteditable="false">
          <div class="blank-head">
            <div class="blank-title">诚实留白 · 待人工补充依据（已自动止损防编造）</div>
            <span class="pill warn">人工复核</span>
          </div>
          <div class="blank-desc">${escHtml(friendlyReason)}</div>
          ${pointsHtml}
          <div class="blank-fill-row">
            <button class="btn btn-sm btn-terra" onclick="triggerProjectFileUpload()">上传补充资料</button>
            <button class="btn btn-sm btn-slate" id="btn-blank-ai-${escAttr(block.id)}" onclick="aiRewriteBlankBlock('${escAttr(block.id)}')">补充依据后 AI 重写本段</button>
          </div>
        </div>`;
    }

    const slotKey = meta.slot_key
      || meta.missing_slot_key
      || meta.missing_slot
      || (Array.isArray(meta.missing_slots) ? meta.missing_slots[0] : null);
    const slot = slotKey ? STATE.slotMap[slotKey] : null;
    const slotStillMissing = Boolean(slot && (slot.status === 'missing' || slot.status === 'waived'));
    const isTxt = isTextSlot(slot);
    const reason = meta.reason || meta.prompt || meta.message || (slot ? `缺少「${slot.label}」原始依据，请上传补充材料或填入真实值` : '当前段落存在待补齐资料或待确认事项');
    const ph = slot ? getSlotInputPlaceholder(slot) : `直接补录数值${cleanUnit(meta.unit || '') ? ` (${cleanUnit(meta.unit || '')})` : ''}`;

    return `
      <div class="blank-card" contenteditable="false">
        <div class="blank-head">
          <div class="blank-title">缺料留白卡 · ${escHtml((slot && slot.label) || meta.label || block.title)}</div>
          <button class="btn btn-sm btn-terra" onclick="triggerProjectFileUpload()">上传补充资料</button>
        </div>
        <div class="blank-desc">${escHtml(reason)}</div>
        ${slotKey && slotStillMissing ? `
          <div class="blank-fill-row">
            <input type="text" class="blank-input ${isTxt ? 'blank-input-text' : ''}" id="blank-input-${escAttr(block.id)}" placeholder="${escAttr(ph)}" onkeydown="if(event.key==='Enter'){fillBlankSlot('${escAttr(block.id)}','${escAttr(slotKey)}');}" />
            <button class="btn btn-sm btn-dark" onclick="fillBlankSlot('${escAttr(block.id)}','${escAttr(slotKey)}')">${isTxt ? '填入保存' : '填入并 0.1s 重算'}</button>
          </div>` : `
          <div class="blank-fill-row">
            <button class="btn btn-sm btn-slate" id="btn-blank-ai-${escAttr(block.id)}" onclick="aiRewriteBlankBlock('${escAttr(block.id)}')">尝试 AI 补全本段</button>
          </div>`}
      </div>`;
  }

  function renderEditor() {
    const root = $('editor-root');
    if (!root) return;
    const ch = STATE.activeChapter;
    if (!ch) {
      root.innerHTML = renderNbaCapsule() + `<div class="loading-card">请在左侧章节目录选择一章开始编辑。</div>`;
      return;
    }

    const lensRef = STATE.stdLens !== 'all' ? STATE.allRefsMap[STATE.stdLens] : null;
    const lockedCount = STATE.blocks.filter((b) => b.locked).length;
    const blocksHtml = STATE.blocks.map((b) => {
      const isInvalidated = b.claim_status === 'claim_invalidated';
      const stage = b.stage === 'pending' ? 'pending' : 'ready';
      const effectiveStage = isInvalidated ? 'pending' : stage;
      const dimStage = STATE.stageFilter !== 'all' && STATE.stageFilter !== effectiveStage;
      const refIds = Array.isArray(b.ref_ids) ? b.ref_ids : [];
      const htmlStr = b.html_content || '';
      const matchLens = STATE.stdLens !== 'all' && (
        (STATE.stdLensBlocks && STATE.stdLensBlocks.has(b.id))
        || refIds.includes(STATE.stdLens)
        || (lensRef && lensRef.code && refIds.includes(lensRef.code))
        || htmlStr.includes(STATE.stdLens)
        || (lensRef && lensRef.code && htmlStr.includes(lensRef.code))
      );
      const dimLens = STATE.stdLens !== 'all' && !matchLens;
      const srcKind = classifyBlockSourceKind(b);
      const srcMeta = SOURCE_KIND_META[srcKind] || SOURCE_KIND_META.ai_reasoned;
      const dimSource = STATE.sourceLensFilter !== 'all' && STATE.sourceLensFilter !== srcKind;
      const cls = [
        'block',
        `stage-${stage}`,
        isInvalidated ? 'claim-invalidated' : '',
        b.locked ? 'human-locked' : '',
        (dimStage || dimLens || dimSource) ? 'dimmed' : '',
        matchLens ? 'std-focus' : '',
        STATE.sourceLensEnabled ? `source-tinted source-tint-${srcKind}` : '',
      ].filter(Boolean).join(' ');

      const isCollapsed = Boolean(b.is_collapsed);
      const rawHtml = (isCollapsed && b.raw_summary_html) ? b.raw_summary_html : getDisplayBlockHtml(b);
      const hydrated = hydrateBlockHtml(rawHtml, b.id);
      const countsForBlk = computePendingCounts();
      const isReadySkeleton = isInitialSkeletonBlock(b) && countsForBlk.uploadedFilesCount > 0 && countsForBlk.preWriteBlockers === 0;
      const stageTagCls = isInvalidated ? 'invalidated' : (isReadySkeleton ? 'ready' : stage);
      const stageTagHtml = isInvalidated
        ? `${statusDot('invalid')}<span>论断已失效</span>`
        : (stage === 'pending'
          ? (isReadySkeleton ? `${statusDot('draft')}<span>待 AI 写稿</span>` : `${statusDot('pending')}<span>待处理</span>`)
          : `${statusDot('ready')}<span>已成稿</span>`);
      const verdictText = b.verdict ? String(typeof b.verdict === 'string' ? b.verdict : (b.verdict.label || '')) : '';
      const isAbnormalVerdict = Boolean(verdictText && !['已核验', '通过', '合规', '已成稿'].includes(verdictText));
      const defendedList = getBlockDefendedChallenges(b);
      const blkDisplayTitle = isReadySkeleton
        ? String(b.title || '').replace(/[（(](?:骨架留白|待提资与生成)[）)]/g, '（待 AI 写稿）')
        : (b.title || '');
      const lockMetaParts = [
        b.locked_by ? `锁定人：${b.locked_by}` : '',
        b.locked_at ? `时间：${b.locked_at}` : '',
        b.lock_reason ? `原因：${b.lock_reason}` : '',
      ].filter(Boolean);
      const lockTooltip = b.locked
        ? `人工已锁定${lockMetaParts.length ? '（' + lockMetaParts.join(' · ') + '）' : ''} — AI 重写本章将严格跳过此段，联动变更仅生成红绿建议卡`
        : '点击锁定此段内容（防 AI 覆盖，联动变更仅出红绿建议卡）';

      return `
        <div class="${cls}" id="block-${escAttr(b.id)}" data-block-id="${escAttr(b.id)}" data-source-kind="${escAttr(srcKind)}" onclick="setActiveBlock('${escAttr(b.id)}')">
          <div class="blk-head" contenteditable="false">
            <div class="blk-head-left">
              <span class="stage-tag ${stageTagCls}">${stageTagHtml}</span>
              ${STATE.sourceLensEnabled ? `<span class="source-kind-pill sk-${escAttr(srcKind)}" title="${escAttr(srcMeta.desc)}">${escHtml(srcMeta.label)}</span>` : ''}
              <span class="blk-title">${escHtml(blkDisplayTitle)}</span>
              ${defendedList.length ? `<button type="button" class="defended-pill" onclick="event.stopPropagation();openDefendedChallengesModal('${escAttr(b.id)}')" title="点击查看蓝军发改委退审拷问与正文封堵回应摘要">${uiIco('shield', 'ui-ico-xs')}<span>已封堵 ${defendedList.length} 条退审质疑</span></button>` : ''}
              <span class="presence-pill-slot" id="presence-slot-${escAttr(b.id)}"></span>
              ${isAbnormalVerdict ? `<span class="pill warn">${escHtml(verdictText)}</span>` : ''}
            </div>
            <div class="blk-head-right">
              <button class="lock-badge ${b.locked ? 'locked is-locked' : 'is-unlocked'}" onclick="event.stopPropagation();toggleBlockLock('${escAttr(b.id)}')" title="${escAttr(lockTooltip)}">
                ${b.locked ? `${uiIco('lock', 'ui-ico-xs')}<span>已锁定</span>` : uiIco('unlock', 'ui-ico-xs')}
              </button>
              <button class="btn btn-xs blk-action-ghost" id="btn-collapse-${escAttr(b.id)}" onclick="event.stopPropagation();toggleBlockCollapse('${escAttr(b.id)}')" title="无损切换领导摘要视图 / 完整详表（保留原稿与表格）">
                ${b.is_collapsed ? '/展开' : '/精简'}
              </button>
              ${!b.locked ? `<button class="btn btn-xs blk-action-ghost ${STATE.confirmDeleteKey === 'blk:' + b.id ? 'btn-del-confirm' : ''}" onclick="event.stopPropagation();deleteBlockItem('${escAttr(b.id)}','${escJsArg(b.title || b.id)}')" title="删除此未锁定段落">${STATE.confirmDeleteKey === 'blk:' + b.id ? '确认删?' : uiIco('trash', 'ui-ico-xs')}</button>` : ''}
            </div>
          </div>

          ${renderClaimInvalidBanner(b)}
          ${renderLocalDraftBanner(b)}
          ${renderSuggestionCard(b)}
          ${isCollapsed ? `
            <div class="collapsed-preview-banner" contenteditable="false">
              <span>精简预览态（只读保护，防误改覆盖原文）· 点击「/展开」后可编辑与排版</span>
              <button class="btn btn-xs btn-slate" onclick="event.stopPropagation();toggleBlockCollapse('${escAttr(b.id)}', false)">/展开编辑</button>
            </div>
            <div class="block-body is-collapsed-preview"
                 id="block-body-${escAttr(b.id)}"
                 data-block-id="${escAttr(b.id)}"
                 contenteditable="false">${hydrated}</div>` : (isPlateModeEnabled() ? `
            <div class="block-body plate-host"
                 id="block-body-${escAttr(b.id)}"
                 data-block-id="${escAttr(b.id)}"
                 data-plate-host="${escAttr(b.id)}"></div>` : `
            <div class="block-body"
                 id="block-body-${escAttr(b.id)}"
                 data-block-id="${escAttr(b.id)}"
                 contenteditable="true"
                 onfocus="setActiveBlock('${escAttr(b.id)}')"
                 oninput="markBlockEdited('${escAttr(b.id)}')"
                 onblur="handleBlockBlur('${escAttr(b.id)}', this)">${hydrated}</div>`)}

          ${renderBlankFillCard(b)}
        </div>`;
    }).join('');

    root.innerHTML = `
      ${renderNbaCapsule()}
      ${lockedCount > 0 ? `<div class="doc-meta-slim">${uiIco('lock', 'ui-ico-xs')}<span>已锁定 ${lockedCount}/${STATE.blocks.length} 段</span></div>` : ''}
      <div class="doc-title-row">
        <h1 class="doc-h1">第${escHtml(ch.num)}章 ${escHtml(ch.title)}</h1>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button class="btn btn-sm" id="btn-chapter-lock-ready" onclick="batchLockChapter('lock_ready')" title="一键锁定本章所有「已成稿」段落，AI 重写本章时将严格跳过保护">锁定本章已成稿</button>
          ${lockedCount > 0 ? `<button class="btn btn-sm" id="btn-chapter-unlock-all" onclick="batchLockChapter('unlock_all')" title="解锁本章全部段落">解锁本章 (${lockedCount})</button>` : ''}
          <button class="btn btn-sm" onclick="openAddBlockModal()">＋ 新增段落</button>
        </div>
      </div>
      ${renderChapterInterfacesBanner()}
      ${blocksHtml || `<div class="info-card empty-hint">本章暂无正文段落。点击右上角「AI 写本章」生成符合 304 号文与强条规范的初稿，或点击「＋ 新增段落」手动编写。</div>`}
      <div id="ch-charts-strip-host">${renderChapterInlineChartsStrip(ch.id)}</div>
    `;

    // Sync dirty snapshots (native mode) OR mount/sync Plate AI micro-editors (Plate mode)
    STATE.userEditedBlocks = new Set();
    if (isPlateModeEnabled()) {
      syncPlateChapter();
    } else {
      STATE.blocks.forEach((b) => {
        const bodyEl = $(`block-body-${b.id}`);
        if (bodyEl && !b.is_collapsed) {
          STATE.dirtySnapshots[b.id] = sanitizeBlockHtmlForSave(bodyEl.innerHTML);
        }
      });
    }
    renderPresencePills();
    renderSaveRetryBar();
    syncRibbonLockButton();
    syncPreWriteGateButtons();
  }

  function sanitizeBlockHtmlForSave(rawHtml) {
    const parser = new DOMParser();
    const doc = parser.parseFromString(`<div>${sanitizeUntrustedHtml(rawHtml || '')}</div>`, 'text/html');
    const wrap = doc.body.firstElementChild || doc.createElement('div');
    wrap.querySelectorAll('[data-editor-chrome="1"]').forEach((el) => el.remove());
    wrap.querySelectorAll('[data-editor-table-wrap="1"]').forEach((holder) => {
      const parent = holder.parentNode;
      while (holder.firstChild) {
        parent.insertBefore(holder.firstChild, holder);
      }
      holder.remove();
    });
    wrap.querySelectorAll('table[data-inline-table-idx]').forEach((tbl) => {
      tbl.removeAttribute('data-inline-table-idx');
    });
    wrap.querySelectorAll('td.editable-cell, th.editable-cell').forEach((cell) => {
      cell.classList.remove('editable-cell');
      cell.removeAttribute('contenteditable');
    });
    wrap.querySelectorAll('.slot-chip, .cite-pill').forEach((el) => {
      el.classList.remove('ripple-pulse', 'updated', 'missing');
      el.removeAttribute('title');
      el.removeAttribute('contenteditable');
    });
    return wrap.innerHTML.trim();
  }

  async function persistInlineTableEdit(blockId, successMsg) {
    const bodyEl = $(`block-body-${blockId}`);
    if (!bodyEl) return;
    const cleanHtml = sanitizeBlockHtmlForSave(bodyEl.innerHTML);
    STATE.dirtySnapshots[blockId] = cleanHtml;
    STATE.userEditedBlocks.delete(blockId);
    try {
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}`), {
        method: 'PATCH',
        body: { html_content: cleanHtml },
      });
      if (res && res.block) replaceLocalBlock(res.block);
      renderEditor();
      fetchQualityMetrics(false);
      fetchProvenance();
      toast(successMsg || '✓ 已保存表格修改并自动加保护锁');
    } catch (err) {
      toast(`保存表格失败：${err.message}`, 3500);
    }
  }

  async function inlineTableAddRow(blockId, tableIdx) {
    const bodyEl = $(`block-body-${blockId}`);
    if (!bodyEl) return;
    const tbl = bodyEl.querySelector(`table[data-inline-table-idx="${tableIdx}"]`) || bodyEl.querySelectorAll('table')[tableIdx];
    if (!tbl) return;
    const tbody = tbl.querySelector('tbody') || tbl;
    const rows = tbody.querySelectorAll('tr');
    const colCount = rows.length
      ? rows[rows.length - 1].querySelectorAll('td, th').length
      : (tbl.querySelectorAll('thead tr th, tr th').length || 3);
    const tr = document.createElement('tr');
    for (let i = 0; i < Math.max(1, colCount); i += 1) {
      const td = document.createElement('td');
      td.className = 'editable-cell';
      td.setAttribute('contenteditable', 'true');
      td.textContent = i === 0 ? '新增项' : '待填';
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
    await persistInlineTableEdit(blockId, '✓ 已新增表格行并自动加保护锁');
  }

  async function inlineTableDelRow(blockId, tableIdx) {
    const bodyEl = $(`block-body-${blockId}`);
    if (!bodyEl) return;
    const tbl = bodyEl.querySelector(`table[data-inline-table-idx="${tableIdx}"]`) || bodyEl.querySelectorAll('table')[tableIdx];
    if (!tbl) return;
    const tbody = tbl.querySelector('tbody') || tbl;
    const rows = Array.from(tbody.querySelectorAll('tr')).filter((r) => !r.closest('thead'));
    if (rows.length <= 1) {
      toast('表格至少保留 1 行数据');
      return;
    }
    rows[rows.length - 1].remove();
    await persistInlineTableEdit(blockId, '✓ 已删除表格末行并自动加保护锁');
  }

  async function saveInlineTableNow(blockId) {
    await persistInlineTableEdit(blockId, '✓ 已保存正文表格修改并自动加保护锁');
  }

  function markBlockEdited(blockId) {
    if (blockId) {
      STATE.userEditedBlocks.add(blockId);
      scheduleLocalBlockDraft(STATE.projectId, blockId);
    }
  }

  function setActiveBlock(blockId) {
    if (STATE.activeBlockId !== blockId) {
      STATE.activeBlockId = blockId;
      updateContextPill();
      syncOutlineActiveBlock(blockId, { scrollOutline: true });
    }
    if (blockId) {
      acquireBlockPresence(blockId);
    }
    syncRibbonLockButton();
    syncPreWriteGateButtons();
  }

  function syncRibbonLockButton() {
    const btn = $('btn-ribbon-lock-blk');
    if (!btn) return;
    const bid = STATE.activeBlockId;
    const blk = bid ? STATE.blocks.find((b) => b.id === bid) : null;
    const isLocked = Boolean(blk && blk.locked);
    btn.classList.toggle('active', isLocked);
    btn.textContent = isLocked ? '解锁当前段' : '锁当前段';
    btn.title = isLocked ? '点击解锁当前选中段落' : '点击锁定当前选中段落（防 AI 覆盖）';
  }

  async function handleBlockBlur(blockId, el) {
    const block = STATE.blocks.find((b) => b.id === blockId);
    if (!block || !el) return;
    if (block.is_collapsed) return; // Never overwrite full html while block is collapsed
    if (!STATE.userEditedBlocks.has(blockId)) return; // Only save when user genuinely typed/formatted
    const cleanHtml = sanitizeBlockHtmlForSave(el.innerHTML);
    const prevClean = STATE.dirtySnapshots[blockId] ?? '';
    STATE.userEditedBlocks.delete(blockId);
    if (cleanHtml === prevClean) return;

    STATE.dirtySnapshots[blockId] = cleanHtml;
    try {
      const body = { html_content: cleanHtml };
      if (typeof block.version === 'number') body.base_version = block.version;
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}`), {
        method: 'PATCH',
        body,
      });
      clearLocalBlockDraft(STATE.projectId, blockId);
      STATE.failedSaves.delete(blockId);
      renderSaveRetryBar();
      if (res && res.block) {
        replaceLocalBlock(res.block);
      }
      if (res && res.vitals) STATE.vitals = { ...STATE.vitals, ...res.vitals };
      // Update lock badge in-place without losing scroll/caret abruptly
      const blkEl = $(`block-${blockId}`);
      if (blkEl && res && res.block && res.block.locked) {
        blkEl.classList.add('human-locked');
        const badge = blkEl.querySelector('.lock-badge');
        if (badge) {
          badge.classList.remove('is-unlocked');
          badge.classList.add('locked', 'is-locked');
          badge.innerHTML = `${uiIco('lock', 'ui-ico-xs')}<span>已锁定</span>`;
        }
      }
      renderChapterOutline();
      renderVitals();
      fetchQualityMetrics(false);
      fetchProvenance();
      toast('已保存人工编辑并自动加保护锁');
    } catch (err) {
      saveLocalBlockDraft(STATE.projectId, blockId, cleanHtml, block.version, block.title);
      if (isVersionConflictError(err)) {
        openConflictMergeModal({
          kind: 'block',
          projectId: STATE.projectId,
          blockId,
          blockTitle: block.title || '正文段落',
          myHtml: cleanHtml,
          locked: Boolean(block.locked),
          payload: err.payload || {},
        });
      } else {
        STATE.failedSaves.set(blockId, {
          projectId: STATE.projectId,
          cleanHtml,
          locked: Boolean(block.locked),
          title: block.title || '正文段落',
          error: err && err.message,
          failedAt: Date.now(),
        });
        renderSaveRetryBar();
        toast(`保存段落失败（已暂存本地草稿）：${err.message}`, 4000);
      }
    }
  }

  function replaceLocalBlock(updated) {
    const idx = STATE.blocks.findIndex((b) => b.id === updated.id);
    if (idx >= 0) STATE.blocks[idx] = updated;
    else STATE.blocks.push(updated);
    syncActiveChapterSectionsCache();
  }

  async function toggleBlockLock(blockId) {
    // [RACE-03] Flush unsaved Plate edits BEFORE toggling lock so locked view NEVER flashes stale text!
    await flushPlateDirtyBeforeNav();
    const block = STATE.blocks.find((b) => b.id === blockId);
    if (!block) return;
    const nextLocked = !block.locked;
    try {
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}/lock`), {
        method: 'POST',
        body: {
          locked: nextLocked,
          reason: nextLocked ? '正文逐段人工锁定（防 AI 覆盖）' : '手动解锁允许协同更新',
        },
      });
      if (res && res.block) replaceLocalBlock(res.block);
      renderEditor();
      renderChapterOutline();
      syncRibbonLockButton();
      fetchProvenance().then(() => {
        if (STATE.rightTab === 'inspector' && STATE.provActiveCat === 'other') {
          renderOtherProvenance();
        }
      });
      toast(res && res.block && res.block.locked
        ? '已锁定段落（AI 重写将跳过本段，联动仅生成红绿建议卡）'
        : '已解锁段落，允许 AI 协同更新');
    } catch (err) {
      toast(`切换锁状态失败：${err.message}`, 3500);
    }
  }

  async function batchLockChapter(action) {
    if (!STATE.projectId || !STATE.activeChapterId || STATE.isBatchLocking) return;
    await flushPlateDirtyBeforeNav();
    STATE.isBatchLocking = true;
    const btn = action === 'unlock_all' ? $('btn-chapter-unlock-all') : $('btn-chapter-lock-ready');
    if (btn) btn.disabled = true;
    const reasonMap = {
      lock_ready: '一键锁定本章已成稿段落',
      lock_all: '一键锁定本章全部段落',
      unlock_all: '一键解锁本章全部段落',
    };
    try {
      const res = await apiFetch(projApi(`chapters/${encodeURIComponent(STATE.activeChapterId)}/lock-batch`), {
        method: 'POST',
        body: { action, reason: reasonMap[action] || '章节批量锁定操作' },
      });
      if (res && Array.isArray(res.blocks)) {
        STATE.blocks = res.blocks;
        syncActiveChapterSectionsCache();
      } else {
        await loadChapter(STATE.activeChapterId, { skipViewSwitch: true });
      }
      renderEditor();
      renderChapterOutline();
      await fetchProvenance();
      if (STATE.rightTab === 'inspector' && STATE.provActiveCat === 'other') {
        renderOtherProvenance();
      }
      const cnt = (res && res.updated_count !== undefined) ? res.updated_count : 0;
      if (action === 'unlock_all') {
        toast(`已解锁本章 ${cnt} 个段落`);
      } else {
        toast(`已锁定保护本章 ${cnt} 个已成稿段落（AI 重写将严格跳过）`);
      }
    } catch (err) {
      toast(`批量锁定失败：${err.message}`, 3500);
    } finally {
      STATE.isBatchLocking = false;
      if (btn) btn.disabled = false;
    }
  }

  function toggleActiveBlockLock() {
    const bid = resolveSelectionBlockId() || STATE.activeBlockId;
    if (!bid) {
      toast('请先点击或选中一个正文段落');
      return;
    }
    STATE.activeBlockId = bid;
    toggleBlockLock(bid);
  }

  function deleteBlockItem(blockId, blockTitle) {
    armOrExecuteDelete(`blk:${blockId}`, blockTitle || blockId, async () => {
      try {
        await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}`), { method: 'DELETE' });
        await Promise.all([
          refreshChaptersSummary(),
          loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
          fetchProvenance(),
        ]);
        renderVitals();
        toast(`已删除段落「${blockTitle || blockId}」`);
      } catch (err) {
        toast(`删除段落失败：${err.message}`, 3500);
      }
    }, renderEditor);
  }

  async function toggleBlockCollapse(blockId, forceCollapsed = null) {
    const block = STATE.blocks.find((b) => b.id === blockId);
    if (!block) return;
    const nextCollapsed = forceCollapsed !== null ? forceCollapsed : !block.is_collapsed;
    const btn = $(`btn-collapse-${blockId}`);
    try {
      // When condensing a block that has no AI summary yet, call real AI rewrite endpoint (ZERO fake truncation!)
      if (nextCollapsed && !block.raw_summary_html) {
        if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 精简中'; }
        toast('正在调用 AI 生成本段精炼摘要…', 4000);
        const rw = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}/rewrite`), {
          method: 'POST',
          body: { action: 'simplify' },
        });
        if (rw && rw.ok === false) {
          toast(`AI 精简失败：${rw.llm_error || rw.reply || '模型暂不可用'}`, 4000);
          return;
        }
        if (rw && rw.block) replaceLocalBlock(rw.block);
        else await loadChapter(STATE.activeChapterId, { skipViewSwitch: true });
        renderEditor();
        toast('已通过 AI 生成本段精炼摘要');
        return;
      }

      const patchBody = {
        is_collapsed: nextCollapsed,
        locked: block.locked,
      };
      if (typeof block.version === 'number') patchBody.base_version = block.version;
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}`), {
        method: 'PATCH',
        body: patchBody,
      });
      if (res && res.block) replaceLocalBlock(res.block);
      renderEditor();
      toast(nextCollapsed ? '已执行 /精简：无损切换领导摘要视图' : '已执行 /展开：恢复完整正文与详表');
    } catch (err) {
      toast(`切换折叠失败：${err.message}`, 3500);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function aiRewriteBlankBlock(blockId) {
    ensurePreWriteReady(() => _execAiRewriteBlankBlock(blockId), { label: '立即 AI 补全本段' });
  }

  async function _execAiRewriteBlankBlock(blockId) {
    await flushPlateDirtyBeforeNav();
    const btn = $(`btn-blank-ai-${blockId}`);
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> AI 补全中…'; }
    toast('正在调用 AI 结合已确认参数与强条定向补全本段…', 5000);
    try {
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}/rewrite`), {
        method: 'POST',
        body: { action: 'fill_blank' },
      });
      if (res && res.ok === false) {
        toast(`AI 补全失败：${res.llm_error || res.reply || '模型暂不可用'}`, 4000);
        return;
      }
      await Promise.all([
        refreshChaptersSummary(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
        fetchProvenance(),
      ]);
      renderVitals();
      if (res && res.suggestion) {
        STATE.revisionMode = true;
        $('btn-rev-mode')?.classList.add('active');
        await jumpToPatchCard(STATE.activeChapterId, blockId);
        toast('已为锁定段生成 AI 补全红绿建议卡');
      } else {
        toast('已定向完成本段 AI 补全并同步更新状态');
      }
    } catch (err) {
      toast(`AI 补全本段失败：${err.message}`, 4000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '尝试 AI 补全本段'; }
    }
  }

  async function refreshRubrics() {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('audit/rubrics'));
      if (res && Array.isArray(res.rubrics)) {
        STATE.rubrics = res.rubrics;
        renderAuditPanel();
      }
    } catch (_) {}
  }

  async function acceptSuggestion(blockId) {
    try {
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}/suggestion/accept`), {
        method: 'POST',
        body: {},
      });
      if (res && res.block) {
        replaceLocalBlock(res.block);
        STATE.dirtySnapshots[blockId] = res.block.html_content || '';
      }
      if (res && res.vitals) STATE.vitals = { ...STATE.vitals, ...res.vitals };
      await Promise.all([
        refreshChaptersSummary(),
        runLintScan({ silent: true }),
        fetchProvenance(),
        fetchImportedComments(),
        refreshRubrics(),
      ]);
      renderEditor();
      renderVitals();
      fetchQualityMetrics(false);
      toast('已接受红绿修订建议并同步刷新校验状态');
    } catch (err) {
      toast(`接受修订失败：${err.message}`, 3500);
    }
  }

  async function dismissSuggestion(blockId) {
    try {
      const res = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}/suggestion/dismiss`), {
        method: 'POST',
        body: {},
      });
      if (res && res.block) replaceLocalBlock(res.block);
      renderEditor();
      fetchImportedComments();
      refreshRubrics();
      toast('已忽略该修订建议卡');
    } catch (err) {
      toast(`操作失败：${err.message}`, 3500);
    }
  }

  async function fillBlankSlot(blockId, slotKey) {
    const slot = STATE.slotMap[slotKey];
    const isTxt = isTextSlot(slot);
    const inp = $(`blank-input-${blockId}`);
    const raw = (inp ? inp.value : '').trim();
    if (!raw) {
      toast(isTxt ? '请输入真实文字内容' : '请输入补录的参数值');
      return;
    }
    const val = parseSlotInputValue(slot, raw);
    try {
      await updateSlotValue(slotKey, val, { status: 'confirmed', source_file: '手工留白补录' });
      // Try targeted AI fill_blank rewrite so stale placeholder prose is cleanly updated; fallback to stage=ready
      const rw = await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}/rewrite`), {
        method: 'POST',
        body: { action: 'fill_blank' },
      }).catch(() => null);
      if (!rw || rw.ok === false) {
        await apiFetch(projApi(`blocks/${encodeURIComponent(blockId)}`), {
          method: 'PATCH',
          body: { stage: 'ready', blank_meta: null, locked: false },
        }).catch(() => null);
      }
      await Promise.all([
        fetchSlots(),
        refreshFilesAndDiffs(),
        refreshChaptersSummary(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
        fetchProvenance(),
      ]);
      renderVitals();
      renderLeftRail();
      renderParamsTable();
      renderProgressView();
      toast(`已补录 ${slotKey} = ${val} 并完成全篇 0.1s 重算与段落更新`);
    } catch (err) {
      toast(`补录失败：${err.message}`, 3500);
    }
  }

  function openAddBlockModal() {
    if (!STATE.activeChapter) return;
    $('modal-title').textContent = `＋ 新增段落 · 第${STATE.activeChapter.num}章 ${STATE.activeChapter.title}`;
    $('modal-body').innerHTML = `
      <div class="form-field">
        <label>段落标题</label>
        <input id="new-blk-title" placeholder="例如：5.2.9 专项补充论证" />
      </div>
      <div class="form-field">
        <label>正文内容</label>
        <textarea id="new-blk-text" rows="5" style="width:100%;padding:9px;border:1px solid var(--glass-border-strong);border-radius:10px;font-family:inherit;font-size:13px;" placeholder="输入段落正文..."></textarea>
      </div>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-dark" onclick="submitNewBlock()">保存段落</button>`;
    openModal();
  }

  async function submitNewBlock() {
    const title = ($('new-blk-title')?.value || '').trim() || '新增段落';
    const text = ($('new-blk-text')?.value || '').trim();
    if (!text) { toast('请输入正文内容'); return; }
    try {
      await apiFetch(projApi(`chapters/${encodeURIComponent(STATE.activeChapterId)}/blocks`), {
        method: 'POST',
        body: {
          title,
          html_content: `<p><strong>${escHtml(title)}：</strong>${escHtml(text)}</p>`,
          stage: 'ready',
          owner: 'human',
        },
      });
      closeModal();
      await Promise.all([
        refreshChaptersSummary(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
      ]);
      toast('已新增段落');
    } catch (err) {
      toast(`新增失败：${err.message}`, 3500);
    }
  }

  function setDraftMode(_mode) {
    // 保留无害兼容入口：v0.9.15 起已取消前端二选一开关，统一走智能分层深度 mode="full"
    STATE.draftMode = 'full';
    syncDraftModeUi();
  }

  function syncDraftModeUi() {
    syncPreWriteGateButtons();
  }

  async function triggerWriteCurrentChapter() {
    if (!STATE.activeChapterId || STATE.isWritingChapter) return;
    ensurePreWriteReady(() => _execWriteCurrentChapter(), {
      label: '立即 AI 写本章',
    });
  }

  async function _execWriteCurrentChapter() {
    if (!STATE.activeChapterId || STATE.isWritingChapter) return;
    await flushPlateDirtyBeforeNav();
    STATE.isWritingChapter = true;
    const mode = 'full';
    const btn = $('btn-ai-write-ch');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> AI 写稿中...'; }
    toast(`正在调用 ${getFastModelName()} 生成第 ${STATE.activeChapter?.num || ''} 章并进行 V1–V11 校验...`, 5000);
    try {
      const res = await apiFetch(projApi('ai/write-chapter'), {
        method: 'POST',
        body: { chapter_id: STATE.activeChapterId, mode },
      });
      await Promise.all([
        refreshChaptersSummary(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
        runLintScan({ silent: true }),
        fetchQualityMetrics(false),
        fetchProvenance(),
      ]);
      const sugCnt = res.suggestions_created || 0;
      const preservedCnt = res.locked_preserved_count
        ?? (Array.isArray(res.preserved_locked_blocks) ? res.preserved_locked_blocks.length : 0);
      if (res && (res.llm_error || res.model === 'deterministic')) {
        toast(`AI 写章模型异常（${res.llm_error || '降级响应'}），已保护既有正文未强行覆盖`, 5000);
      } else if (preservedCnt > 0) {
        toast(`AI 写作完成 · 已保护 ${preservedCnt} 个人工锁定段（仅重写未锁定段）${sugCnt ? `，生成 ${sugCnt} 条建议卡` : ''}`, 4600);
      } else {
        toast(`AI 写作完成（模型：${res.model || getFastModelName()}，自愈 ${res.heal_rounds || 0} 轮${sugCnt ? `，为锁定段生成 ${sugCnt} 条建议卡` : ''}）`, 3800);
      }
    } catch (err) {
      toast(`AI 写章失败：${err.message}`, 4000);
    } finally {
      STATE.isWritingChapter = false;
      if (btn) { btn.disabled = false; syncDraftModeUi(); }
    }
  }

  /* ==================== SLOT MICRO-EDIT POPOVER & FACT STRIP (0ms FUSED CARD + DYNAMIC CLAMP) ==================== */

  function openSlotPopoverFromPlate(slotKey, anchorElOrRect) {
    if (!slotKey) return;
    let rect = null;
    if (anchorElOrRect && typeof anchorElOrRect.getBoundingClientRect === 'function') {
      rect = anchorElOrRect.getBoundingClientRect();
    } else if (anchorElOrRect && typeof anchorElOrRect === 'object' && typeof anchorElOrRect.left === 'number') {
      rect = anchorElOrRect;
    } else {
      const found = document.querySelector(`[data-slot-key="${CSS.escape(String(slotKey))}"]`);
      if (found) rect = found.getBoundingClientRect();
    }
    const fakeTarget = {
      getBoundingClientRect: () => rect || { left: Math.round(window.innerWidth / 2 - 140), top: 140, bottom: 164, width: 60, height: 24 },
    };
    openSlotPopover({ target: fakeTarget, stopPropagation: () => {} }, slotKey);
  }

  function openSlotPopover(evOrEl, slotKey) {
    if (evOrEl && typeof evOrEl.stopPropagation === 'function') evOrEl.stopPropagation();
    const pop = $('slot-popover');
    if (!pop) return;
    const slot = STATE.slotMap[slotKey];
    if (!slot) {
      toast(`未找到参数：${slotKey}`);
      return;
    }

    const isDerived = slot.status === 'derived' || Boolean(slot.formula);
    const isTxt = isTextSlot(slot);
    $('pop-title').textContent = `${slot.label || slotKey} (${slot.locked ? '已锁定' : (isDerived ? '自动派生' : '可编辑')})`;
    $('pop-meta').innerHTML = `
      <div>来源：${escHtml(slot.source_file || '项目统一基准参数')}${slot.source_page ? ` ${escHtml(slot.source_page)}` : ''}</div>
      ${slot.formula ? `<div class="formula-tip">公式：${escHtml(slot.formula)}</div>` : ''}`;

    const dispUnit = cleanUnit(slot.unit);
    if (isDerived) {
      $('pop-controls').innerHTML = `
        <div class="pop-controls-row">
          <strong style="font-size:14px;">${escHtml(formatValWithUnit(slot.value, dispUnit))}</strong>
          <button class="btn btn-sm btn-slate" onclick="closePopover();toggleFactStrip(true)">调源头参数</button>
        </div>
        <div class="pop-footer-links">
          <span style="font-size:11.5px;color:var(--ink-3);">由自动核算引擎实时联动派生</span>
          <button class="btn btn-xs btn-dark" onclick="closePopover();inspectDerived('${escAttr(slotKey)}')">查看全链路溯源 →</button>
        </div>`;
    } else if (slot.locked) {
      $('pop-controls').innerHTML = `
        <div class="pop-controls-row">
          <strong style="font-size:14px;">${escHtml(formatValWithUnit(slot.value, dispUnit))}</strong>
          <span class="pill neutral">已冻结</span>
        </div>
        <div class="pop-footer-links">
          <button class="btn btn-xs" onclick="closePopover();toggleSlotLock('${escAttr(slotKey)}')">解锁参数</button>
          <button class="btn btn-xs btn-dark" onclick="closePopover();inspectFactProvenance('${escAttr(slotKey)}')">查看全链路溯源 →</button>
        </div>`;
    } else {
      $('pop-controls').innerHTML = `
        <div class="pop-controls-row">
          <input type="text" id="pop-input" class="blank-input" style="${isTxt ? 'flex:1;min-width:190px;' : 'width:116px;'}" value="${escAttr(slot.value ?? '')}" placeholder="${escAttr(getSlotInputPlaceholder(slot))}" onkeydown="if(event.key==='Enter'){applyPopoverEdit('${escAttr(slotKey)}');}" />
          ${dispUnit ? `<span style="font-size:11.5px;color:var(--ink-3);">${escHtml(dispUnit)}</span>` : ''}
          <button class="btn btn-sm btn-dark" onclick="applyPopoverEdit('${escAttr(slotKey)}')">${isTxt ? '保存更新' : '更新联动'}</button>
        </div>
        <div class="pop-footer-links">
          <button class="btn btn-xs" onclick="closePopover();toggleSlotLock('${escAttr(slotKey)}')">锁定参数</button>
          <button class="btn btn-xs" onclick="closePopover();inspectFactProvenance('${escAttr(slotKey)}')">查看全链路溯源 →</button>
        </div>`;
    }

    const anchorEl = (evOrEl && evOrEl.target && typeof evOrEl.target.getBoundingClientRect === 'function')
      ? evOrEl.target
      : (evOrEl && typeof evOrEl.getBoundingClientRect === 'function' ? evOrEl : null);
    const rect = anchorEl
      ? anchorEl.getBoundingClientRect()
      : { left: Math.round(window.innerWidth / 2 - 160), top: 140, bottom: 164, width: 60, height: 24 };

    // Measure actual rendered popover size cleanly before placing (prevents right/bottom edge clip!)
    pop.style.visibility = 'hidden';
    pop.classList.add('open');
    const popW = pop.offsetWidth || 336;
    const popH = pop.offsetHeight || 168;
    const pad = 12;
    const clampedLeft = Math.max(pad, Math.min(rect.left, window.innerWidth - popW - pad));
    let clampedTop = rect.bottom + 8;
    if (clampedTop + popH > window.innerHeight - pad) {
      clampedTop = Math.max(58, rect.top - popH - 8);
    }
    pop.style.left = `${Math.round(clampedLeft)}px`;
    pop.style.top = `${Math.round(clampedTop)}px`;
    pop.style.visibility = '';
    setTimeout(() => $('pop-input')?.focus(), 20);
  }

  function closePopover() {
    $('slot-popover')?.classList.remove('open');
  }

  async function applyPopoverEdit(slotKey) {
    const raw = ($('pop-input')?.value || '').trim();
    if (raw === '') return;
    const val = parseSlotInputValue(STATE.slotMap[slotKey], raw);
    closePopover();
    await updateSlotValue(slotKey, val, { status: 'confirmed', source_file: '正文微编辑' });
  }

  async function updateSlotValue(slotKey, value, extra = {}) {
    try {
      const { skipReloadChecklist, skipSimulate, ...apiExtra } = extra || {};
      const curSlot = STATE.slotMap[slotKey];

      // M2 F2: Pre-flight DAG blast-radius simulation (<50ms); silent pass on low-impact changes
      if (!skipSimulate && apiExtra.base_version === undefined) {
        const patch = { scalars: { [slotKey]: value } };
        const sim = await simulateDagPatch(patch);
        if (sim.ok && sim.data && isHighImpactBlastRadius(sim.data.blast_radius)) {
          const baseVersions = (curSlot && typeof curSlot.version === 'number')
            ? { [slotKey]: curSlot.version }
            : {};
          openBlastRadiusModal(sim.data, {
            kind: 'slot',
            slotKey,
            value,
            extra: apiExtra,
            patch,
            baseVersions,
            reason: `调整指标：${(curSlot && curSlot.label) || resolveFriendlySlotLabel(slotKey)}`,
          });
          return;
        }
      }

      const reqBody = { value, ...apiExtra };
      if (curSlot && typeof curSlot.version === 'number' && reqBody.base_version === undefined) {
        reqBody.base_version = curSlot.version;
      }
      const res = await apiFetch(projApi(`slots/${encodeURIComponent(slotKey)}`), {
        method: 'PATCH',
        body: reqBody,
      });
      const changed = (res.recalc && res.recalc.changed_slots)
        ? res.recalc.changed_slots.map((x) => x.slot_key || x)
        : [slotKey];
      STATE.changedSlotKeys = new Set([slotKey, ...changed]);
      applySlotsPayload(res);
      if (res.recalc && Array.isArray(res.recalc.sensitivity)) {
        STATE.sensitivity = res.recalc.sensitivity;
      }

      // Reload current chapter if locked blocks received PatchSuggestion; otherwise refresh live UI & skeleton cards
      const hasLockedImpact = Array.isArray(res.impacted_blocks) && res.impacted_blocks.some((ib) => {
        const blk = STATE.blocks.find((b) => b.id === (ib.block_id || ib.id || ib));
        return Boolean(blk && blk.locked);
      });
      const hasSkeletonBlk = (STATE.blocks || []).some((b) => isInitialSkeletonBlock(b));
      if (hasLockedImpact || (res.triggered_interfaces && res.triggered_interfaces.length)) {
        await Promise.all([
          hasLockedImpact ? loadChapter(STATE.activeChapterId, { skipViewSwitch: true }) : Promise.resolve(),
          refreshInterfaces(),
        ]);
      } else if (hasSkeletonBlk) {
        renderEditor();
      } else if (isPlateModeEnabled()) {
        window.PlateBlockBridge.updateSlots(STATE.slotMap, Array.from(STATE.changedSlotKeys || []));
        // Update NBA capsule & blank cards without remounting Plate unnecessarily
        renderEditor();
      } else {
        renderEditor();
      }
      renderVitals();
      renderLeftRail();
      renderFactStrip();
      renderParamsTable();
      renderProgressView();
      if (!skipReloadChecklist && STATE.preWriteChecklistOpen) {
        renderPreWriteChecklistModal();
      }
      fetchStandardTables();
      fetchProvenance();
      fetchSchemes();

      const slot = STATE.slotMap[slotKey];
      const triggered = (res.triggered_interfaces && res.triggered_interfaces.length)
        ? ` · 触发 ${res.triggered_interfaces.length} 项跨专业接口单` : '';
      const dispVal = isTextSlot(slot)
        ? (String(value ?? '').length > 26 ? `${String(value).slice(0, 26)}…` : String(value ?? ''))
        : formatNum(value);
      toast(`已更新「${(slot && slot.label) || slotKey} = ${dispVal}」${isTextSlot(slot) ? '并同步保存' : '，全篇联动重算完成'}${triggered}`);
    } catch (err) {
      if (isVersionConflictError(err)) {
        const curSlot = STATE.slotMap[slotKey];
        openConflictMergeModal({
          kind: 'slot',
          projectId: STATE.projectId,
          slotKey,
          slotLabel: (curSlot && curSlot.label) || slotKey,
          unit: (curSlot && curSlot.unit) || '',
          myValue: value,
          extra,
          payload: err.payload || {},
        });
      } else if (err && (err.status === 409 || String(err.message || '').includes('LOCKED') || String(err.message || '').includes('冻结'))) {
        toast('该参数已冻结锁定，请先点击 解锁后再修改', 3800);
        renderParamsTable();
        renderFactStrip();
      } else {
        toast(`更新参数失败：${err.message}`, 3500);
      }
    }
  }

  async function toggleSlotLock(slotKey) {
    const slot = STATE.slotMap[slotKey];
    if (!slot) return;
    try {
      const res = await apiFetch(projApi(`slots/${encodeURIComponent(slotKey)}`), {
        method: 'PATCH',
        body: { locked: !slot.locked },
      });
      applySlotsPayload(res);
      if (res && res.slot) STATE.slotMap[slotKey] = res.slot;
      renderFactStrip();
      renderParamsTable();
      if (STATE.inspectedItem && (STATE.inspectedItem.type === 'slot' || STATE.inspectedItem.type === 'fact' || STATE.inspectedItem.type === 'formula') && STATE.inspectedItem.key === slotKey) {
        fetchProvenance().then(() => inspectSlot(slotKey, { preserveHistory: true }));
      } else {
        fetchProvenance();
      }
      toast(`参数「${slot.label || slotKey}」已${!slot.locked ? '上锁' : '解锁'}`);
    } catch (err) {
      toast(`锁定操作失败：${err.message}`, 3500);
    }
  }

  function renderFactStrip() {
    const strip = $('fact-strip');
    if (!strip) return;
    strip.classList.toggle('open', STATE.factStripOpen && STATE.view === 'editor');
    $('btn-fact-strip')?.classList.toggle('active-toggle', STATE.factStripOpen);
    if (!STATE.factStripOpen) return;

    const pid = String((STATE.project && STATE.project.pack_id) || '');
    const isHosp = pid.includes('hospital');
    const isPark = pid.includes('industrial') || pid.includes('park');
    const preferredKeys = isPark
      ? ['site_area_mu', 'above_ground_area', 'eng_cost', 'special_bond_amount', 'annual_rent_revenue', 'occupancy_rate_pct']
      : (isHosp
        ? ['bed_count', 'above_ground_area', 'underground_area', 'eng_cost', 'medical_equip_cost', 'annual_medical_revenue']
        : ['class_count', 'above_ground_area', 'underground_area', 'eng_cost', 'duration_months']);
    const editableSlots = preferredKeys
      .map((k) => STATE.slotMap[k])
      .filter(Boolean);
    const displaySlots = editableSlots.length
      ? editableSlots
      : STATE.slots.filter((s) => s.status !== 'derived').slice(0, 5);

    strip.innerHTML = displaySlots.map((item) => {
      const u = cleanUnit(item.unit);
      return `
      <div class="fstrip-card">
        <label>${escHtml(item.label || item.slot_key)}</label>
        <input type="text" value="${escAttr(item.value ?? '')}" ${item.locked ? 'disabled title="该参数已锁定，请先点击右侧 解锁"' : ''} onchange="updateSlotValue('${escAttr(item.slot_key)}', isNaN(Number(this.value)) ? this.value : Number(this.value))" />
        ${u ? `<span style="font-size:11.5px;color:var(--ink-3);">${escHtml(u)}</span>` : ''}
        <span style="cursor:pointer;display:inline-flex;align-items:center;color:var(--ink-2);" onclick="toggleSlotLock('${escAttr(item.slot_key)}')" title="${item.locked ? '点击解锁参数' : '点击锁定参数'}">${uiIco(item.locked ? 'lock' : 'unlock', 'ui-ico-xs')}</span>
        <button class="btn-chip-ins" onclick="insertSlotChipIntoActiveBlock('${escAttr(item.slot_key)}')" title="向当前正文段落插入该参数联动芯片">＋插芯片</button>
      </div>`;
    }).join('')
      + `<button class="btn btn-sm btn-slate" onclick="triggerRecalc()">重算</button>`
      + `<button class="btn btn-sm" style="margin-left:auto;" onclick="switchView('params')">完整参数表 →</button>`;
  }

  function openSlotPickerPopover(ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const pop = $('slot-picker-popover');
    if (!pop) return;
    closePopover();
    closeSlashMenu();
    const anchor = (ev && (ev.currentTarget || ev.target)) || $('btn-ribbon-insert-slot') || $('btn-ribbon-toggle');
    let left = 260;
    let top = 120;
    if (anchor && anchor.getBoundingClientRect) {
      const r = anchor.getBoundingClientRect();
      if (r.width > 0 || r.height > 0) {
        left = r.left;
        top = r.bottom + 8;
      }
    }
    pop.style.left = Math.max(12, Math.min(left, window.innerWidth - 336)) + 'px';
    pop.style.top = Math.max(66, Math.min(top, window.innerHeight - 380)) + 'px';
    const inp = $('slot-picker-search');
    if (inp) inp.value = '';
    renderSlotPickerList('');
    pop.classList.add('open');
    setTimeout(() => inp?.focus(), 20);
  }

  function closeSlotPickerPopover() {
    $('slot-picker-popover')?.classList.remove('open');
  }

  function renderSlotPickerList(query = '') {
    const listEl = $('slot-picker-list');
    if (!listEl) return;
    const q = String(query || '').trim().toLowerCase();
    const all = Array.isArray(STATE.slots) ? STATE.slots : [];
    const filtered = all.filter((s) => {
      if (!q) return true;
      return String(s.label || '').toLowerCase().includes(q)
        || String(s.slot_key || '').toLowerCase().includes(q)
        || String(s.category || '').toLowerCase().includes(q);
    });
    if (!filtered.length) {
      listEl.innerHTML = `<div class="empty-hint" style="padding:12px 6px;">未找到匹配工程参数</div>`;
      return;
    }
    listEl.innerHTML = filtered.slice(0, 40).map((s) => {
      const valStr = (s.value !== null && s.value !== undefined && String(s.value).trim() !== '')
        ? formatValWithUnit(s.value, s.unit)
        : '待补参数';
      return `
        <button type="button" class="slot-picker-item" onclick="insertSlotChipIntoActiveBlock('${escJsArg(s.slot_key)}')">
          <span class="slot-picker-item-left">
            <span class="slot-picker-item-label">${escHtml(s.label || resolveFriendlySlotLabel(s.slot_key))}${s.locked ? '' : ''}</span>
            <span class="slot-picker-item-key">${escHtml(s.category || s.source_file || '项目基准参数')}</span>
          </span>
          <span class="slot-picker-item-val">${escHtml(valStr)} ＋</span>
        </button>`;
    }).join('');
  }

  async function insertSlotChipIntoActiveBlock(slotKey, chipHtmlOverride = '') {
    closeSlotPickerPopover();
    const bid = resolveSelectionBlockId() || STATE.activeBlockId || (STATE.blocks[0] && STATE.blocks[0].id);
    if (!bid) {
      toast('请先进入或点击一个正文段落再插入参数芯片');
      return false;
    }
    const targetBlk = STATE.blocks.find((b) => b.id === bid);
    if (!targetBlk) {
      toast('未找到当前目标正文段落');
      return false;
    }
    if (targetBlk.is_collapsed) {
      toast('当前段落处于精简折叠态，请先点击「/展开」再插入参数芯片', 3800);
      return false;
    }
    if (targetBlk.locked) {
      if (slotKey) {
        try {
          const slashRes = await apiFetch(projApi('ai/slash'), {
            method: 'POST',
            body: {
              cmd: '/插参数',
              arg: slotKey,
              chapter_id: STATE.activeChapterId,
              block_id: targetBlk.id,
            },
          });
          const actObj = (slashRes && slashRes.action && typeof slashRes.action === 'object') ? slashRes.action : null;
          if (slashRes && (slashRes.locked || (actObj && actObj.type === 'refresh_block'))) {
            STATE.revisionMode = true;
            $('btn-rev-mode')?.classList.add('active');
            const destCh = (actObj && actObj.chapter_id) || STATE.activeChapterId;
            await loadChapter(destCh, { skipViewSwitch: true });
            await jumpToPatchCard(destCh, (actObj && actObj.block_id) || targetBlk.id);
            toast(slashRes.message || '当前段落已人工锁定（V7 保护），已在段顶生成参数芯片修订建议卡', 4200);
            return true;
          }
        } catch (_) {}
      }
      toast('当前段落已人工锁定（V7 保护），请先点击段头「人工已锁定」解锁后再插入参数芯片', 4200);
      return false;
    }
    const s = slotKey ? STATE.slotMap[slotKey] : null;
    const chipLabel = s
      ? ((s.value !== null && s.value !== undefined && String(s.value).trim() !== '')
        ? formatValWithUnit(s.value, s.unit)
        : '待补参数')
      : (slotKey || '待补参数');
    if (isPlateModeEnabled() && slotKey) {
      const inserted = window.PlateBlockBridge.exec(targetBlk.id, 'insertSlotChip', {
        slotKey,
        valueText: chipLabel,
      });
      if (inserted) {
        if (STATE.view !== 'editor') switchView('editor', { skipReload: true });
        toast(`已向「${targetBlk.title || targetBlk.id}」插入参数芯片「${(s && s.label) || slotKey}」（支持 ⌘Z 撤销）`);
        return true;
      }
    }
    const finalChip = chipHtmlOverride
      || `<span class="slot-chip" data-slot-key="${escAttr(slotKey)}" contenteditable="false">${escHtml(chipLabel)}</span>`;
    try {
      const nextHtml = `${targetBlk.html_content || ''}<p>【关联参数】${escHtml((s && s.label) || slotKey || '核心指标')}：${finalChip}</p>`;
      const nextSlots = slotKey ? Array.from(new Set([...(targetBlk.slot_keys || []), slotKey])) : (targetBlk.slot_keys || []);
      const patchBody = { html_content: nextHtml, slot_keys: nextSlots };
      if (typeof targetBlk.version === 'number') patchBody.base_version = targetBlk.version;
      const patchRes = await apiFetch(projApi(`blocks/${encodeURIComponent(targetBlk.id)}`), {
        method: 'PATCH',
        body: patchBody,
      });
      if (patchRes && patchRes.block) {
        replaceLocalBlock(patchRes.block);
        STATE.dirtySnapshots[patchRes.block.id] = patchRes.block.html_content || '';
      }
      if (STATE.view !== 'editor') switchView('editor', { skipReload: true });
      renderEditor();
      fetchProvenance();
      fetchQualityMetrics(false);
      toast(`已向「${targetBlk.title || targetBlk.id}」插入参数芯片「${(s && s.label) || slotKey}」`);
      return true;
    } catch (err) {
      toast(`插入参数芯片失败：${err.message}`, 3500);
      return false;
    }
  }

  function toggleFactStrip(forceOpen) {
    STATE.factStripOpen = typeof forceOpen === 'boolean' ? forceOpen : !STATE.factStripOpen;
    if (STATE.factStripOpen && STATE.view !== 'editor') switchView('editor', { skipReload: true });
    renderFactStrip();
  }

  function getBlockDefendedChallenges(b) {
    if (!b || typeof b !== 'object') return [];
    if (Array.isArray(b.defended_challenges) && b.defended_challenges.length) return b.defended_challenges;
    if (b.verdict && typeof b.verdict === 'object' && Array.isArray(b.verdict.defended_challenges) && b.verdict.defended_challenges.length) {
      return b.verdict.defended_challenges;
    }
    return [];
  }

  function openDefendedChallengesModal(blockId) {
    const b = (STATE.blocks || []).find((x) => x.id === blockId);
    const items = getBlockDefendedChallenges(b);
    if (!b || !items.length) {
      toast('当前段落暂无退审质疑封堵记录');
      return;
    }
    $('modal-title').textContent = `退审质疑封堵记录 · ${b.title || blockId}`;
    $('modal-body').innerHTML = `
      <p style="font-size:12px;color:var(--ink-2);margin-bottom:12px;">
        以下为写作阶段模拟发改委/行业评审专家发起的退审拷问，以及本段正文已完成的定量与强条封堵回应摘要（共 ${items.length} 条）：
      </p>
      <div class="defended-list">
        ${items.map((item, idx) => {
          const isObj = item && typeof item === 'object';
          const q = isObj ? (item.challenge || item.question || item.critique || item.issue || item.title || '') : String(item);
          const a = isObj ? (item.defense || item.response || item.resolution || item.summary || item.answer || '') : '';
          const tag = isObj ? (item.dimension || item.category || item.severity || '') : '';
          return `
            <div class="defended-item">
              <div class="defended-item-head">
                <span class="defended-item-no">质疑 #${idx + 1}</span>
                ${tag ? `<span class="pill neutral">${escHtml(String(tag))}</span>` : ''}
                <span class="pill ok">已封堵</span>
              </div>
              <div class="defended-item-q"><strong>发改委拷问：</strong>${escHtml(q || '—')}</div>
              ${a ? `<div class="defended-item-a"><strong>正文封堵回应：</strong>${escHtml(a)}</div>` : ''}
            </div>`;
        }).join('')}
      </div>`;
    $('modal-foot').innerHTML = `<button class="btn btn-dark" onclick="closeModal()">关闭</button>`;
    openModal();
  }

  /* ==================== CENTER VIEW 2: PARAMETERS TABLE ==================== */

  function renderProjectModeTags() {
    const el = $('params-mode-tags');
    if (!el || !STATE.project) return;
    const cm = String(STATE.project.construction_mode || (STATE.slotMap?.construction_mode?.value) || 'new').toLowerCase();
    const fm = String(STATE.project.funding_mode || (STATE.slotMap?.funding_mode?.value) || 'gov_direct').toLowerCase();
    const cmLabel = (cm === 'expansion' || cm === 'renovation' || cm === '改扩建') ? '改扩建' : '新建';
    const fmLabel = (fm === 'special_bond' || fm === '专项债') ? '专项债 / 经营性' : '政府直投';
    el.innerHTML = `<span class="pill neutral">${escHtml(cmLabel)}</span><span class="pill ok">${escHtml(fmLabel)}</span>`;
  }

  function renderParamsTable() {
    const root = $('params-table-root');
    if (!root) return;
    if (STATE.project) {
      const titleEl = $('params-view-title');
      if (titleEl) titleEl.textContent = '项目参数表';
      renderProjectModeTags();
    }
    syncFreezeAllButton();

    // Render sensitivity analysis card if present
    const sensEl = $('sensitivity-card');
    if (sensEl) {
      if (Array.isArray(STATE.sensitivity) && STATE.sensitivity.length) {
        sensEl.innerHTML = `
          <div class="info-card" style="margin-bottom:14px;">
            <h4><span>±10% 投资敏感性测算预览（0.1s 确定性引擎）</span><span class="pill ok">实时联动</span></h4>
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:8px;">
              ${STATE.sensitivity.map((s) => {
                const val = s.metric_value ?? s.total_investment ?? s.value;
                const unitStr = cleanUnit(s.unit !== undefined ? s.unit : '万元');
                const deltaVal = s.delta ?? s.delta_investment;
                const deltaPctStr = s.delta_pct !== undefined && s.delta_pct !== null
                  ? (String(s.delta_pct).includes('%') ? String(s.delta_pct) : `${Number(s.delta_pct) > 0 ? '+' : ''}${s.delta_pct}%`)
                  : '';
                return `
                <div style="background:#FFF;border:1px solid var(--glass-border);border-radius:10px;padding:8px 10px;font-size:12px;">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                    <strong style="color:var(--ink);">${escHtml(s.factor || s.scenario || s.label || '敏感项')}</strong>
                    ${s.change_pct ? `<span class="pill neutral">${escHtml(String(s.change_pct))}</span>` : ''}
                  </div>
                  <div style="color:var(--ink-2);margin-top:4px;">
                    ${escHtml(s.metric || '估算总投资')}：<strong>${formatNum(val)}${unitStr ? ' ' + escHtml(unitStr) : ''}</strong>
                  </div>
                  ${(deltaVal !== undefined || deltaPctStr) ? `
                    <div style="font-size:11.5px;color:var(--ink-3);margin-top:2px;">
                      变动：${deltaVal !== undefined ? `${Number(deltaVal) > 0 ? '+' : ''}${formatNum(deltaVal)}${unitStr ? escHtml(unitStr) : ''}` : ''}${deltaPctStr ? ` (${escHtml(deltaPctStr)})` : ''}
                    </div>` : ''}
                </div>`;
              }).join('')}
            </div>
          </div>`;
      } else {
        sensEl.innerHTML = '';
      }
    }

    if (!STATE.slots.length) {
      root.innerHTML = `<div class="info-card empty-hint">当前项目暂无工程参数。</div>`;
      return;
    }

    const groups = {};
    STATE.slots.forEach((s) => {
      const g = s.group_name || '核心指标';
      if (!groups[g]) groups[g] = [];
      groups[g].push(s);
    });

    root.innerHTML = Object.entries(groups).map(([grpName, list]) => `
      <div class="param-group-card">
        <div class="param-group-head">
          <span>${escHtml(grpName)}</span>
          <span class="pill neutral">${list.length} 项</span>
        </div>
        <div class="table-scroll-wrap">
          <table class="legora-table">
            <thead>
              <tr>
                <th style="min-width:168px;">参数名称</th>
                <th style="min-width:130px;">当前生效值</th>
                <th style="min-width:60px;">单位</th>
                <th style="min-width:82px;">状态</th>
                <th style="min-width:160px;">来源文件与页码</th>
                <th style="min-width:70px;">锁</th>
              </tr>
            </thead>
          <tbody>
            ${list.map((s) => {
              const isDerived = s.status === 'derived' || Boolean(s.formula);
              const isTxt = isTextSlot(s);
              const isMissing = s.value === null || s.value === undefined || isSlotMissingOrWaived(s);
              const statusMap = {
                confirmed: ['ok', '已确认'],
                derived: ['neutral', '自动派生'],
                missing: ['warn', '待补充'],
                waived: ['warn', '待补充'],
                conflict: ['err', '存在冲突'],
              };
              const [pCls, pTxt] = statusMap[s.status] || ['neutral', s.status || '正常'];
              const valCell = isDerived
                ? `<strong title="${escAttr(s.formula ? '公式：' + s.formula : '自动计算')}">${isMissing ? 'MISSING' : formatNum(s.value)}</strong>`
                : `<input type="text" class="param-inline-input ${isMissing ? 'missing' : ''} ${s.locked ? 'is-locked' : ''} ${isTxt ? 'is-text-param' : ''}"
                     value="${escAttr(s.value ?? '')}"
                     placeholder="${escAttr(isTxt ? getSlotInputPlaceholder(s) : '待补充')}"
                     ${s.locked ? 'disabled title="该参数已冻结锁定，请先点击右侧 解锁后再修改"' : ''}
                     onchange="updateSlotValue('${escAttr(s.slot_key)}', ${isTxt ? "this.value.trim()==='' ? null : this.value.trim()" : "this.value.trim()==='' ? null : (isNaN(Number(this.value)) ? this.value.trim() : Number(this.value))"}, { status: 'confirmed' })" />`;
              return `
                <tr>
                  <td>
                    <strong style="cursor:pointer;" onclick="inspectSlot('${escAttr(s.slot_key)}')">${escHtml(s.label || s.slot_key)}</strong>
                    <div class="formula-tip">${escHtml(s.slot_key)}${s.formula ? ` · = ${escHtml(s.formula)}` : ''}</div>
                  </td>
                  <td>${valCell}</td>
                  <td>${escHtml(cleanUnit(s.unit) || '—')}</td>
                  <td><span class="pill ${pCls}">${pTxt}</span></td>
                  <td>
                    <span style="font-size:12px;color:var(--ink-2);cursor:pointer;" onclick="inspectSlot('${escAttr(s.slot_key)}')" title="${escAttr(s.source_quote || '')}">
                      ${escHtml(s.source_file || (isDerived ? '自动核算引擎' : '待提资'))}${s.source_page ? ` <span class="pill neutral">${escHtml(s.source_page)}</span>` : ''}
                    </span>
                  </td>
                  <td>
                    <button class="btn btn-xs ${s.locked ? 'btn-dark' : ''}" onclick="toggleSlotLock('${escAttr(s.slot_key)}')" title="切换参数锁">
                      ${uiIco(s.locked ? 'lock' : 'unlock', 'ui-ico-xs')}<span>${s.locked ? '已锁' : '解锁'}</span>
                    </button>
                  </td>
                </tr>`;
            }).join('')}
          </tbody>
          </table>
        </div>
      </div>`).join('');
  }

  async function triggerRecalc() {
    const btn = $('btn-recalc-all');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 重算中...'; }
    try {
      const res = await apiFetch(projApi('recalc'), { method: 'POST', body: {} });
      const changed = (res.changed_slots || []).map((x) => x.slot_key || x);
      STATE.changedSlotKeys = new Set(changed);
      applySlotsPayload(res);
      await Promise.all([
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
        refreshInterfaces(),
        fetchStandardTables(),
        fetchProvenance(),
        fetchSchemes(),
      ]);
      renderParamsTable();
      renderFactStrip();
      renderVitals();
      if (STATE.rightTab === 'inspector' && STATE.provActiveCat === 'formula' && STATE.inspectedItem && STATE.inspectedItem.key) {
        renderFormulaProvenance(STATE.inspectedItem.key);
      }
      toast(`自动核算引擎重算完成（${res.elapsed_ms ?? 12}ms · 总投资 ${formatNum(STATE.vitals.total_investment)} 万元）`);
    } catch (err) {
      toast(`重算失败：${err.message}`, 3500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '一键重算'; }
    }
  }

  function switchParamsSubTab(tab) {
    const valid = ['slots', 'tables', 'schemes'].includes(tab) ? tab : 'slots';
    STATE.paramsSubTab = valid;
    ['slots', 'tables', 'schemes'].forEach((k) => {
      $(`ptab-${k}`)?.classList.toggle('active', valid === k);
      const pane = $(`params-${k}-pane`);
      if (pane) pane.style.display = valid === k ? 'block' : 'none';
    });
    if (valid === 'tables') {
      fetchStandardTables();
      fetchStandardCharts();
    } else if (valid === 'schemes') {
      fetchSchemes();
    } else {
      renderParamsTable();
    }
  }

  /* ----- v0.8.0 WHAT-IF SCHEME COMPARATOR (⚖️ 方案比选沙盘) ----- */

  function getPackSchemeOverrideFields() {
    const pid = String((STATE.project && STATE.project.pack_id) || 'edu-school');
    if (pid.includes('hospital')) {
      return [
        { key: 'bed_count', label: '规划床位数', unit: '床', type: 'number' },
        { key: 'above_ground_area', label: '地上建筑面积', unit: 'm²', type: 'number' },
        { key: 'underground_area', label: '地下建筑面积', unit: 'm²', type: 'number' },
        { key: 'eng_cost', label: '建安工程费用', unit: '万元', type: 'number' },
        { key: 'medical_equip_cost', label: '医疗设备购置费', unit: '万元', type: 'number' },
        { key: 'other_cost', label: '工程建设其他费', unit: '万元', type: 'number' },
      ];
    }
    if (pid.includes('industrial') || pid.includes('park')) {
      return [
        { key: 'site_area_mu', label: '规划用地面积', unit: '亩', type: 'number' },
        { key: 'above_ground_area', label: '地上计容建面', unit: 'm²', type: 'number' },
        { key: 'underground_area', label: '地下建筑面积', unit: 'm²', type: 'number' },
        { key: 'eng_cost', label: '工程费用', unit: '万元', type: 'number' },
        { key: 'other_cost', label: '工程建设其他费', unit: '万元', type: 'number' },
        { key: 'special_bond_amount', label: '地方专项债额度', unit: '万元', type: 'number' },
      ];
    }
    return [
      { key: 'class_count', label: '办学规模（班数）', unit: '班', type: 'number' },
      { key: 'above_ground_area', label: '地上建筑面积', unit: 'm²', type: 'number' },
      { key: 'underground_area', label: '地下建筑面积', unit: 'm²', type: 'number' },
      { key: 'eng_cost', label: '工程费用', unit: '万元', type: 'number' },
      { key: 'other_cost', label: '工程建设其他费', unit: '万元', type: 'number' },
      { key: 'green_star', label: '绿建星级目标', unit: '', type: 'text' },
    ];
  }

  async function fetchSchemes() {
    if (!STATE.projectId) return null;
    try {
      const res = await apiFetch(projApi('schemes'));
      STATE.schemesData = res || null;
      renderSchemesView();
      return STATE.schemesData;
    } catch (err) {
      const root = $('schemes-root');
      if (root) root.innerHTML = `<div class="info-card empty-hint">加载方案比选沙盘失败：${escHtml(err.message)}</div>`;
      return null;
    }
  }

  function extractBaselineSlotVal(key, baselineObj) {
    if (baselineObj) {
      if (baselineObj.slots && baselineObj.slots[key] !== undefined) {
        const v = baselineObj.slots[key];
        return (v && typeof v === 'object' && 'value' in v) ? v.value : v;
      }
      if (baselineObj.metrics && baselineObj.metrics[key] !== undefined) {
        const v = baselineObj.metrics[key];
        return (v && typeof v === 'object' && 'value' in v) ? v.value : v;
      }
      if (baselineObj[key] !== undefined) return baselineObj[key];
    }
    const s = STATE.slotMap[key];
    return s ? s.value : '';
  }

  function formatSchemeDeltaBadge(delta, deltaPct, metricKey, unit, prefer = '') {
    const numDelta = Number(delta);
    const numPct = Number(deltaPct);
    const hasDelta = delta !== null && delta !== undefined && delta !== '' && !Number.isNaN(numDelta);
    const hasPct = deltaPct !== null && deltaPct !== undefined && deltaPct !== '' && !Number.isNaN(numPct);
    if (!hasDelta && !hasPct) return '';
    if (hasDelta && Math.abs(numDelta) < 1e-6 && (!hasPct || Math.abs(numPct) < 1e-6)) {
      return '<span class="scheme-delta-pill flat">持平</span>';
    }
    const lowerIsBetter = prefer === 'lower'
      ? true
      : (prefer === 'higher' ? false : /cost|investment|far|om|deficit|energy|duration/i.test(String(metricKey || '')));
    const refSign = hasDelta ? numDelta : numPct;
    const cls = prefer === 'neutral' ? 'flat' : ((lowerIsBetter ? (refSign < 0) : (refSign > 0)) ? 'good' : 'warn');
    const sign = refSign > 0 ? '+' : '';
    const pctStr = hasPct ? `${numPct > 0 ? '+' : ''}${Math.round(numPct * 100) / 100}%` : '';
    const u = cleanUnit(unit);
    const valStr = hasDelta ? `${sign}${formatNum(numDelta)}${u ? u : ''}` : '';
    const text = pctStr && valStr ? `${valStr} (${pctStr})` : (pctStr || valStr);
    return `<span class="scheme-delta-pill ${cls}">${escHtml(text)}</span>`;
  }

  function normalizeSchemeRows(data) {
    const ct = data && data.comparison_table;
    const schemes = (data && Array.isArray(data.schemes)) ? data.schemes : [];
    const baseline = (data && data.baseline) || {};

    // Case 1: comparison_table has structured rows [{key/metric_key, label, unit, baseline_value/baseline, scheme_values/schemes/values}]
    const rawRows = Array.isArray(ct) ? ct : ((ct && Array.isArray(ct.rows)) ? ct.rows : ((ct && Array.isArray(ct.metrics)) ? ct.metrics : []));
    if (rawRows.length && typeof rawRows[0] === 'object' && !Array.isArray(rawRows[0])) {
      return rawRows.map((r) => {
        const key = r.key || r.metric_key || r.slot_key || '';
        const label = r.label || r.metric || r.name || key;
        const unit = cleanUnit(r.unit || '');
        const prefer = r.prefer || '';
        const baseVal = r.baseline_value !== undefined ? r.baseline_value : (r.baseline !== undefined ? r.baseline : extractBaselineSlotVal(key, baseline));
        const cells = schemes.map((sc, idx) => {
          let cell = null;
          if (r.schemes && typeof r.schemes === 'object' && !Array.isArray(r.schemes)) {
            cell = r.schemes[sc.id] || r.schemes[sc.name];
          } else if (Array.isArray(r.schemes)) {
            cell = r.schemes.find((x) => x && (x.scheme_id === sc.id || x.id === sc.id))
              || r.schemes.filter((x) => x && !x.is_baseline)[idx];
          } else if (Array.isArray(r.values)) {
            cell = r.values.find((x) => x && (x.scheme_id === sc.id || x.id === sc.id))
              || r.values.filter((x) => x && !x.is_baseline)[idx];
          } else if (r.deltas && typeof r.deltas === 'object') {
            cell = r.deltas[sc.id];
          }
          if (cell && typeof cell === 'object') {
            return {
              value: cell.value !== undefined ? cell.value : cell.val,
              delta: cell.delta,
              delta_pct: cell.delta_pct,
              prefer: cell.prefer || prefer,
              compliance: cell.compliance,
            };
          }
          // Fallback: inspect sc.metrics / sc.evaluated / sc.deltas
          const mVal = (sc.metrics && sc.metrics[key] !== undefined)
            ? sc.metrics[key]
            : ((sc.evaluated && sc.evaluated[key] !== undefined) ? sc.evaluated[key] : cell);
          const dObj = (sc.deltas && sc.deltas[key]) || {};
          return {
            value: (mVal && typeof mVal === 'object' && 'value' in mVal) ? mVal.value : mVal,
            delta: dObj.delta,
            delta_pct: dObj.delta_pct,
            prefer: dObj.prefer || prefer,
            compliance: dObj.compliance,
          };
        });
        return { key, label, unit, prefer, baseVal, cells };
      });
    }

    // Fallback: build rows from pack override + key derived slots
    const fallbackKeys = [
      ...getPackSchemeOverrideFields().map((f) => ({ key: f.key, label: f.label, unit: f.unit })),
      { key: 'total_students', label: '学位总数', unit: '人' },
      { key: 'total_area', label: '总建筑面积', unit: 'm²' },
      { key: 'far', label: '容积率', unit: '' },
      { key: 'total_investment', label: '估算总投资', unit: '万元' },
    ];
    const seen = new Set();
    return fallbackKeys.filter((fk) => {
      if (seen.has(fk.key)) return false;
      seen.add(fk.key);
      return Boolean(STATE.slotMap[fk.key]);
    }).map((fk) => {
      const baseVal = extractBaselineSlotVal(fk.key, baseline);
      const cells = schemes.map((sc) => {
        const m = sc.metrics || sc.evaluated || sc.slots || {};
        const raw = m[fk.key];
        const v = (raw && typeof raw === 'object' && 'value' in raw) ? raw.value : raw;
        const dObj = (sc.deltas && sc.deltas[fk.key]) || {};
        const d = dObj.delta !== undefined ? dObj.delta : ((typeof v === 'number' && typeof baseVal === 'number') ? (v - baseVal) : null);
        const dp = dObj.delta_pct !== undefined ? dObj.delta_pct : ((typeof d === 'number' && typeof baseVal === 'number' && baseVal !== 0) ? (d / baseVal * 100) : null);
        return { value: v, delta: d, delta_pct: dp };
      });
      return { key: fk.key, label: fk.label, unit: fk.unit, baseVal, cells };
    });
  }

  function renderSchemesView() {
    const root = $('schemes-root');
    if (!root) return;
    const data = STATE.schemesData;
    const schemes = (data && Array.isArray(data.schemes)) ? data.schemes : [];
    const baseline = (data && data.baseline) || {};
    const fields = getPackSchemeOverrideFields();

    const ptab = $('ptab-schemes');
    if (ptab) {
      ptab.textContent = schemes.length ? `方案比选沙盘 (${schemes.length})` : '方案比选沙盘';
    }

    const editingScheme = STATE.editingSchemeId ? schemes.find((s) => s.id === STATE.editingSchemeId) : null;
    const showBuilder = STATE.schemeBuilderOpen || Boolean(editingScheme) || schemes.length === 0;
    const ovMap = (editingScheme && editingScheme.overrides) || {};

    const builderHtml = showBuilder ? `
      <div class="scheme-builder-card" id="scheme-builder-card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
          <strong style="font-size:13px;">${editingScheme ? `编辑比选方案 · ${escHtml(editingScheme.name)}` : '＋ 新建 What-If 比选方案（纯内存沙盘，绝不修改基准方案）'}</strong>
          ${schemes.length > 0 ? `<button class="btn btn-xs" onclick="cancelSchemeBuilder()">收起表单</button>` : ''}
        </div>
        <div class="scheme-builder-top">
          <div class="form-field" style="margin-bottom:0;">
            <label for="scheme-name-input">比选方案名称</label>
            <input id="scheme-name-input" type="text" value="${escAttr(editingScheme ? editingScheme.name : `方案${schemes.length + 2}：集约节能比选方案`)}" placeholder="如：方案二：54班集约节能比选方案" />
          </div>
          <div class="form-field" style="margin-bottom:0;">
            <label for="scheme-desc-input">方案设计思路 / 差异说明</label>
            <input id="scheme-desc-input" type="text" value="${escAttr(editingScheme ? (editingScheme.description || '') : '')}" placeholder="如：优化地下室规模与装配式方案，控制总投资" />
          </div>
        </div>
        <div style="font-size:11.5px;font-weight:700;color:var(--ink-2);margin-bottom:6px;">
          调整任意关键参数（仅提交与基准不同的覆写值，0.1s 沙盘全量重算）：
        </div>
        <div class="scheme-override-grid">
          ${fields.map((f) => {
            const baseVal = extractBaselineSlotVal(f.key, baseline);
            const curVal = ovMap[f.key] !== undefined ? ovMap[f.key] : baseVal;
            const isMod = ovMap[f.key] !== undefined && String(ovMap[f.key]) !== String(baseVal);
            return `
              <div class="scheme-override-item ${isMod ? 'modified' : ''}" id="sch-ov-wrap-${escAttr(f.key)}">
                <label for="sch-ov-${escAttr(f.key)}">
                  <span>${escHtml(f.label)}</span>
                  <span style="font-size:11.5px;color:var(--ink-3);font-weight:500;">${escHtml(cleanUnit(f.unit))}</span>
                </label>
                <input id="sch-ov-${escAttr(f.key)}" data-scheme-key="${escAttr(f.key)}" data-base-val="${escAttr(baseVal ?? '')}" data-val-type="${escAttr(f.type)}" type="text" value="${escAttr(curVal ?? '')}" oninput="handleSchemeOverrideInput(this)" />
                <div class="scheme-override-base">基准：${escHtml(formatValWithUnit(baseVal, f.unit))}</div>
              </div>`;
          }).join('')}
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:600;color:var(--ink-2);cursor:pointer;">
            <input type="checkbox" id="scheme-rec-checkbox" ${editingScheme && editingScheme.is_recommended ? 'checked' : ''} />
            <span>设为 推荐方案</span>
          </label>
          <div style="display:flex;gap:7px;">
            ${editingScheme ? `<button class="btn btn-sm" onclick="cancelSchemeBuilder()">取消编辑</button>` : ''}
            <button class="btn btn-sm btn-dark" id="btn-submit-scheme" onclick="submitSchemeForm()">
              ${editingScheme ? '✓ 保存方案修改并重算' : '计算并保存比选方案'}
            </button>
          </div>
        </div>
      </div>` : '';

    const rows = normalizeSchemeRows(data);
    const ct = data && data.comparison_table;
    const recText = (ct && ct.recommendation_text) || (data && data.recommendation_text) || '';
    const rawSummaryHtml = (ct && ct.summary_html) || (data && data.summary_html) || '';
    const summaryBoxContent = recText
      ? `<strong>比选结论与推荐意见：</strong>${escHtml(recText)}`
      : (rawSummaryHtml && !/<table[\s>]/i.test(rawSummaryHtml) ? rawSummaryHtml : '');

    const tableHtml = schemes.length ? `
      <div class="scheme-cmp-card">
        <div class="scheme-cmp-head">
          <div>
            <strong style="font-size:13px;">技术经济方案比选表（基准方案 A vs ${schemes.length} 个比选方案）</strong>
            <span style="font-size:11.5px;color:var(--ink-3);margin-left:8px;">系统自动核算测算 · 绿色=指标更优 · 陶土橙=成本增高/需关注</span>
          </div>
          <span class="pill ok">0 误差沙盘</span>
        </div>
        <div class="scheme-cmp-scroll">
          <table class="scheme-cmp-table">
            <thead>
              <tr>
                <th style="min-width:140px;">技术经济指标</th>
                <th style="min-width:130px;">
                  <div>基准方案 A（当前在编）</div>
                  <div style="font-size:11.5px;font-weight:500;color:var(--ink-3);margin-top:2px;">实时项目真相源</div>
                </th>
                ${schemes.map((sc) => `
                  <th class="${sc.is_recommended ? 'is-rec-col' : ''}" style="min-width:180px;">
                    <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
                      <span>${escHtml(sc.name)}</span>
                      ${sc.is_recommended ? `<span class="pill green">${uiIco('star-fill', 'ui-ico-xs')} 推荐方案</span>` : ''}
                    </div>
                    ${sc.description ? `<div style="font-size:11.5px;font-weight:500;color:var(--ink-2);margin-top:2px;">${escHtml(sc.description)}</div>` : ''}
                    <div class="scheme-col-actions">
                      <button class="btn btn-xs ${sc.is_recommended ? 'active-toggle' : ''}" onclick="toggleRecommendScheme('${escAttr(sc.id)}')">${uiIco(sc.is_recommended ? 'star-fill' : 'star', 'ui-ico-xs')} ${sc.is_recommended ? '已推荐' : '设推荐'}</button>
                      <button class="btn btn-xs" onclick="startEditScheme('${escAttr(sc.id)}')">${uiIco('edit', 'ui-ico-xs')} 编辑</button>
                      <button class="btn btn-xs ${STATE.confirmDeleteKey === 'sch:' + sc.id ? 'btn-del-confirm' : ''}" onclick="deleteSchemeItem('${escAttr(sc.id)}','${escJsArg(sc.name || sc.id)}')">${STATE.confirmDeleteKey === 'sch:' + sc.id ? '确认删?' : `${uiIco('trash', 'ui-ico-xs')} 删除`}</button>
                    </div>
                  </th>`).join('')}
              </tr>
            </thead>
            <tbody>
              ${rows.map((r) => `
                <tr>
                  <td><strong>${escHtml(r.label)}</strong>${r.unit ? ` <span style="font-size:11.5px;color:var(--ink-3);">(${escHtml(r.unit)})</span>` : ''}</td>
                  <td class="num-val"><strong>${escHtml(formatNum(r.baseVal))}</strong></td>
                  ${r.cells.map((c) => `
                    <td class="num-val">
                      <strong>${escHtml(formatNum(c.value))}</strong>
                      ${formatSchemeDeltaBadge(c.delta, c.delta_pct, r.key, r.unit, c.prefer || r.prefer)}
                    </td>`).join('')}
                </tr>`).join('')}
            </tbody>
          </table>
        </div>
        ${summaryBoxContent ? `<div class="scheme-summary-box">${summaryBoxContent}</div>` : ''}
      </div>` : `
      <div class="info-card empty-hint">
        尚未创建比选方案。在上方输入调整参数（如减少班数、压缩地下建面或调整造价），点击「计算并保存比选方案」即可 0.1s 生成并排技术经济比选表与 Excel Sheet 8！
      </div>`;

    root.innerHTML = `
      <div class="scheme-toolbar">
        <div>
          <strong style="font-size:13px;">多方案 What-If 技术经济比选沙盘</strong>
          <div style="font-size:11.5px;color:var(--ink-2);margin-top:2px;">在不改动基准方案的前提下，实时测算不同建设规模/造价/节能方案的指标差异，一键写入第 5 章正文与导出 Excel 第 8 表。</div>
        </div>
        <div style="display:flex;gap:7px;flex-wrap:wrap;align-items:center;">
          ${schemes.length > 0 && !showBuilder ? `<button class="btn btn-sm" onclick="toggleSchemeBuilder(true)">＋ 新建比选方案</button>` : ''}
          <button class="btn btn-sm btn-terra" id="btn-insert-schemes-ch05" onclick="insertSchemesToChapter('ch05')" ${schemes.length === 0 ? 'disabled' : ''}>＋ 插入第5章比选正文</button>
          <button class="btn btn-sm btn-slate" onclick="exportDeliverable('xlsx')">导出含比选表 Excel</button>
        </div>
      </div>
      ${builderHtml}
      ${tableHtml}`;
  }

  function toggleSchemeBuilder(open) {
    STATE.schemeBuilderOpen = Boolean(open);
    if (!open) STATE.editingSchemeId = null;
    renderSchemesView();
  }

  function startEditScheme(sid) {
    STATE.editingSchemeId = sid;
    STATE.schemeBuilderOpen = true;
    renderSchemesView();
    $('scheme-builder-card')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function cancelSchemeBuilder() {
    STATE.editingSchemeId = null;
    STATE.schemeBuilderOpen = false;
    renderSchemesView();
  }

  function handleSchemeOverrideInput(input) {
    const key = input.getAttribute('data-scheme-key');
    const base = input.getAttribute('data-base-val') || '';
    const isMod = String(input.value).trim() !== String(base).trim();
    $(`sch-ov-wrap-${key}`)?.classList.toggle('modified', isMod);
  }

  async function submitSchemeForm() {
    if (!STATE.projectId || STATE.isSavingScheme) return;
    const name = ($('scheme-name-input')?.value || '').trim();
    if (!name) {
      toast('请填写比选方案名称');
      $('scheme-name-input')?.focus();
      return;
    }
    const description = ($('scheme-desc-input')?.value || '').trim();
    const is_recommended = Boolean($('scheme-rec-checkbox')?.checked);

    const overrides = {};
    document.querySelectorAll('#scheme-builder-card input[data-scheme-key]').forEach((inp) => {
      const k = inp.getAttribute('data-scheme-key');
      const base = inp.getAttribute('data-base-val') || '';
      const raw = inp.value.trim();
      if (raw !== '' && raw !== String(base).trim()) {
        const typ = inp.getAttribute('data-val-type');
        const num = Number(raw);
        overrides[k] = (typ === 'number' && !Number.isNaN(num)) ? num : raw;
      }
    });

    STATE.isSavingScheme = true;
    const btn = $('btn-submit-scheme');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 沙盘测算中…'; }

    try {
      if (STATE.editingSchemeId) {
        await apiFetch(projApi(`schemes/${encodeURIComponent(STATE.editingSchemeId)}`), {
          method: 'PATCH',
          body: { name, description, overrides, is_recommended },
        });
        toast(`已更新比选方案「${name}」并完成沙盘重算`);
      } else {
        await apiFetch(projApi('schemes'), {
          method: 'POST',
          body: { name, description, overrides, is_recommended },
        });
        toast(`已新建比选方案「${name}」（0.1s 沙盘测算完成，基准方案未受影响）`);
      }
      STATE.editingSchemeId = null;
      STATE.schemeBuilderOpen = false;
      await fetchSchemes();
    } catch (err) {
      toast(`保存比选方案失败：${err.message}`, 4000);
    } finally {
      STATE.isSavingScheme = false;
      if (btn) { btn.disabled = false; btn.textContent = '计算并保存比选方案'; }
    }
  }

  async function toggleRecommendScheme(sid) {
    const schemes = (STATE.schemesData && Array.isArray(STATE.schemesData.schemes)) ? STATE.schemesData.schemes : [];
    const target = schemes.find((s) => s.id === sid);
    if (!target) return;
    try {
      await apiFetch(projApi(`schemes/${encodeURIComponent(sid)}`), {
        method: 'PATCH',
        body: { is_recommended: !target.is_recommended },
      });
      await fetchSchemes();
      toast(!target.is_recommended ? `已将「${target.name}」设为推荐方案` : '已取消推荐标记');
    } catch (err) {
      toast(`更新推荐状态失败：${err.message}`, 3500);
    }
  }

  function deleteSchemeItem(sid, schemeName = '') {
    armOrExecuteDelete(`sch:${sid}`, schemeName || sid, async () => {
      try {
        await apiFetch(projApi(`schemes/${encodeURIComponent(sid)}`), { method: 'DELETE' });
        if (STATE.editingSchemeId === sid) STATE.editingSchemeId = null;
        await fetchSchemes();
        toast(`已删除比选方案「${schemeName || sid}」`);
      } catch (err) {
        toast(`删除方案失败：${err.message}`, 3500);
      }
    }, renderSchemesView);
  }

  async function insertSchemesToChapter(chapterId = 'ch05') {
    if (!STATE.projectId || STATE.isInsertingScheme) return;
    STATE.isInsertingScheme = true;
    const btn = $('btn-insert-schemes-ch05');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 正在写入正文…'; }
    try {
      const res = await apiFetch(projApi('schemes/insert-to-chapter'), {
        method: 'POST',
        body: { chapter_id: chapterId },
      });
      const outCh = (res && res.chapter_id) || chapterId;
      const outBlkId = (res && res.block && res.block.id) || '';
      await refreshChaptersSummary();
      await jumpToBlock(outCh, outBlkId);
      toast(`已将多方案技术经济比选表插入第 5 章正文（不触碰任何人工锁定段）`, 4200);
    } catch (err) {
      toast(`插入比选正文失败：${err.message}`, 4000);
    } finally {
      STATE.isInsertingScheme = false;
      if (btn) { btn.disabled = false; btn.textContent = '＋ 插入第5章比选正文'; }
    }
  }

  async function fetchStandardTables() {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('tables'));
      STATE.standardTables = (res && Array.isArray(res.tables)) ? res.tables : [];
      if (res && res.vitals) STATE.vitals = { ...STATE.vitals, ...res.vitals };
      renderStandardTables();
      // Keep charts synced whenever schedules refresh
      fetchStandardCharts();
    } catch (err) {
      const root = $('std-tables-root');
      if (root && !STATE.standardTables.length) {
        root.innerHTML = `<div class="info-card empty-hint">加载专业附表失败：${escHtml(err.message)}</div>`;
      }
    }
  }

  async function fetchStandardCharts() {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('charts'));
      STATE.standardCharts = (res && Array.isArray(res.charts)) ? res.charts : [];
      renderStandardCharts();
    } catch (_) {}
  }

  function renderChapterInlineChartsStrip(chId) {
    if (!chId) return '';
    const charts = (STATE.standardCharts || []).filter(
      (c) => String(c.chapter_id || '').toLowerCase() === String(chId).toLowerCase()
    );
    if (!charts.length) return '';
    return `
      <details class="ch-charts-strip" id="ch-charts-strip-${escAttr(chId)}" open>
        <summary class="ch-charts-summary">
          <span>本章配套工程图表预览（${charts.length} 幅 · 同步嵌入导出 Word）</span>
          <span style="font-size:11.5px;color:var(--ink-3);font-weight:500;">点击缩略图放大查看</span>
        </summary>
        <div class="ch-charts-grid">
          ${charts.map((c) => {
            const pngPath = c.png_url
              ? String(c.png_url).replace(/^\/?(apps\/1212zz-writing\/)?/, '')
              : projApi(`charts/${encodeURIComponent(c.id)}.png`);
            const label = `${c.fig_no || c.id} ${c.title || ''}`.trim();
            const thumbSrc = c.svg
              ? `data:image/svg+xml;charset=utf-8,${encodeURIComponent(String(c.svg))}`
              : pngPath;
            return `
              <div class="ch-chart-card">
                <div class="ch-chart-head">
                  <span class="pill ok">${escHtml(c.fig_no || c.id)}</span>
                  <span class="ch-chart-title" title="${escAttr(label)}">${escHtml(c.title || c.id)}</span>
                  <button class="btn btn-xs" onclick="downloadBinary('${escJsArg(pngPath)}', '${escJsArg((c.fig_no || c.id) + '.png')}')">PNG</button>
                </div>
                <div class="ch-chart-img-wrap" onclick="openChartLightbox('${escJsArg(pngPath)}', '${escJsArg(label)}')">
                  <img class="ch-chart-thumb" loading="lazy" src="${escAttr(thumbSrc)}" alt="${escAttr(label)}" />
                </div>
              </div>`;
          }).join('')}
        </div>
      </details>`;
  }

  function updateInlineChapterChartsStrip() {
    const host = $('ch-charts-strip-host');
    if (!host || !STATE.activeChapterId) return;
    host.innerHTML = renderChapterInlineChartsStrip(STATE.activeChapterId);
  }

  function openChartLightbox(pngPath, title) {
    $('modal-title').textContent = `${title || '工程统计图预览'}`;
    $('modal-body').innerHTML = `
      <div style="text-align:center;padding:6px 0;">
        <img src="${escAttr(pngPath)}" alt="${escAttr(title || '')}" style="max-width:100%;max-height:70vh;border-radius:10px;border:1px solid rgba(20,21,21,0.1);background:#fff;" />
      </div>`;
    $('modal-foot').innerHTML = `
      <button class="btn btn-slate" onclick="downloadBinary('${escJsArg(pngPath)}', '${escJsArg((title || 'chart') + '.png')}')">下载高清 PNG</button>
      <button class="btn btn-dark" onclick="closeModal()">关闭</button>`;
    openModal();
  }

  function renderStandardCharts() {
    const root = $('std-charts-root');
    if (!root) return;
    const charts = STATE.standardCharts || [];
    if (!charts.length) {
      root.innerHTML = '';
      return;
    }
    root.innerHTML = `
      <div class="charts-gallery-card" id="charts-gallery-card">
        <div class="schedule-card-head">
          <div class="schedule-title-wrap">
            <span>自动生成工程与财务统计图</span>
            <span class="pill ok">同步嵌入报批 Word (.docx)</span>
          </div>
          <span class="pill neutral">${charts.length} 幅高清统计图</span>
        </div>
        <div class="charts-grid">
          ${charts.map((c) => {
            const pngPath = c.png_url
              ? String(c.png_url).replace(/^\/?(apps\/1212zz-writing\/)?/, '')
              : projApi(`charts/${encodeURIComponent(c.id)}.png`);
            return `
              <div class="chart-tile" id="chart-tile-${escAttr(c.id)}">
                <div class="chart-tile-head">
                  <div class="chart-tile-title">
                    <span class="pill ok">${escHtml(c.fig_no || c.id)}</span>
                    <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escAttr(c.title || '')}">${escHtml(c.title || '')}</span>
                  </div>
                  <div style="display:flex;gap:4px;align-items:center;flex-shrink:0;">
                    ${c.has_png !== false ? `<button class="btn btn-xs" onclick="downloadBinary('${escJsArg(pngPath)}', '${escJsArg((c.fig_no || c.id) + '.png')}')" title="下载高清 PNG">PNG</button>` : ''}
                    ${c.chapter_id ? `<button class="btn btn-xs" onclick="loadChapter('${escAttr(c.chapter_id)}')">${escHtml(c.chapter_id)} →</button>` : ''}
                  </div>
                </div>
                <div class="chart-svg-box" onclick="openChartLightbox('${escJsArg(pngPath)}', '${escJsArg((c.fig_no ? c.fig_no + ' ' : '') + (c.title || ''))}')" title="点击放大查看高清统计图">${c.svg || '<div class="empty-hint">图表生成中</div>'}</div>
              </div>`;
          }).join('')}
        </div>
      </div>`;
  }

  function formatScheduleCell(cellVal) {
    const raw = String(cellVal ?? '').trim().replace(/\s+无$/g, '');
    if (!raw) return '—';
    if (/^(待补充|缺失|待测算|MISSING)/.test(raw)) {
      return `<span class="pill warn">${escHtml(raw)}</span>`;
    }
    if (/^(达标|符合|平衡|已满足|通过|可行)/.test(raw)) {
      return `<span class="pill green">${escHtml(raw)}</span>`;
    }
    if (/^(超标|不满足|待核|冲突|不足)/.test(raw)) {
      return `<span class="pill err">${escHtml(raw)}</span>`;
    }
    return escHtml(raw);
  }

  function classifyScheduleCell(cellVal, headerText, colIdx) {
    const raw = String(cellVal ?? '').trim().replace(/\s+无$/g, '');
    const h = String(headerText ?? '').trim();
    if (h === '单位' || h === '计量单位') return 'unit-cell';
    if (colIdx === 0 && /^(序号|年份|年度|计算期|编号)/.test(h)) return 'code-cell';
    if (/^[+\-]?\d[\d,.]*(\s*(%|年|万|万元|亿元|m²|㎡|床|班|人|个|kW|kPa|月))?$/.test(raw)) {
      return 'num-cell';
    }
    if (/(面积|投资|费用|金额|万元|亿元|占比|比例|%|现金|收入|成本|FIRR|FNPV|回收期|单方|数值|指标值)/.test(h) && raw.length <= 20) {
      return 'num-cell';
    }
    return '';
  }

  function extractFinancialSummaryRibbon(table) {
    const isT5 = table.id === 'T5'
      || String(table.table_no || '').includes('7-3')
      || /现金流量|财务|效益测算/.test(String(table.title || ''));
    if (!isT5) return '';

    const kpis = [];
    const smObj = table.summary_metrics || table.summary;
    if (smObj && typeof smObj === 'object' && !Array.isArray(smObj)) {
      const s = smObj;
      const dr = s.discount_rate_pct !== undefined && s.discount_rate_pct !== null ? s.discount_rate_pct : 5;
      if (s.dscr !== undefined && s.dscr !== null) {
        kpis.push({ label: '专项债本息覆盖 DSCR', val: `${formatNum(s.dscr)}×`, positive: Number(s.dscr) >= 1.2 });
      }
      if (s.firr !== undefined && s.firr !== null) kpis.push({ label: '全投资 FIRR', val: `${formatNum(s.firr)}%`, positive: Number(s.firr) > 0 });
      if (s.fnpv !== undefined && s.fnpv !== null) kpis.push({ label: `财务净现值 FNPV (${dr}%)`, val: `${formatNum(s.fnpv)} 万元`, positive: Number(s.fnpv) > 0 });
      if (s.payback_years !== undefined && s.payback_years !== null) kpis.push({ label: '静态投资回收期', val: `${formatNum(s.payback_years)} 年`, positive: true });
      if (s.annual_net_cashflow !== undefined && s.annual_net_cashflow !== null) kpis.push({ label: '运营期年均净现金流', val: `${formatNum(s.annual_net_cashflow)} 万元`, positive: Number(s.annual_net_cashflow) > 0 });
      if (s.annual_fiscal_subsidy !== undefined && s.annual_fiscal_subsidy !== null) kpis.push({ label: '运营期年均财政运维', val: `${formatNum(s.annual_fiscal_subsidy)} 万元/年`, positive: true });
      if (s.energy_saving_pv !== undefined && s.energy_saving_pv !== null) kpis.push({ label: '新能源节费现值', val: `${formatNum(s.energy_saving_pv)} 万元`, positive: Number(s.energy_saving_pv) > 0 });
    }

    if (!kpis.length && Array.isArray(table.rows)) {
      table.rows.forEach((row) => {
        const cells = Array.isArray(row) ? row : Object.values(row || {});
        const joined = cells.map((c) => String(c ?? '')).join(' ');
        const first = String(cells[0] ?? '').trim();
        const valCell = cells.find((c, i) => i > 0 && String(c ?? '').trim() && !/^(—|-|无)$/.test(String(c ?? '').trim()));
        if (/DSCR|本息覆盖/i.test(first) && valCell !== undefined) {
          const numVal = parseFloat(String(valCell));
          kpis.push({ label: first, val: String(valCell).trim(), positive: !Number.isNaN(numVal) ? numVal >= 1.2 : /达标|满足/.test(joined) });
        } else if (/FIRR|内部收益率/i.test(first) && valCell !== undefined) {
          kpis.push({ label: first, val: String(valCell).trim(), positive: !String(valCell).startsWith('-') && !/待补充|缺失/.test(String(valCell)) });
        } else if (/FNPV|净现值/i.test(first) && valCell !== undefined) {
          kpis.push({ label: first, val: String(valCell).trim(), positive: !String(valCell).startsWith('-') && !/待补充|缺失/.test(String(valCell)) });
        } else if (/回收期/i.test(first) && valCell !== undefined) {
          kpis.push({ label: first, val: String(valCell).trim(), positive: !/待补充|缺失/.test(String(valCell)) });
        } else if (/财政运维|补贴平衡|年节电|社会效益/i.test(first) && valCell !== undefined && kpis.length < 5) {
          kpis.push({ label: first, val: String(valCell).trim(), positive: /平衡|达标|节/.test(joined) });
        }
      });
    }

    if (!kpis.length && table.notes) {
      const noteTxt = Array.isArray(table.notes) ? table.notes.join('；') : String(table.notes);
      const dscrM = noteTxt.match(/DSCR[=：:\s]*([\d.]+(?:倍|x|×)?)/i);
      const firrM = noteTxt.match(/FIRR[=：:\s]*([+\-]?\d+(?:\.\d+)?%)/i);
      const fnpvM = noteTxt.match(/FNPV[^=：:\d\-+]*[=：:\s]*([+\-]?[\d,.]+\s*万元)/i);
      const pbM = noteTxt.match(/回收期[=：:\s]*([\d.]+\s*年)/);
      if (dscrM) kpis.push({ label: '专项债本息覆盖 DSCR', val: dscrM[1], positive: parseFloat(dscrM[1]) >= 1.2 });
      if (firrM) kpis.push({ label: '全投资 FIRR', val: firrM[1], positive: !firrM[1].startsWith('-') });
      if (fnpvM) kpis.push({ label: '财务净现值 FNPV', val: fnpvM[1], positive: !fnpvM[1].startsWith('-') });
      if (pbM) kpis.push({ label: '静态投资回收期', val: pbM[1], positive: true });
    }

    if (!kpis.length) return '';
    return `
      <div class="fin-kpi-strip">
        ${kpis.slice(0, 5).map((k) => `
          <div class="fin-kpi-chip ${k.positive ? 'positive' : ''}">
            <span class="fin-kpi-label">${escHtml(k.label)}</span>
            <span class="fin-kpi-val">${escHtml(k.val)}</span>
          </div>`).join('')}
      </div>`;
  }

  function renderStandardTables() {
    const root = $('std-tables-root');
    if (!root) return;
    const tables = STATE.standardTables || [];
    const tabBtn = $('ptab-tables');
    if (tabBtn) tabBtn.textContent = `专业附表预览 (${tables.length || 5}表)`;

    if (!tables.length) {
      root.innerHTML = `<div class="info-card empty-hint">暂无专业附表数据，点击右上角「一键重算」刷新确定性附表。</div>`;
      return;
    }

    root.innerHTML = tables.map((t) => {
      const headers = Array.isArray(t.headers) ? t.headers : [];
      const rows = Array.isArray(t.rows) ? t.rows : [];
      const notes = Array.isArray(t.notes) ? t.notes.join('；') : (t.notes || '');
      const kpiRibbon = extractFinancialSummaryRibbon(t);
      return `
        <div class="schedule-card" id="schedule-${escAttr(t.id || t.table_no)}">
          <div class="schedule-card-head">
            <div class="schedule-title-wrap">
              <span class="pill ok">${escHtml(t.table_no || t.id || '附表')}</span>
              <span>${escHtml(t.title || '')}</span>
            </div>
            <div style="display:flex;gap:6px;align-items:center;">
              <span class="pill neutral">确定性实时同步</span>
              ${t.chapter_id ? `<button class="btn btn-xs" onclick="loadChapter('${escAttr(t.chapter_id)}')">定位 ${escHtml(t.chapter_id)} →</button>` : ''}
            </div>
          </div>
          ${kpiRibbon}
          <div class="table-scroll-wrap">
            <table class="legora-table schedule-table">
              ${headers.length ? `<thead><tr>${headers.map((h) => `<th>${escHtml(h)}</th>`).join('')}</tr></thead>` : ''}
              <tbody>
                ${rows.map((row) => {
                  const cells = Array.isArray(row) ? row : Object.values(row || {});
                  const firstTxt = String(cells[0] ?? '').trim();
                  const isKpi = /(FIRR|FNPV|内部收益率|财务净现值|投资回收期)/i.test(firstTxt);
                  const isTotal = !isKpi && /^(合计|总计|估算总投资|总建筑面积|小计|累计)/.test(firstTxt);
                  const trCls = isKpi ? 'schedule-kpi-row' : (isTotal ? 'schedule-total-row' : '');
                  return `<tr class="${trCls}">${cells.map((c, ci) => {
                    const tdCls = classifyScheduleCell(c, headers[ci], ci);
                    return `<td${tdCls ? ` class="${tdCls}"` : ''}>${formatScheduleCell(c)}</td>`;
                  }).join('')}</tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
          ${notes ? `<div class="schedule-notes"><strong>说明：</strong>${escHtml(notes)}</div>` : ''}
        </div>`;
    }).join('');
  }

  function areAllEditableSlotsFrozen() {
    const candidates = (STATE.slots || []).filter((s) => !s.is_derived && s.value !== null && s.value !== undefined && String(s.value).trim() !== '');
    return candidates.length > 0 && candidates.every((s) => Boolean(s.locked || s.frozen));
  }

  function syncFreezeAllButton() {
    const btn = $('btn-toggle-freeze-all');
    if (!btn) return;
    const allFrozen = areAllEditableSlotsFrozen();
    btn.textContent = allFrozen ? '全部解锁' : '全部锁定';
    btn.classList.toggle('btn-dark', !allFrozen);
    btn.title = allFrozen ? '一键解锁全部已锁定参数以便修改' : '一键锁定全部已确认参数防误改';
  }

  async function toggleFreezeAllSlots() {
    if (areAllEditableSlotsFrozen()) {
      await unfreezeAllSlots();
    } else {
      await freezeAllSlots();
    }
  }

  async function freezeAllSlots() {
    const btn = $('btn-toggle-freeze-all') || $('btn-freeze-all');
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch(projApi('slots/freeze-all'), { method: 'POST', body: {} });
      applySlotsPayload(res);
      renderParamsTable();
      renderFactStrip();
      renderVitals();
      await fetchProvenance();
      if (STATE.rightTab === 'inspector' && STATE.provActiveCat === 'fact' && STATE.inspectedItem && STATE.inspectedItem.key) {
        renderFactProvenance(STATE.inspectedItem.key);
      }
      toast(`已锁定全部 ${res.frozen_count || 0} 项已确认参数`);
    } catch (err) {
      toast(`锁定失败：${err.message}`, 3500);
    } finally {
      if (btn) btn.disabled = false;
      syncFreezeAllButton();
    }
  }

  async function unfreezeAllSlots() {
    const btn = $('btn-toggle-freeze-all') || $('btn-unfreeze-all');
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch(projApi('slots/unfreeze-all'), { method: 'POST', body: {} });
      applySlotsPayload(res);
      renderParamsTable();
      renderFactStrip();
      renderVitals();
      await fetchProvenance();
      if (STATE.rightTab === 'inspector' && STATE.provActiveCat === 'fact' && STATE.inspectedItem && STATE.inspectedItem.key) {
        renderFactProvenance(STATE.inspectedItem.key);
      }
      toast(`已解锁全部 ${res.unfrozen_count ?? res.unlocked_count ?? 0} 项参数`);
    } catch (err) {
      toast(`解锁失败：${err.message}`, 3500);
    } finally {
      if (btn) btn.disabled = false;
      syncFreezeAllButton();
    }
  }

  /* ==================== CENTER VIEW 3: THREE-SOURCE REFS LIBRARY ==================== */

  function setRefCat(cat, btn) {
    STATE.refCat = cat;
    STATE.normWatchAlertOnly = false;
    document.querySelectorAll('#ref-cat-bar .btn').forEach((b) => b.classList.remove('active-toggle'));
    if (btn) btn.classList.add('active-toggle');
    fetchRefs();
  }

  function debouncedRefSearch() {
    clearTimeout(STATE.refSearchTimer);
    STATE.refSearchTimer = setTimeout(() => fetchRefs(), 220);
  }

  async function fetchRefs() {
    const q = ($('ref-search')?.value || '').trim();
    STATE.refQuery = q;
    const params = new URLSearchParams();
    if (q) params.set('q', q);
    if (STATE.refCat && STATE.refCat !== 'all') params.set('ref_type', STATE.refCat);
    try {
      const res = await apiFetch(projApi(`refs${params.toString() ? '?' + params.toString() : ''}`));
      STATE.refs = (res && res.refs) || [];
      STATE.refElapsedMs = res && res.elapsed_ms;
      indexRefs(STATE.refs);
      renderRefsPrecedenceBar();
      renderRefsList();
      renderLensBar();
      fetchRefsGraphPreview({ query: q || undefined });
      if (q && STATE.refElapsedMs !== null && STATE.refElapsedMs !== undefined) {
        toast(`本地规范检索命中 ${STATE.refs.length} 条依据（${STATE.refElapsedMs}ms）`, 1800);
      }
    } catch (err) {
      toast(`检索依据失败：${err.message}`, 3500);
    }
  }

  /* ----- v0.6.0 CLAUSE GRAPH & PRECEDENCE PRUNING HELPERS ----- */

  function normalizeStdCode(str) {
    return String(str || '').toUpperCase().replace(/[\s\-—–－_]+/g, '');
  }

  function extractStdCodeFromText(text) {
    const s = String(text || '').trim();
    if (!s) return '';
    const mDoc = s.match(/[\u4e00-\u9fa5]{2,10}[〔\[（(]\d{4}[〕\]）)]\d+号/);
    if (mDoc) return mDoc[0].replace(/\[/g, '〔').replace(/\]/g, '〕');
    const mGb = s.match(/(?:GB\/T|GB|JGJ\/T|JGJ|DB\d+\/T|DB\d+\/?|CJJ\/T|CJJ|CECA\/GC|T\/[A-Z]+|建标)\s*[\d\.]+(?:[\-—–－]\d{2,4})?/i);
    if (mGb) return mGb[0].replace(/[—–－]/g, '-').replace(/\s+/g, ' ').trim();
    return '';
  }

  function extractClauseNoFromText(text) {
    const s = String(text || '').trim();
    if (!s) return '';
    const mExplicit = s.match(/(?:§|第)\s*([0-9]+(?:\.[0-9]+)*|总纲)\s*条?/);
    if (mExplicit) return mExplicit[1];
    const mDotted = s.match(/(?:^|[\s,，;；(（])(\d+\.\d+(?:\.\d+)*)(?:$|[\s,，;；)）条])/);
    if (mDotted) return mDotted[1];
    return '';
  }

  function parseCitationTarget(refKey, opts = {}) {
    const key = String(refKey || '').trim();
    const rawText = String(opts.rawText || key).trim();
    const normKey = normalizeStdCode(key);
    let ref = STATE.allRefsMap[key] || null;
    if (!ref && opts.code) {
      const normOpt = normalizeStdCode(opts.code);
      ref = STATE.allRefsMap[opts.code]
        || Object.values(STATE.allRefsMap).find((r) => r.code && normalizeStdCode(r.code) === normOpt)
        || null;
    }
    if (!ref && key) {
      ref = Object.values(STATE.allRefsMap).find((r) => {
        const rc = r.code ? normalizeStdCode(r.code) : '';
        return (rc && (rc === normKey || normKey.includes(rc)))
          || (r.id && key.includes(r.id))
          || (r.title && key.includes(r.title));
      }) || null;
    }
    const code = String(
      opts.code
      || extractStdCodeFromText(rawText)
      || (ref && ref.code)
      || extractStdCodeFromText(key)
      || ''
    ).trim();
    const clause = String(
      opts.clause
      || extractClauseNoFromText(rawText)
      || extractClauseNoFromText(key)
      || ''
    ).trim();
    return { key, rawText, ref, code, clause };
  }

  function formatPdfPages(pages) {
    if (pages === null || pages === undefined || pages === '') return '';
    if (Array.isArray(pages)) {
      const nums = pages.map((p) => String(p).replace(/^P/i, '').trim()).filter(Boolean);
      if (!nums.length) return '';
      if (nums.length === 1) return `P${nums[0]}`;
      return `P${nums[0]}–${nums[nums.length - 1]}`;
    }
    const s = String(pages).trim();
    if (!s) return '';
    return /^P/i.test(s) ? s.toUpperCase() : `P${s}`;
  }

  function formatModalityBadge(modality) {
    const m = String(modality || '').trim();
    const up = m.toUpperCase();
    if (!m) return null;
    if (up === 'MANDATORY' || m.includes('强条') || m.includes('强制')) {
      return { cls: 'mod-mandatory', label: 'MANDATORY 强制条文', isStrict: true };
    }
    if (up === 'PROHIBITED' || m.includes('严禁') || m.includes('禁止')) {
      return { cls: 'mod-prohibited', label: 'PROHIBITED 严禁', isStrict: true };
    }
    if (up === 'REQUIRED' || m === '应' || m.includes('必须')) {
      return { cls: 'mod-required', label: 'REQUIRED 应', isStrict: false };
    }
    if (up === 'SHOULD_NOT' || m.includes('不宜') || m.includes('不应')) {
      return { cls: 'mod-should-not', label: 'SHOULD_NOT 不宜', isStrict: false };
    }
    if (up === 'RECOMMENDED' || m === '宜' || m.includes('推荐')) {
      return { cls: 'mod-recommended', label: 'RECOMMENDED 宜', isStrict: false };
    }
    return { cls: 'mod-recommended', label: m, isStrict: false };
  }

  function formatPrecedenceNote(note) {
    if (!note) return '';
    if (typeof note === 'string') return note.trim();
    if (typeof note === 'object') {
      if (note.note) return String(note.note);
      if (note.summary) return String(note.summary);
      if (note.message) return String(note.message);
      const hi = note.local_code || note.local || note.new_code || note.active || note.winner || note.code;
      const lo = note.national_code || note.national || note.old_code || note.superseded || note.overrides;
      const reason = note.reason || note.scope || note.rule || note.topic || '';
      if (hi && lo) return `${hi} 优先于 ${lo}${reason ? `（${reason}）` : ''}`;
      if (hi) return `${hi}${reason ? `：${reason}` : ''}`;
      return reason || '';
    }
    return String(note);
  }

  function renderGraphTableHtml(tbl) {
    if (!tbl) return '';
    const titleParts = [tbl.table_no, tbl.title || tbl.caption || tbl.name].filter(Boolean);
    const titleLine = titleParts.length
      ? `<div style="font-weight:700;font-size:11.5px;color:var(--tone-obsidian);margin-bottom:4px;">${escHtml(titleParts.join(' · '))}${tbl.pdf_pages ? ` <span class="pill neutral" style="margin-left:4px;">${escHtml(formatPdfPages(tbl.pdf_pages))}</span>` : ''}</div>`
      : '';
    if (tbl.html) {
      return `${titleLine}<div class="graph-table-wrap">${tbl.html}</div>`;
    }
    let headers = Array.isArray(tbl.headers) ? tbl.headers : (Array.isArray(tbl.columns) ? tbl.columns : []);
    const rows = Array.isArray(tbl.rows) ? tbl.rows : [];
    if (!headers.length && rows.length && typeof rows[0] === 'object' && !Array.isArray(rows[0])) {
      headers = Object.keys(rows[0]);
    }
    if (headers.length || rows.length) {
      const thead = headers.length
        ? `<thead><tr>${headers.map((h) => `<th>${escHtml(h)}</th>`).join('')}</tr></thead>`
        : '';
      const tbody = rows.map((r) => {
        const cells = Array.isArray(r) ? r : headers.map((h) => (r && r[h] !== undefined ? r[h] : ''));
        return `<tr>${cells.map((c) => `<td>${escHtml(c)}</td>`).join('')}</tr>`;
      }).join('');
      return `${titleLine}<div class="graph-table-wrap"><table class="graph-mini-table">${thead}<tbody>${tbody}</tbody></table></div>`;
    }
    const fallbackText = tbl.text || tbl.normalized_text_candidate || tbl.content || '';
    if (fallbackText) {
      return `${titleLine}<div class="quote-box" style="margin-bottom:4px;font-size:11.5px;">${escHtml(fallbackText)}</div>`;
    }
    return titleLine;
  }

  function renderClauseGraphCard(cl, idx, opts = {}) {
    const stdCode = cl.standard_code || cl.code || opts.fallbackCode || '';
    const clauseNo = cl.clause_no || cl.clause || '';
    const clauseTitle = cl.title || cl.heading || '';
    const pathStr = cl.business_path || cl.path || cl.section_path || '';
    const mod = formatModalityBadge(cl.modality);
    const pageStr = formatPdfPages(cl.pdf_pages || cl.page);
    const bodyText = cl.text || cl.body_text || cl.normalized_text_candidate || cl.statement || '';
    const explains = Array.isArray(cl.explains) ? cl.explains : (cl.commentary ? [cl.commentary] : []);
    const tables = Array.isArray(cl.tables) ? cl.tables : [];
    const formulas = Array.isArray(cl.formulas) ? cl.formulas : [];
    const conditions = Array.isArray(cl.conditions) ? cl.conditions : [];
    const exceptions = Array.isArray(cl.exceptions) ? cl.exceptions : [];
    const condExcCount = conditions.length + exceptions.length;
    const isHighlighted = Boolean(opts.highlightFirst && idx === 0);
    const defaultOpen = idx === 0 || isHighlighted;
    const displayNo = clauseNo ? (clauseNo.startsWith('§') || clauseNo.startsWith('第') ? clauseNo : `§${clauseNo}`) : '';
    const headTitle = [stdCode, displayNo, clauseTitle].filter(Boolean).join(' ');

    const crumbHtml = pathStr
      ? `<div class="graph-breadcrumb">${escHtml(String(pathStr).replace(/\s*(?:->|→)\s*/g, ' › '))}</div>`
      : '';

    const localPrecNotes = (Array.isArray(cl.precedence_notes) ? cl.precedence_notes : [])
      .map(formatPrecedenceNote).filter(Boolean);
    const precHtml = (!opts.hideInlinePrecedence && localPrecNotes.length)
      ? localPrecNotes.map((n) => `<div class="precedence-alert-pill"><span>${uiIco('bolt', 'ui-ico-xs')}</span><span>优先适用：${escHtml(n)}</span></div>`).join('')
      : '';

    const explainsHtml = explains.length ? `
      <details class="graph-section" ${defaultOpen ? 'open' : ''}>
        <summary><span>条文说明（EXPLAINS）</span><span class="pill neutral">${explains.length} 条</span></summary>
        <div class="graph-section-body">
          ${explains.map((ex) => {
            const txt = typeof ex === 'string' ? ex : (ex.text || ex.normalized_text_candidate || ex.content || ex.explanation || '');
            const exPage = typeof ex === 'object' ? formatPdfPages(ex.pdf_pages) : '';
            return `<div class="graph-explain-item">${escHtml(txt)}${exPage ? ` <span class="pill neutral">${escHtml(exPage)}</span>` : ''}</div>`;
          }).join('')}
        </div>
      </details>` : '';

    const tablesHtml = tables.length ? `
      <details class="graph-section" ${defaultOpen ? 'open' : ''}>
        <summary><span>关联附表（USES_TABLE）</span><span class="pill ok">${tables.length} 张</span></summary>
        <div class="graph-section-body">
          ${tables.map((t) => renderGraphTableHtml(t)).join('')}
        </div>
      </details>` : '';

    const formulasHtml = formulas.length ? `
      <details class="graph-section" ${defaultOpen ? 'open' : ''}>
        <summary><span>计算公式（USES_FORMULA）</span><span class="pill ok">${formulas.length} 条</span></summary>
        <div class="graph-section-body">
          ${formulas.map((fm) => {
            if (typeof fm === 'string') {
              return `<div class="graph-formula-card"><div class="graph-formula-expr">${escHtml(fm)}</div></div>`;
            }
            const fname = fm.formula_name || fm.name || fm.title || '标准计算公式';
            const expr = fm.linear_expression || fm.expression || fm.formula || fm.text || fm.normalized_text_candidate || '';
            const desc = fm.description || fm.notes || fm.explanation || '';
            return `
              <div class="graph-formula-card">
                <div class="graph-formula-name">${escHtml(fname)}</div>
                ${expr ? `<div class="graph-formula-expr">${escHtml(expr)}</div>` : ''}
                ${desc ? `<div style="font-size:11.5px;color:var(--ink-2);margin-top:4px;">${escHtml(desc)}</div>` : ''}
              </div>`;
          }).join('')}
        </div>
      </details>` : '';

    const condExcHtml = condExcCount ? `
      <details class="graph-section" ${defaultOpen ? 'open' : ''}>
        <summary><span>前提条件与例外情形（CONDITIONAL_ON / HAS_EXCEPTION）</span><span class="pill warn">${condExcCount} 项</span></summary>
        <div class="graph-section-body">
          ${conditions.map((c) => {
            const txt = typeof c === 'string' ? c : (c.text || c.condition || c.description || c.normalized_text_candidate || c.label || '');
            return `<div class="graph-cond-item"><span class="pill ok" style="flex-shrink:0;">前提条件</span><span>${escHtml(txt)}</span></div>`;
          }).join('')}
          ${exceptions.map((e) => {
            const txt = typeof e === 'string' ? e : (e.text || e.exception || e.description || e.normalized_text_candidate || e.label || '');
            return `<div class="graph-cond-item"><span class="pill err" style="flex-shrink:0;">例外情形</span><span>${escHtml(txt)}</span></div>`;
          }).join('')}
        </div>
      </details>` : '';

    return `
      <div class="graph-clause-card ${isHighlighted ? 'highlighted' : ''}" data-clause-no="${escAttr(clauseNo)}">
        ${crumbHtml}
        <div class="graph-clause-head">
          <div class="graph-clause-title">${escHtml(headTitle || '标准条款')}</div>
          <div class="graph-clause-badges">
            ${mod ? `<span class="modality-pill ${mod.cls}">${escHtml(mod.label)}</span>` : ''}
            ${pageStr ? `<span class="pill neutral">${escHtml(pageStr)}</span>` : ''}
          </div>
        </div>
        ${precHtml}
        <div class="graph-verbatim ${mod && mod.isStrict ? 'mandatory' : ''}">${escHtml(bodyText || '（暂无原文正文）')}${cl.source_text_id ? `<div class="graph-provenance"><span>锚点：${escHtml(cl.source_text_id)}</span>${pageStr ? `<span>页码：${escHtml(pageStr)}</span>` : ''}</div>` : ''}</div>
        ${explainsHtml}
        ${tablesHtml}
        ${formulasHtml}
        ${condExcHtml}
        <div class="graph-clause-foot">
          <span style="font-size:11.5px;color:var(--ink-3);">
            ${[
              explains.length ? `说明×${explains.length}` : '',
              tables.length ? `附表×${tables.length}` : '',
              formulas.length ? `公式×${formulas.length}` : '',
              condExcCount ? `边界×${condExcCount}` : '',
            ].filter(Boolean).join(' · ') || '原文条款'}
          </span>
          <button class="btn btn-xs btn-slate" onclick="insertClauseCitationToChapter('${escJsArg(stdCode)}','${escJsArg(clauseNo)}','${escJsArg(bodyText.slice(0, 140))}')">＋ 插入此条款引文</button>
        </div>
      </div>`;
  }

  async function fetchRefPrecedence() {
    if (!STATE.projectId) return null;
    try {
      const res = await apiFetch(projApi('refs/precedence'));
      STATE.refPrecedence = res || null;
      renderRefsPrecedenceBar();
      return STATE.refPrecedence;
    } catch (_) {
      return null;
    }
  }

  function normalizePriorityStdItem(item) {
    if (!item) return null;
    if (typeof item === 'string') return { code: item, title: '', keyClauses: [], reason: '' };
    return {
      code: item.standard_code || item.code || item.id || '',
      title: item.title || item.name || '',
      keyClauses: Array.isArray(item.key_clauses) ? item.key_clauses : (item.clause ? [item.clause] : []),
      reason: item.reason || item.role || '',
    };
  }

  function renderRefsPrecedenceBar() {
    const root = $('refs-precedence-bar');
    if (!root) return;
    const prec = STATE.refPrecedence;
    if (!prec) {
      root.innerHTML = '';
      return;
    }

    const pruningMap = prec.chapter_pruning_map || {};
    const supersedesRaw = prec.supersedes || [];
    const localRaw = prec.local_overrides_national || [];
    const chKeys = Object.keys(pruningMap);

    const hasAny = chKeys.length > 0
      || (Array.isArray(supersedesRaw) ? supersedesRaw.length > 0 : Object.keys(supersedesRaw || {}).length > 0)
      || (Array.isArray(localRaw) ? localRaw.length > 0 : Object.keys(localRaw || {}).length > 0);
    if (!hasAny) {
      root.innerHTML = '';
      return;
    }

    const selCh = STATE.refGraphChapterId || STATE.activeChapterId || chKeys[0] || 'ch05';
    STATE.refGraphChapterId = selCh;
    const entry = pruningMap[selCh] || null;
    let priorityList = [];
    let chReason = '';
    if (Array.isArray(entry)) {
      priorityList = entry.map(normalizePriorityStdItem).filter((x) => x && x.code);
    } else if (entry && typeof entry === 'object') {
      const rawStds = entry.priority_standards || entry.standards || entry.active_standards || [];
      priorityList = rawStds.map(normalizePriorityStdItem).filter((x) => x && x.code);
      chReason = entry.reason || entry.note || '';
      if (Array.isArray(entry.key_clauses) && entry.key_clauses.length && priorityList.length && !priorityList[0].keyClauses.length) {
        priorityList[0].keyClauses = entry.key_clauses;
      }
    }

    const chapterOptions = (STATE.chapters.length ? STATE.chapters : chKeys.map((k) => ({ id: k, title: k }))).map((c) => {
      const cid = c.id || c;
      const label = c.title ? `${cid.toUpperCase()} · ${c.title}` : cid.toUpperCase();
      return `<option value="${escAttr(cid)}" ${cid === selCh ? 'selected' : ''}>${escHtml(label)}</option>`;
    }).join('');

    const localItems = (Array.isArray(localRaw) ? localRaw : Object.entries(localRaw || {}).map(([k, v]) => ({ local_code: k, national_code: typeof v === 'string' ? v : (v && v.overrides), reason: typeof v === 'object' ? (v.reason || v.scope) : '' })))
      .slice(0, 4);
    const supItems = (Array.isArray(supersedesRaw) ? supersedesRaw : Object.entries(supersedesRaw || {}).map(([k, v]) => ({ new_code: k, old_code: typeof v === 'string' ? v : (v && v.replaces), reason: typeof v === 'object' ? v.reason : '' })))
      .slice(0, 4);

    const stdChipsHtml = priorityList.map((st) => {
      const active = STATE.refGraphSelectedCode && normalizeStdCode(STATE.refGraphSelectedCode) === normalizeStdCode(st.code);
      const firstClause = st.keyClauses && st.keyClauses[0] ? String(st.keyClauses[0]).replace(/^§/, '') : '';
      const subText = st.keyClauses && st.keyClauses.length
        ? st.keyClauses.slice(0, 2).map((c) => (String(c).startsWith('§') ? c : `§${c}`)).join('/')
        : (st.title ? st.title.slice(0, 10) : '');
      return `
        <button class="pruned-std-chip ${active ? 'active' : ''}" title="${escAttr(st.reason || st.title || st.code)}" onclick="filterRefsByPrunedStandard('${escJsArg(st.code)}','${escJsArg(firstClause)}')">
          <span>${escHtml(st.code)}</span>
          ${subText ? `<span class="chip-sub">${escHtml(subText)}</span>` : ''}
        </button>`;
    }).join('');

    const rulesHtml = [
      ...localItems.map((it) => {
        const hi = it.local_code || it.local || it.code || '';
        const lo = it.national_code || it.national || it.overrides || '';
        const txt = hi && lo ? `地方优先：${hi} ＞ ${lo}` : `${formatPrecedenceNote(it)}`;
        return `<span class="prec-rule-pill local" title="${escAttr(it.reason || it.scope || txt)}" onclick="inspectClauseGraph('${escJsArg(hi || txt)}','')">${escHtml(txt)}</span>`;
      }),
      ...supItems.map((it) => {
        const hi = it.new_code || it.active || it.replacement || it.code || '';
        const lo = it.old_code || it.superseded || it.replaces || '';
        const txt = hi && lo ? `强规替代：${hi} 替代 ${lo}` : `${formatPrecedenceNote(it)}`;
        return `<span class="prec-rule-pill supersede" title="${escAttr(it.reason || txt)}" onclick="inspectClauseGraph('${escJsArg(hi || txt)}','')">${escHtml(txt)}</span>`;
      }),
    ].join('');

    const latencyMs = STATE.refGraphData && STATE.refGraphData.latency_ms !== undefined
      ? STATE.refGraphData.latency_ms : null;

    const isExpanded = Boolean(STATE.refsPrecExpanded);
    root.innerHTML = `
      <div class="precedence-bar-card ${isExpanded ? '' : 'is-collapsed'}">
        <div class="precedence-bar-head">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong style="font-size:12px;">本章优先剪枝规范</strong>
            <select id="refs-prec-chapter" class="wselect" style="font-size:11.5px;padding:2.5px 7px;" onchange="selectPrecedenceChapter(this.value)">
              ${chapterOptions}
            </select>
            <span class="pill ok">${priorityList.length || 0} 本优先标准</span>
            ${latencyMs !== null ? `<span class="pill green">${escHtml(latencyMs)}ms</span>` : ''}
            ${STATE.refGraphSelectedCode ? `<button class="btn btn-xs" onclick="filterRefsByPrunedStandard('','')">显示本章全部</button>` : ''}
          </div>
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
            <button type="button" class="btn btn-xs" id="btn-toggle-refs-prec" onclick="toggleRefsPrecBar()">${isExpanded ? '收起剪枝 ▴' : '展开剪枝 ▾'}</button>
          </div>
        </div>
        ${chReason && isExpanded ? `<div style="font-size:11.5px;color:var(--ink-3);margin-bottom:7px;">${escHtml(chReason)}</div>` : ''}
        ${stdChipsHtml ? `<div class="precedence-std-row">${stdChipsHtml}</div>` : ''}
        ${rulesHtml ? `<div class="precedence-rules-row">${rulesHtml}</div>` : ''}
      </div>`;
  }

  function toggleRefsPrecBar() {
    STATE.refsPrecExpanded = !STATE.refsPrecExpanded;
    renderRefsPrecedenceBar();
  }

  function toggleRefsPacksBar() {
    STATE.refsPacksExpanded = !STATE.refsPacksExpanded;
    renderRefsPacksBar();
  }

  function selectPrecedenceChapter(chapterId) {
    STATE.refGraphChapterId = chapterId;
    STATE.refGraphSelectedCode = null;
    renderRefsPrecedenceBar();
    fetchRefsGraphPreview({ chapterId });
  }

  function filterRefsByPrunedStandard(code, keyClause = '') {
    STATE.refGraphSelectedCode = code || null;
    renderRefsPrecedenceBar();
    if (code) {
      fetchRefsGraphPreview({ code });
      inspectClauseGraph(code, keyClause || '');
    } else {
      fetchRefsGraphPreview({ chapterId: STATE.refGraphChapterId || STATE.activeChapterId });
    }
  }

  async function fetchRefsGraphPreview(opts = {}) {
    if (!STATE.projectId) return;
    const params = new URLSearchParams();
    const q = opts.query !== undefined ? opts.query : (STATE.refQuery || '');
    const code = opts.code !== undefined ? opts.code : (STATE.refGraphSelectedCode || '');
    const chId = opts.chapterId || STATE.refGraphChapterId || STATE.activeChapterId || '';
    if (code) params.set('code', code);
    else if (q) params.set('q', q);
    else if (chId) params.set('chapter_id', chId);
    params.set('limit', String(opts.limit || 6));

    try {
      const res = await apiFetch(projApi(`refs/graph?${params.toString()}`));
      STATE.refGraphData = res || null;
      renderRefsPacksBar();
      renderRefsPrecedenceBar();
      renderRefsGraphPreview();
    } catch (_) {
      // Non-fatal if pack has no JSONL graph
    }
  }

  function renderRefsPacksBar() {
    const root = $('refs-packs-bar');
    if (!root) return;
    const gd = STATE.refGraphData;
    const packs = (gd && Array.isArray(gd.loaded_packs)) ? gd.loaded_packs : [];
    if (!packs.length) {
      root.innerHTML = '';
      return;
    }

    const scopeMeta = (sc) => {
      const s = String(sc || 'builtin').toLowerCase();
      if (s === 'global') return { cls: 'global', text: '全局' };
      if (s === 'project') return { cls: 'project', text: '项目' };
      return { cls: 'builtin', text: '内置' };
    };

    const gCnt = packs.filter((p) => p.scope === 'global').length;
    const pCnt = packs.filter((p) => p.scope === 'project').length;
    const bCnt = packs.length - gCnt - pCnt;

    const isExpanded = Boolean(STATE.refsPacksExpanded);
    root.innerHTML = `
      <div class="sg-packs-bar ${isExpanded ? '' : 'is-collapsed'}">
        <div class="sg-packs-head">
          <div class="sg-packs-title">
            <span>已载入标准图谱包</span>
            <span class="pill ok">${packs.length} 套</span>
            <span style="font-size:11.5px;font-weight:500;color:var(--ink-3);">内置 ${bCnt}${gCnt ? ` · 全局 ${gCnt}` : ''}${pCnt ? ` · 项目 ${pCnt}` : ''}</span>
          </div>
          <div style="display:inline-flex;align-items:center;gap:6px;">
            <button type="button" class="btn btn-xs" id="btn-toggle-refs-packs" onclick="toggleRefsPacksBar()">${isExpanded ? '收起图谱包 ▴' : '展开图谱包 ▾'}</button>
            <button type="button" class="btn btn-xs btn-atlas-hero" onclick="openStandardKnowledgeAtlas({ mode: 'constellation' })">全景星图</button>
          </div>
        </div>
        <div class="sg-packs-strip">
          ${packs.map((p) => {
            const sc = scopeMeta(p.scope);
            const slug = p.slug || p.standard_code || '';
            const code = p.standard_code || slug;
            const canDel = Boolean(p.can_delete && p.scope !== 'builtin');
            const delKey = `jsonl-pack:${p.scope || 'project'}:${slug}`;
            const isArmed = STATE.confirmDeleteKey === delKey;
            const statParts = [
              `${p.clauses_count ?? p.rules_count ?? 0}条`,
              p.mandatory_count ? `${p.mandatory_count}强` : '',
              p.formulas_count ? `${p.formulas_count}式` : '',
              p.tables_count ? `${p.tables_count}表` : '',
            ].filter(Boolean).join(' · ');
            return `
              <div class="sg-pack-card" data-pack-slug="${escAttr(slug)}">
                <div class="sg-pack-top">
                  <span class="sg-pack-code" title="${escAttr(`${code} ${p.title || ''}`)}">${escHtml(code)}</span>
                  <span class="sg-scope-pill ${sc.cls}">${sc.text}</span>
                </div>
                <div class="sg-pack-meta" title="${escAttr(p.title || '')}">${escHtml(statParts)}${p.title && p.title !== code ? ` · ${escHtml(p.title)}` : ''}</div>
                <div class="sg-pack-actions">
                  <button type="button" class="btn btn-xs btn-slate" onclick="openStandardKnowledgeAtlas({ mode: 'topology', focusCode: '${escJsArg(code)}' })">看图谱</button>
                  <button type="button" class="btn btn-xs" onclick="exportJsonlPackZip('${escJsArg(slug)}','${escJsArg(code)}')">导出 .zip</button>
                  ${canDel ? `<button type="button" class="btn btn-xs ${isArmed ? 'btn-del-confirm' : ''}" style="margin-left:auto;" onclick="deleteJsonlPack('${escJsArg(slug)}','${escJsArg(code)}','${escJsArg(p.scope || 'project')}')">${isArmed ? '确认删?' : '删除'}</button>` : ''}
                </div>
              </div>`;
          }).join('')}
        </div>
      </div>`;
  }

  function exportJsonlPackZip(slug, stdCode = '') {
    if (!STATE.projectId || !slug) return;
    const safeName = `${String(stdCode || slug).replace(/[^\w.\-\u4e00-\u9fa5]+/g, '_')}.zip`;
    downloadBinary(
      projApi(`refs/jsonl-packs/${encodeURIComponent(slug)}/export-zip`),
      safeName,
      `正在打包导出标准图谱包 ${stdCode || slug} (.zip)…`
    );
  }

  function deleteJsonlPack(slug, stdCode = '', scope = 'project') {
    if (!STATE.projectId || !slug) return;
    const delKey = `jsonl-pack:${scope || 'project'}:${slug}`;
    armOrExecuteDelete(delKey, stdCode || slug, async () => {
      try {
        const qs = scope ? `?scope=${encodeURIComponent(scope)}` : '';
        await apiFetch(projApi(`refs/jsonl-packs/${encodeURIComponent(slug)}${qs}`), { method: 'DELETE' });
        if (STATE.refGraphSelectedCode && normalizeStdCode(STATE.refGraphSelectedCode) === normalizeStdCode(stdCode)) {
          STATE.refGraphSelectedCode = null;
        }
        await Promise.all([
          fetchRefs(),
          fetchRefsGraphPreview(),
          fetchProvenance(),
        ]);
        toast(`已删除标准图谱包「${stdCode || slug}」`);
      } catch (err) {
        toast(`删除标准图谱包失败：${err.message}`, 4000);
      }
    }, renderRefsPacksBar);
  }

  function renderRefsGraphPreview() {
    const root = $('refs-graph-results');
    if (!root) return;
    if (STATE.refCat === 'uploaded' || STATE.refCat === 'web') {
      root.innerHTML = '';
      return;
    }
    const gd = STATE.refGraphData;
    const clauses = gd && Array.isArray(gd.clauses) ? gd.clauses : [];
    if (!clauses.length) {
      root.innerHTML = '';
      return;
    }

    const headLabel = STATE.refGraphSelectedCode
      ? `条款图谱聚焦 · ${STATE.refGraphSelectedCode}`
      : (STATE.refQuery ? `条款图谱命中 · 「${STATE.refQuery}」` : `当前章节优先条款图谱（点击卡片展开说明 / 附表 / 公式）`);

    const firstCl = clauses[0] || {};
    const totalFormulas = clauses.reduce((s, c) => s + (Array.isArray(c.formulas) ? c.formulas.length : 0), 0);
    const totalTables = clauses.reduce((s, c) => s + (Array.isArray(c.tables) ? c.tables.length : 0), 0);
    const totalExplains = clauses.reduce((s, c) => s + (Array.isArray(c.explains) ? c.explains.length : 0), 0);
    const miniHtml = (window.StandardGraphAtlas && typeof window.StandardGraphAtlas.renderInlineMiniCard === 'function')
      ? window.StandardGraphAtlas.renderInlineMiniCard({
        mode: STATE.refGraphSelectedCode ? 'topology' : 'constellation',
        standardCode: STATE.refGraphSelectedCode || firstCl.standard_code || firstCl.code || '标准图谱',
        clauseNo: firstCl.clause_no || '',
        clausesCount: clauses.length,
        isMandatory: clauses.some((c) => /MANDATORY|PROHIBITED|强/.test(String(c.modality || ''))),
        formulasCount: totalFormulas,
        tablesCount: totalTables,
        explainsCount: totalExplains,
        chapterLabel: STATE.refGraphChapterId ? STATE.refGraphChapterId.toUpperCase() : '全篇适用',
      })
      : '';

    root.innerHTML = `
      <div class="refs-graph-strip">
        ${miniHtml}
        <div class="refs-graph-strip-head">
          <span>${escHtml(headLabel)}</span>
          <span style="display:inline-flex;gap:5px;align-items:center;">
            ${gd.latency_ms !== undefined ? `<span class="pill green">${escHtml(gd.latency_ms)}ms</span>` : ''}
            <span class="pill ok">${clauses.length} 条图谱条款</span>
          </span>
        </div>
        <div class="refs-graph-grid">
          ${clauses.slice(0, 6).map((cl) => {
            const stdCode = cl.standard_code || cl.code || '';
            const cno = cl.clause_no || cl.clause || '';
            const mod = formatModalityBadge(cl.modality);
            const pg = formatPdfPages(cl.pdf_pages);
            const edges = [
              Array.isArray(cl.explains) && cl.explains.length ? `说明×${cl.explains.length}` : '',
              Array.isArray(cl.tables) && cl.tables.length ? `附表×${cl.tables.length}` : '',
              Array.isArray(cl.formulas) && cl.formulas.length ? `公式×${cl.formulas.length}` : '',
              ((cl.conditions && cl.conditions.length) || (cl.exceptions && cl.exceptions.length)) ? '前提/例外' : '',
            ].filter(Boolean);
            return `
              <div class="graph-preview-card" onclick="inspectClauseGraph('${escJsArg(stdCode)}','${escJsArg(cno)}')">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:5px;flex-wrap:wrap;">
                  <strong style="font-size:12px;">${escHtml(stdCode)}${cno ? ` §${escHtml(cno)}` : ''}</strong>
                  <span style="display:inline-flex;gap:4px;align-items:center;">
                    ${mod ? `<span class="modality-pill ${mod.cls}">${escHtml(mod.label.includes('·') ? mod.label.split('·').pop().trim() : mod.label)}</span>` : ''}
                    ${pg ? `<span class="pill neutral">${escHtml(pg)}</span>` : ''}
                  </span>
                </div>
                ${cl.business_path ? `<div style="font-size:11.5px;color:var(--tone-slate-deep);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escHtml(String(cl.business_path).replace(/\s*(?:->|→)\s*/g, ' › '))}</div>` : ''}
                <div class="graph-preview-snippet">${escHtml(cl.text || cl.body_text || cl.normalized_text_candidate || '')}</div>
                <div style="display:flex;justify-content:space-between;align-items:center;font-size:11.5px;color:var(--ink-3);margin-top:auto;">
                  <span>${escHtml(edges.join(' · ') || '点击查看完整条款图谱')}</span>
                  <span style="color:var(--tone-slate-deep);font-weight:600;">查看图谱 →</span>
                </div>
              </div>`;
          }).join('')}
        </div>
      </div>`;
  }

  async function insertClauseCitationToChapter(stdCode, clauseNo, excerptText = '') {
    const label = [stdCode, clauseNo ? (String(clauseNo).startsWith('§') ? clauseNo : `§${clauseNo}`) : ''].filter(Boolean).join(' ') || '技术标准条款';
    const normCode = normalizeStdCode(stdCode);
    const matchedRef = Object.values(STATE.allRefsMap).find((r) => r.code && normalizeStdCode(r.code) === normCode);
    const pillHtml = `<span class="cite-pill" ${matchedRef ? `data-ref-id="${escAttr(matchedRef.id)}"` : ''} data-ref-code="${escAttr(stdCode)}" data-clause-no="${escAttr(clauseNo)}" contenteditable="false">${escHtml(label)}</span>`;
    const snippet = excerptText ? `${excerptText}${excerptText.length >= 140 ? '…' : ''}` : `应严格执行 ${label} 相关技术要求。`;

    const targetBlock = STATE.blocks.find((b) => b.id === STATE.activeBlockId) || STATE.blocks[0];
    try {
      if (targetBlock && targetBlock.locked) {
        const sugRes = await apiFetch(projApi(`blocks/${encodeURIComponent(targetBlock.id)}/suggest-citation`), {
          method: 'POST',
          body: {
            ref_id: matchedRef ? matchedRef.id : '',
            label,
            clause_id: clauseNo || '',
            citation_html: pillHtml,
            snippet,
          },
        });
        STATE.revisionMode = true;
        $('btn-rev-mode')?.classList.add('active');
        const destCh = (sugRes && sugRes.chapter_id) || STATE.activeChapterId;
        await loadChapter(destCh, { skipViewSwitch: true });
        await jumpToPatchCard(destCh, (sugRes && sugRes.block_id) || targetBlock.id);
        toast((sugRes && sugRes.message) || `当前段落已人工锁定，已为「${label}」生成段顶修订建议卡`, 4200);
        return;
      }
      if (
        targetBlock &&
        !targetBlock.is_collapsed &&
        !targetBlock.locked &&
        isPlateModeEnabled() &&
        window.PlateBlockBridge &&
        typeof window.PlateBlockBridge.exec === 'function'
      ) {
        const ok = window.PlateBlockBridge.exec(targetBlock.id, 'insertCitePill', {
          refId: matchedRef ? matchedRef.id : '',
          refCode: stdCode || '',
          clauseNo: clauseNo || '',
          label,
        });
        if (ok) {
          switchView('editor', { skipReload: true });
          toast(`已将「${label}」条款引用芯片插入当前段落（支持 ⌘Z 撤销）`);
          return;
        }
      }
      if (targetBlock) {
        const nextHtml = `${targetBlock.html_content || ''}<p>【条款依据】${escHtml(snippet)} ${pillHtml}</p>`;
        const nextRefs = matchedRef
          ? Array.from(new Set([...(targetBlock.ref_ids || []), matchedRef.id]))
          : (targetBlock.ref_ids || []);
        const patchBody = {
          html_content: nextHtml,
          ref_ids: nextRefs,
          locked: Boolean(targetBlock.locked),
        };
        if (targetBlock.is_collapsed) patchBody.is_collapsed = false;
        if (typeof targetBlock.version === 'number') patchBody.base_version = targetBlock.version;
        const res = await apiFetch(projApi(`blocks/${encodeURIComponent(targetBlock.id)}`), {
          method: 'PATCH',
          body: patchBody,
        });
        if (res && res.block) {
          replaceLocalBlock(res.block);
          STATE.dirtySnapshots[res.block.id] = res.block.html_content || '';
        }
      } else if (STATE.activeChapterId) {
        await apiFetch(projApi(`chapters/${encodeURIComponent(STATE.activeChapterId)}/blocks`), {
          method: 'POST',
          body: {
            title: `条款依据 · ${label}`,
            html_content: `<p>${escHtml(snippet)} ${pillHtml}</p>`,
            stage: 'ready',
            ref_ids: matchedRef ? [matchedRef.id] : [],
          },
        });
        await loadChapter(STATE.activeChapterId, { skipViewSwitch: true });
      }
      switchView('editor', { skipReload: true });
      renderEditor();
      fetchProvenance();
      toast(`已将「${label}」条款引文插入当前章节`);
    } catch (err) {
      toast(`插入条款引文失败：${err.message}`, 3500);
    }
  }

  function renderRefsList() {
    const root = $('ref-list');
    if (!root) return;

    const bannerEl = $('web-policy-banner');
    if (bannerEl) {
      if (STATE.webSearchBanner) {
        const wb = STATE.webSearchBanner;
        bannerEl.innerHTML = `
          <div class="extract-item fill" style="margin-bottom:12px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:5px;flex-wrap:wrap;">
              <strong>联网政策检索完成（关键词：${escHtml(wb.query)}）</strong>
              <span class="pill ok">命中 ${wb.count} 条外部政策</span>
            </div>
            <div style="font-size:12px;color:var(--ink-2);">已自动加入「Web 检索」分组，您可点击下方卡片「＋ 采纳进本项目」将其纳入写作与审校依据。</div>
            <div style="font-size:11.5px;color:#1F5B42;margin-top:4px;font-weight:600;">已自动脱敏敏感实体（项目名/地块/投资额未出网${wb.strippedCount ? ` · 本次剥离 ${wb.strippedCount} 处` : ''}）</div>
          </div>`;
      } else {
        bannerEl.innerHTML = '';
      }
    }

    const displayRefs = STATE.normWatchAlertOnly
      ? (STATE.refs || []).filter((r) => r.status === 'superseded' || isNormWatchAlertItem(lookupNormWatchItem(r)))
      : (STATE.refs || []);

    if (!displayRefs.length) {
      root.innerHTML = STATE.normWatchAlertOnly
        ? `<div class="info-card empty-hint">当前筛选下无超 90 天待复核或已废止规范。点击「全部」可查看完整规范库。</div>`
        : `<div class="info-card empty-hint">未检索到匹配的规范或政策。您可以清空筛选条件，或点击右上角「联网政策检索」/「＋ 上传红头文件」。</div>`;
      return;
    }

    const typeLabels = {
      standard: ['ok', '技术标准'],
      policy: ['warn', '政策文件'],
      local: ['ok', '地方导则'],
      uploaded: ['err', '上传红头文件 · 最高优'],
      web: ['neutral', 'Web 实时检索'],
    };
    const isAirGap = effectiveSecurityMode() === 'air_gapped';

    root.innerHTML = displayRefs.map((r) => {
      const [tCls, tTxt] = typeLabels[r.ref_type] || ['neutral', r.ref_type || '依据'];
      const wItem = lookupNormWatchItem(r);
      const wStatus = String((wItem && wItem.status) || '').toLowerCase();
      const isSup = r.status === 'superseded' || wStatus === 'superseded' || wStatus === 'replaced' || wStatus === 'abolished' || wStatus === 'repealed';
      const isUnverified = !isSup && (wStatus === 'in_use_unverified' || wStatus === 'unknown');
      const isStale = !isSup && !isUnverified && Boolean(wItem && (wItem.stale || wStatus === 'stale' || Number(wItem.days_old || 0) > 90));
      const daysOld = wItem && Number.isFinite(Number(wItem.days_old)) ? Math.round(Number(wItem.days_old)) : 90;
      const supersededBy = (wItem && wItem.superseded_by) || r.superseded_by || '现行替代强规';
      const normIdArg = (wItem && wItem.norm_id) || r.norm_id || r.id || '';
      const normCodeArg = r.code || r.title || r.id || '';
      const firstClause = Array.isArray(r.clauses) && r.clauses[0] ? r.clauses[0] : null;
      const excerpt = r.summary || (firstClause && firstClause.text) || (r.full_text || '').slice(0, 180);

      let freshnessBadgeHtml = '';
      if (isSup) {
        freshnessBadgeHtml = `<span class="pill err">已废止 → ${escHtml(supersededBy)}</span>`;
      } else if (isStale || isUnverified) {
        const pillText = isUnverified ? '待首次核验' : `待复核 · 已超 ${daysOld} 天`;
        const staleTip = isUnverified
          ? '该规范尚无最近核验记录，建议点击核验现行状态'
          : (wItem && wItem.verified_at
            ? `上次核验：${wItem.verified_at}（已超 ${daysOld} 天，建议联网核验现行状态）`
            : `已超 ${daysOld} 天未核验现行状态`);
        freshnessBadgeHtml = `
          <span class="pill warn" title="${escAttr(staleTip)}">${pillText}</span>
          <button type="button" class="btn btn-xs ${isAirGap ? '' : 'btn-slate'}" data-norm-recheck="${escAttr(normCodeArg)}" ${isAirGap ? 'disabled title="离线隔离模式（air_gapped）已禁用在线现行核验"' : ''} onclick="triggerNormWatchRecheck('${escJsArg(normIdArg)}','${escJsArg(normCodeArg)}',event)">↻ 核验现行</button>`;
      } else {
        const okTip = wItem && wItem.verified_at
          ? `现行有效 · 最近核验：${wItem.verified_at}（${Number(wItem.days_old || 0)} 天前）`
          : '现行有效规范';
        freshnessBadgeHtml = `<span class="pill green" title="${escAttr(okTip)}">✓ 现行</span>`;
      }

      const replaceTraceHtml = isSup
        ? `<div class="norm-replace-trace" onclick="event.stopPropagation()">
             <strong>替代追溯（软约束提醒）：</strong>${escHtml(r.code || r.title || '该规范')} 已被 <strong>${escHtml(supersededBy)}</strong> 替代${(wItem && wItem.action) ? ` · ${escHtml(wItem.action)}` : ' · 建议核对本项目关联条款与审校结论'}
           </div>`
        : '';

      return `
        <div class="std-card ${isSup ? 'superseded' : ''} ${r.adopted ? 'adopted' : ''}" onclick="inspectRef('${escAttr(r.id)}')">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:6px;gap:8px;flex-wrap:wrap;">
            <div>
              <strong>${escHtml(r.code || '')}${r.code && r.title ? ' · ' : ''}${escHtml(r.title || '')}</strong>
              ${r.publisher ? `<span style="font-size:11.5px;color:var(--ink-3);margin-left:6px;">${escHtml(r.publisher)}${r.pub_date ? ` (${escHtml(r.pub_date)})` : ''}</span>` : ''}
            </div>
            <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap;">
              <span class="pill ${tCls}">${tTxt}</span>
              ${freshnessBadgeHtml}
              <button class="btn btn-xs ${r.adopted ? 'active-toggle' : 'btn-slate'}" onclick="event.stopPropagation();toggleAdoptRef('${escAttr(r.id)}', ${!r.adopted})">
                ${r.adopted ? '✓ 已采纳' : '＋ 采纳进本项目'}
              </button>
              <button class="btn btn-xs" onclick="event.stopPropagation();insertRefIntoCurrentChapter('${escAttr(r.id)}')">＋ 插入正文</button>
            </div>
          </div>
          <p style="font-size:12.5px;color:var(--ink-2);line-height:1.6;">${escHtml(excerpt)}</p>
          ${replaceTraceHtml}
          ${r.url ? `<div style="margin-top:5px;font-size:11.5px;"><a href="${escAttr(r.url)}" target="_blank" rel="noopener" onclick="event.stopPropagation()" style="color:var(--tone-slate-deep);">${escHtml(r.url)}</a></div>` : ''}
        </div>`;
    }).join('');
  }

  const SOURCE_KIND_META = {
    input: { label: '原件直嵌', short: '原件', desc: '来自设计院/甲方上传原件直嵌（黄）' },
    standard: { label: '规范查表', short: '标准', desc: '来自确定性定额/规范强条查表（绿）' },
    reusable: { label: '区域复用', short: '复用', desc: '来自区域可复用底稿库（灰）' },
    ai_reasoned: { label: 'AI 推理', short: 'AI 推理', desc: '由 AI 基于口径与约束推理起草（蓝）' },
  };

  function classifyBlockSourceKind(b) {
    const sk = String((b && b.source_kind) || '').trim();
    if (sk === 'input' || sk === 'standard' || sk === 'reusable') return sk;
    const html = String((b && b.html_content) || '');
    const title = String((b && b.title) || '');
    if (
      html.includes('data-source-kind="standard"')
      || html.includes('class="norm-table"')
      || /(?:定额|核准表|装配式建筑评分|取费标准|风险分级矩阵|用房规模需求表)/.test(title)
    ) {
      return 'standard';
    }
    return 'ai_reasoned';
  }

  function computeSourceRatioStats(blocks) {
    const chars = { input: 0, standard: 0, reusable: 0, ai_reasoned: 0 };
    const counts = { input: 0, standard: 0, reusable: 0, ai_reasoned: 0 };
    let totalChars = 0;
    for (const b of (blocks || [])) {
      const k = classifyBlockSourceKind(b);
      const plain = String(b.html_content || '').replace(/<[^>]+>/g, '').replace(/\s+/g, '');
      const w = Math.max(plain.length, 1);
      chars[k] += w;
      counts[k] += 1;
      totalChars += w;
    }
    const pct = (k) => (totalChars > 0 ? Math.round((chars[k] / totalChars) * 100) : 0);
    return { chars, counts, totalChars, pct };
  }

  function toggleSourceLens() {
    STATE.sourceLensEnabled = !STATE.sourceLensEnabled;
    if (!STATE.sourceLensEnabled) STATE.sourceLensFilter = 'all';
    renderLensBar();
    renderEditor();
    toast(STATE.sourceLensEnabled ? '已开启四色来源着色视图（黄原件 / 绿标准 / 灰复用 / 蓝 AI）' : '已关闭四色来源着色视图');
  }

  function setSourceLensFilter(kind) {
    const next = String(kind || 'all');
    STATE.sourceLensFilter = STATE.sourceLensFilter === next && next !== 'all' ? 'all' : next;
    if (STATE.sourceLensFilter !== 'all') STATE.sourceLensEnabled = true;
    renderLensBar();
    renderEditor();
  }

  async function openReusableModulesModal() {
    if (!STATE.projectId) {
      toast('请先选择或创建项目');
      return;
    }
    $('modal-title').textContent = '区域可复用底稿库（北京市朝阳区）';
    $('modal-body').innerHTML = `<div class="loading-card" style="padding:18px;">正在加载区域复用底稿并执行时效巡检...</div>`;
    openModal({ wide: true });
    try {
      const data = await apiFetch(projApi('reusable-modules?region=beijing-chaoyang'));
      STATE.reusableModulesCache = data;
      const mods = Array.isArray(data.modules) ? data.modules : [];
      const staleCnt = Number(data.stale_count || 0);
      const activeCid = (STATE.activeChapter && STATE.activeChapter.id) || 'ch05';
      const rows = mods.map((m) => {
        const isStale = m.freshness === 'stale_warn';
        const statusBadge = isStale
          ? `<span class="pill warn" title="基准日期 ${escAttr(m.effective_date || '')}，已超过 ${escAttr(m.stale_after_days || 365)} 天">需复核 (${escHtml(m.age_days || '')}天)</span>`
          : `<span class="pill ok">现行有效</span>`;
        const insertedBadge = m.already_inserted ? `<span class="pill neutral">已插入</span>` : '';
        const stdTags = (m.standards || []).slice(0, 3).map((s) => `<span class="reuse-std-tag">${escHtml(s)}</span>`).join('');
        return `
          <div class="reuse-mod-card ${isStale ? 'is-stale' : ''}">
            <div class="reuse-mod-head">
              <div class="reuse-mod-title">${escHtml(m.title)}</div>
              <div class="reuse-mod-badges">
                <span class="pill neutral">${escHtml(m.category)}</span>
                <span class="pill neutral">${escHtml(m.chapter_id)}</span>
                ${statusBadge}
                ${insertedBadge}
              </div>
            </div>
            <div class="reuse-mod-meta">基准日期：${escHtml(m.effective_date || '—')} · ${stdTags || '通用模板'}</div>
            <div class="reuse-mod-actions">
              <button type="button" class="btn btn-sm" onclick="insertReusableModule('${escAttr(m.id)}', '${escAttr(m.chapter_id)}')">插入建议章 (${escHtml(m.chapter_id)})</button>
              ${activeCid !== m.chapter_id ? `<button type="button" class="btn btn-sm btn-slate" onclick="insertReusableModule('${escAttr(m.id)}', '${escAttr(activeCid)}')">插入当前章 (${escHtml(activeCid)})</button>` : ''}
            </div>
          </div>`;
      }).join('');
      $('modal-body').innerHTML = `
        <div class="reuse-modal-banner">
          <span>${escHtml(data.description || '通用底稿模块均标记为「灰色 · 区域复用」，严禁直接沿用过期统计年鉴。')}</span>
          <span class="pill ${staleCnt > 0 ? 'warn' : 'ok'}">共 ${mods.length} 项 · ${staleCnt > 0 ? `${staleCnt} 项待时效复核` : '全部现行有效'}</span>
        </div>
        <div class="reuse-mod-list">${rows || '<div class="empty-hint">暂无可用区域底稿</div>'}</div>`;
    } catch (err) {
      $('modal-body').innerHTML = `<div class="empty-hint" style="color:#b91c1c;">加载失败：${escHtml(err.message || err)}</div>`;
    }
  }

  async function insertReusableModule(moduleId, chapterId) {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi(`reusable-modules/${encodeURIComponent(moduleId)}/insert`), {
        method: 'POST',
        body: JSON.stringify({ region_id: 'beijing-chaoyang', chapter_id: chapterId || '' }),
      });
      if (res && res.locked_protected) {
        toast('目标段落已锁定，已生成红绿建议卡（未自动覆写）');
      } else {
        toast(`已将区域复用底稿插入 ${res.chapter_id || chapterId}`);
      }
      STATE.sourceLensEnabled = true;
      closeModal();
      const targetCid = (res && res.chapter_id) || chapterId;
      if (targetCid) await loadChapter(targetCid);
      if (STATE.view !== 'editor') switchView('editor', { skipReload: true });
      $('lens-bar')?.classList.add('open');
      STATE.lensOpen = true;
      $('btn-lens-toggle')?.classList.add('active-toggle');
      renderLensBar();
    } catch (err) {
      toast(`插入失败：${err.message || err}`);
    }
  }

  function renderLensBar() {
    const colorBtn = $('btn-source-lens-color');
    if (colorBtn) colorBtn.classList.toggle('active', Boolean(STATE.sourceLensEnabled));
    const srcWrap = $('source-lens-container');
    const ratioEl = $('source-lens-ratios');
    const stats = computeSourceRatioStats(STATE.blocks || []);
    if (srcWrap) {
      const order = ['input', 'standard', 'reusable', 'ai_reasoned'];
      const pills = [
        `<button type="button" class="lens-pill ${STATE.sourceLensFilter === 'all' ? 'active' : ''}" onclick="setSourceLensFilter('all')">全部 (${(STATE.blocks || []).length})</button>`,
        ...order.map((k) => {
          const m = SOURCE_KIND_META[k];
          const active = STATE.sourceLensFilter === k;
          return `<button type="button" class="lens-pill lens-src-pill sk-btn-${k} ${active ? 'active' : ''}" onclick="setSourceLensFilter('${k}')" title="${escAttr(m.desc)}"><span class="sk-dot sk-dot-${k}"></span>${escHtml(m.short)} ${stats.pct(k)}%</button>`;
        }),
      ];
      srcWrap.innerHTML = pills.join('');
    }
    if (ratioEl) {
      ratioEl.textContent = '';
    }

    const container = $('lens-pills-container');
    if (!container) return;
    const adoptedRefs = Object.values(STATE.allRefsMap)
      .filter((r, idx, arr) => arr.findIndex((x) => x.id === r.id) === idx)
      .filter((r) => r.adopted)
      .slice(0, 7);

    const adoptedKeys = new Set();
    const pills = [
      `<button class="lens-pill ${STATE.stdLens === 'all' ? 'active' : ''}" onclick="setStdLens('all')">全部正文</button>`,
      ...adoptedRefs.map((r) => {
        const key = r.id || r.code;
        adoptedKeys.add(key);
        if (r.code) adoptedKeys.add(r.code);
        const label = `${r.code || r.id} ${(r.title || '').slice(0, 8)}`;
        const isActive = STATE.stdLens === key || (r.code && STATE.stdLens === r.code);
        return `<button class="lens-pill ${isActive ? 'active' : ''}" onclick="setStdLens('${escAttr(key)}')">${escHtml(label)}</button>`;
      }),
    ];
    if (STATE.stdLens !== 'all' && !adoptedKeys.has(STATE.stdLens)) {
      pills.push(`<button class="lens-pill active" onclick="clearStdLens()" title="点击清除当前依据透镜聚焦">${escHtml(STATE.stdLens)} ✕</button>`);
    }
    container.innerHTML = pills.join('');
  }

  function triggerUnifiedRefUpload() {
    const inp = $('unified-ref-file-input');
    if (inp) { inp.value = ''; inp.click(); }
  }

  function handleUnifiedRefFileSelected(input) {
    const file = input && input.files && input.files[0];
    if (!file) return;
    routeUnifiedRefFile(file);
  }

  function routeUnifiedRefFile(file) {
    if (!file) return;
    if (!STATE.projectId) {
      toast('请先选择或创建项目');
      return;
    }
    const name = String(file.name || '');
    if (/\.zip$/i.test(name)) {
      openJsonlImportScopeModal(file);
      return;
    }
    openRefPdfRouteModal(file);
  }

  function openJsonlImportScopeModal(file) {
    if (!file) return;
    STATE.pendingRefUpload = { kind: 'zip', file };
    $('modal-title').textContent = '热导入标准图谱包 (.zip)';
    $('modal-body').innerHTML = `
      <div class="prov-section" style="margin-bottom:11px;">
        <div class="prov-label">
          <span>待导入标准图谱包</span>
          <span class="pill ok">${escHtml(formatBytesShort(file.size))}</span>
        </div>
        <div style="font-size:13px;font-weight:700;color:var(--ink);">${escHtml(file.name)}</div>
        <div style="font-size:11.5px;color:var(--ink-2);margin-top:3px;">将自动校验 标准规范图谱包 条款、公式、附表与关系边，完成后立即展开全景标准知识图谱。</div>
      </div>
      <label class="sg-scope-check">
        <input type="checkbox" id="sg-zip-global-scope" />
        <span><strong>设为同行业全局共享</strong>（勾选后同行业所有新建与既有项目自动生效）</span>
      </label>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-terra" id="btn-confirm-zip-import" onclick="confirmJsonlImportWithScope()">立即热导入图谱包</button>`;
    openModal();
  }

  async function confirmJsonlImportWithScope() {
    const pending = STATE.pendingRefUpload;
    if (!pending || !pending.file) return;
    const isGlobal = Boolean($('sg-zip-global-scope')?.checked);
    const file = pending.file;
    STATE.pendingRefUpload = null;
    closeModal();
    await uploadJsonlPackWithScope(file, isGlobal ? 'global' : 'project');
  }

  function guessStdCodeFromFilename(filename) {
    const base = String(filename || '').replace(/\.[^.]+$/, '');
    const m = base.match(/((?:GB\/T|GB|JGJ\/T|JGJ|DB\d+\/T|DB\d+|CJJ\/T|CJJ|DGJ|DBJ|T\/[A-Z]+)\s*[\dA-Z]+(?:[-—]\d{4})?)/i);
    return m ? m[1].replace(/\s+/g, ' ').toUpperCase() : '';
  }

  function openRefPdfRouteModal(file) {
    if (!file) return;
    const guessedCode = guessStdCodeFromFilename(file.name);
    const defaultMode = guessedCode ? 'build_graph' : 'red_header';
    STATE.pendingRefUpload = { kind: 'doc', file, mode: defaultMode, guessedCode };
    renderRefPdfRouteModal();
    openModal();
  }

  function setRefRouteMode(mode) {
    if (!STATE.pendingRefUpload) return;
    STATE.pendingRefUpload.mode = mode === 'build_graph' ? 'build_graph' : 'red_header';
    renderRefPdfRouteModal();
  }

  function renderRefPdfRouteModal() {
    const pending = STATE.pendingRefUpload;
    if (!pending || !pending.file) return;
    const isGraph = pending.mode === 'build_graph';
    const file = pending.file;

    $('modal-title').textContent = '上传规范 / 政策文件';
    $('modal-body').innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
        <strong style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(file.name)}</strong>
        <span class="pill neutral">${escHtml(formatBytesShort(file.size))}</span>
      </div>
      <div class="sg-route-grid">
        <button type="button" class="sg-route-card ${!isGraph ? 'active' : ''}" id="sg-route-opt-red" onclick="setRefRouteMode('red_header')">
          <div class="sg-route-title">快速作为红头文件入库（~3秒）</div>
          <div class="sg-route-sub">即时抽取正文并赋予本项目最高优先级（L1），适合批复、会议纪要与地方红头政策。</div>
        </button>
        <button type="button" class="sg-route-card ${isGraph ? 'active' : ''}" id="sg-route-opt-graph" onclick="setRefRouteMode('build_graph')">
          <div class="sg-route-title">AI 智能提取强条与公式构建图谱（~20秒）</div>
          <div class="sg-route-sub">自动识别黑体强条、附表与公式生成结构化标准图谱，支持全景可视化与导出 .zip 复用。</div>
        </button>
      </div>
      ${isGraph ? `
        <div style="display:flex;flex-direction:column;gap:8px;">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <label for="sg-build-std-code" style="font-size:11.5px;font-weight:600;color:var(--ink-2);white-space:nowrap;">标准号（可选）：</label>
            <input id="sg-build-std-code" class="winput" style="flex:1;min-width:180px;" placeholder="留空由 AI 自动识别，如 GB 50099-2011 / DB11/T 1832" value="${escAttr(pending.guessedCode || '')}" />
          </div>
          <label class="sg-scope-check">
            <input type="checkbox" id="sg-build-global-scope" />
            <span><strong>设为同行业全局共享</strong>（同行业所有新建与既有项目自动继承该标准图谱）</span>
          </label>
        </div>` : ''}`;

    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn ${isGraph ? 'btn-terra' : 'btn-dark'}" id="btn-confirm-ref-route" onclick="confirmRefPdfRoute()">
        ${isGraph ? '开始 AI 构建标准图谱' : '立即作为红头文件入库'}
      </button>`;
  }

  async function confirmRefPdfRoute() {
    const pending = STATE.pendingRefUpload;
    if (!pending || !pending.file) return;
    const file = pending.file;
    const mode = pending.mode;
    const isGlobal = Boolean($('sg-build-global-scope')?.checked);
    const stdCode = ($('sg-build-std-code')?.value || '').trim();
    STATE.pendingRefUpload = null;
    closeModal();
    if (mode === 'build_graph') {
      await buildStandardGraphFromFile(file, { scope: isGlobal ? 'global' : 'project', standardCode: stdCode });
    } else {
      await uploadPolicyRedHeaderFile(file);
    }
  }

  function triggerJsonlPackUpload() {
    const inp = $('jsonl-pack-input');
    if (inp) { inp.value = ''; inp.click(); }
  }

  async function handleJsonlPackSelected(input) {
    const file = input && input.files && input.files[0];
    if (!file) return;
    openJsonlImportScopeModal(file);
  }

  async function uploadJsonlPackWithScope(file, scope = 'project') {
    if (!file || STATE.isImportingJsonlZip) return;
    STATE.isImportingJsonlZip = true;
    const btn = $('btn-unified-ref-upload');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 热加载图谱包…'; }

    const fd = new FormData();
    fd.append('file', file);
    fd.append('scope', scope === 'global' ? 'global' : 'project');
    try {
      let loadedCode = file.name.replace(/\.zip$/i, '');
      const res = await runUploadWithProgressModal({
        url: projApi('refs/import-jsonl-pack'),
        formData: fd,
        files: [file],
        iconName: 'box',
        title: `热导入标准图谱包（${scope === 'global' ? '全局共享' : '本项目'}）`,
        steps: ['1. 上传传输', '2. 校验图谱压缩包', '3. 构建条款/公式索引', '4. 点亮全景知识图谱'],
        step1Desc: `正在上传图谱包《${file.name}》`,
        step2Desc: '正在解压校验 JSONL 标准条款、公式与附表结构…',
        step3Desc: '正在建立内存高速图谱索引与关联边…',
        step4Desc: '正在刷新规范库并准备展开全景知识图谱…',
        hint: '正在热加载标准知识图谱包，完成后将自动打开全景知识图谱聚焦该标准…',
        afterUpload: async (data) => {
          loadedCode = (data && data.standard_code) || loadedCode;
          STATE.refGraphSelectedCode = loadedCode;
          await Promise.all([
            fetchRefs(),
            fetchRefsGraphPreview({ code: loadedCode, limit: 16 }),
            fetchProvenance(),
          ]);
        },
      });
      const clCnt = (res && res.clauses_count) ?? 0;
      const fmCnt = (res && res.formulas_count) ?? 0;
      const tbCnt = (res && res.tables_count) ?? 0;
      const lat = (res && res.latency_ms !== undefined && res.latency_ms !== null) ? `${res.latency_ms}ms` : '<2ms';
      switchView('refs', { skipReload: true });
      toast(`已热加载 ${loadedCode}（${scope === 'global' ? '全局共享' : '本项目'}）：${clCnt} 条条款 · ${fmCnt} 个公式 · ${tbCnt} 张附表（${lat}）`, 5000);
      openStandardKnowledgeAtlas({ mode: 'topology', focusCode: loadedCode });
    } catch (err) {
      toast(`导入标准图谱包失败：${err.message}`, 4500);
    } finally {
      STATE.isImportingJsonlZip = false;
      if (btn) { btn.disabled = false; btn.textContent = '＋ 上传规范 / 政策'; }
    }
  }

  async function buildStandardGraphFromFile(file, opts = {}) {
    if (!file || STATE.isImportingJsonlZip) return;
    STATE.isImportingJsonlZip = true;
    const scope = opts.scope === 'global' ? 'global' : 'project';
    const btn = $('btn-unified-ref-upload');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> AI 构建图谱…'; }

    const fd = new FormData();
    fd.append('file', file);
    fd.append('scope', scope);
    if (opts.standardCode) fd.append('standard_code', opts.standardCode);
    if (opts.title) fd.append('title', opts.title);
    else fd.append('title', file.name.replace(/\.[^.]+$/, ''));

    try {
      let builtCode = opts.standardCode || file.name.replace(/\.[^.]+$/, '');
      const res = await runUploadWithProgressModal({
        url: projApi('refs/build-graph'),
        formData: fd,
        files: [file],
        iconName: 'sparkle',
        title: `AI 构建结构化标准图谱（${scope === 'global' ? '全局共享' : '本项目'}）`,
        steps: ['1. 上传规范文件', '2. 扫描检测与原文提取', '3. AI 提取强条/公式/附表', '4. 热加载并点亮图谱'],
        step1Desc: `正在上传规范原文《${file.name}》`,
        step2Desc: '正在提取忠实原文、页码与扫描件检测（零幻觉防伪造）…',
        step3Desc: 'DeepSeek 正在提取强制条文、定量公式、附表与章节关系边…',
        step4Desc: '正在热加载至内存图谱引擎并打开全景视图…',
        hint: '正在由 AI 自动提取强条、公式与附表构建标准知识图谱（约 15–30 秒），完成后将自动打开全景图谱…',
        afterUpload: async (data) => {
          builtCode = (data && data.standard_code) || builtCode;
          STATE.refGraphSelectedCode = builtCode;
          await Promise.all([
            fetchRefs(),
            fetchRefsGraphPreview({ code: builtCode, limit: 16 }),
            fetchProvenance(),
          ]);
        },
      });
      const clCnt = (res && res.clauses_count) ?? 0;
      const fmCnt = (res && res.formulas_count) ?? 0;
      const tbCnt = (res && res.tables_count) ?? 0;
      switchView('refs', { skipReload: true });
      toast(`已成功构建标准图谱 ${builtCode}：${clCnt} 条条款 · ${fmCnt} 个公式 · ${tbCnt} 张附表`, 5200);
      openStandardKnowledgeAtlas({ mode: 'topology', focusCode: builtCode });
    } catch (err) {
      toast(`AI 构建图谱失败：${err.message}`, 5000);
    } finally {
      STATE.isImportingJsonlZip = false;
      if (btn) { btn.disabled = false; btn.textContent = '＋ 上传规范 / 政策'; }
    }
  }

  function triggerPolicyFileUpload() {
    const inp = $('policy-file-input');
    if (inp) { inp.value = ''; inp.click(); }
  }

  async function handlePolicyFileSelected(input) {
    const file = input && input.files && input.files[0];
    if (!file) return;
    await uploadPolicyRedHeaderFile(file);
  }

  async function uploadPolicyRedHeaderFile(file) {
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    fd.append('title', file.name.replace(/\.[^.]+$/, ''));
    fd.append('publisher', '用户上传红头文件');
    try {
      const res = await runUploadWithProgressModal({
        url: projApi('refs/upload'),
        formData: fd,
        files: [file],
        iconName: 'file',
        title: '上传并解析红头文件',
        steps: ['1. 上传传输', '2. 文档解析与扫描检测', '3. 抽取条文与设最高优', '4. 同步刷新依据库'],
        step1Desc: `正在上传红头文件《${file.name}》`,
        step2Desc: '正在提取红头文件正文、文号与扫描件检测…',
        step3Desc: '正在建立本项目最高优先级政策依据索引…',
        step4Desc: '正在刷新规范与政策列表…',
        hint: '正在解析红头文件并赋予本项目最高优先级，完成后将自动刷新依据库，请稍候勿切换页面…',
        afterUpload: async (data) => {
          if (data && data.ref) indexRefs([data.ref]);
          STATE.refCat = 'all';
          document.querySelectorAll('#ref-cat-bar .btn').forEach((b) => b.classList.toggle('active-toggle', b.dataset.refcat === 'all'));
          await fetchRefs();
        },
      });
      if (res && res.is_scanned_pdf) {
        notifyScannedPdfIfNeeded(res, file.name);
      } else {
        toast(`已上传红头文件《${file.name}》并赋予本项目最高优先级`);
      }
    } catch (err) {
      toast(`上传红头文件失败：${err.message}`, 3500);
    }
  }

  async function openStandardKnowledgeAtlas(opts = {}) {
    if (!window.StandardGraphAtlas) {
      toast('标准知识图谱模块未加载');
      return;
    }
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    const mode = opts.mode || (opts.focusCode ? 'topology' : 'constellation');
    const focusCode = opts.focusCode || '';
    const focusClauseNo = opts.focusClauseNo || '';

    let graphData = STATE.refGraphData;
    const params = new URLSearchParams();
    if (focusCode) params.set('code', focusCode);
    if (focusClauseNo) params.set('clause', focusClauseNo);
    params.set('limit', '18');

    try {
      const fresh = await apiFetch(projApi(`refs/graph?${params.toString()}`));
      if (fresh) {
        graphData = fresh;
        STATE.refGraphData = fresh;
        renderRefsPacksBar();
      }
    } catch (_) {}

    if (!STATE.refPrecedence) {
      await fetchRefPrecedence().catch(() => {});
    }

    window.StandardGraphAtlas.open({
      mode,
      focusCode,
      focusClauseNo,
      graphData: graphData || {},
      ctx: {
        project: STATE.project,
        vitals: STATE.vitals,
        chapters: STATE.chapters,
        precedence: STATE.refPrecedence,
        slots: STATE.slots,
        slotMap: STATE.slotMap,
      },
      callbacks: {
        onFetchStandardGraph: async (code, clause) => {
          const p = new URLSearchParams();
          if (code) p.set('code', code);
          if (clause) p.set('clause', clause);
          p.set('limit', '18');
          return apiFetch(projApi(`refs/graph?${p.toString()}`));
        },
        onInsertCitation: (code, clNo, excerpt) => {
          insertClauseCitationToChapter(code, clNo, excerpt);
        },
        onJumpChapter: (chId) => {
          loadChapter(chId);
        },
        onExportPack: (slug, code) => {
          exportJsonlPackZip(slug, code);
        },
      },
    });
  }

  async function triggerWebPolicySearch() {
    if (STATE.isWebSearching) return;
    if (effectiveSecurityMode() === 'air_gapped') {
      toast('当前为涉密纯内网模式，已物理禁用外网检索，仅使用本地三源标准包', 3800);
      return;
    }
    STATE.isWebSearching = true;
    const btn = $('btn-web-search');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Web 检索中...'; }
    const q = ($('ref-search')?.value || '').trim();
    try {
      const res = await apiFetch(projApi('refs/web-search'), {
        method: 'POST',
        body: { query: q || undefined },
      });
      const added = (res && (res.refs || res.results)) || [];
      indexRefs(added);
      STATE.webSearchBanner = {
        query: (res && (res.sanitized_query || res.query)) || q || '项目画像政策检索',
        count: added.length,
        strippedCount: Number((res && res.stripped_count) || 0),
      };
      STATE.refCat = 'web';
      document.querySelectorAll('#ref-cat-bar .btn').forEach((b) => b.classList.toggle('active-toggle', b.dataset.refcat === 'web'));
      await Promise.all([fetchRefs(), fetchProvenance(), fetchSecurityMode()]);
      toast(`联网政策检索命中 ${added.length} 条政策/规范`);
    } catch (err) {
      if (err && err.payload && err.payload.code === 'AIR_GAPPED_BLOCKED') {
        STATE.securityMode = 'air_gapped';
        syncSecurityModeUi();
        toast('涉密内网模式已拦截外网请求，请使用本地三源标准库', 4000);
      } else {
        toast(`Web 政策检索失败：${err.message}`, 3500);
      }
    } finally {
      STATE.isWebSearching = false;
      syncSecurityModeUi();
    }
  }

  async function toggleAdoptRef(refId, adoptVal) {
    try {
      const res = await apiFetch(projApi(`refs/${encodeURIComponent(refId)}/adopt`), {
        method: 'POST',
        body: { adopted: adoptVal },
      });
      if (res && res.ref) {
        indexRefs([res.ref]);
        const idx = STATE.refs.findIndex((r) => r.id === res.ref.id);
        if (idx >= 0) STATE.refs[idx] = res.ref;
      }
      if (res && res.recalc) {
        applySlotsPayload(res.recalc);
        renderVitals();
        renderParamsTable();
        fetchStandardTables();
      }
      renderRefsPrecedenceBar();
      renderRefsGraphPreview();
      renderRefsList();
      renderLensBar();
      fetchProvenance();
      fetchSchemes();
      if (STATE.inspectedItem && STATE.inspectedItem.type === 'ref' && STATE.inspectedItem.id === refId) {
        inspectRef(refId);
      }
      toast(adoptVal ? '✓ 已采纳进本项目依据并同步重算关联政策口径' : '已取消采纳');
    } catch (err) {
      toast(`采纳操作失败：${err.message}`, 3500);
    }
  }

  async function insertRefIntoCurrentChapter(refId) {
    const r = STATE.allRefsMap[refId];
    if (!r) { toast('未找到该依据'); return; }
    const pillHtml = `<span class="cite-pill" data-ref-id="${escAttr(r.id)}" contenteditable="false">${escHtml(r.code || r.title)}</span>`;
    const firstClause = Array.isArray(r.clauses) && r.clauses[0] ? r.clauses[0] : null;
    const snippet = firstClause ? firstClause.text : (r.summary || r.title);

    const targetBlock = STATE.blocks.find((b) => b.id === STATE.activeBlockId) || STATE.blocks[0];
    try {
      if (targetBlock && targetBlock.locked) {
        const refLabel = r.code || r.title || '规范依据';
        const sugRes = await apiFetch(projApi(`blocks/${encodeURIComponent(targetBlock.id)}/suggest-citation`), {
          method: 'POST',
          body: {
            ref_id: r.id || '',
            label: refLabel,
            clause_id: (firstClause && (firstClause.clause_no || firstClause.id)) || '',
            citation_html: pillHtml,
            snippet,
          },
        });
        STATE.revisionMode = true;
        $('btn-rev-mode')?.classList.add('active');
        const destCh = (sugRes && sugRes.chapter_id) || STATE.activeChapterId;
        await loadChapter(destCh, { skipViewSwitch: true });
        await jumpToPatchCard(destCh, (sugRes && sugRes.block_id) || targetBlock.id);
        toast((sugRes && sugRes.message) || `当前段落已人工锁定，已为「${refLabel}」生成段顶修订建议卡`, 4200);
        return;
      }
      if (
        targetBlock &&
        !targetBlock.is_collapsed &&
        !targetBlock.locked &&
        isPlateModeEnabled() &&
        window.PlateBlockBridge &&
        typeof window.PlateBlockBridge.exec === 'function'
      ) {
        const ok = window.PlateBlockBridge.exec(targetBlock.id, 'insertCitePill', {
          refId: r.id || '',
          refCode: r.code || '',
          clauseNo: '',
          label: r.code || r.title || '规范依据',
        });
        if (ok) {
          switchView('editor', { skipReload: true });
          toast(`已将「${r.code || r.title}」引用芯片插入当前段落（支持 ⌘Z 撤销）`);
          return;
        }
      }
      if (targetBlock) {
        const nextHtml = `${targetBlock.html_content || ''}<p>【引用依据】${escHtml(snippet)} ${pillHtml}</p>`;
        const nextRefs = Array.from(new Set([...(targetBlock.ref_ids || []), r.id]));
        const patchBody = {
          html_content: nextHtml,
          ref_ids: nextRefs,
          locked: Boolean(targetBlock.locked),
        };
        if (targetBlock.is_collapsed) patchBody.is_collapsed = false;
        if (typeof targetBlock.version === 'number') patchBody.base_version = targetBlock.version;
        const res = await apiFetch(projApi(`blocks/${encodeURIComponent(targetBlock.id)}`), {
          method: 'PATCH',
          body: patchBody,
        });
        if (res && res.block) {
          replaceLocalBlock(res.block);
          STATE.dirtySnapshots[res.block.id] = res.block.html_content || '';
        }
      } else if (STATE.activeChapterId) {
        await apiFetch(projApi(`chapters/${encodeURIComponent(STATE.activeChapterId)}/blocks`), {
          method: 'POST',
          body: {
            title: `引用依据 · ${r.code || r.title}`,
            html_content: `<p>${escHtml(snippet)} ${pillHtml}</p>`,
            stage: 'ready',
            ref_ids: [r.id],
          },
        });
        await loadChapter(STATE.activeChapterId, { skipViewSwitch: true });
      }
      switchView('editor', { skipReload: true });
      renderEditor();
      fetchProvenance();
      toast(`已将「${r.code || r.title}」引文插入当前章节`);
    } catch (err) {
      toast(`插入引文失败：${err.message}`, 3500);
    }
  }

  /* ==================== CENTER VIEW 4: WAVES PROGRESS BOARD ==================== */

  function renderProgressView() {
    const grid = $('progress-grid');
    if (!grid) return;

    const job = STATE.waveJob;
    const jobChMap = {};
    if (job && Array.isArray(job.chapters)) {
      job.chapters.forEach((jc) => { jobChMap[jc.chapter_id] = jc; });
    }

    const waveDefs = [
      { wave: 1, title: '第一波次 · 基础方案', desc: '第 2–5 章：需求产出、选址保障、建筑/结构/机电方案' },
      { wave: 2, title: '第二波次 · 评估测算', desc: '第 6–9 章：运营方案、投融资财务、节能环保与风险' },
      { wave: 3, title: '第三波次 · 总纲收口', desc: '第 1、10 章：全篇口径汇总、主要指标表与研究结论' },
    ];

    grid.innerHTML = waveDefs.map((wd) => {
      const chs = STATE.chapters.filter((c) => Number(c.wave || 1) === wd.wave);
      const allDone = chs.length > 0 && chs.every((c) => {
        const jc = jobChMap[c.id];
        return (jc && (jc.status === 'done' || jc.status === 'completed')) || (!jc && (c.pending_blocks || 0) === 0 && (c.ready_blocks || 0) > 0);
      });
      const anyRunning = chs.some((c) => jobChMap[c.id] && jobChMap[c.id].status === 'running');
      const wavePill = anyRunning
        ? '<span class="pill warn"><span class="spinner"></span> 生成中</span>'
        : (allDone ? '<span class="pill green">已完成</span>' : '<span class="pill neutral">待完成</span>');

      return `
        <div class="wave-col">
          <div class="wave-col-head">
            <div>
              <strong>${wd.title}</strong>
              <div style="font-size:11.5px;color:var(--ink-3);margin-top:2px;">${wd.desc}</div>
            </div>
            ${wavePill}
          </div>
          ${chs.map((c) => {
            const jc = jobChMap[c.id] || {};
            const st = jc.status || ((c.pending_blocks || 0) > 0 ? 'pending' : ((c.ready_blocks || 0) > 0 ? 'ready' : 'idle'));
            const stMap = {
              done: ['green', '已完成'],
              completed: ['green', '已完成'],
              ready: ['ok', '已成稿'],
              running: ['warn', '生成中...'],
              queued: ['neutral', '排队中'],
              failed: ['err', '失败'],
              pending: ['warn', `${c.pending_blocks || 0} 处待处理`],
              idle: ['neutral', '未生成'],
            };
            const [sCls, sTxt] = stMap[st] || ['neutral', st];
            const badge = formatModelBadge(jc.model);
            const modelName = badge.label;
            const modelCls = badge.cls;

            return `
              <div class="wave-ch-card">
                <div class="wave-ch-top">
                  <strong style="font-size:12.5px;cursor:pointer;" onclick="loadChapter('${escAttr(c.id)}')">${escHtml(c.num)}. ${escHtml(c.title)}</strong>
                  <span class="pill ${sCls}">${sTxt}</span>
                </div>
                <div class="wave-ch-meta">
                  <span class="pill ${modelCls}">${modelName}</span>
                  ${jc.lint_pass === true ? '<span class="pill green">V1–V11 通过</span>' : (jc.lint_pass === false ? '<span class="pill warn">V1–V11 有提示</span>' : '')}
                  ${jc.heal_rounds ? `<span>自愈 ${jc.heal_rounds} 轮</span>` : ''}
                  ${jc.elapsed_s ? `<span>${jc.elapsed_s}s</span>` : ''}
                  <button class="btn btn-xs" id="btn-wave-ch-${escAttr(c.id)}" style="margin-left:auto;" onclick="runSingleChapterFromProgress('${escAttr(c.id)}')">单章生成/重跑</button>
                </div>
                ${jc.error ? `<div style="font-size:11.5px;color:var(--err-ink);">${escHtml(jc.error)}</div>` : ''}
              </div>`;
          }).join('')}
        </div>`;
    }).join('');

    const wfPill = $('wf-pill');
    const wfLog = $('wf-log');
    if (job) {
      const stLabel = {
        running: ['warn', '波次运行中...'],
        queued: ['warn', '排队中'],
        done: ['green', '波次已完成'],
        completed: ['green', '波次已完成'],
        completed_with_errors: ['warn', '部分异常'],
        failed: ['err', '存在异常'],
      }[job.status] || ['neutral', job.status || '空闲'];
      if (wfPill) { wfPill.className = `pill ${stLabel[0]}`; wfPill.textContent = stLabel[1]; }
      if (wfLog) {
        const logs = Array.isArray(job.logs) ? job.logs : [];
        wfLog.textContent = logs.length
          ? logs.map((l) => (typeof l === 'string' ? l : `[${l.time || ''}] ${l.message || JSON.stringify(l)}`)).join('\n')
          : '任务已启动，正在等待章节输出日志...';
      }
    } else {
      if (wfPill) { wfPill.className = 'pill neutral'; wfPill.textContent = '空闲'; }
    }
    syncPreWriteGateButtons();
  }

  async function startAllWaves() {
    ensurePreWriteReady(() => _execStartAllWaves(), { label: '立即启动三波次全篇生成' });
  }

  async function _execStartAllWaves() {
    const btn = $('btn-start-waves');
    const mode = 'full';
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 启动中...'; }
    try {
      const res = await apiFetch(projApi('ai/waves/start'), { method: 'POST', body: { mode } });
      STATE.waveJob = (res && res.job) || null;
      renderProgressView();
      startWavePolling();
      toast('已启动三波次全篇生成（核心专章自动深化）');
    } catch (err) {
      if (isJobAlreadyRunningError(err)) {
        toast('该项目已有全篇生成任务正在运行，已自动接入实时进度', 3600);
        if (STATE.view !== 'progress') switchView('progress');
        await fetchWaveStatus(true);
        startWavePolling();
      } else {
        toast(`启动波次生成失败：${err.message}`, 3500);
      }
    } finally {
      if (btn) { btn.disabled = false; syncPreWriteGateButtons(); }
    }
  }

  async function runSingleChapterFromProgress(chapterId) {
    ensurePreWriteReady(() => _execRunSingleChapterFromProgress(chapterId), { label: `立即生成第 ${chapterId} 章` });
  }

  async function _execRunSingleChapterFromProgress(chapterId) {
    const btn = $(`btn-wave-ch-${chapterId}`);
    if (btn && btn.disabled) return;
    const mode = 'full';
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 生成中…'; }
    toast(`正在触发第 ${chapterId} 章单章生成...`, 4000);
    try {
      const res = await apiFetch(projApi('ai/write-chapter'), {
        method: 'POST',
        body: { chapter_id: chapterId, mode },
      });
      await Promise.all([
        refreshChaptersSummary(),
        fetchWaveStatus(false),
        runLintScan({ silent: true }),
        fetchProvenance(),
        fetchQualityMetrics(false),
      ]);
      if (chapterId === STATE.activeChapterId) {
        await loadChapter(chapterId, { skipViewSwitch: true });
      }
      const preservedCnt = res.locked_preserved_count
        ?? (Array.isArray(res.preserved_locked_blocks) ? res.preserved_locked_blocks.length : 0);
      if (res && (res.llm_error || res.model === 'deterministic')) {
        toast(`章节 ${chapterId} AI 模型异常（${res.llm_error || '降级响应'}），已保留原有正文`, 5000);
      } else if (preservedCnt > 0) {
        toast(`章节 ${chapterId} AI 写作完成 · 已保护 ${preservedCnt} 个人工锁定段（仅重写未锁定段）`, 4600);
      } else {
        toast(`章节 ${chapterId} AI 写作完成（模型：${res.model || getFastModelName()}）`);
      }
    } catch (err) {
      toast(`单章生成失败：${err.message}`, 3500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '单章生成/重跑'; }
    }
  }

  async function fetchWaveStatus(showToast = false) {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('ai/waves/status'));
      const prevStatus = STATE.waveJob ? STATE.waveJob.status : null;
      STATE.waveJob = (res && res.job) || null;
      renderProgressView();
      if (STATE.waveJob && (STATE.waveJob.status === 'running' || STATE.waveJob.status === 'queued')) {
        startWavePolling();
      } else {
        stopWavePolling();
        if (prevStatus === 'running') {
          await Promise.all([
            refreshChaptersSummary(),
            loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
            runLintScan({ silent: true }),
            fetchProvenance(),
            fetchQualityMetrics(false),
          ]);
          toast('三波次全篇生成已完成！');
        }
      }
      if (showToast) toast('已刷新生成进度');
    } catch (_) {}
  }

  function startWavePolling() {
    if (STATE.wavePollTimer) return;
    STATE.wavePollTimer = setInterval(() => fetchWaveStatus(false), 2500);
  }

  function stopWavePolling() {
    if (STATE.wavePollTimer) {
      clearInterval(STATE.wavePollTimer);
      STATE.wavePollTimer = null;
    }
  }

  /* ----- PRECEDENT VAULT (PAGEINDEX) CONTROL BAR ----- */

  async function fetchPrecedentBar() {
    if (!STATE.projectId) return;
    const [listRes, bindRes] = await Promise.allSettled([
      apiFetch('api/precedents'),
      apiFetch(projApi('precedent-binding')),
    ]);
    const rawList = listRes.status === 'fulfilled' ? listRes.value : null;
    const items = Array.isArray(rawList)
      ? rawList
      : (rawList && Array.isArray(rawList.cases)
        ? rawList.cases
        : (rawList && Array.isArray(rawList.precedents)
          ? rawList.precedents
          : (rawList && Array.isArray(rawList.items) ? rawList.items : [])));
    STATE.precedentsList = items;
    const rawBind = bindRes.status === 'fulfilled' ? bindRes.value : null;
    STATE.precedentBinding = (rawBind && (rawBind.binding || rawBind)) || null;
    renderPrecedentBar();
  }

  function renderPrecedentBar() {
    const sel = $('precedent-select');
    const pill = $('precedent-status-pill');
    if (!sel) return;
    const items = Array.isArray(STATE.precedentsList) ? STATE.precedentsList : [];
    const bind = STATE.precedentBinding || {};
    const boundIds = Array.isArray(bind.precedent_case_ids) ? bind.precedent_case_ids : [];
    const autoIds = Array.isArray(bind.auto_selected_case_ids) ? bind.auto_selected_case_ids : [];
    const boundId = String(bind.precedent_id || bind.selected_id || bind.id || boundIds[0] || '').trim();
    const matchedObj = items.find((p) => String(p.case_id || p.id || '') === (autoIds[0] || boundId));
    const matchedTitle = String(bind.matched_title || bind.title || bind.precedent_title || (matchedObj && (matchedObj.title || matchedObj.case_id)) || '').trim();
    const isManual = Boolean(boundId && bind.mode !== 'auto' && bind.precedent_auto_pair !== true);

    const opts = [`<option value="auto" ${!isManual ? 'selected' : ''}>自动匹配${matchedTitle ? ` · ${escHtml(matchedTitle)}` : '（按行业与模式）'}</option>`];
    items.forEach((p) => {
      const pid = String(p.case_id || p.id || p.precedent_id || '').trim();
      if (!pid) return;
      const ptitle = String(p.title || p.name || p.filename || pid).trim();
      const tag = p.build_nature ? ` [${p.build_nature}]` : (p.pack_id ? ` [${p.pack_id}]` : '');
      opts.push(`<option value="${escAttr(pid)}" ${isManual && boundId === pid ? 'selected' : ''}>${escHtml(ptitle + tag)}</option>`);
    });
    sel.innerHTML = opts.join('');

    if (pill) {
      if (isManual) {
        pill.className = 'pill ok';
        pill.textContent = '已手动指定';
      } else if (matchedTitle || items.length > 0) {
        pill.className = 'pill ok';
        pill.textContent = items.length ? `自动匹配 · 库内 ${items.length} 份` : '自动匹配';
      } else {
        pill.className = 'pill neutral';
        pill.textContent = '暂无过会判例';
      }
    }
  }

  async function handlePrecedentBindingChange(val) {
    if (!STATE.projectId) return;
    const isAuto = !val || val === 'auto';
    try {
      const res = await apiFetch(projApi('precedent-binding'), {
        method: 'PUT',
        body: {
          precedent_id: isAuto ? '' : val,
          mode: isAuto ? 'auto' : 'manual',
          precedent_case_ids: isAuto ? [] : [val],
          precedent_auto_pair: isAuto,
        },
      });
      STATE.precedentBinding = (res && (res.binding || res)) || { precedent_id: isAuto ? '' : val, mode: isAuto ? 'auto' : 'manual' };
      renderPrecedentBar();
      toast(isAuto ? '已切换为自动匹配参考判例' : '已更新当前项目的参考判例绑定');
    } catch (_) {
      STATE.precedentBinding = { precedent_id: isAuto ? '' : val, mode: isAuto ? 'auto' : 'manual' };
      renderPrecedentBar();
    }
  }

  function triggerPrecedentDocxUpload() {
    const inp = $('precedent-docx-input');
    if (inp) {
      inp.value = '';
      inp.click();
    }
  }

  async function handlePrecedentDocxSelected(input) {
    const file = input && input.files && input.files[0];
    if (!file) return;
    const btn = $('btn-import-precedent');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 解析建库中...'; }
    try {
      const fd = new FormData();
      fd.append('file', file);
      if (STATE.project && STATE.project.pack_id) fd.append('pack_id', STATE.project.pack_id);
      if (STATE.project && STATE.project.construction_mode) fd.append('construction_mode', STATE.project.construction_mode);
      if (STATE.project && STATE.project.funding_mode) fd.append('funding_mode', STATE.project.funding_mode);
      const res = await fetch(apiUrl('api/precedents/import-docx'), { method: 'POST', body: fd });
      if (!res.ok) {
        if (res.status === 404) {
          toast('判例库接口暂未就绪，稍后重试', 3000);
          return;
        }
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || errData.error || `HTTP ${res.status}`);
      }
      toast(`已导入过会终稿判例：${file.name}`, 3200);
      await fetchPrecedentBar();
    } catch (err) {
      toast(`导入参考判例失败：${err.message}`, 3500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '导入过会终稿 (.docx)'; }
    }
  }

  /* ==================== RIGHT RAIL: 4 TABS ==================== */

  function switchRightTab(tab) {
    STATE.rightTab = tab;
    $('body-grid')?.classList.remove('right-collapsed');
    ['assistant', 'inspector', 'audit', 'blind'].forEach((k) => {
      $(`rpane-${k}`)?.classList.toggle('active', k === tab);
      $(`rtab-btn-${k}`)?.classList.toggle('active', k === tab);
    });
    if (tab === 'audit') {
      fetchQualityMetrics(false);
    }
    if (tab === 'inspector') {
      if (!STATE.provenance) {
        fetchProvenance().then(() => {
          if (!STATE.provActiveCat) switchProvenanceTab('fact', { skipTabSwitch: true });
        });
      } else {
        updateProvenanceCounts();
        if (!STATE.provActiveCat) switchProvenanceTab('fact', { skipTabSwitch: true });
      }
    }
  }

  function updateContextPill() {
    const label = $('ctx-label');
    if (!label) return;
    const ch = STATE.activeChapter;
    const blk = STATE.blocks.find((b) => b.id === STATE.activeBlockId);
    const chTxt = ch ? `第${ch.num}章 ${ch.title}` : '项目总览';
    const blkTxt = blk && blk.title ? ` · ${blk.title}` : '';
    label.textContent = `${chTxt}${blkTxt}`;
  }

  function showContextSummary() {
    const pname = STATE.project ? STATE.project.name : '';
    toast(`当前挂载：${pname} · ${STATE.chapters.length} 章 · ${STATE.files.length} 份文件 · ${Object.keys(STATE.slotMap).length} 项参数`);
  }

  /* ----- RIGHT TAB 1: AI COPILOT (REAL SSE STREAMING) ----- */

  function setChatStreamingUi(streaming) {
    const sendBtn = $('btn-chat-send');
    const stopBtn = $('btn-chat-stop');
    if (sendBtn) sendBtn.style.display = streaming ? 'none' : 'grid';
    if (stopBtn) stopBtn.style.display = streaming ? 'inline-flex' : 'none';
  }

  function stopChatStream() {
    if (STATE.chatAbortController) {
      try { STATE.chatAbortController.abort(); } catch (_) {}
    }
  }

  function renderCitationsRow(citations) {
    if (!Array.isArray(citations) || !citations.length) return '';
    return `
      <div class="ai-citations-row">
        <span style="font-size:11.5px;color:var(--ink-3);">引用依据：</span>
        ${citations.map((c) => {
          if (typeof c === 'string') {
            return `<span class="cite-pill" onclick="inspectRef('${escJsArg(c)}')">${escHtml(c)}</span>`;
          }
          if (c && c.slot_key) {
            return `<span class="slot-chip" style="font-size:11.5px;padding:0 6px;" onclick="inspectSlot('${escJsArg(c.slot_key)}')">${escHtml(c.label || resolveFriendlySlotLabel(c.slot_key))}</span>`;
          }
          const refKey = (c && (c.ref_id || c.id || c.code || c.title)) || '';
          const label = (c && (c.code || c.label || c.title || c.ref_id)) || '';
          if (!label) return '';
          return `<span class="cite-pill" onclick="inspectRef('${escJsArg(refKey || label)}')">${escHtml(label)}</span>`;
        }).join('')}
      </div>`;
  }

  function renderCopilotQuickChips() {
    const box = $('copilot-quick-chips');
    const packId = String((STATE.project && STATE.project.pack_id) || 'edu-school');
    const isHosp = packId.includes('hospital') || packId.includes('med');
    const isPark = packId.includes('industrial') || packId.includes('park');
    const isResearch = packId.includes('research') || packId.includes('lab');
    const refSearchEl = $('ref-search');
    if (refSearchEl) {
      refSearchEl.placeholder = isPark
        ? '本地规范检索：输入标准号、条款号或关键词（如 专项债、DSCR、7%行政用地红线、GB 55037、工业厂房）...'
        : (isHosp
          ? '本地规范检索：输入标准号、条款号或关键词（如 GB 51039、建标 110-2021、洁净手术部、床均面积、抗震乙类）...'
          : (isResearch
            ? '本地规范检索：输入标准号、条款号或关键词（如 建标191-2018、科研用房、高校重点实验室、生物安全、绿建三星）...'
            : '本地规范检索：输入标准号、条款号或关键词（如 GB 50099、绿建三星、1309号、人防9%、抗震744号）...'));
    }
    if (!box) return;
    const domainChip = isPark
      ? { cmd: '/查依据 专项债 DSCR 7%', label: '/查依据 专项债/7%红线' }
      : (isHosp
        ? { cmd: '/查依据 GB 51039 床均', label: '/查依据 医院强条' }
        : (isResearch
          ? { cmd: '/查依据 建标191-2018 科研用房', label: '/查依据 高校科研指标' }
          : { cmd: '/查依据 地源热泵 30% 补助', label: '/查依据 新能源补助' }));
    box.innerHTML = `
      <button class="qchip" onclick="runSlashFromUi('/比差异')">/比差异</button>
      <button class="qchip" onclick="runSlashFromUi('/审校')">/审校 V1-V11</button>
      <button class="qchip" onclick="runSlashFromUi('${escJsArg(domainChip.cmd)}')">${escHtml(domainChip.label)}</button>
      <button class="qchip" onclick="runSlashFromUi('/重算')">/重算</button>`;
  }

  async function applyCopilotSuggestionFromChat(msgIdx, opts = {}) {
    const msg = STATE.chatMessages[msgIdx];
    if (!msg || !String(msg.content || '').trim()) {
      toast('未找到可转为修订建议的 AI 回答内容');
      return;
    }
    const targetBlockId = opts.blockId || STATE.activeBlockId || (STATE.blocks[0] && STATE.blocks[0].id) || '';
    const targetChapterId = opts.chapterId || STATE.activeChapterId || '';
    if (!targetBlockId) {
      toast('请先在正文中点击选择一个目标段落，再生成段顶修订建议卡', 3600);
      return;
    }
    const btn = opts.btnEl || null;
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> 生成建议卡中…';
    }
    try {
      const payload = {
        block_id: targetBlockId,
        chapter_id: targetChapterId,
        draft_text: String(msg.content || ''),
      };
      if (msg.id) payload.message_id = msg.id;
      const res = await apiFetch(projApi('ai/chat/apply-suggestion'), {
        method: 'POST',
        body: payload,
      });
      STATE.revisionMode = true;
      $('btn-rev-mode')?.classList.add('active');
      const destCh = (res && res.chapter_id) || targetChapterId || STATE.activeChapterId;
      const destBlk = (res && res.block_id) || targetBlockId;
      await loadChapter(destCh, { skipViewSwitch: true });
      await jumpToPatchCard(destCh, destBlk);
      if (btn) btn.innerHTML = '✓ 已生成建议卡';
      toast((res && res.message) || '✓ 已在段顶生成修订建议卡，请审阅后点「接受」写入正文', 4200);
    } catch (err) {
      if (btn) btn.innerHTML = origHtml || '＋ 转为段顶修订建议卡';
      toast(`转为段顶修订建议卡失败：${err.message}`, 4000);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function executeCopilotAction(msgIdx, actIdx, btnEl = null) {
    const msg = STATE.chatMessages[msgIdx];
    const rawActions = (msg && msg.meta && Array.isArray(msg.meta.actions)) ? msg.meta.actions : [];
    const filtered = rawActions.filter((act) => {
      if (typeof act === 'string') return Boolean(act.trim());
      return Boolean(act && typeof act === 'object' && String(act.label || '').trim());
    });
    const act = filtered[actIdx];
    if (!act) return;
    if (typeof act === 'string') {
      const s = act.trim();
      if (s.startsWith('/')) runSlashFromUi(s);
      else sendQuick(s);
      return;
    }
    const typ = String(act.type || '').trim();
    const cmd = String(act.cmd || '').trim();
    const arg = String(act.arg || '').trim();
    const lbl = String(act.label || '').trim();
    if (typ === 'apply_copilot_suggestion') {
      applyCopilotSuggestionFromChat(msgIdx, {
        blockId: act.block_id || '',
        chapterId: act.chapter_id || '',
        btnEl,
      });
      return;
    }
    if (typ === 'refresh_block') {
      STATE.revisionMode = true;
      $('btn-rev-mode')?.classList.add('active');
      const destCh = act.chapter_id || STATE.activeChapterId;
      const destBlk = act.block_id || STATE.activeBlockId;
      loadChapter(destCh, { skipViewSwitch: true }).then(() => jumpToPatchCard(destCh, destBlk));
      return;
    }
    if (typ === 'refresh_chapter') {
      const destCh = act.chapter_id || STATE.activeChapterId;
      Promise.all([
        refreshChaptersSummary(),
        loadChapter(destCh, { skipViewSwitch: true }),
      ]);
      return;
    }
    if (typ === 'refresh_all') {
      triggerRecalc();
      return;
    }
    if (typ === 'open_tab') {
      const tab = String(act.tab || '').trim();
      if (tab === 'refs' || tab === 'params' || tab === 'progress' || tab === 'editor') {
        switchView(tab);
      } else {
        switchRightTab(tab || 'audit');
        if (act.section === 'interfaces') {
          setTimeout(() => $('audit-interfaces-card')?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 80);
        }
      }
      return;
    }
    if (typ === 'open_export') {
      if (act.kind === 'data-request') openDataRequestModal();
      else openExportModal();
      return;
    }
    if (typ === 'open_diff_modal' || typ === 'open_diff') {
      openNextPendingDiff();
      return;
    }
    if (typ === 'open_slot_picker') {
      openSlotPickerPopover();
      return;
    }
    if (typ === 'insert_html' && (act.slot_key || act.html)) {
      insertSlotChipIntoActiveBlock(act.slot_key || '', act.html || '');
      return;
    }
    if (typ === 'open_view' || typ === 'switch_view') {
      switchView(act.view || 'params');
      return;
    }
    if (typ === 'open_audit') {
      switchRightTab('audit');
      return;
    }
    if (typ === 'open_data_request') {
      openDataRequestModal();
      return;
    }
    if (typ === 'jump_block' && (act.chapter_id || act.block_id)) {
      jumpToBlock(act.chapter_id || '', act.block_id || '');
      return;
    }
    if (typ === 'focus_blank') {
      jumpToNextPending();
      return;
    }
    if ((typ === 'focus_slot' || typ === 'inspect_slot') && act.slot_key) {
      inspectSlot(act.slot_key);
      return;
    }
    if (typ === 'inspect_ref' && (act.ref_id || act.code)) {
      inspectRef(act.ref_id || act.code);
      return;
    }
    if (cmd.startsWith('/')) {
      const fullCmd = arg
        ? `${cmd} ${arg}`
        : ((cmd === '/插参数' && act.slot_key) ? `${cmd} ${act.slot_key}` : cmd);
      runSlashFromUi(fullCmd);
      return;
    }
    if (lbl) sendQuick(lbl);
  }

  function renderChatStream() {
    const stream = $('chat-stream');
    if (!stream) return;
    if (!STATE.chatMessages.length) {
      stream.innerHTML = `
        <div class="ai-msg">
          <div class="ai-msg-head"><span class="ai-star">✦</span><span>1212zz AI 副驾 · 实时流式输出</span></div>
          <div class="ai-body">
            已加载当前项目工程参数、提资文件差异与三源依据库。您可以直接提问体验<strong>实时流式回答</strong>，或输入 <code>/</code> 呼出 <strong>14 条工程快捷命令</strong>（如 <code>/查依据</code>、<code>/扩写</code>、<code>/比差异</code>、<code>/重算</code>、<code>/审校</code>）。
          </div>
        </div>`;
      return;
    }

    stream.innerHTML = STATE.chatMessages.map((m, msgIdx) => {
      if (m.role === 'divider') {
        return `<div class="chat-ch-divider" data-chapter-id="${escAttr(m.chapter_id || '')}"><span>${escHtml(m.label || '已切换章节')}</span></div>`;
      }
      if (m.role === 'user') {
        return `
          <div class="u-msg-wrap">
            <div class="u-avatar">工</div>
            <div class="u-bubble">${escHtml(m.content)}</div>
          </div>`;
      }
      const meta = m.meta || {};
      const modelTag = meta.model ? `<span class="pill neutral" style="font-size:11.5px;">${escHtml(meta.model)}</span>` : '';
      const elapsedTag = meta.elapsed_ms ? `<span style="font-size:11.5px;color:var(--ink-3);">${(Number(meta.elapsed_ms) / 1000).toFixed(1)}s</span>` : '';
      const abortedTag = meta.aborted ? `<span class="pill warn" style="font-size:11.5px;">已停止</span>` : '';
      const thinkingHtml = meta.thinking ? `
        <details class="ai-thinking-box">
          <summary>深度思考过程 · 点击展开</summary>
          <div class="ai-thinking-content">${escHtml(meta.thinking)}</div>
        </details>` : '';
      const citesHtml = renderCitationsRow(meta.citations);
      const actions = (Array.isArray(meta.actions) ? meta.actions : []).filter((act) => {
        if (typeof act === 'string') return Boolean(act.trim());
        return Boolean(act && typeof act === 'object' && String(act.label || '').trim());
      });
      const hasApplyAction = actions.some((act) => act && typeof act === 'object' && act.type === 'apply_copilot_suggestion');
      const rawContentStr = String(m.content || '').trim();
      const prevMsg = msgIdx > 0 ? STATE.chatMessages[msgIdx - 1] : null;
      const isSlashReply = m.model === 'slash'
        || meta.model === 'slash'
        || String(meta.model || m.model || '').toLowerCase().includes('slash')
        || Boolean(prevMsg && prevMsg.role === 'user' && String(prevMsg.content || '').trim().startsWith('/'))
        || /^(已将「|已恢复|已锁定|已解锁|已完成|已定位|已切换|已生成|已精简|已展开)/.test(rawContentStr);
      const canOfferFallbackApply = !hasApplyAction
        && !isSlashReply
        && !meta.aborted
        && rawContentStr.length >= 30
        && !rawContentStr.startsWith('调用 AI 副驾失败');
      const actionBtns = actions.map((act, actIdx) => {
        const lbl = typeof act === 'string' ? act : String(act.label || '').trim();
        const isApply = act && typeof act === 'object' && act.type === 'apply_copilot_suggestion';
        return `<button type="button" class="qchip${isApply ? ' qchip-apply-sug' : ''}" onclick="executeCopilotAction(${msgIdx}, ${actIdx}, this)">${escHtml(lbl)}</button>`;
      });
      if (canOfferFallbackApply) {
        actionBtns.push(`<button type="button" class="qchip qchip-apply-sug" onclick="applyCopilotSuggestionFromChat(${msgIdx}, { btnEl: this })">＋ 转为段顶修订建议卡</button>`);
      }
      const actionsHtml = actionBtns.length ? `
        <div class="quick-chips" style="margin-top:6px;">
          ${actionBtns.join('')}
        </div>` : '';
      return `
        <div class="ai-msg">
          <div class="ai-msg-head"><span class="ai-star">✦</span><span>AI 副驾</span>${modelTag}${elapsedTag}${abortedTag}</div>
          ${thinkingHtml}
          <div class="ai-body">${formatMarkdownLite(m.content)}</div>
          ${citesHtml}
          ${actionsHtml}
        </div>`;
    }).join('');
    stream.scrollTop = stream.scrollHeight;
  }

  function sendQuick(text) {
    const inp = $('chat-input');
    if (inp) inp.value = text;
    switchRightTab('assistant');
    sendChat();
  }

  function handleChatKeydown(ev) {
    const inp = $('chat-input');
    const rawVal = String((inp && inp.value) || '').trimStart();
    // [v1.0.3 P0] When user typed `/cmd arg`, Enter MUST submit the full command + argument, NEVER truncate to picked.cmd!
    const hasSlashArg = rawVal.startsWith('/') && /\s+\S/.test(rawVal);
    if (ev.key === 'Enter' && !ev.shiftKey && hasSlashArg) {
      ev.preventDefault();
      closeSlashMenu();
      sendChat();
      return;
    }
    const sm = $('slash-menu');
    if (sm && sm.classList.contains('open') && STATE.slashFilteredCmds.length) {
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        STATE.slashActiveIdx = (STATE.slashActiveIdx + 1) % STATE.slashFilteredCmds.length;
        updateSlashMenuSelection();
        return;
      }
      if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        STATE.slashActiveIdx = (STATE.slashActiveIdx - 1 + STATE.slashFilteredCmds.length) % STATE.slashFilteredCmds.length;
        updateSlashMenuSelection();
        return;
      }
      if (ev.key === 'Enter' && !ev.shiftKey) {
        ev.preventDefault();
        const picked = STATE.slashFilteredCmds[STATE.slashActiveIdx];
        if (picked) runSlashFromUi(picked.cmd);
        return;
      }
      if (ev.key === 'Escape') {
        ev.preventDefault();
        closeSlashMenu();
        return;
      }
    }
    if (ev.key === 'Enter' && !ev.shiftKey) {
      ev.preventDefault();
      closeSlashMenu();
      sendChat();
    }
  }

  async function fallbackNonStreamChat(text) {
    const res = await apiFetch(projApi('ai/chat'), {
      method: 'POST',
      body: {
        message: text,
        chapter_id: STATE.activeChapterId,
        selected_block_id: STATE.activeBlockId,
      },
    });
    if (Array.isArray(res.messages) && res.messages.length) {
      STATE.chatMessages = res.messages;
      if (Array.isArray(res.actions) && res.actions.length) {
        const last = STATE.chatMessages[STATE.chatMessages.length - 1];
        if (last && last.role === 'assistant') {
          last.meta = { ...(last.meta || {}), model: res.model, actions: res.actions };
        }
      }
    } else {
      STATE.chatMessages.push({
        role: 'assistant',
        content: res.reply || '已完成处理。',
        meta: { model: res.model, actions: res.actions || [] },
      });
    }
    renderChatStream();
    if (res.slash_result) handleSlashBackendEffect(res.slash_result);
  }

  async function sendChat() {
    const inp = $('chat-input');
    const text = (inp ? inp.value : '').trim();
    if (!text || STATE.isSendingChat) return;

    // Intercept leading `/` command for instant hybrid UI + backend slash execution
    if (text.startsWith('/')) {
      const parts = text.split(/\s+/);
      const cmd = parts[0];
      const arg = parts.slice(1).join(' ');
      inp.value = '';
      await runSlashCommand(cmd, arg);
      return;
    }

    STATE.isSendingChat = true;
    inp.value = '';
    STATE.chatMessages.push({ role: 'user', content: text });
    renderChatStream();

    const ctrl = new AbortController();
    STATE.chatAbortController = ctrl;
    setChatStreamingUi(true);

    const stream = $('chat-stream');
    const liveEl = document.createElement('div');
    liveEl.className = 'ai-msg';
    liveEl.innerHTML = `
      <div class="ai-msg-head">
        <span class="ai-star">✦</span>
        <span>AI 副驾</span>
        <span class="pill neutral" id="live-stream-model" style="font-size:11.5px;">${escHtml(getFastModelName())}</span>
        <span class="pill warn" id="live-stream-status" style="font-size:11.5px;"><span class="spinner"></span> 实时生成</span>
      </div>
      <details class="ai-thinking-box" id="live-thinking-box" style="display:none;" open>
        <summary id="live-thinking-summary">深度思考中…</summary>
        <div class="ai-thinking-content" id="live-thinking-content"></div>
      </details>
      <div class="ai-body" id="live-stream-body"><span class="stream-caret"></span></div>
      <div class="ai-citations-row" id="live-stream-cites" style="display:none;"></div>`;
    stream.appendChild(liveEl);
    stream.scrollTop = stream.scrollHeight;

    let streamModel = getFastModelName();
    let thinkingText = '';
    let replyText = '';
    let citations = [];
    let streamActions = [];
    let streamMessageId = null;
    let elapsedMs = null;
    let hasDelta = false;
    let receivedDone = false;
    let streamError = null;
    const t0 = performance.now();

    const isPinnedNearBottom = () => (stream.scrollHeight - stream.scrollTop - stream.clientHeight) < 96;
    const autoScroll = (pinned) => { if (pinned) stream.scrollTop = stream.scrollHeight; };

    const handleSseEvent = (evt) => {
      if (!evt || typeof evt !== 'object') return;
      const pinned = isPinnedNearBottom();
      const etype = evt.type;
      if (etype === 'meta') {
        if (evt.model) {
          streamModel = evt.model;
          const mEl = $('live-stream-model');
          if (mEl) mEl.textContent = streamModel;
        }
      } else if (etype === 'thinking') {
        const chunk = evt.text || '';
        if (chunk) {
          thinkingText += chunk;
          const box = $('live-thinking-box');
          const contentEl = $('live-thinking-content');
          if (box) box.style.display = 'block';
          if (contentEl) {
            contentEl.textContent = thinkingText;
            contentEl.scrollTop = contentEl.scrollHeight;
          }
          autoScroll(pinned);
        }
      } else if (etype === 'delta') {
        const chunk = evt.text || '';
        if (chunk) {
          if (!hasDelta) {
            hasDelta = true;
            const box = $('live-thinking-box');
            const sumEl = $('live-thinking-summary');
            if (box && box.style.display !== 'none') {
              box.open = false;
              if (sumEl) sumEl.textContent = '已深度思考 · 点击展开过程';
            }
          }
          replyText += chunk;
          const bodyEl = $('live-stream-body');
          if (bodyEl) {
            bodyEl.innerHTML = `${formatMarkdownLite(replyText)}<span class="stream-caret"></span>`;
          }
          autoScroll(pinned);
        }
      } else if (etype === 'done') {
        receivedDone = true;
        if (evt.reply && String(evt.reply).length >= replyText.length) replyText = evt.reply;
        if (evt.model) streamModel = evt.model;
        if (evt.elapsed_ms !== undefined && evt.elapsed_ms !== null) elapsedMs = evt.elapsed_ms;
        if (Array.isArray(evt.citations)) citations = evt.citations;
        if (Array.isArray(evt.actions)) streamActions = evt.actions;
        if (evt.message_id || evt.id) streamMessageId = evt.message_id || evt.id;
      } else if (etype === 'error') {
        streamError = evt.message || '流式对话发生异常';
      }
    };

    try {
      const resp = await fetch(projApi('ai/chat/stream'), {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify({
          message: text,
          chapter_id: STATE.activeChapterId,
          block_id: STATE.activeBlockId,
          selected_block_id: STATE.activeBlockId,
        }),
        signal: ctrl.signal,
      });

      const ct = (resp.headers.get('content-type') || '').toLowerCase();
      if (!resp.ok || !resp.body || !ct.includes('text/event-stream')) {
        throw new Error(`SSE unavailable (HTTP ${resp.status})`);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let lineBuf = '';

      const processLine = (rawLine) => {
        const line = rawLine.replace(/\r$/, '');
        if (!line.startsWith('data:')) return;
        const payloadStr = line.slice(5).trim();
        if (!payloadStr || payloadStr === '[DONE]') return;
        try {
          handleSseEvent(JSON.parse(payloadStr));
        } catch (_) {}
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        lineBuf += decoder.decode(value, { stream: true });
        const lines = lineBuf.split('\n');
        lineBuf = lines.pop() || '';
        for (const ln of lines) processLine(ln);
        if (streamError && !hasDelta) break;
      }
      lineBuf += decoder.decode();
      if (lineBuf.trim()) {
        for (const ln of lineBuf.split('\n')) processLine(ln);
      }

      if (streamError && !hasDelta) {
        throw new Error(streamError);
      }
      if (!hasDelta && !receivedDone) {
        throw new Error('流式连接未返回内容');
      }

      const finalText = streamError
        ? `${replyText}\n\n 流式传输中断：${streamError}`
        : (replyText || '已完成处理。');
      STATE.chatMessages.push({
        id: streamMessageId || undefined,
        role: 'assistant',
        content: finalText,
        meta: {
          model: streamModel,
          thinking: thinkingText,
          citations,
          actions: streamActions,
          elapsed_ms: elapsedMs ?? Math.round(performance.now() - t0),
        },
      });
      renderChatStream();
    } catch (err) {
      if (err && err.name === 'AbortError') {
        const partial = replyText
          ? `${replyText}\n\n*(已由用户手动停止生成)*`
          : '*(已停止生成)*';
        STATE.chatMessages.push({
          role: 'assistant',
          content: partial,
          meta: { model: streamModel, thinking: thinkingText, aborted: true, elapsed_ms: Math.round(performance.now() - t0) },
        });
        renderChatStream();
        toast('已停止 AI 副驾生成');
      } else if (!hasDelta) {
        // Graceful fallback to non-streaming POST api/projects/:id/ai/chat
        try {
          await fallbackNonStreamChat(text);
        } catch (fbErr) {
          liveEl.remove();
          STATE.chatMessages.push({ role: 'assistant', content: `调用 AI 副驾失败：${fbErr.message}` });
          renderChatStream();
          toast(`AI 对话失败：${fbErr.message}`, 3500);
        }
      } else {
        STATE.chatMessages.push({
          role: 'assistant',
          content: `${replyText}\n\n 连接中断：${err.message}`,
          meta: { model: streamModel, thinking: thinkingText, citations, elapsed_ms: Math.round(performance.now() - t0) },
        });
        renderChatStream();
      }
    } finally {
      STATE.isSendingChat = false;
      STATE.chatAbortController = null;
      setChatStreamingUi(false);
    }
  }

  function askCopilotAboutSelection() {
    const sel = window.getSelection();
    const txt = sel ? sel.toString().trim() : '';
    closeSelBubble();
    if (!txt) return;
    sendQuick(`请结合现行规范与项目参数核对这段表述是否准确：「${txt.slice(0, 120)}」`);
  }

  /* ----- RIGHT TAB 2: 4-TYPE FULL-CHAIN PROVENANCE INSPECTOR ----- */

  async function fetchProvenance(query = {}) {
    if (!STATE.projectId) return null;
    const params = new URLSearchParams();
    if (query.category) params.set('category', query.category);
    if (query.slot_key) params.set('slot_key', query.slot_key);
    if (query.code) params.set('code', query.code);
    if (query.clause) params.set('clause', query.clause);
    if (query.block_id) params.set('block_id', query.block_id);
    const qs = params.toString();
    try {
      const res = await apiFetch(projApi(`provenance${qs ? '?' + qs : ''}`));
      if (!qs || query.category === 'all') {
        STATE.provenance = res || null;
      } else if (res) {
        // Merge targeted fetch into cached provenance safely
        STATE.provenance = { ...(STATE.provenance || {}), ...res };
      }
      updateProvenanceCounts();
      return res;
    } catch (_) {
      return STATE.provenance;
    }
  }

  function updateProvenanceCounts() {
    const p = STATE.provenance;
    const counts = (p && p.counts) || {};
    const factCnt = counts.fact ?? (p && Array.isArray(p.facts) ? p.facts.length : STATE.slots.filter((s) => s.status !== 'derived' && !s.formula).length);
    const formCnt = counts.formula ?? (p && Array.isArray(p.formulas) ? p.formulas.length : STATE.slots.filter((s) => s.status === 'derived' || Boolean(s.formula)).length);
    const consCnt = counts.constraint ?? (p && Array.isArray(p.constraints) ? p.constraints.length : STATE.refs.length);
    const otherCnt = counts.other ?? (
      (p && p.others
        ? ((p.others.handoffs || []).length + (p.others.locked_blocks || []).length)
        : (STATE.interfaces.length + STATE.blocks.filter((b) => b.locked).length))
    );
    if ($('pcnt-fact')) $('pcnt-fact').textContent = String(factCnt);
    if ($('pcnt-formula')) $('pcnt-formula').textContent = String(formCnt);
    if ($('pcnt-constraint')) $('pcnt-constraint').textContent = String(consCnt);
    if ($('pcnt-other')) $('pcnt-other').textContent = String(otherCnt);
  }

  function setProvTypeActive(cat) {
    STATE.provActiveCat = cat;
    ['fact', 'formula', 'constraint', 'other'].forEach((k) => {
      $(`ptype-${k}`)?.classList.toggle('active', k === cat);
    });
  }

  function renderProvBreadcrumb() {
    const el = $('prov-breadcrumb');
    if (!el) return;
    if (!STATE.provHistoryStack.length) {
      el.style.display = 'none';
      el.innerHTML = '';
      return;
    }
    const prev = STATE.provHistoryStack[STATE.provHistoryStack.length - 1];
    el.style.display = 'flex';
    el.innerHTML = `
      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
        ${STATE.provHistoryStack.length > 1 ? `深度 ${STATE.provHistoryStack.length} · ` : ''}来自：${escHtml(prev.label || '上层溯源')}
      </span>
      <button class="btn btn-xs btn-slate" onclick="popProvHistory()">← 返回${escHtml(prev.shortBack || '上层')}</button>`;
  }

  function pushProvHistory(entry) {
    if (!entry) return;
    const top = STATE.provHistoryStack[STATE.provHistoryStack.length - 1];
    if (top && top.kind === entry.kind && top.key === entry.key) return;
    STATE.provHistoryStack.push(entry);
    if (STATE.provHistoryStack.length > 8) STATE.provHistoryStack.shift();
    renderProvBreadcrumb();
  }

  function popProvHistory() {
    const prev = STATE.provHistoryStack.pop();
    renderProvBreadcrumb();
    if (!prev) return;
    if (prev.kind === 'formula') {
      inspectDerived(prev.key, { fromHistory: true });
    } else if (prev.kind === 'fact') {
      inspectFactProvenance(prev.key, { fromHistory: true });
    } else if (prev.kind === 'constraint') {
      inspectClauseGraph(prev.code || prev.key, prev.clause || '', { fromHistory: true });
    } else if (prev.kind === 'other') {
      renderOtherProvenance({ fromHistory: true });
    }
  }

  async function switchProvenanceTab(cat, opts = {}) {
    if (!opts.preserveHistory) {
      STATE.provHistoryStack = [];
      renderProvBreadcrumb();
    }
    setProvTypeActive(cat);
    if (!opts.skipTabSwitch) switchRightTab('inspector');

    if (!STATE.provenance || opts.forceRefresh) {
      await fetchProvenance();
    }
    const prov = STATE.provenance || {};

    if (cat === 'fact') {
      const facts = Array.isArray(prov.facts) ? prov.facts : [];
      const curKey = (STATE.inspectedItem && STATE.inspectedItem.type === 'fact' && STATE.inspectedItem.key)
        || (facts.find((x) => Array.isArray(x.history) && x.history.length > 0)?.slot_key)
        || (facts[0] && facts[0].slot_key)
        || (STATE.slots.find((s) => s.status !== 'derived' && !s.formula)?.slot_key);
      if (curKey) renderFactProvenance(curKey);
      else renderEmptyProvenance('fact', '暂无数字溯源项');
      return;
    }

    if (cat === 'formula') {
      const formulas = Array.isArray(prov.formulas) ? prov.formulas : [];
      const preferred = formulas.find((f) => ['total_investment', 'far', 'land_per_student', 'air_defense_area'].includes(f.slot_key)) || formulas[0];
      const curKey = (STATE.inspectedItem && STATE.inspectedItem.type === 'formula' && STATE.inspectedItem.key)
        || (preferred && preferred.slot_key)
        || (STATE.slots.find((s) => s.status === 'derived' || Boolean(s.formula))?.slot_key);
      if (curKey) renderFormulaProvenance(curKey);
      else renderEmptyProvenance('formula', '暂无公式推导项');
      return;
    }

    if (cat === 'constraint') {
      const constraints = Array.isArray(prov.constraints) ? prov.constraints : [];
      renderConstraintSelectorBar(null);
      if (STATE.inspectedItem && (STATE.inspectedItem.type === 'ref' || STATE.inspectedItem.type === 'graph') && STATE.inspectedItem.code) {
        inspectClauseGraph(STATE.inspectedItem.code, STATE.inspectedItem.clause || '', { preserveHistory: opts.preserveHistory });
      } else if (constraints.length) {
        const c0 = constraints[0];
        inspectClauseGraph(c0.code, c0.clause_no || '', { preserveHistory: opts.preserveHistory });
      } else if (STATE.refs.length) {
        inspectRef(STATE.refs[0].id, { preserveHistory: opts.preserveHistory });
      } else {
        renderEmptyProvenance('constraint', '暂无标准/政策约束');
      }
      return;
    }

    if (cat === 'other') {
      renderOtherProvenance({ forceRefresh: opts.forceRefresh });
    }
  }

  function renderEmptyProvenance(cat, msg) {
    const selBar = $('prov-selector-bar');
    if (selBar) { selBar.style.display = 'none'; selBar.innerHTML = ''; }
    $('insp-source-type').textContent = ({ fact: '数字溯源', formula: '公式溯源', constraint: '约束溯源', other: '其他溯源' })[cat] || '全链路溯源';
    $('insp-title').textContent = msg;
    $('insp-badge').className = 'pill neutral';
    $('insp-badge').textContent = '空';
    $('insp-superseded-warn').style.display = 'none';
    if ($('insp-precedence-alerts')) $('insp-precedence-alerts').innerHTML = '';
    if ($('insp-prov-body')) $('insp-prov-body').innerHTML = `<div class="empty-hint">${escHtml(msg)}</div>`;
    $('insp-quote').style.display = 'none';
    $('insp-clauses-list').innerHTML = '';
    $('insp-actions').innerHTML = '';
  }

  function renderProvSelectorBar(items, activeKey, onClickFn) {
    const bar = $('prov-selector-bar');
    if (!bar) return;
    if (!items || items.length <= 1) {
      bar.style.display = 'none';
      bar.innerHTML = '';
      return;
    }
    bar.style.display = 'flex';
    bar.innerHTML = items.map((it) => {
      const active = it.key === activeKey;
      return `<button class="prov-sel-chip ${active ? 'active' : ''} ${it.warn ? 'warn' : ''}" onclick="${onClickFn}('${escJsArg(it.key)}')" title="${escAttr(it.title || it.label)}">${escHtml(it.label)}</button>`;
    }).join('');
  }

  function renderConstraintSelectorBar(activeCode) {
    const constraints = (STATE.provenance && Array.isArray(STATE.provenance.constraints)) ? STATE.provenance.constraints : [];
    const bar = $('prov-selector-bar');
    if (!bar) return;
    if (!constraints.length) {
      bar.style.display = 'none';
      bar.innerHTML = '';
      return;
    }
    // Deduplicate by code+clause
    const seen = new Set();
    const list = [];
    constraints.forEach((c) => {
      const k = `${c.code || ''}|${c.clause_no || ''}`;
      if (!seen.has(k) && c.code) {
        seen.add(k);
        list.push(c);
      }
    });
    const normActive = activeCode ? normalizeStdCode(activeCode) : '';
    bar.style.display = 'flex';
    bar.innerHTML = list.slice(0, 14).map((c) => {
      const isAct = normActive && normalizeStdCode(c.code) === normActive;
      const lbl = `${c.code}${c.clause_no ? ` §${c.clause_no}` : ''}`;
      const affCnt = Array.isArray(c.affected_blocks) ? c.affected_blocks.length : 0;
      return `<button class="prov-sel-chip ${isAct ? 'active' : ''}" onclick="inspectClauseGraph('${escJsArg(c.code)}','${escJsArg(c.clause_no || '')}')" title="${escAttr(c.title || lbl)}">${escHtml(lbl)}${affCnt ? ` (${affCnt})` : ''}</button>`;
    }).join('');
  }

  function renderFactProvenance(slotKey) {
    const prov = STATE.provenance || {};
    const facts = Array.isArray(prov.facts) ? prov.facts : [];
    const factItem = facts.find((f) => f.slot_key === slotKey) || null;
    const slot = STATE.slotMap[slotKey] || factItem;
    if (!slot) {
      renderEmptyProvenance('fact', `未找到参数：${slotKey}`);
      return;
    }

    setProvTypeActive('fact');
    STATE.inspectedItem = { type: 'fact', key: slotKey, data: factItem || slot };

    const selItems = (facts.length ? facts : STATE.slots.filter((s) => s.status !== 'derived' && !s.formula)).map((f) => ({
      key: f.slot_key,
      label: `${f.label || f.slot_key}${Array.isArray(f.history) && f.history.length ? ' · 多轮' : ''}`,
      warn: f.value === null || f.value === undefined || f.status === 'missing',
    }));
    renderProvSelectorBar(selItems, slotKey, 'inspectFactProvenance');

    const val = factItem ? factItem.value : slot.value;
    const unit = factItem ? factItem.unit : slot.unit;
    const locked = factItem ? factItem.locked : slot.locked;
    const label = (factItem && factItem.label) || slot.label || slotKey;
    const srcFile = (factItem && factItem.source_file) || slot.source_file || '待客户提资';
    const srcPage = (factItem && factItem.source_page) || slot.source_page || '';
    const srcQuote = (factItem && factItem.source_quote) || slot.source_quote || '';
    const history = (factItem && Array.isArray(factItem.history)) ? factItem.history : [];
    const usedChs = (factItem && Array.isArray(factItem.used_in_chapters)) ? factItem.used_in_chapters : [];
    const isMissing = val === null || val === undefined || val === '' || (factItem && factItem.status === 'missing');

    $('insp-source-type').textContent = '数字溯源';
    $('insp-title').textContent = `数字溯源 · ${label}`;
    $('insp-badge').className = `pill ${locked ? 'ok' : (isMissing ? 'warn' : 'neutral')}`;
    $('insp-badge').textContent = locked ? '已锁定' : (isMissing ? '待补齐' : '可编辑');
    $('insp-superseded-warn').style.display = 'none';
    if ($('insp-precedence-alerts')) $('insp-precedence-alerts').innerHTML = '';
    $('insp-quote').style.display = 'none';
    $('insp-clauses-list').innerHTML = '';

    const decLabels = { adopt: '✓ 已采纳', keep: '保留原值', ask_client: '转甲方确认', pending: '待裁决' };
    const historyHtml = history.length ? `
      <div class="prov-section">
        <div class="prov-label"><span>多轮提资变更时间线</span><span class="pill ok">${history.length} 轮记录</span></div>
        <div class="prov-timeline">
          ${history.map((h) => {
            const oldTxt = (h.old_val === null || h.old_val === undefined || h.old_val === '') ? '缺失（留白）' : formatValWithUnit(h.old_val, unit);
            const newTxt = formatValWithUnit(h.new_val, unit);
            const isConf = String(h.diff_kind || '').toUpperCase() === 'CONFLICT';
            const decTxt = decLabels[h.decision] || h.decision || '已记录';
            return `
              <div class="prov-tl-item ${isConf ? 'conflict' : ''}">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:5px;flex-wrap:wrap;margin-bottom:2px;">
                  <strong>${escHtml(h.filename || h.file_name || h.source_file || '提资文件')}${h.page ? ` · ${escHtml(h.page)}` : ''}</strong>
                  <span class="pill ${isConf ? 'warn' : 'ok'}" style="font-size:11.5px;">${escHtml(decTxt)}</span>
                </div>
                <div><code>${escHtml(oldTxt)}</code> → <strong style="color:var(--tone-obsidian);">${escHtml(newTxt)}</strong></div>
                ${h.quote ? `<div style="font-size:11.5px;color:var(--ink-3);margin-top:2px;">「${escHtml(h.quote)}」</div>` : ''}
                ${h.decided_at ? `<div style="font-size:11.5px;color:var(--ink-3);margin-top:2px;">裁决时间：${escHtml(h.decided_at)}</div>` : ''}
              </div>`;
          }).join('')}
        </div>
      </div>` : '';

    const chaptersHtml = usedChs.length ? `
      <div class="prov-section">
        <div class="prov-label">引用章节（点击跳转核对）</div>
        <div class="prov-chain">
          ${usedChs.map((c) => {
            const cid = typeof c === 'string' ? c : (c.chapter_id || c.id || '');
            const chObj = STATE.chapters.find((x) => x.id === cid);
            const lbl = typeof c === 'object' && c.title ? `${cid.toUpperCase()} ${c.title}` : (chObj ? `第${chObj.num}章 ${chObj.title}` : cid.toUpperCase());
            return `<button class="prov-node" onclick="loadChapter('${escAttr(cid)}')">${escHtml(lbl)}</button>`;
          }).join('')}
        </div>
      </div>` : '';

    if ($('insp-prov-body')) {
      $('insp-prov-body').innerHTML = `
        <div class="prov-check ${isMissing ? 'warn' : 'ok'}">
          ${isMissing
            ? '客户资料缺失 · 已诚实留白（绝不编造数值，待补传或手工补录）'
            : `✓ 当前唯一口径：${escHtml(formatValWithUnit(val, unit))}（客户原件输入 · 键名 ${escHtml(slotKey)}）`}
        </div>
        <div class="prov-section">
          <div class="prov-label"><span>客户原始文件与页码摘录</span>${srcPage ? `<span class="pill neutral">${escHtml(srcPage)}</span>` : ''}</div>
          <div style="margin-bottom:4px;"><strong>原件出处：</strong>${escHtml(srcFile)}${srcPage ? ` · ${escHtml(srcPage)}` : ''}</div>
          ${srcQuote ? `<div style="color:var(--ink-2);background:rgba(246,248,250,0.9);padding:6px 8px;border-radius:7px;border-left:2.5px solid var(--tone-slate);">「${escHtml(srcQuote)}」</div>` : '<div style="font-size:11.5px;color:var(--ink-3);">暂无原文摘录，上传正式提资原件后自动回填页码与摘录。</div>'}
        </div>
        ${historyHtml}
        ${chaptersHtml}`;
    }

    $('insp-meta').textContent = `项目参数基准库 · 修改后 0.1s 触发自动核算引擎全篇联动`;
    $('insp-actions').innerHTML = `
      <input type="text" id="insp-edit-val" class="blank-input" style="width:118px;" value="${escAttr(val ?? '')}" ${locked ? 'disabled title="该参数已冻结锁定，请先点击解锁"' : ''} placeholder="输入新值" onkeydown="if(event.key==='Enter'){applyInspectorSlotEdit('${escAttr(slotKey)}');}" />
      <button class="btn btn-sm btn-dark" ${locked ? 'disabled title="请先点击右侧解锁后再修改"' : ''} onclick="applyInspectorSlotEdit('${escAttr(slotKey)}')">更新联动</button>
      <button class="btn btn-sm" onclick="toggleSlotLock('${escAttr(slotKey)}')">${locked ? '解锁' : '上锁'}</button>`;
  }

  function renderFormulaProvenance(slotKey) {
    const prov = STATE.provenance || {};
    const formulas = Array.isArray(prov.formulas) ? prov.formulas : [];
    const fItem = formulas.find((f) => f.slot_key === slotKey) || null;
    const slot = STATE.slotMap[slotKey] || fItem;
    if (!slot) {
      renderEmptyProvenance('formula', `未找到计算公式参数：${slotKey}`);
      return;
    }

    setProvTypeActive('formula');
    STATE.inspectedItem = { type: 'formula', key: slotKey, data: fItem || slot };

    const selItems = (formulas.length ? formulas : STATE.slots.filter((s) => s.status === 'derived' || Boolean(s.formula))).map((f) => ({
      key: f.slot_key,
      label: f.label || f.slot_key,
      warn: Boolean(f.compliance && f.compliance.status === 'warn'),
    }));
    renderProvSelectorBar(selItems, slotKey, 'inspectDerived');

    const label = (fItem && fItem.label) || slot.label || slotKey;
    const val = fItem ? fItem.value : slot.value;
    const unit = fItem ? fItem.unit : slot.unit;
    const valStr = (val === null || val === undefined || val === '') ? '待补上游参数' : formatValWithUnit(val, unit);
    const formulaDisp = (fItem && (fItem.formula_display || fItem.formula_expr)) || slot.formula || '自动核算公式';
    const subExpr = (fItem && fItem.substituted_expr) || '';
    const upstream = (fItem && Array.isArray(fItem.upstream_inputs)) ? fItem.upstream_inputs : [];
    const comp = (fItem && fItem.compliance) || null;
    const compCls = comp ? (comp.status === 'warn' ? 'warn' : (comp.status === 'info' ? 'info' : 'ok')) : 'ok';
    const compText = comp
      ? `${comp.status === 'warn' ? '' : '✓'} ${comp.benchmark ? `【${comp.benchmark}】` : ''}${comp.note || '符合确定性测算口径'}`
      : `✓ 自动核算引擎推导（系统校验核算 · 当前结果：${valStr}）`;

    const stdRefs = [];
    if (fItem && fItem.standard_ref) {
      if (Array.isArray(fItem.standard_ref)) stdRefs.push(...fItem.standard_ref);
      else stdRefs.push(fItem.standard_ref);
    }
    if (fItem && Array.isArray(fItem.standard_refs)) stdRefs.push(...fItem.standard_refs);
    const usedChs = (fItem && Array.isArray(fItem.used_in_chapters)) ? fItem.used_in_chapters : [];

    $('insp-source-type').textContent = '公式溯源';
    $('insp-title').textContent = `公式溯源 · ${label}`;
    $('insp-badge').className = `pill ${compCls === 'warn' ? 'warn' : 'ok'}`;
    $('insp-badge').textContent = '自动派生';
    $('insp-superseded-warn').style.display = 'none';
    if ($('insp-precedence-alerts')) $('insp-precedence-alerts').innerHTML = '';
    $('insp-quote').style.display = 'none';
    $('insp-clauses-list').innerHTML = '';

    const upstreamHtml = upstream.length ? `
      <div class="prov-section">
        <div class="prov-label"><span>上游输入项（点击逐级向上溯源）</span><span class="pill neutral">${upstream.length} 项输入</span></div>
        <div class="prov-chain">
          ${upstream.map((u) => {
            const uk = u.slot_key || u.key || '';
            const uKind = u.kind === 'formula' ? 'formula' : 'fact';
            const uVal = (u.value === null || u.value === undefined || u.value === '') ? '待补充' : formatValWithUnit(u.value, u.unit);
            const icon = uiIco(uKind === 'formula' ? 'formula' : 'file', 'ui-ico-xs');
            const srcTip = u.source_file ? `${u.source_file}${u.source_page ? ' ' + u.source_page : ''}` : '点击向上追溯';
            return `<button class="prov-node" title="${escAttr(srcTip)}" onclick="drillToUpstreamSlot('${escJsArg(uk)}','${escJsArg(uKind)}','${escJsArg(slotKey)}','${escJsArg(label)}')">${icon} ${escHtml(u.label || uk)}：<strong>${escHtml(uVal)}</strong></button>`;
          }).join('')}
        </div>
      </div>` : '';

    const stdRefsHtml = stdRefs.length ? `
      <div class="prov-section">
        <div class="prov-label">公式依据的标准 / 政策（点击直达约束图谱）</div>
        <div class="prov-chain">
          ${stdRefs.map((sr) => {
            const sCode = typeof sr === 'string' ? sr : (sr.code || sr.standard_code || '');
            const sClause = typeof sr === 'object' ? (sr.clause || sr.clause_no || '') : '';
            const sTitle = typeof sr === 'object' ? (sr.title || '') : '';
            const lbl = `${sCode}${sClause ? ` §${sClause}` : ''}${sTitle ? ` · ${sTitle}` : ''}`;
            return `<button class="prov-node std" onclick="drillToStandardRef('${escJsArg(sCode)}','${escJsArg(sClause)}','${escJsArg(slotKey)}','${escJsArg(label)}')">${uiIco('ruler', 'ui-ico-xs')} ${escHtml(lbl)}</button>`;
          }).join('')}
        </div>
      </div>` : '';

    const chaptersHtml = usedChs.length ? `
      <div class="prov-section">
        <div class="prov-label">关联正文章节</div>
        <div class="prov-chain">
          ${usedChs.map((c) => {
            const cid = typeof c === 'string' ? c : (c.chapter_id || c.id || '');
            const chObj = STATE.chapters.find((x) => x.id === cid);
            const lbl = chObj ? `第${chObj.num}章 ${chObj.title}` : cid.toUpperCase();
            return `<button class="prov-node" onclick="loadChapter('${escAttr(cid)}')">${escHtml(lbl)}</button>`;
          }).join('')}
        </div>
      </div>` : '';

    if ($('insp-prov-body')) {
      $('insp-prov-body').innerHTML = `
        <div class="prov-check ${compCls}">${escHtml(compText)}</div>
        <div class="prov-section">
          <div class="prov-label"><span>计算公式与实时代入</span><span class="pill ok">${escHtml(valStr)}</span></div>
          <div class="prov-formula">${escHtml(formulaDisp)}</div>
          ${subExpr ? `<div class="prov-formula substituted">= ${escHtml(subExpr)}</div>` : ''}
        </div>
        ${upstreamHtml}
        ${stdRefsHtml}
        ${chaptersHtml}`;
    }

    $('insp-meta').textContent = `自动核算引擎（系统自动校验核算，任意上游数字改动 0.1s 全篇重算）`;
    $('insp-actions').innerHTML = `
      <button class="btn btn-sm btn-slate" onclick="triggerRecalc()">一键重算</button>
      <button class="btn btn-sm" onclick="toggleFactStrip(true)">⊞ 调源头参数</button>`;
  }

  function drillToUpstreamSlot(targetSlotKey, targetKind, fromFormulaKey, fromFormulaLabel) {
    pushProvHistory({
      kind: 'formula',
      key: fromFormulaKey,
      label: `公式：${fromFormulaLabel}`,
      shortBack: '上层公式',
    });
    if (targetKind === 'formula') {
      inspectDerived(targetSlotKey, { fromHistory: true });
    } else {
      inspectFactProvenance(targetSlotKey, { fromHistory: true });
    }
  }

  function drillToStandardRef(code, clause, fromFormulaKey, fromFormulaLabel) {
    pushProvHistory({
      kind: 'formula',
      key: fromFormulaKey,
      label: `公式：${fromFormulaLabel}`,
      shortBack: '上层公式',
    });
    inspectClauseGraph(code, clause || '', { preserveHistory: true });
  }

  function inspectFactProvenance(slotKey, opts = {}) {
    if (!opts.fromHistory && !opts.preserveHistory) {
      STATE.provHistoryStack = [];
      renderProvBreadcrumb();
    }
    renderFactProvenance(slotKey);
    switchRightTab('inspector');
  }

  function inspectDerived(slotKey, opts = {}) {
    if (!opts.fromHistory && !opts.preserveHistory) {
      STATE.provHistoryStack = [];
      renderProvBreadcrumb();
    }
    renderFormulaProvenance(slotKey);
    switchRightTab('inspector');
  }

  function findConstraintProvenance(code, clauseNo = '') {
    const constraints = (STATE.provenance && Array.isArray(STATE.provenance.constraints)) ? STATE.provenance.constraints : [];
    if (!constraints.length || !code) return null;
    const normCode = normalizeStdCode(code);
    const normClause = String(clauseNo || '').replace(/^§/, '').trim();
    const matches = constraints.filter((c) => c.code && (normalizeStdCode(c.code) === normCode || normalizeStdCode(c.code).includes(normCode) || normCode.includes(normalizeStdCode(c.code))));
    if (!matches.length) return null;
    if (normClause) {
      const exact = matches.find((c) => String(c.clause_no || '').replace(/^§/, '').trim() === normClause);
      if (exact) return exact;
    }
    // Merge affected_blocks across matching clauses of the same standard
    const mergedBlocks = [];
    const seenIds = new Set();
    matches.forEach((m) => {
      (Array.isArray(m.affected_blocks) ? m.affected_blocks : []).forEach((b) => {
        if (b && b.block_id && !seenIds.has(b.block_id)) {
          seenIds.add(b.block_id);
          mergedBlocks.push(b);
        }
      });
    });
    return { ...matches[0], affected_blocks: mergedBlocks };
  }

  function renderConstraintAffectedPanel(code, clauseNo = '') {
    const provMatch = findConstraintProvenance(code, clauseNo);
    const affected = (provMatch && Array.isArray(provMatch.affected_blocks)) ? provMatch.affected_blocks : [];
    const channel = (provMatch && provMatch.channel) || '';
    const blockIds = affected.map((b) => b.block_id).filter(Boolean);
    const firstBlk = affected[0] || null;
    const encodedIds = escJsArg(JSON.stringify(blockIds));
    const firstCh = escJsArg((firstBlk && firstBlk.chapter_id) || '');
    const firstBid = escJsArg((firstBlk && firstBlk.block_id) || '');

    return `
      <div class="prov-section" style="margin-bottom:9px;">
        <div class="prov-label">
          <span>受该规范约束的正文段落</span>
          <span style="display:inline-flex;gap:4px;align-items:center;">
            ${channel ? `<span class="pill neutral">${escHtml(channel)}</span>` : ''}
            <span class="pill ${affected.length ? 'ok' : 'neutral'}">${affected.length} 处命中</span>
          </span>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:${affected.length ? '7px' : '0'};">
          <button class="btn btn-sm btn-slate" onclick="highlightAffectedBlocks('${escJsArg(code)}', '${encodedIds}', '${firstCh}', '${firstBid}')">
            依据透镜高亮受影响段落 (${affected.length})
          </button>
          ${STATE.stdLens !== 'all' ? `<button class="btn btn-xs" onclick="clearStdLens()">清除透镜高亮</button>` : ''}
        </div>
        ${affected.length ? `
          <div class="prov-chain">
            ${affected.slice(0, 8).map((ab) => `
              <button class="prov-node" onclick="jumpToBlock('${escAttr(ab.chapter_id || '')}','${escAttr(ab.block_id || '')}')">
                ${escHtml((ab.chapter_id || '').toUpperCase())} · ${escHtml(ab.title || ab.block_id)}
              </button>`).join('')}
          </div>` : ''}
      </div>`;
  }

  async function highlightAffectedBlocks(code, blockIdsJson, firstChapterId = '', firstBlockId = '') {
    let ids = [];
    try { ids = JSON.parse(blockIdsJson || '[]'); } catch (_) {}
    STATE.stdLens = code || 'all';
    STATE.stdLensBlocks = ids.length ? new Set(ids) : null;
    STATE.lensOpen = true;
    $('lens-bar')?.classList.add('open');
    $('btn-lens-toggle')?.classList.add('active-toggle');
    renderLensBar();

    const curHasMatch = ids.length
      ? STATE.blocks.some((b) => ids.includes(b.id))
      : STATE.blocks.some((b) => (b.html_content || '').includes(code));

    if (!curHasMatch && firstChapterId && firstChapterId !== STATE.activeChapterId) {
      await loadChapter(firstChapterId);
    } else if (STATE.view !== 'editor') {
      switchView('editor', { skipReload: true });
    }
    setStageFilter('all');
    renderEditor();

    const focusId = (curHasMatch && STATE.blocks.find((b) => ids.includes(b.id))?.id) || firstBlockId || '';
    if (focusId) {
      setTimeout(() => {
        const el = $(`block-${focusId}`);
        if (el) {
          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
          el.classList.add('flash-ring');
          setTimeout(() => el.classList.remove('flash-ring'), 1500);
        }
      }, 70);
    }
    toast(`依据透镜已高亮「${code}」受影响段落（共 ${ids.length || '匹配'} 处）`);
  }

  function clearStdLens() {
    STATE.stdLens = 'all';
    STATE.stdLensBlocks = null;
    renderLensBar();
    renderEditor();
    toast('已清除依据透镜高亮');
  }

  async function renderOtherProvenance(opts = {}) {
    if (!opts.fromHistory && !opts.preserveHistory) {
      STATE.provHistoryStack = [];
      renderProvBreadcrumb();
    }
    setProvTypeActive('other');
    const selBar = $('prov-selector-bar');
    if (selBar) { selBar.style.display = 'none'; selBar.innerHTML = ''; }

    if (opts.forceRefresh || !STATE.provenance) {
      await fetchProvenance();
    }

    const others = (STATE.provenance && STATE.provenance.others) || {};
    const handoffs = Array.isArray(others.handoffs) ? others.handoffs : STATE.interfaces;
    const lockedBlocks = Array.isArray(others.locked_blocks)
      ? others.locked_blocks
      : STATE.blocks.filter((b) => b.locked).map((b) => ({
          block_id: b.id, chapter_id: b.chapter_id || STATE.activeChapterId,
          chapter_title: STATE.activeChapter ? `第${STATE.activeChapter.num}章 ${STATE.activeChapter.title}` : '',
          title: b.title, locked_by: b.locked_by, locked_at: b.locked_at, lock_reason: b.lock_reason,
        }));
    const auditLogs = Array.isArray(others.lock_audit_log) ? others.lock_audit_log : [];

    const pendingHandoffs = handoffs.filter((h) => h.status !== 'signed').length;
    STATE.inspectedItem = { type: 'other' };
    $('insp-source-type').textContent = '其他溯源';
    $('insp-title').textContent = '其他溯源 · 跨专业签认与人工定稿锁定';
    $('insp-badge').className = `pill ${pendingHandoffs > 0 ? 'warn' : 'ok'}`;
    $('insp-badge').textContent = pendingHandoffs > 0 ? `${pendingHandoffs} 项待签认` : `${lockedBlocks.length} 段已锁`;
    $('insp-superseded-warn').style.display = 'none';
    if ($('insp-precedence-alerts')) $('insp-precedence-alerts').innerHTML = '';
    $('insp-quote').style.display = 'none';
    $('insp-clauses-list').innerHTML = '';

    const handoffsHtml = `
      <div class="prov-section">
        <div class="prov-label">
          <span>一、跨专业接口签认台账</span>
          <span class="pill ${pendingHandoffs > 0 ? 'warn' : 'green'}">${handoffs.length - pendingHandoffs}/${handoffs.length} 已签认</span>
        </div>
        ${handoffs.length ? handoffs.map((h) => {
          const signed = h.status === 'signed';
          return `
            <div class="lock-audit-row">
              <div style="min-width:0;flex:1;">
                <div style="font-weight:700;color:var(--ink);">
                  ${signed ? '✓' : ''} ${escHtml(h.from_discipline || '')}(${escHtml(h.from_chapter || '')}) → ${escHtml(h.to_discipline || '')}(${escHtml(h.to_chapter || '')})
                </div>
                <div style="color:var(--ink-2);font-size:11.5px;margin-top:2px;">
                  <strong>${escHtml(h.param_key || '')}</strong>：${escHtml(h.old_val ?? '')} → <strong>${escHtml(h.new_val ?? '')}</strong>
                  ${h.impact_note ? ` · ${escHtml(h.impact_note)}` : ''}
                </div>
                ${signed && (h.signed_by || h.signed_at) ? `<div style="font-size:11.5px;color:var(--ink-3);margin-top:2px;">签认人：${escHtml(h.signed_by || '专业负责人')}${h.signed_at ? ` · ${escHtml(h.signed_at)}` : ''}</div>` : ''}
              </div>
              <div style="display:flex;flex-direction:column;gap:4px;flex-shrink:0;align-items:flex-end;">
                ${signed
                  ? '<span class="pill ok">已签认</span>'
                  : `<button class="btn btn-xs btn-terra" onclick="signInterfaceFromProvenance('${escAttr(h.id)}')">✓ 签认</button>`}
                ${h.to_chapter ? `<button class="btn btn-xs" onclick="loadChapter('${escAttr(h.to_chapter)}')">定位章节</button>` : ''}
              </div>
            </div>`;
        }).join('') : '<div style="font-size:11.5px;color:var(--ink-3);">当前暂无跨专业接口条件单。修改负荷/规模等敏感参数时将自动生成。</div>'}
      </div>`;

    const lockedHtml = `
      <div class="prov-section">
        <div class="prov-label">
          <span>二、逐段人工定稿锁定清单（防 AI 覆盖）</span>
          <span class="pill ok">${lockedBlocks.length} 段</span>
        </div>
        ${lockedBlocks.length ? lockedBlocks.map((lb) => {
          const bid = lb.block_id || lb.id || '';
          const cid = lb.chapter_id || '';
          return `
            <div class="lock-audit-row">
              <div style="min-width:0;flex:1;">
                <div style="font-weight:700;color:var(--ink);">${escHtml(lb.title || lb.block_title || bid)}</div>
                <div style="font-size:11.5px;color:var(--ink-2);margin-top:2px;">
                  ${escHtml(lb.chapter_title || cid.toUpperCase())}
                  ${lb.lock_reason ? ` · 原因：${escHtml(lb.lock_reason)}` : ''}
                </div>
                ${(lb.locked_by || lb.locked_at) ? `<div style="font-size:11.5px;color:var(--ink-3);margin-top:1px;">${escHtml(lb.locked_by || '人工定稿')}${lb.locked_at ? ` · ${escHtml(lb.locked_at)}` : ''}</div>` : ''}
              </div>
              <div style="display:flex;gap:4px;flex-shrink:0;">
                <button class="btn btn-xs btn-slate" onclick="jumpToBlock('${escAttr(cid)}','${escAttr(bid)}')">定位段落</button>
              </div>
            </div>`;
        }).join('') : '<div style="font-size:11.5px;color:var(--ink-3);">尚未锁定任何段落。可在正文各段标题栏点击「可自动更新」或「锁定本章已成稿」保护人工定稿内容。</div>'}
      </div>`;

    const auditHtml = `
      <div class="prov-section">
        <div class="prov-label">
          <span>三、锁定审计日志</span>
          <span class="pill neutral">${auditLogs.length} 条记录</span>
        </div>
        ${auditLogs.length ? auditLogs.slice(0, 12).map((lg) => {
          const isLock = String(lg.action || '').includes('lock') && !String(lg.action || '').includes('unlock');
          return `
            <div class="lock-audit-row">
              <div style="min-width:0;flex:1;">
                <span class="pill ${isLock ? 'ok' : 'neutral'}" style="font-size:11.5px;margin-right:4px;">${isLock ? '锁定' : '解锁'}</span>
                <strong>${escHtml(lg.block_title || lg.block_id || '')}</strong>
                <div style="font-size:11.5px;color:var(--ink-3);margin-top:2px;">
                  ${escHtml(lg.actor || 'human')}${lg.reason ? ` · ${escHtml(lg.reason)}` : ''}${lg.created_at ? ` · ${escHtml(lg.created_at)}` : ''}
                </div>
              </div>
              ${lg.block_id ? `<button class="btn btn-xs" onclick="jumpToBlock('${escAttr(lg.chapter_id || '')}','${escAttr(lg.block_id)}')">定位</button>` : ''}
            </div>`;
        }).join('') : '<div style="font-size:11.5px;color:var(--ink-3);">暂无锁定/解锁审计记录。</div>'}
      </div>`;

    if ($('insp-prov-body')) {
      $('insp-prov-body').innerHTML = `
        <div class="prov-check ${pendingHandoffs > 0 ? 'warn' : 'ok'}">
          ${pendingHandoffs > 0
            ? `尚有 ${pendingHandoffs} 项跨专业接口条件单待复核签认 · 当前已锁定保护 ${lockedBlocks.length} 个人工定稿段落`
            : `✓ 全部跨专业接口已闭环签认 · 当前已锁定保护 ${lockedBlocks.length} 个人工定稿段落（V7 防 AI 覆盖）`}
        </div>
        ${handoffsHtml}
        ${lockedHtml}
        ${auditHtml}`;
    }

    $('insp-meta').textContent = '协同台账：跨专业接口条件单 + 逐段锁定审计日志（block_lock_logs）';
    $('insp-actions').innerHTML = `
      <button class="btn btn-sm btn-slate" onclick="renderOtherProvenance({ forceRefresh: true })">↻ 刷新台账</button>
      ${STATE.activeChapterId ? `<button class="btn btn-sm btn-dark" onclick="batchLockChapter('lock_ready')">锁定当前章已成稿</button>` : ''}`;
  }

  async function signInterfaceFromProvenance(interfaceId) {
    await signInterfaceContract(interfaceId);
    await renderOtherProvenance({ forceRefresh: true });
  }

  function inspectClauseGraph(code, clauseNo = '', opts = {}) {
    const key = [code, clauseNo ? (String(clauseNo).startsWith('§') ? clauseNo : `§${clauseNo}`) : ''].filter(Boolean).join(' ');
    return inspectRef(key || code, { ...opts, code, clause: clauseNo, rawText: key });
  }

  function renderLegacyRefClauses(ref) {
    const clauses = Array.isArray(ref && ref.clauses) ? ref.clauses : [];
    return clauses.map((cl) => `
      <div class="clause-card">
        <div class="clause-card-head">
          <span>${escHtml(cl.clause_no || '条文')} ${escHtml(cl.title || '')}</span>
          <span style="display:inline-flex;gap:4px;">
            ${cl.modality ? `<span class="pill ${String(cl.modality).includes('强') || cl.modality === 'mandatory' ? 'err' : 'neutral'}">${escHtml(cl.modality)}</span>` : ''}
            ${cl.pdf_pages ? `<span class="pill neutral">${escHtml(formatPdfPages(cl.pdf_pages))}</span>` : ''}
          </span>
        </div>
        <div style="line-height:1.65;color:var(--ink);">${escHtml(cl.text || '')}</div>
        ${cl.commentary ? `<div class="clause-commentary"><strong>条文说明：</strong>${escHtml(cl.commentary)}</div>` : ''}
        ${cl.table_html ? `<div style="margin-top:6px;overflow-x:auto;">${cl.table_html}</div>` : ''}
      </div>`).join('');
  }

  async function inspectRef(refKey, opts = {}) {
    const parsed = parseCitationTarget(refKey, opts);
    const { key, ref, code, clause } = parsed;
    const reqToken = ++STATE.inspectReqToken;

    if (!opts.preserveHistory && !opts.fromHistory) {
      STATE.provHistoryStack = [];
      renderProvBreadcrumb();
    }
    setProvTypeActive('constraint');
    renderConstraintSelectorBar(code || (ref && ref.code) || key);

    const precEl = $('insp-precedence-alerts');
    if (precEl) precEl.innerHTML = '';
    const provBodyEl = $('insp-prov-body');
    if (provBodyEl) provBodyEl.innerHTML = renderConstraintAffectedPanel(code || (ref && ref.code) || key, clause);

    if (ref) {
      STATE.inspectedItem = { type: 'ref', id: ref.id, data: ref, code: code || ref.code, clause };
      $('insp-source-type').textContent = ({
        standard: '技术标准', policy: '政策文件', local: '地方导则', uploaded: '用户红头文件', web: 'Web 检索',
      })[ref.ref_type] || '约束溯源';
      $('insp-title').textContent = `${ref.code || ''}${clause ? ` §${clause}` : ''}${ref.code && ref.title ? ' · ' : ''}${ref.title || ''}`;

      const isSup = ref.status === 'superseded';
      const badge = $('insp-badge');
      badge.className = `pill ${isSup ? 'err' : 'green'}`;
      badge.textContent = isSup ? '已废止' : '现行有效';

      const warnEl = $('insp-superseded-warn');
      if (isSup) {
        warnEl.style.display = 'block';
        warnEl.textContent = `废止预警：该标准已废止或被全文强规替代，请改用现行标准「${ref.superseded_by || 'GB 55xxx 现行通用规范'}」！`;
      } else {
        warnEl.style.display = 'none';
      }

      const quoteEl = $('insp-quote');
      quoteEl.style.display = 'block';
      quoteEl.textContent = ref.summary || (ref.full_text ? ref.full_text.slice(0, 500) : '正在检索标准条款图谱...');
      $('insp-clauses-list').innerHTML = renderLegacyRefClauses(ref);

      $('insp-meta').innerHTML = `
        发布机构：${escHtml(ref.publisher || '国家/地方主管部门')} ${ref.pub_date ? `· 发布日期：${escHtml(ref.pub_date)}` : ''}
        ${ref.url ? `<br/><a href="${escAttr(ref.url)}" target="_blank" rel="noopener" style="color:var(--tone-slate-deep);">查看官方原文链接</a>` : ''}`;

      $('insp-actions').innerHTML = `
        <button class="btn btn-sm btn-slate" onclick="insertRefIntoCurrentChapter('${escAttr(ref.id)}')">＋ 插入引文到当前章</button>
        <button class="btn btn-sm ${ref.adopted ? 'active-toggle' : ''}" onclick="toggleAdoptRef('${escAttr(ref.id)}', ${!ref.adopted})">
          ${ref.adopted ? '✓ 已采纳' : '＋ 采纳进本项目'}
        </button>`;
      switchRightTab('inspector');
    } else if (code || key) {
      STATE.inspectedItem = { type: 'graph', code: code || key, clause };
      $('insp-source-type').textContent = '约束溯源';
      $('insp-title').textContent = `${code || key}${clause ? ` §${clause}` : ''}`;
      $('insp-badge').className = 'pill ok';
      $('insp-badge').textContent = '图谱查询中';
      $('insp-superseded-warn').style.display = 'none';
      $('insp-quote').style.display = 'none';
      $('insp-clauses-list').innerHTML = `<div class="loading-card" style="padding:20px;"><span class="spinner"></span> 正在加载标准条款图谱...</div>`;
      $('insp-meta').textContent = '来源：标准规范图谱引擎';
      $('insp-actions').innerHTML = '';
      switchRightTab('inspector');
    } else {
      return;
    }

    if (!STATE.projectId) return;

    // Query live JSONL Clause Graph Engine (graceful fallback if pack/standard not in JSONL)
    const params = new URLSearchParams();
    if (code) params.set('code', code);
    else if (key) params.set('q', key);
    if (clause) params.set('clause', clause);
    params.set('limit', clause ? '6' : '8');

    try {
      const gRes = await apiFetch(projApi(`refs/graph?${params.toString()}`));
      if (reqToken !== STATE.inspectReqToken) return;

      const graphClauses = (gRes && Array.isArray(gRes.clauses)) ? gRes.clauses : [];
      if (!graphClauses.length) {
        if (!ref) {
          toast(`依据库中暂未找到：${key}，正在为您搜索...`);
          switchView('refs', { skipReload: true });
          if ($('ref-search')) $('ref-search').value = key;
          fetchRefs();
        }
        return;
      }

      // Sort exact requested clause to the top
      const sortedClauses = [...graphClauses];
      if (clause) {
        const targetNorm = String(clause).replace(/^§/, '').trim();
        sortedClauses.sort((a, b) => {
          const aMatch = String(a.clause_no || '').replace(/^§/, '').trim() === targetNorm ? 0 : 1;
          const bMatch = String(b.clause_no || '').replace(/^§/, '').trim() === targetNorm ? 0 : 1;
          return aMatch - bMatch;
        });
      }

      const first = sortedClauses[0];
      const resolvedCode = code || first.standard_code || first.code || (ref && ref.code) || key;
      const resolvedTitle = first.standard_title || (ref && ref.title) || '';

      STATE.inspectedItem = { ...(STATE.inspectedItem || {}), code: resolvedCode, clause };
      renderConstraintSelectorBar(resolvedCode);
      if (provBodyEl) provBodyEl.innerHTML = renderConstraintAffectedPanel(resolvedCode, clause || first.clause_no || '');

      $('insp-source-type').textContent = '标准条款图谱';
      $('insp-title').textContent = `${resolvedCode}${clause ? ` §${clause}` : ''}${resolvedTitle && !String(resolvedCode).includes(resolvedTitle) ? ` · ${resolvedTitle}` : ''}`;

      if (!ref) {
        $('insp-badge').className = 'pill green';
        $('insp-badge').textContent = '图谱现行';
        $('insp-meta').textContent = `来源：标准规范图谱引擎（包 ${gRes.pack_id || 'edu-school'} · 已载入 ${gRes.total_packs_loaded || 1} 套规范包）`;
        $('insp-actions').innerHTML = `
          <button class="btn btn-sm btn-slate" onclick="insertClauseCitationToChapter('${escJsArg(resolvedCode)}','${escJsArg(first.clause_no || clause || '')}','${escJsArg((first.text || first.normalized_text_candidate || '').slice(0, 140))}')">＋ 插入引文到当前章</button>
          <button class="btn btn-sm" onclick="switchView('refs');filterRefsByPrunedStandard('${escJsArg(resolvedCode)}','')">在规范库中查看</button>`;
      }

      // Deduplicated precedence notes (top-level + clause-level)
      const allPrecNotes = [];
      const seenPrec = new Set();
      const pushNote = (n) => {
        const txt = formatPrecedenceNote(n);
        if (txt && !seenPrec.has(txt)) {
          seenPrec.add(txt);
          allPrecNotes.push(txt);
        }
      };
      (Array.isArray(gRes.precedence_notes) ? gRes.precedence_notes : []).forEach(pushNote);
      sortedClauses.forEach((c) => (Array.isArray(c.precedence_notes) ? c.precedence_notes : []).forEach(pushNote));

      if (precEl) {
        precEl.innerHTML = allPrecNotes.map((n) => `
          <div class="precedence-alert-pill">
            <span>${uiIco('bolt', 'ui-ico-xs')}</span>
            <span>优先适用：${escHtml(n)}</span>
          </div>`).join('');
      }

      if (!ref || sortedClauses.length > 0) {
        const qEl = $('insp-quote');
        if (qEl) qEl.style.display = ref && ref.summary ? 'block' : 'none';
      }

      const latTxt = gRes.latency_ms !== undefined && gRes.latency_ms !== null ? `${gRes.latency_ms}ms` : '图谱就绪';
      const inspMiniHtml = (window.StandardGraphAtlas && typeof window.StandardGraphAtlas.renderInlineMiniCard === 'function')
        ? window.StandardGraphAtlas.renderInlineMiniCard({
          mode: 'topology',
          standardCode: resolvedCode,
          clauseNo: clause || first.clause_no || '',
          clausesCount: sortedClauses.length,
          isMandatory: sortedClauses.some((c) => /MANDATORY|PROHIBITED|强/.test(String(c.modality || ''))),
          formulasCount: sortedClauses.reduce((s, c) => s + (Array.isArray(c.formulas) ? c.formulas.length : 0), 0),
          tablesCount: sortedClauses.reduce((s, c) => s + (Array.isArray(c.tables) ? c.tables.length : 0), 0),
          explainsCount: sortedClauses.reduce((s, c) => s + (Array.isArray(c.explains) ? c.explains.length : 0), 0),
          chapters: Array.isArray(first.report_sections) ? first.report_sections : [],
        })
        : '';
      $('insp-clauses-list').innerHTML = `
        ${inspMiniHtml}
        <div class="graph-meta-strip">
          <span>标准条款图谱卡片</span>
          <span style="display:inline-flex;gap:5px;align-items:center;">
            <span class="pill green">${escHtml(latTxt)}</span>
            <span class="pill ok">${sortedClauses.length} 条条款</span>
          </span>
        </div>
        ${sortedClauses.map((cl, idx) => renderClauseGraphCard(cl, idx, {
          fallbackCode: resolvedCode,
          highlightFirst: Boolean(clause),
          hideInlinePrecedence: allPrecNotes.length > 0,
        })).join('')}`;
    } catch (_) {
      if (reqToken !== STATE.inspectReqToken) return;
      if (!ref) {
        toast(`依据库中暂未找到：${key}，正在为您搜索...`);
        switchView('refs', { skipReload: true });
        if ($('ref-search')) $('ref-search').value = key;
        fetchRefs();
      }
    }
  }

  async function inspectSlot(slotKey, opts = {}) {
    if (!opts.fromHistory && !opts.preserveHistory) {
      STATE.provHistoryStack = [];
      renderProvBreadcrumb();
    }
    if (!STATE.provenance) {
      await fetchProvenance();
    }
    const prov = STATE.provenance || {};
    const inFormulas = Array.isArray(prov.formulas) && prov.formulas.some((f) => f.slot_key === slotKey);
    const s = STATE.slotMap[slotKey];
    const isDerived = inFormulas || (s && (s.status === 'derived' || Boolean(s.formula)));

    if (isDerived) {
      renderFormulaProvenance(slotKey);
    } else {
      renderFactProvenance(slotKey);
    }
    switchRightTab('inspector');
  }

  async function applyInspectorSlotEdit(slotKey) {
    const raw = ($('insp-edit-val')?.value || '').trim();
    if (raw === '') return;
    const val = !Number.isNaN(Number(raw)) ? Number(raw) : raw;
    await updateSlotValue(slotKey, val, { source_file: '侧栏微编辑' });
    await fetchProvenance();
    renderFactProvenance(slotKey);
  }

  /* ----- RIGHT TAB 3: UNIFIED AUDIT DESK (COMMENTS + V1-V10 + RUBRICS + INTERFACES) ----- */

  function commentCacheKey(pid) {
    return `w1212zz_docx_comments_${pid || 'default'}`;
  }

  function loadCachedComments(pid) {
    try {
      const raw = sessionStorage.getItem(commentCacheKey(pid));
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_) {
      return [];
    }
  }

  function saveCachedComments(pid, list) {
    try {
      sessionStorage.setItem(commentCacheKey(pid), JSON.stringify(list || []));
    } catch (_) {}
  }

  /* ==================== M3+M4 F3: WORD ROUNDTRIP, EXCEL INGEST, REQUIREMENTS/UNMAPPED & ARGUMENT SPINE ==================== */

  function sanitizeStopLossHintText(raw) {
    if (!raw) return '';
    let txt = String(raw);
    // Strip internal anchor markers & technical identifiers so users only see natural Chinese
    txt = txt.replace(/〔[^〕]*〕/g, '');
    txt = txt.replace(/\b(?:proof_stop_loss|stop_loss|claim_invalidated|base_version|linear_expression|P-\d+|O-[A-Za-z0-9_-]+|GAP-[A-Za-z0-9_-]+|T\d+:?)\b/gi, '');
    txt = txt.replace(/\b([a-z][a-z0-9_]{2,})\b/g, (m) => {
      const slot = STATE.slotMap && STATE.slotMap[m];
      if (slot && slot.label) return `「${slot.label}」`;
      if (FRIENDLY_SLOT_FALLBACKS[m]) return `「${FRIENDLY_SLOT_FALLBACKS[m]}」`;
      return m;
    });
    return txt.replace(/\s{2,}/g, ' ').replace(/^[：:，,；;\-–—\s]+/, '').trim();
  }

  function resolveChapterFriendlyTitle(chapterId) {
    const cid = String(chapterId || '').trim();
    if (!cid) return '全篇 / 未指定章';
    const ch = (STATE.chapters || []).find((c) => c.id === cid);
    if (ch) return ch.num ? `第${ch.num}章 ${ch.title || cid}` : (ch.title || cid);
    const m = cid.match(/^ch0?(\d+)$/i);
    if (m) return `第${m[1]}章`;
    return cid;
  }

  function buildSlotBaseVersionsMap(keys) {
    const out = {};
    (keys || []).forEach((k) => {
      const s = STATE.slotMap && STATE.slotMap[k];
      if (s && typeof s.version === 'number') out[k] = s.version;
    });
    return out;
  }

  function tokenizeDiffText(str) {
    const s = String(str || '');
    const tokens = [];
    const re = /[A-Za-z0-9._%-]+|[\u4e00-\u9fa5]|[^\sA-Za-z0-9._%\-\u4e00-\u9fa5]|\s+/g;
    let m;
    while ((m = re.exec(s)) !== null) tokens.push(m[0]);
    return tokens;
  }

  function renderWordDiffHtml(oldText, newText, diffOps) {
    if (Array.isArray(diffOps) && diffOps.length) {
      return diffOps.map((op) => {
        const kind = String(op.op || op.type || 'equal').toLowerCase();
        const txt = escHtml(op.text ?? op.value ?? '');
        if (kind === 'delete' || kind === 'del' || kind === 'remove' || kind === '-') return `<span class="rt-del">${txt}</span>`;
        if (kind === 'insert' || kind === 'ins' || kind === 'add' || kind === '+') return `<span class="rt-ins">${txt}</span>`;
        return txt;
      }).join('');
    }
    const a = tokenizeDiffText(oldText);
    const b = tokenizeDiffText(newText);
    if (!a.length && !b.length) return '<span style="color:var(--ink-3);">（无文本变化）</span>';
    // Fast bounded LCS (<= 220 tokens per side); longer texts fall back to prefix/suffix diff for <3ms speed
    if (a.length * b.length > 48000) {
      let pref = 0;
      const minLen = Math.min(a.length, b.length);
      while (pref < minLen && a[pref] === b[pref]) pref++;
      let suf = 0;
      while (suf < (minLen - pref) && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf++;
      const head = escHtml(a.slice(0, pref).join(''));
      const delMid = a.slice(pref, a.length - suf).join('');
      const insMid = b.slice(pref, b.length - suf).join('');
      const tail = escHtml(a.slice(a.length - suf).join(''));
      return `${head}${delMid ? `<span class="rt-del">${escHtml(delMid)}</span>` : ''}${insMid ? `<span class="rt-ins">${escHtml(insMid)}</span>` : ''}${tail}`;
    }
    const n = a.length;
    const m = b.length;
    const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const parts = [];
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (a[i] === b[j]) {
        parts.push({ k: 'eq', t: a[i] });
        i++; j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        parts.push({ k: 'del', t: a[i] });
        i++;
      } else {
        parts.push({ k: 'ins', t: b[j] });
        j++;
      }
    }
    while (i < n) { parts.push({ k: 'del', t: a[i++] }); }
    while (j < m) { parts.push({ k: 'ins', t: b[j++] }); }
    // Coalesce adjacent spans
    const merged = [];
    parts.forEach((p) => {
      if (merged.length && merged[merged.length - 1].k === p.k) merged[merged.length - 1].t += p.t;
      else merged.push({ ...p });
    });
    return merged.map((p) => {
      if (p.k === 'del') return `<span class="rt-del">${escHtml(p.t)}</span>`;
      if (p.k === 'ins') return `<span class="rt-ins">${escHtml(p.t)}</span>`;
      return escHtml(p.t);
    }).join('');
  }

  function renderCompactBlastStripHtml(br, idAttr = 'rt-blast-strip') {
    if (!br || typeof br !== 'object') return '';
    const changedScalars = Array.isArray(br.changed_scalars) ? br.changed_scalars : [];
    const changedTables = Array.isArray(br.changed_tables) ? br.changed_tables : [];
    const flipped = Array.isArray(br.flipped_assertions) ? br.flipped_assertions : [];
    const invClaims = Array.isArray(br.invalidated_claims) ? br.invalidated_claims : [];
    const lockedSugs = Array.isArray(br.locked_block_suggestions) ? br.locked_block_suggestions : [];
    if (!changedScalars.length && !flipped.length && !invClaims.length && !lockedSugs.length) {
      return `
        <div class="rt-blast-strip" id="${escAttr(idAttr)}">
          <strong>✓ 影响半径预演：</strong>所选数值变更未触发强条翻红或论证失效，可直接安全同步。
        </div>`;
    }
    const hasDanger = flipped.length > 0 || invClaims.length > 0;
    const flippedHtml = flipped.length
      ? `<div style="margin-top:6px;display:flex;flex-direction:column;gap:4px;">${flipped.map((a) => `
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <span class="pill err">强条翻红</span>
            <span>${escHtml(a.message || a.title || a.std_ref || '指标超出规范允许阈值')}</span>
            ${a.std_ref ? `<span class="pill neutral">${escHtml(a.std_ref)}</span>` : ''}
          </div>`).join('')}</div>`
      : '';
    const tablesHtml = changedTables.length
      ? `<div style="margin-top:6px;display:flex;gap:5px;flex-wrap:wrap;">${changedTables.map((t) => `<span class="pill ok">${escHtml(resolveFriendlyTableLabel(t))}</span>`).join('')}</div>`
      : '';
    return `
      <div class="rt-blast-strip ${hasDanger ? 'has-danger' : ''}" id="${escAttr(idAttr)}">
        <div>
          <strong>${hasDanger ? '影响半径预警：' : '影响半径联动预演：'}</strong>
          将联动重算 <strong>${changedScalars.length}</strong> 项指标${changedTables.length ? ` / <strong>${changedTables.length}</strong> 张附表` : ''}${flipped.length ? ` · <strong>${flipped.length}</strong> 处强条翻红` : ''}${invClaims.length ? ` · <strong>${invClaims.length}</strong> 段定性论证将标橙待重审` : ''}${lockedSugs.length ? ` · <strong>${lockedSugs.length}</strong> 个锁定段转为红绿建议卡` : ''}
        </div>
        ${flippedHtml}
        ${tablesHtml}
      </div>`;
  }

  function triggerDocxCommentsImport() {
    const inp = $('docx-comments-input');
    if (inp) {
      inp.value = '';
      inp.click();
    }
  }

  async function handleDocxCommentsSelected(input) {
    const file = input && input.files && input.files[0];
    if (!file || STATE.isImportingComments) return;
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    STATE.isImportingComments = true;
    const btn = $('btn-import-comments');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 解析中...'; }

    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await runUploadWithProgressModal({
        url: projApi('docx/roundtrip-diff'),
        formData: fd,
        files: [file],
        iconName: 'file',
        title: '外部修订版 Word 全量三轨回流解析',
        steps: [
          '1. 上传外部修订版 Word',
          '2. 轨道 A/B 解析修订、批注与纯文本对齐',
          '3. 提取正文 Diff 与表内数值漂移',
          '4. 试算影响半径并生成三页签回流台',
        ],
        step1Desc: `正在安全上传修订版文档《${file.name}》`,
        step2Desc: '正在执行防炸弹校验并双轨对齐正文段落（兼容 WPS 关修订改字）…',
        step3Desc: '正在提取文本红绿 Diff、表内数值漂移与专家批注…',
        step4Desc: '正在运行 <50ms 影响半径试算并准备三页签回流台…',
        hint: '正在三轨比对外部 Word 修订、数值与批注，绝不自动覆盖任何正文或锁定段…',
      });
      openWordRoundtripModal(res || {}, file.name);
    } catch (err) {
      // Graceful fallback ONLY if backend lacks roundtrip-diff (404)
      if (err && Number(err.status) === 404) {
        try {
          const fd2 = new FormData();
          fd2.append('file', file);
          fd2.append('generate_patches', 'true');
          const leg = await apiFetch(projApi('import-docx-comments'), { method: 'POST', body: fd2 });
          const comments = (leg && Array.isArray(leg.comments)) ? leg.comments : [];
          STATE.importedComments = comments;
          saveCachedComments(STATE.projectId, comments);
          switchRightTab('audit');
          renderAuditPanel();
          toast(`已回读 ${leg.imported_count ?? comments.length} 条 Word 批注`, 3600);
        } catch (err2) {
          toast(`导入修订版 Word 失败：${err2.message}`, 4000);
        }
      } else {
        toast(`解析修订版 Word 失败：${err.message}`, 4000);
      }
    } finally {
      STATE.isImportingComments = false;
      if (btn) { btn.disabled = false; btn.textContent = '导入修订版 Word'; }
    }
  }

  function openWordRoundtripModal(res, filename) {
    const rawTexts = Array.isArray(res.text_edits) ? res.text_edits : [];
    const rawNums = Array.isArray(res.numeric_drifts) ? res.numeric_drifts : [];
    const rawComments = Array.isArray(res.word_comments) ? res.word_comments : [];

    const textEdits = rawTexts.map((t, idx) => ({
      ...t,
      _uid: String(t.id || t.edit_id || t.block_id || `te_${idx}`),
      _blockId: String(t.block_id || t.id || ''),
      _chapterId: String(t.chapter_id || ''),
      _oldText: String(t.old_text ?? t.before_text ?? t.original_text ?? ''),
      _newText: String(t.new_text ?? t.after_text ?? t.updated_text ?? ''),
      _locked: Boolean(t.locked || t.is_locked),
      _selected: true,
    }));
    const numericDrifts = rawNums.map((n, idx) => {
      const sk = String(n.slot_key || n.key || '');
      const slot = sk && STATE.slotMap ? STATE.slotMap[sk] : null;
      return {
        ...n,
        _uid: String(n.id || sk || `nd_${idx}`),
        _slotKey: sk,
        _label: resolveFriendlySlotLabel(sk, n.label || n.slot_label),
        _unit: cleanUnit(n.unit || (slot && slot.unit) || ''),
        _oldVal: n.old_val ?? n.old ?? n.system_value ?? (slot && slot.value),
        _newVal: n.new_val ?? n.new ?? n.word_value ?? n.value,
        _tableLabel: n.table_title || (n.table_name ? resolveFriendlyTableLabel(n.table_name) : (n.source_location || '正文 / 附表')),
        _selected: true,
      };
    });
    const wordComments = rawComments.map((c, idx) => ({
      ...c,
      _uid: String(c.id || c.comment_id || `wc_${idx}`),
      _author: String(c.author || '外部审阅专家'),
      _content: String(c.comment_text ?? c.content ?? c.text ?? ''),
      _anchor: String(c.anchor_text ?? c.target_excerpt ?? ''),
      _chapterId: String(c.chapter_id || ''),
      _blockId: String(c.block_id || ''),
      _priority: String(c.priority || 'high'),
      _selected: true,
    }));

    // Smart initial tab: land on first non-empty tab
    let activeTab = 'text';
    if (textEdits.length > 0) activeTab = 'text';
    else if (numericDrifts.length > 0) activeTab = 'numeric';
    else if (wordComments.length > 0) activeTab = 'comments';

    STATE.roundtripState = {
      filename: filename || res.filename || '外部修订版.docx',
      exportId: res.export_id || '',
      matchedBlocksCount: Number(res.matched_blocks_count || 0),
      textEdits,
      numericDrifts,
      wordComments,
      blastRadius: res.blast_radius || null,
      activeTab,
      onlyUnlocked: false,
      lockAccepted: true,
      importToRequirements: true,
      createCommentPatches: false,
    };

    renderWordRoundtripModal();
    openModal({ rt: true });
  }

  function renderWordRoundtripModal() {
    const st = STATE.roundtripState;
    if (!st) return;
    const selTextCnt = st.textEdits.filter((x) => x._selected).length;
    const selNumCnt = st.numericDrifts.filter((x) => x._selected).length;
    const selComCnt = st.wordComments.filter((x) => x._selected).length;

    $('modal-title').textContent = `外部修订版 Word 全量回流台 · ${st.filename}`;

    const tabsHtml = `
      <div class="rt-tabs" id="rt-tabs-bar" role="tablist">
        <button type="button" class="rt-tab-btn ${st.activeTab === 'text' ? 'active' : ''}" id="rt-tab-text" onclick="switchRoundtripTab('text')">
          正文文本 Diff <span class="rt-tab-cnt">${st.textEdits.length}</span>
        </button>
        <button type="button" class="rt-tab-btn ${st.activeTab === 'numeric' ? 'active' : ''}" id="rt-tab-numeric" onclick="switchRoundtripTab('numeric')">
          表内数值漂移 <span class="rt-tab-cnt">${st.numericDrifts.length}</span>
        </button>
        <button type="button" class="rt-tab-btn ${st.activeTab === 'comments' ? 'active' : ''}" id="rt-tab-comments" onclick="switchRoundtripTab('comments')">
          外部专家批注 <span class="rt-tab-cnt">${st.wordComments.length}</span>
        </button>
        ${st.matchedBlocksCount > 0 ? `<span class="pill neutral" style="margin-left:auto;">已精准对齐 ${st.matchedBlocksCount} 段</span>` : ''}
      </div>`;

    let bodyContent = '';
    if (st.activeTab === 'text') {
      const visible = st.onlyUnlocked ? st.textEdits.filter((x) => !x._locked) : st.textEdits;
      bodyContent = `
        <div class="rt-toolbar">
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-xs" onclick="batchToggleRoundtripItems('text', true)">全选采纳</button>
            <button type="button" class="btn btn-xs" onclick="batchToggleRoundtripItems('text', false)">全不选</button>
            <label class="rt-check-label">
              <input type="checkbox" ${st.onlyUnlocked ? 'checked' : ''} onchange="toggleRoundtripOption('onlyUnlocked', this.checked)" />
              仅看未锁定段
            </label>
          </div>
          <label class="rt-check-label">
            <input type="checkbox" ${st.lockAccepted ? 'checked' : ''} onchange="toggleRoundtripOption('lockAccepted', this.checked)" />
            采纳后默认锁定该段（防 AI 覆写）
          </label>
        </div>
        ${visible.length ? `<div class="rt-card-list" id="rt-text-list">${visible.map((item) => {
          const blkLabel = resolveFriendlyBlockLabel({ block_id: item._blockId, chapter_id: item._chapterId, title: item.heading || item.title || item.block_title });
          const mm = String(item.match_method || item.match_kind || '').toLowerCase();
          const simRaw = Number(item.similarity ?? item.confidence);
          let confTxt = '段落对齐';
          if (mm === 'track_changes' || mm === 'xml_track') confTxt = '原生修订记录';
          else if (mm === 'heading' || mm === 'exact' || mm === 'heading_exact') confTxt = '标题精准锚定';
          else if (Number.isFinite(simRaw) && simRaw > 0) confTxt = `语义匹配 ${Math.round(simRaw > 1 ? simRaw : simRaw * 100)}%`;
          const diffHtml = renderWordDiffHtml(item._oldText, item._newText, item.diff_ops || item.word_diff);
          return `
            <div class="rt-edit-card ${item._selected ? 'is-selected' : ''} ${item._locked ? 'is-locked-card' : ''}">
              <div class="rt-edit-head">
                <label class="rt-edit-title-wrap" style="cursor:pointer;">
                  <input type="checkbox" ${item._selected ? 'checked' : ''} onchange="toggleRoundtripItem('text','${escJsArg(item._uid)}',this.checked)" />
                  <span>${escHtml(blkLabel)}</span>
                </label>
                <span style="display:inline-flex;gap:5px;align-items:center;flex-wrap:wrap;">
                  <span class="pill neutral">${escHtml(confTxt)}</span>
                  ${item._locked ? '<span class="pill ok">锁定段 · 自动转为建议卡</span>' : '<span class="pill green">✓ 采纳写入正文</span>'}
                </span>
              </div>
              <div class="rt-diff-box">${diffHtml}</div>
            </div>`;
        }).join('')}</div>` : `<div class="info-card empty-hint">${st.textEdits.length ? '当前筛选下无未锁定段改动，可取消勾选「仅看未锁定段」查看锁定段建议卡。' : '未检出外部正文文本修改。'}</div>`}`;
    } else if (st.activeTab === 'numeric') {
      bodyContent = `
        <div class="rt-toolbar">
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-xs" onclick="batchToggleRoundtripItems('numeric', true)">全选数值</button>
            <button type="button" class="btn btn-xs" onclick="batchToggleRoundtripItems('numeric', false)">全不选</button>
          </div>
          <span style="color:var(--ink-2);font-size:11.5px;">勾选后将自动串联计算图并实时预演下方影响半径</span>
        </div>
        ${st.numericDrifts.length ? `
          <div class="br-delta-wrap">
            <table class="br-delta-table" id="rt-numeric-table">
              <thead>
                <tr>
                  <th style="width:36px;">选</th>
                  <th>工程指标</th>
                  <th>系统现值</th>
                  <th>Word 改后值</th>
                  <th>差额 / 所在位置</th>
                </tr>
              </thead>
              <tbody>
                ${st.numericDrifts.map((item) => {
                  const oldTxt = formatValWithUnit(item._oldVal, item._unit);
                  const newTxt = formatValWithUnit(item._newVal, item._unit);
                  const dRaw = item.delta !== undefined && item.delta !== null
                    ? Number(item.delta)
                    : (Number(item._newVal) - Number(item._oldVal));
                  const dValid = Number.isFinite(dRaw);
                  const dCls = dValid && dRaw !== 0 ? (dRaw > 0 ? 'br-delta-pos' : 'br-delta-neg') : '';
                  const dTxt = dValid ? `${dRaw > 0 ? '+' : ''}${formatNum(dRaw)}${item._unit ? ' ' + item._unit : ''}` : '数值更新';
                  return `
                    <tr>
                      <td><input type="checkbox" ${item._selected ? 'checked' : ''} onchange="toggleRoundtripItem('numeric','${escJsArg(item._uid)}',this.checked)" /></td>
                      <td><strong>${escHtml(item._label)}</strong></td>
                      <td>${escHtml(oldTxt)}</td>
                      <td><strong>${escHtml(newTxt)}</strong></td>
                      <td class="${dCls}">${escHtml(dTxt)} <span style="color:var(--ink-3);font-weight:400;">· ${escHtml(item._tableLabel)}</span></td>
                    </tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
          ${renderCompactBlastStripHtml(st.blastRadius, 'rt-blast-strip')}` : `<div class="info-card empty-hint">未检出外部表内或正文指标数值漂移。</div>`}`;
    } else {
      bodyContent = `
        <div class="rt-toolbar">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-xs" onclick="batchToggleRoundtripItems('comments', true)">全选批注</button>
            <button type="button" class="btn btn-xs" onclick="batchToggleRoundtripItems('comments', false)">全不选</button>
            <label class="rt-check-label">
              <input type="checkbox" ${st.importToRequirements ? 'checked' : ''} onchange="toggleRoundtripOption('importToRequirements', this.checked)" />
              转入审校台「定性意见台账」（默认）
            </label>
          </div>
          <label class="rt-check-label">
            <input type="checkbox" ${st.createCommentPatches ? 'checked' : ''} onchange="toggleRoundtripOption('createCommentPatches', this.checked)" />
            同时在正文挂建议卡
          </label>
        </div>
        ${st.wordComments.length ? `<div class="rt-card-list" id="rt-comments-list">${st.wordComments.map((c) => {
          const loc = resolveFriendlyBlockLabel({ block_id: c._blockId, chapter_id: c._chapterId, title: c.block_title || '' });
          return `
            <div class="rt-edit-card ${c._selected ? 'is-selected' : ''}">
              <div class="rt-edit-head">
                <label class="rt-edit-title-wrap" style="cursor:pointer;">
                  <input type="checkbox" ${c._selected ? 'checked' : ''} onchange="toggleRoundtripItem('comments','${escJsArg(c._uid)}',this.checked)" />
                  <span>${escHtml(c._author)}</span>
                  <span class="pill neutral">${escHtml(loc)}</span>
                </label>
                <select class="wselect" style="font-size:11.5px;padding:2px 6px;" onchange="setRoundtripCommentPriority('${escJsArg(c._uid)}', this.value)">
                  <option value="normal" ${c._priority === 'normal' ? 'selected' : ''}>普通意见</option>
                  <option value="high" ${c._priority === 'high' ? 'selected' : ''}>高优意见</option>
                  <option value="blocker" ${c._priority === 'blocker' ? 'selected' : ''}>阻断导出</option>
                </select>
              </div>
              ${c._anchor ? `<div class="comment-anchor" style="margin-bottom:4px;">原文锚点：「${escHtml(c._anchor.slice(0, 90))}${c._anchor.length > 90 ? '…' : ''}」</div>` : ''}
              <div style="font-size:12.5px;color:var(--ink);line-height:1.55;">${escHtml(c._content)}</div>
            </div>`;
        }).join('')}</div>` : `<div class="info-card empty-hint">该修订版 Word 中未检出外部专家批注。</div>`}`;
    }

    $('modal-body').innerHTML = `${tabsHtml}${bodyContent}`;
    const totalSel = selTextCnt + selNumCnt + selComCnt;
    $('modal-foot').innerHTML = `
      <span class="rt-foot-summary" id="rt-foot-summary">已选：正文 ${selTextCnt} 处 · 数值 ${selNumCnt} 处 · 批注 ${selComCnt} 条</span>
      <button type="button" class="btn" onclick="closeModal()">取消</button>
      <button type="button" class="btn btn-terra" id="btn-rt-apply" ${totalSel === 0 ? 'disabled' : ''} onclick="submitWordRoundtripApply()">✓ 确认回流并同步全篇</button>`;
  }

  function switchRoundtripTab(tab) {
    if (!STATE.roundtripState) return;
    STATE.roundtripState.activeTab = tab;
    renderWordRoundtripModal();
  }

  function toggleRoundtripItem(bucket, uid, checked) {
    const st = STATE.roundtripState;
    if (!st) return;
    const arr = bucket === 'text' ? st.textEdits : (bucket === 'numeric' ? st.numericDrifts : st.wordComments);
    const it = arr.find((x) => x._uid === uid);
    if (it) it._selected = Boolean(checked);
    renderWordRoundtripModal();
    if (bucket === 'numeric') refreshRoundtripBlastPreview();
  }

  function batchToggleRoundtripItems(bucket, checked) {
    const st = STATE.roundtripState;
    if (!st) return;
    const arr = bucket === 'text' ? st.textEdits : (bucket === 'numeric' ? st.numericDrifts : st.wordComments);
    arr.forEach((x) => { x._selected = Boolean(checked); });
    renderWordRoundtripModal();
    if (bucket === 'numeric') refreshRoundtripBlastPreview();
  }

  function toggleRoundtripOption(key, val) {
    if (!STATE.roundtripState) return;
    STATE.roundtripState[key] = Boolean(val);
    renderWordRoundtripModal();
  }

  function setRoundtripCommentPriority(uid, priority) {
    const st = STATE.roundtripState;
    if (!st) return;
    const it = st.wordComments.find((x) => x._uid === uid);
    if (it) it._priority = priority || 'normal';
  }

  async function refreshRoundtripBlastPreview() {
    const st = STATE.roundtripState;
    if (!st) return;
    const scalars = {};
    st.numericDrifts.filter((x) => x._selected && x._slotKey).forEach((x) => {
      scalars[x._slotKey] = parseSlotInputValue(STATE.slotMap[x._slotKey], x._newVal);
    });
    if (!Object.keys(scalars).length) {
      st.blastRadius = { changed_scalars: [], changed_tables: [], flipped_assertions: [], invalidated_claims: [], locked_block_suggestions: [] };
      if (st.activeTab === 'numeric') renderWordRoundtripModal();
      return;
    }
    const sim = await simulateDagPatch({ scalars });
    if (sim.ok && sim.data && sim.data.blast_radius && STATE.roundtripState === st) {
      st.blastRadius = sim.data.blast_radius;
      if (st.activeTab === 'numeric') renderWordRoundtripModal();
    }
  }

  async function submitWordRoundtripApply() {
    const st = STATE.roundtripState;
    if (!st || !STATE.projectId) return;
    const btn = $('btn-rt-apply');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 正在回流同步...'; }

    const selTexts = st.textEdits.filter((x) => x._selected);
    const selNums = st.numericDrifts.filter((x) => x._selected);
    const selComments = st.wordComments.filter((x) => x._selected);
    const numKeys = selNums.map((x) => x._slotKey).filter(Boolean);

    try {
      const res = await apiFetch(projApi('docx/roundtrip-apply'), {
        method: 'POST',
        body: {
          export_id: st.exportId,
          accepted_text_ids: selTexts.map((x) => x.id || x.edit_id || x._blockId).filter(Boolean),
          accepted_texts: selTexts.map((x) => ({
            id: x.id || x.edit_id || x._uid,
            block_id: x._blockId,
            chapter_id: x._chapterId,
            new_text: x._newText,
            new_html: x.new_html || undefined,
          })),
          accepted_numeric_keys: numKeys,
          accepted_numerics: selNums.map((x) => ({
            slot_key: x._slotKey,
            value: parseSlotInputValue(STATE.slotMap[x._slotKey], x._newVal),
            old_val: x._oldVal,
            new_val: x._newVal,
          })),
          accepted_comment_ids: selComments.map((x) => x.id || x.comment_id || x._uid),
          accepted_comments: selComments.map((x) => ({
            id: x.id || x.comment_id || x._uid,
            author: x._author,
            content: x._content,
            chapter_id: x._chapterId,
            block_id: x._blockId,
            anchor_text: x._anchor,
            priority: x._priority,
          })),
          import_comments_to_requirements: Boolean(st.importToRequirements),
          create_comment_patches: Boolean(st.createCommentPatches),
          lock_accepted: Boolean(st.lockAccepted),
          base_versions: buildSlotBaseVersionsMap(numKeys),
        },
      });
      STATE.roundtripState = null;
      closeModal();
      STATE.revisionMode = true;
      $('btn-rev-mode')?.classList.add('active');
      await Promise.all([
        fetchSlots(),
        refreshChaptersSummary(),
        refreshInterfaces(),
        fetchRequirements(),
        fetchImportedComments(),
        fetchStandardTables(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
      ]);
      renderParamsTable();
      renderLeftRail();
      renderVitals();
      renderAuditPanel();
      if (selComments.length > 0) {
        switchRightTab('audit');
        setTimeout(() => scrollToAuditCard('audit-comments-card', 'comments'), 80);
      }
      const tCnt = res.applied_texts ?? selTexts.length;
      const reqCnt = Array.isArray(res.created_requirements) ? res.created_requirements.length : selComments.length;
      toast(`Word 全量回流完成：正文 ${tCnt} 处 · 数值 ${selNums.length} 处 · 意见入台账 ${reqCnt} 条`, 4200);
    } catch (err) {
      if (isVersionConflictError(err)) {
        const rawPayload = err.payload || {};
        const firstConflict = Array.isArray(rawPayload.conflicts) && rawPayload.conflicts[0] ? rawPayload.conflicts[0] : null;
        const sk = (firstConflict && firstConflict.slot_key) || numKeys[0] || '';
        const curSlot = sk ? STATE.slotMap[sk] : null;
        const picked = selNums.find((x) => x._slotKey === sk);
        openConflictMergeModal({
          kind: 'slot',
          projectId: STATE.projectId,
          slotKey: sk,
          slotLabel: (curSlot && curSlot.label) || resolveFriendlySlotLabel(sk),
          unit: (curSlot && curSlot.unit) || '',
          myValue: picked ? picked._newVal : '',
          extra: { skipSimulate: true },
          payload: firstConflict && !rawPayload.server_slot
            ? {
                ...rawPayload,
                current_version: firstConflict.current_version ?? rawPayload.current_version,
                base_version: firstConflict.base_version ?? rawPayload.base_version,
                server_slot: { slot_key: sk, value: firstConflict.server_value ?? firstConflict.current_value, version: firstConflict.current_version, updated_at: firstConflict.updated_at || '' },
              }
            : rawPayload,
        });
      } else {
        toast(`Word 回流提交失败：${err.message}`, 4000);
        if (btn) { btn.disabled = false; btn.textContent = '✓ 确认回流并同步全篇'; }
      }
    }
  }

  /* ---- Excel Semantic Ingest Preview Modal ---- */
  function triggerExcelSemanticImport() {
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    const inp = $('excel-semantic-input');
    if (inp) {
      inp.value = '';
      inp.click();
    }
  }

  async function handleExcelSemanticSelected(input) {
    const file = input && input.files && input.files[0];
    if (!file || STATE.isImportingExcel) return;
    STATE.isImportingExcel = true;
    const btn = $('btn-excel-semantic-import');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 解析中...'; }

    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await runUploadWithProgressModal({
        url: projApi('excel/preview-diff'),
        formData: fd,
        files: [file],
        iconName: 'chart',
        title: 'Excel 语义底稿智能摄入预演',
        steps: [
          '1. 上传客户 Excel',
          '2. 双读公式与计算值并展开合并格',
          '3. 隔离合计/小计行与表头语义映射',
          '4. 生成语义主键 Diff 与影响半径',
        ],
        step1Desc: `正在安全上传《${file.name}》`,
        step2Desc: '正在同时读取原始公式与计算值，自动展开合并单元格…',
        step3Desc: '正在识别并隔离小计/合计行防双算，匹配列语义映射…',
        step4Desc: '正在按主键对比现有数据并试算计算图影响半径…',
        hint: '预览阶段绝不落库，您确认表头映射与变更行后再提交同步…',
      });
      openExcelIngestModal(res || {}, file.name);
    } catch (err) {
      toast(`Excel 语义摄入解析失败：${err.message}`, 4000);
    } finally {
      STATE.isImportingExcel = false;
      if (btn) { btn.disabled = false; btn.innerHTML = `${uiIco('chart')}<span>语义导入 Excel</span>`; }
    }
  }

  function openExcelIngestModal(res, filename) {
    const rawDiffs = Array.isArray(res.semantic_diffs) ? res.semantic_diffs : [];
    const diffs = rawDiffs.map((d, idx) => ({
      ...d,
      _uid: String(d.id || d.row_pk || `xl_${idx}`),
      _selected: true,
    }));
    STATE.excelIngestState = {
      filename: filename || res.filename || '导入底稿.xlsx',
      tableName: res.table_name || 'cost_items',
      headerMapping: (res.header_mapping && typeof res.header_mapping === 'object') ? { ...res.header_mapping } : {},
      cachedHeaders: new Set(Array.isArray(res.cached_headers) ? res.cached_headers : []),
      unmappedHeaders: Array.isArray(res.unmapped_headers) ? res.unmapped_headers : [],
      subtotalChecks: Array.isArray(res.subtotal_checks) ? res.subtotal_checks : [],
      diffs,
      blastRadius: res.blast_radius || null,
    };
    renderExcelIngestModal();
    openModal({ rt: true });
  }

  function formatExcelFieldLabel(key) {
    const map = {
      name: '项目/单体名称', item_name: '费用项名称', building_name: '单体名称',
      area: '建筑面积', gfa: '建筑面积', above_ground_area: '地上建筑面积', underground_area: '地下建筑面积',
      floors: '层数', height: '建筑高度', unit_price: '单方造价', amount: '合价（万元）',
      cost: '费用（万元）', qty: '数量', unit: '单位', remark: '备注', category: '类别',
    };
    const k = String(key || '').trim();
    if (map[k]) return map[k];
    return resolveFriendlySlotLabel(k);
  }

  function renderExcelIngestModal() {
    const st = STATE.excelIngestState;
    if (!st) return;
    const selCnt = st.diffs.filter((d) => d._selected).length;
    const tblLabel = resolveFriendlyTableLabel(st.tableName);
    $('modal-title').textContent = `Excel 语义摄入预览 · ${st.filename}`;

    const mapEntries = Object.entries(st.headerMapping || {});
    const mapHtml = `
      <div class="br-sec">
        <div class="br-sec-title">
          <span>目标语义表：${escHtml(tblLabel)}（表头语义映射 ${mapEntries.length} 列）</span>
          ${st.unmappedHeaders.length ? `<span class="pill warn">${st.unmappedHeaders.length} 列未映射（自动保留跳过）</span>` : '<span class="pill green">全部关键列已映射</span>'}
        </div>
        <div class="xl-map-grid" id="xl-header-map-grid">
          ${mapEntries.length ? mapEntries.map(([orig, sem]) => `
            <span class="xl-map-chip ${st.cachedHeaders.has(orig) ? 'is-cached' : ''}">
              <span>${escHtml(orig)}</span>
              <span style="color:var(--ink-3);">→</span>
              <strong>${escHtml(formatExcelFieldLabel(sem))}</strong>
              ${st.cachedHeaders.has(orig) ? '<span style="color:#1F5B42;font-weight:700;">✓</span>' : ''}
            </span>`).join('') : '<span style="font-size:12px;color:var(--ink-3);">使用默认语义列顺序</span>'}
        </div>
      </div>`;

    let subtotalHtml = '';
    if (st.subtotalChecks.length) {
      const hasMismatch = st.subtotalChecks.some((sc) => sc && sc.matched === false);
      subtotalHtml = `
        <div class="xl-subtotal-box ${hasMismatch ? 'has-warn' : ''}" id="xl-subtotal-box">
          <strong>${hasMismatch ? '合计/小计行对账提醒' : '✓ 合计/小计行防双算隔离通过'}：</strong>
          已识别并隔离 <strong>${st.subtotalChecks.length}</strong> 行小计/合计行（仅对账，绝不参与叶子行重复累加）。
          ${st.subtotalChecks.slice(0, 3).map((sc) => {
            const lbl = sc.row_label || sc.label || '合计行';
            const ok = sc.matched !== false;
            const detail = ok
              ? `「${lbl}」对账一致`
              : `「${lbl}」表内值 ${formatNum(sc.reported_value)} vs 叶子汇总 ${formatNum(sc.computed_value)}`;
            return `<div style="margin-top:3px;">· ${escHtml(detail)}</div>`;
          }).join('')}
        </div>`;
    }

    const kindMeta = {
      ADDED: ['green', '新增'],
      MODIFIED: ['ok', '变更'],
      REMOVED: ['err', '删行'],
      FORMULA_CHANGED: ['warn', '公式变更'],
    };

    const diffsTableHtml = st.diffs.length ? `
      <div class="br-sec">
        <div class="br-sec-title">
          <span>语义主键变更明细（共 ${st.diffs.length} 项）</span>
          <span style="display:inline-flex;gap:5px;">
            <button type="button" class="btn btn-xs" onclick="toggleAllExcelDiffRows(true)">全选</button>
            <button type="button" class="btn btn-xs" onclick="toggleAllExcelDiffRows(false)">全不选</button>
          </span>
        </div>
        <div class="br-delta-wrap">
          <table class="br-delta-table" id="xl-diffs-table">
            <thead>
              <tr>
                <th style="width:36px;">选</th>
                <th>变动类型</th>
                <th>行名称（主键）</th>
                <th>变动字段与数值</th>
              </tr>
            </thead>
            <tbody>
              ${st.diffs.map((d) => {
                const k = String(d.change_type || d.kind || 'MODIFIED').toUpperCase();
                const [pCls, pTxt] = kindMeta[k] || ['neutral', k];
                const pkLabel = d.row_label || d.display_name || d.row_pk || '数据行';
                const changes = Array.isArray(d.field_changes) ? d.field_changes : [];
                const changeDesc = changes.length
                  ? changes.map((fc) => `${formatExcelFieldLabel(fc.field || fc.col)}：${formatNum(fc.old)} → ${formatNum(fc.new)}`).join('；')
                  : (d.summary || (d.formula ? `含公式 ${d.formula}` : '整行同步更新'));
                return `
                  <tr>
                    <td><input type="checkbox" ${d._selected ? 'checked' : ''} onchange="toggleExcelDiffRow('${escJsArg(d._uid)}', this.checked)" /></td>
                    <td><span class="pill ${pCls}">${escHtml(pTxt)}</span></td>
                    <td><strong>${escHtml(pkLabel)}</strong></td>
                    <td>${escHtml(changeDesc)}</td>
                  </tr>`;
              }).join('')}
            </tbody>
          </table>
        </div>
      </div>` : `<div class="info-card empty-hint">该 Excel 与当前语义表数据完全一致，无新增或变动行。</div>`;

    $('modal-body').innerHTML = `
      ${mapHtml}
      ${subtotalHtml}
      ${diffsTableHtml}
      ${renderCompactBlastStripHtml(st.blastRadius, 'xl-blast-strip')}`;

    $('modal-foot').innerHTML = `
      <span class="rt-foot-summary">已选入库：${selCnt} / ${st.diffs.length} 行</span>
      <button type="button" class="btn" onclick="closeModal()">取消</button>
      <button type="button" class="btn btn-dark" id="btn-excel-commit" ${selCnt === 0 ? 'disabled' : ''} onclick="submitExcelCommitDiff()">✓ 确认导入并同步计算图</button>`;
  }

  function toggleExcelDiffRow(uid, checked) {
    const st = STATE.excelIngestState;
    if (!st) return;
    const row = st.diffs.find((d) => d._uid === uid);
    if (row) row._selected = Boolean(checked);
    renderExcelIngestModal();
  }

  function toggleAllExcelDiffRows(checked) {
    const st = STATE.excelIngestState;
    if (!st) return;
    st.diffs.forEach((d) => { d._selected = Boolean(checked); });
    renderExcelIngestModal();
  }

  async function submitExcelCommitDiff() {
    const st = STATE.excelIngestState;
    if (!st || !STATE.projectId) return;
    const btn = $('btn-excel-commit');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 同步落盘中...'; }

    const accepted = st.diffs.filter((d) => d._selected).map(({ _uid, _selected, ...rest }) => rest);
    try {
      await apiFetch(projApi('excel/commit-diff'), {
        method: 'POST',
        body: {
          table_name: st.tableName,
          accepted_diffs: accepted,
          header_mapping: st.headerMapping,
          base_versions: buildSlotBaseVersionsMap(Object.keys(STATE.slotMap || {})),
          reason: `Excel 语义导入（${st.filename}）`,
        },
      });
      STATE.excelIngestState = null;
      closeModal();
      await Promise.all([
        fetchSlots(),
        fetchStandardTables(),
        refreshChaptersSummary(),
        refreshInterfaces(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
      ]);
      renderParamsTable();
      renderLeftRail();
      renderVitals();
      renderProgressView();
      toast(`已语义导入 ${accepted.length} 行并同步全篇计算图（表头映射已缓存）`, 4000);
    } catch (err) {
      if (isVersionConflictError(err)) {
        const rawPayload = err.payload || {};
        const firstConflict = Array.isArray(rawPayload.conflicts) && rawPayload.conflicts[0] ? rawPayload.conflicts[0] : null;
        const sk = (firstConflict && firstConflict.slot_key) || Object.keys(STATE.slotMap || {})[0] || '';
        const curSlot = sk ? STATE.slotMap[sk] : null;
        openConflictMergeModal({
          kind: 'slot',
          projectId: STATE.projectId,
          slotKey: sk,
          slotLabel: (curSlot && curSlot.label) || resolveFriendlySlotLabel(sk),
          unit: (curSlot && curSlot.unit) || '',
          myValue: (firstConflict && firstConflict.my_value) ?? '',
          extra: { skipSimulate: true },
          payload: firstConflict && !rawPayload.server_slot
            ? {
                ...rawPayload,
                current_version: firstConflict.current_version ?? rawPayload.current_version,
                base_version: firstConflict.base_version ?? rawPayload.base_version,
                server_slot: { slot_key: sk, value: firstConflict.server_value ?? firstConflict.current_value, version: firstConflict.current_version, updated_at: firstConflict.updated_at || '' },
              }
            : rawPayload,
        });
      } else {
        toast(`Excel 语义提交失败：${err.message}`, 4000);
        if (btn) { btn.disabled = false; btn.textContent = '✓ 确认导入并同步计算图'; }
      }
    }
  }

  /* ---- Audit Desk: Requirements & Unmapped Notes ---- */
  async function fetchRequirements() {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('requirements'));
      if (res && Array.isArray(res.requirements)) {
        STATE.requirements = res.requirements;
        renderRequirementsAndComments();
      }
    } catch (_) {}
  }

  async function fetchUnmappedNotes() {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('unmapped-notes'));
      if (res && Array.isArray(res.notes)) {
        STATE.unmappedNotes = res.notes;
        renderUnmappedNotesList();
      }
    } catch (_) {}
  }

  function toggleAddRequirementForm() {
    STATE.reqFormOpen = !STATE.reqFormOpen;
    if (STATE.reqFormOpen) toggleAuditSection('comments', true);
    renderRequirementAddForm();
  }

  function renderRequirementAddForm() {
    const form = $('req-add-form');
    if (!form) return;
    if (!STATE.reqFormOpen) {
      form.style.display = 'none';
      form.innerHTML = '';
      return;
    }
    const chOpts = [
      `<option value="">全篇 / 通用意见</option>`,
      ...(STATE.chapters || []).map((c) => `<option value="${escAttr(c.id)}" ${c.id === STATE.activeChapterId ? 'selected' : ''}>${escHtml(c.num ? `第${c.num}章 ${c.title}` : (c.title || c.id))}</option>`),
    ].join('');
    form.style.display = 'flex';
    form.innerHTML = `
      <textarea id="req-new-content" rows="2" placeholder="输入甲方或专家定性评审意见（如：补充古树保护专项措施与造价包干说明）…"></textarea>
      <div class="audit-inline-form-row">
        <select id="req-new-chapter" style="flex:1;min-width:110px;">${chOpts}</select>
        <select id="req-new-priority" style="width:96px;">
          <option value="normal">普通意见</option>
          <option value="high" selected>高优意见</option>
          <option value="blocker">阻断导出</option>
        </select>
        <button type="button" class="btn btn-xs btn-dark" id="btn-save-req" onclick="submitNewRequirement()">保存登记</button>
        <button type="button" class="btn btn-xs" onclick="toggleAddRequirementForm()">取消</button>
      </div>`;
  }

  async function submitNewRequirement() {
    if (!STATE.projectId) return;
    const content = ($('req-new-content')?.value || '').trim();
    if (!content) {
      toast('请填写定性评审意见内容');
      return;
    }
    const chapterId = $('req-new-chapter')?.value || '';
    const priority = $('req-new-priority')?.value || 'high';
    const btn = $('btn-save-req');
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      const res = await apiFetch(projApi('requirements'), {
        method: 'POST',
        body: {
          content,
          chapter_id: chapterId,
          priority,
          source_type: 'manual',
          author: STATE.presenceHolderName || '项目总工',
        },
      });
      const created = (res && res.requirement) || res;
      if (created && created.id) {
        STATE.requirements = [created, ...(STATE.requirements || [])];
      } else {
        await fetchRequirements();
      }
      STATE.reqFormOpen = false;
      renderRequirementAddForm();
      renderAuditPanel();
      toast('已登记定性评审意见');
    } catch (err) {
      toast(`登记意见失败：${err.message}`, 3600);
      if (btn) { btn.disabled = false; btn.textContent = '保存登记'; }
    }
  }

  async function updateRequirementStatus(reqId, nextStatus) {
    if (!STATE.projectId || !reqId) return;
    const cur = (STATE.requirements || []).find((r) => r.id === reqId);
    const noteMap = { drafted: '已按评审意见修改对应段落', resolved: '已复核确认核销闭环', open: '' };
    try {
      const res = await apiFetch(projApi(`requirements/${encodeURIComponent(reqId)}`), {
        method: 'PATCH',
        body: {
          status: nextStatus,
          resolution_note: noteMap[nextStatus] ?? undefined,
          base_version: (cur && typeof cur.version === 'number') ? cur.version : undefined,
        },
      });
      const updated = (res && res.requirement) || null;
      if (updated) {
        STATE.requirements = (STATE.requirements || []).map((r) => (r.id === reqId ? updated : r));
      } else if (cur) {
        cur.status = nextStatus;
      }
      renderAuditPanel();
      const lbl = nextStatus === 'resolved' ? '已核销' : (nextStatus === 'drafted' ? '已回应' : '待处理');
      toast(`意见状态已更新为「${lbl}」`);
    } catch (err) {
      toast(`更新意见状态失败：${err.message}`, 3600);
    }
  }

  async function deleteRequirementItem(reqId) {
    if (!STATE.projectId || !reqId) return;
    try {
      await apiFetch(projApi(`requirements/${encodeURIComponent(reqId)}`), { method: 'DELETE' });
      STATE.requirements = (STATE.requirements || []).filter((r) => r.id !== reqId);
      renderAuditPanel();
      toast('已删除该条意见记录');
    } catch (err) {
      toast(`删除意见失败：${err.message}`, 3600);
    }
  }

  function renderRequirementsAndComments() {
    renderRequirementAddForm();
    const reqBox = $('requirements-list');
    const comBox = $('docx-comments-list');
    const pill = $('comments-count-pill');

    const reqs = Array.isArray(STATE.requirements) ? STATE.requirements : [];
    const legacyComments = Array.isArray(STATE.importedComments) ? STATE.importedComments : [];
    const openReqs = reqs.filter((r) => {
      const s = String(r.status || 'open').toLowerCase();
      return s !== 'resolved' && s !== 'wontfix';
    }).length;
    const pendingLeg = legacyComments.filter((c) => {
      const s = String(c.status || '').toLowerCase();
      return s !== 'accepted' && s !== 'dismissed';
    }).length;
    const totalPending = openReqs + pendingLeg;

    if (pill) {
      pill.textContent = totalPending > 0 ? `${totalPending} 条待办` : (reqs.length + legacyComments.length > 0 ? '全部已闭环' : '0 条待办');
      pill.className = `pill ${totalPending > 0 ? 'warn' : ((reqs.length + legacyComments.length) > 0 ? 'green' : 'neutral')}`;
    }

    const srcLabels = { docx_comment: 'Word 批注', meeting_minutes: '会议纪要', review_link: '评审链接', manual: '人工登记' };
    const stMeta = {
      open: ['warn', '待处理'],
      drafted: ['ok', '已回应'],
      resolved: ['green', '已核销'],
      wontfix: ['neutral', '无需改动'],
    };

    if (reqBox) {
      reqBox.innerHTML = reqs.map((r) => {
        const st = String(r.status || 'open').toLowerCase();
        const isBlocker = String(r.priority || '').toLowerCase() === 'blocker';
        const isHigh = String(r.priority || '').toLowerCase() === 'high';
        const [stCls, stTxt] = stMeta[st] || ['neutral', st];
        const chLabel = r.chapter_id ? resolveChapterFriendlyTitle(r.chapter_id) : '全篇';
        const srcTxt = srcLabels[r.source_type] || '定性意见';
        return `
          <div class="req-card ${isBlocker && st !== 'resolved' ? 'is-blocker' : ''} ${st === 'resolved' ? 'is-resolved' : ''}" data-req-id="${escAttr(r.id)}">
            <div class="req-head">
              <span style="display:inline-flex;gap:5px;align-items:center;flex-wrap:wrap;">
                <span class="pill neutral">${escHtml(srcTxt)}</span>
                ${isBlocker ? '<span class="pill err">阻断导出</span>' : (isHigh ? '<span class="pill warn">高优</span>' : '')}
                <strong style="font-size:12px;">${escHtml(r.author || '评审专家')}</strong>
              </span>
              <span class="pill ${stCls}">${stTxt}</span>
            </div>
            <div class="req-body-txt">${escHtml(r.content || '')}</div>
            ${r.resolution_note ? `<div class="req-res-note">处理说明：${escHtml(r.resolution_note)}</div>` : ''}
            <div class="rubric-actions" style="align-items:center;">
              <span style="font-size:11.5px;color:var(--ink-3);">${escHtml(chLabel)}</span>
              ${r.chapter_id ? `<button type="button" class="btn btn-xs" onclick="${r.block_id ? `jumpToBlock('${escJsArg(r.chapter_id)}','${escJsArg(r.block_id)}')` : `loadChapter('${escJsArg(r.chapter_id)}')`}">定位 →</button>` : ''}
              ${st === 'open' ? `<button type="button" class="btn btn-xs btn-slate" onclick="updateRequirementStatus('${escJsArg(r.id)}','drafted')">已回应</button>` : ''}
              ${st !== 'resolved' ? `<button type="button" class="btn btn-xs btn-dark" onclick="updateRequirementStatus('${escJsArg(r.id)}','resolved')">✓ 已核销</button>` : `<button type="button" class="btn btn-xs" onclick="updateRequirementStatus('${escJsArg(r.id)}','open')">重开</button>`}
              <button type="button" class="btn btn-xs" style="margin-left:auto;" onclick="deleteRequirementItem('${escJsArg(r.id)}')" title="删除该意见">${uiIco('trash', 'ui-ico-xs')}</button>
            </div>
          </div>`;
      }).join('');
    }

    if (!comBox) return;
    if (!legacyComments.length) {
      comBox.innerHTML = reqs.length
        ? ''
        : `<div class="empty-hint" style="padding:6px 4px;text-align:left;">可点击「＋ 登记意见」记录定性评审要求，或点「导入修订版 Word」一键回流外部 WPS/Word 改字、表内改数与批注。</div>`;
      return;
    }

    comBox.innerHTML = legacyComments.map((c, idx) => {
      const st = String(c.status || '').toLowerCase();
      const isAccepted = st === 'accepted';
      const isDismissed = st === 'dismissed';
      const hasSug = Boolean(c.suggestion_created || c.suggestion || c.suggestion_id);
      const hasTarget = Boolean(c.chapter_id && c.block_id);
      const dateStr = (c.date || c.created_at) ? String(c.date || c.created_at).slice(0, 10) : '';
      const anchor = c.anchor_text || c.target_excerpt || '';
      const pillCls = isAccepted ? 'green' : (isDismissed ? 'neutral' : (hasSug ? 'ok' : (hasTarget ? 'ok' : 'warn')));
      const pillTxt = isAccepted ? '✓ 已采纳修订' : (isDismissed ? '已忽略' : (hasSug ? '已生成建议卡' : (hasTarget ? '已定位段落' : '待手动定位')));
      return `
        <div class="comment-item ${hasSug || isAccepted ? '' : 'pending-match'}">
          <div class="comment-meta">
            <span class="comment-author">${idx + 1}. ${escHtml(c.author || '审阅专家')}${dateStr ? ` <span style="font-weight:400;color:var(--ink-3);font-size:11.5px;">· ${escHtml(dateStr)}</span>` : ''}</span>
            <span class="pill ${pillCls}">${pillTxt}</span>
          </div>
          ${anchor ? `<div class="comment-anchor">原文锚点：「${escHtml(String(anchor).slice(0, 80))}${String(anchor).length > 80 ? '…' : ''}」</div>` : ''}
          <div class="comment-text">${escHtml(c.comment_text || '')}</div>
          ${c.ai_fallback_reason ? `<div style="font-size:11.5px;color:var(--tone-terra);margin-bottom:4px;">AI 提示：${escHtml(c.ai_fallback_reason)}</div>` : ''}
          <div class="rubric-actions" style="align-items:center;">
            <span style="font-size:11.5px;color:var(--ink-3);">${escHtml(resolveChapterFriendlyTitle(c.chapter_id || c.chapter_hint))}${c.block_title ? ` · ${escHtml(c.block_title)}` : ''}</span>
            ${hasTarget ? `<button class="btn btn-xs btn-slate" style="margin-left:auto;" onclick="jumpToCommentSuggestion('${escAttr(c.chapter_id)}','${escAttr(c.block_id)}')">${isAccepted || isDismissed ? '定位段落 →' : '定位建议卡 →'}</button>` : ''}
          </div>
        </div>`;
    }).join('');
  }

  function renderDocxCommentsList() {
    renderRequirementsAndComments();
  }

  function toggleAddUnmappedForm() {
    STATE.unmappedFormOpen = !STATE.unmappedFormOpen;
    if (STATE.unmappedFormOpen) toggleAuditSection('unmapped', true);
    renderUnmappedAddForm();
  }

  function renderUnmappedAddForm() {
    const form = $('unmapped-add-form');
    if (!form) return;
    if (!STATE.unmappedFormOpen) {
      form.style.display = 'none';
      form.innerHTML = '';
      return;
    }
    const chOpts = [
      `<option value="">全篇 / 通用背景</option>`,
      ...(STATE.chapters || []).map((c) => `<option value="${escAttr(c.id)}" ${c.id === STATE.activeChapterId ? 'selected' : ''}>${escHtml(c.num ? `第${c.num}章 ${c.title}` : (c.title || c.id))}</option>`),
    ].join('');
    form.style.display = 'flex';
    form.innerHTML = `
      <input type="text" id="unmapped-new-summary" placeholder="补充事实概要（如：用地东南角存在 2 株二级古槐需避让 5 米）" />
      <textarea id="unmapped-new-quote" rows="2" placeholder="原文摘录或会议纪要来源（选填）…"></textarea>
      <div class="audit-inline-form-row">
        <select id="unmapped-new-chapter" style="flex:1;">${chOpts}</select>
        <button type="button" class="btn btn-xs btn-dark" id="btn-save-unmapped" onclick="submitNewUnmappedNote()">保存备忘</button>
        <button type="button" class="btn btn-xs" onclick="toggleAddUnmappedForm()">取消</button>
      </div>`;
  }

  async function submitNewUnmappedNote() {
    if (!STATE.projectId) return;
    const summary = ($('unmapped-new-summary')?.value || '').trim();
    if (!summary) {
      toast('请填写补充事实概要');
      return;
    }
    const rawQuote = ($('unmapped-new-quote')?.value || '').trim();
    const chapterId = $('unmapped-new-chapter')?.value || '';
    const btn = $('btn-save-unmapped');
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      const res = await apiFetch(projApi('unmapped-notes'), {
        method: 'POST',
        body: {
          summary,
          raw_quote: rawQuote,
          chapter_id: chapterId,
          source_file: '人工现场踏勘/备忘',
        },
      });
      const created = (res && res.note) || res;
      if (created && created.id) {
        STATE.unmappedNotes = [created, ...(STATE.unmappedNotes || [])];
      } else {
        await fetchUnmappedNotes();
      }
      STATE.unmappedFormOpen = false;
      renderUnmappedNotesList();
      toast('已记录补充事实备忘');
    } catch (err) {
      toast(`保存补充事实失败：${err.message}`, 3600);
      if (btn) { btn.disabled = false; btn.textContent = '保存备忘'; }
    }
  }

  async function insertUnmappedNoteToChapter(noteId) {
    const note = (STATE.unmappedNotes || []).find((n) => n.id === noteId);
    if (!note) return;
    const targetCh = note.chapter_id || STATE.activeChapterId;
    if (targetCh && targetCh !== STATE.activeChapterId) {
      await loadChapter(targetCh);
    } else if (STATE.view !== 'editor') {
      switchView('editor', { skipReload: true });
    }
    switchRightTab('assistant');
    const inp = $('chat-input');
    const promptTxt = `请将以下补充事实自然融入当前章节合适段落（不覆盖锁定段，严格遵守公文风格）：${note.summary}${note.raw_quote ? `（原文依据：${note.raw_quote}）` : ''}`;
    if (inp) {
      inp.value = promptTxt;
      inp.focus();
    }
    toast(`已定位至「${resolveChapterFriendlyTitle(targetCh)}」并填入 AI 副驾提示`);
  }

  async function archiveUnmappedNote(noteId) {
    if (!STATE.projectId || !noteId) return;
    try {
      const res = await apiFetch(projApi(`unmapped-notes/${encodeURIComponent(noteId)}`), {
        method: 'PATCH',
        body: { status: 'archived' },
      });
      const updated = (res && res.note) || null;
      STATE.unmappedNotes = (STATE.unmappedNotes || []).map((n) => (n.id === noteId ? (updated || { ...n, status: 'archived' }) : n));
      renderUnmappedNotesList();
      toast('已标记该条补充事实为「已吸收」');
    } catch (err) {
      toast(`更新事实状态失败：${err.message}`, 3500);
    }
  }

  function renderUnmappedNotesList() {
    renderUnmappedAddForm();
    const box = $('unmapped-notes-list');
    const pill = $('unmapped-count-pill');
    const notes = Array.isArray(STATE.unmappedNotes) ? STATE.unmappedNotes : [];
    const activeCnt = notes.filter((n) => String(n.status || 'active') === 'active').length;
    if (pill) {
      pill.textContent = activeCnt > 0 ? `${activeCnt} 条待吸收` : `${notes.length} 条`;
      pill.className = `pill ${activeCnt > 0 ? 'ok' : 'neutral'}`;
    }
    if (!box) return;
    if (!notes.length) {
      box.innerHTML = `<div class="empty-hint" style="padding:6px 4px;text-align:left;">用于承接暂未入表的重要背景事实、特批条件或现场踏勘备忘，可一键插入对应章节参考。</div>`;
      return;
    }
    box.innerHTML = notes.map((n) => {
      const isArch = String(n.status || 'active') !== 'active';
      const chLbl = n.chapter_id ? resolveChapterFriendlyTitle(n.chapter_id) : '全篇';
      return `
        <div class="unmapped-card ${isArch ? 'is-archived' : ''}" data-note-id="${escAttr(n.id)}">
          <div class="req-head">
            <strong style="font-size:12px;">${escHtml(n.summary || '')}</strong>
            <span class="pill ${isArch ? 'green' : 'neutral'}">${isArch ? '已吸收' : '待吸收'}</span>
          </div>
          ${n.raw_quote ? `<div class="unmapped-quote">${escHtml(n.raw_quote)}</div>` : ''}
          <div class="rubric-actions" style="align-items:center;">
            <span style="font-size:11.5px;color:var(--ink-3);">${escHtml(chLbl)}${n.source_file ? ` · ${escHtml(n.source_file)}` : ''}</span>
            <button type="button" class="btn btn-xs btn-slate" style="margin-left:auto;" onclick="insertUnmappedNoteToChapter('${escJsArg(n.id)}')">插入对应章参考</button>
            ${!isArch ? `<button type="button" class="btn btn-xs" onclick="archiveUnmappedNote('${escJsArg(n.id)}')">✓ 已吸收</button>` : ''}
          </div>
        </div>`;
    }).join('');
  }

  /* ---- Argument Spine Drawer / Modal (论证脊梁) ---- */
  function normalizeArgumentSpineResponse(res) {
    if (!res || typeof res !== 'object') return { spine: null, takeaways: {}, meta: {} };
    const rec = res.argument_spine || res.record || res;
    const rawSpine = rec.spine_json ?? rec.spine ?? (Array.isArray(rec.core_theses) ? rec : null);
    const spine = rawSpine ? safeParseJsonObj(rawSpine, null) : null;
    const rawTakeaways = rec.takeaways_json ?? rec.takeaways ?? res.takeaways ?? {};
    const takeaways = safeParseJsonObj(rawTakeaways, {});
    const meta = {
      edited_by: rec.edited_by || (spine && spine.edited_by) || 'ai',
      model: rec.model || '',
      updated_at: rec.updated_at || rec.created_at || '',
      status: rec.status || '',
    };
    return { spine, takeaways, meta };
  }

  async function openArgumentSpineModal() {
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    $('modal-title').textContent = '论证脊梁（核心立论与各章分工边界）';
    $('modal-body').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在加载全篇论证脊梁…</div>`;
    $('modal-foot').innerHTML = `<button type="button" class="btn" onclick="closeModal()">关闭</button>`;
    openModal({ rt: true });

    try {
      const res = await apiFetch(projApi('argument-spine'));
      const parsed = normalizeArgumentSpineResponse(res);
      STATE.argumentSpine = parsed.spine;
      STATE.argumentSpineTakeaways = parsed.takeaways || {};
      STATE.argumentSpineMeta = parsed.meta || {};
      renderArgumentSpineModal();
    } catch (err) {
      $('modal-body').innerHTML = `<div class="info-card">加载论证脊梁失败：${escHtml(err.message)}</div>`;
    }
  }

  function renderArgumentSpineModal() {
    const spine = STATE.argumentSpine;
    const meta = STATE.argumentSpineMeta || {};
    const takeaways = STATE.argumentSpineTakeaways || {};
    $('modal-title').textContent = '论证脊梁（核心立论与各章分工边界）';

    if (!spine || (!Array.isArray(spine.core_theses) && !spine.chapter_contracts && !spine.chapters)) {
      $('modal-body').innerHTML = `
        <div class="info-card" style="padding:18px;text-align:center;">
          <div style="font-size:14px;font-weight:700;margin-bottom:6px;">尚未生成全篇论证脊梁</div>
          <div style="font-size:12.5px;color:var(--ink-2);line-height:1.6;margin-bottom:14px;">
            系统将在写作前基于当前核定参数与强条，规划全篇 3–5 条核心立论以及第 1–10 章的「必须深化」与「严禁重复」边界，避免各章互相复读概况。
          </div>
          <button type="button" class="btn btn-dark" id="btn-spine-init-gen" onclick="regenerateArgumentSpine(true)">立即规划全篇论证脊梁</button>
        </div>`;
      $('modal-foot').innerHTML = `<button type="button" class="btn" onclick="closeModal()">关闭</button>`;
      return;
    }

    const isHumanLocked = String(meta.edited_by || '').toLowerCase() === 'human';
    const theses = Array.isArray(spine.core_theses) ? spine.core_theses : [];
    const termKeyLabels = {
      domain: '适用领域',
      industry: '行业口径',
      school_stage: '办学学段',
      project_type: '项目类型',
      forbid_terms: '禁用串词',
      preferred_terms: '标准术语',
      locked_terms: '锁定术语',
    };
    const terms = Array.isArray(spine.terminology_locks)
      ? spine.terminology_locks
      : (spine.terminology_locks && typeof spine.terminology_locks === 'object'
        ? Object.entries(spine.terminology_locks)
          .map(([k, v]) => {
            const valStr = Array.isArray(v) ? v.filter(Boolean).join('、') : String(v ?? '').trim();
            if (!valStr) return '';
            const kLabel = termKeyLabels[k] || (/[\u4e00-\u9fa5]/.test(k) ? k : resolveFriendlySlotLabel(k));
            return `${kLabel}：${valStr}`;
          })
          .filter(Boolean)
        : []);
    const chaptersMap = (spine.chapter_contracts && typeof spine.chapter_contracts === 'object')
      ? spine.chapter_contracts
      : ((spine.chapters && typeof spine.chapters === 'object') ? spine.chapters : {});
    const orderedChapterIds = (STATE.chapters && STATE.chapters.length)
      ? STATE.chapters.map((c) => c.id)
      : Object.keys(chaptersMap);
    Object.keys(chaptersMap).forEach((cid) => {
      if (!orderedChapterIds.includes(cid)) orderedChapterIds.push(cid);
    });

    const thesesHtml = theses.map((th, idx) => {
      const tid = (th && typeof th === 'object' && th.id) ? th.id : `T${idx + 1}`;
      const text = typeof th === 'string' ? th : String((th && (th.thesis || th.statement || th.text || th.title)) || '');
      return `
        <div class="spine-thesis-row" data-thesis-idx="${idx}">
          <span class="spine-thesis-badge">${escHtml(tid)}</span>
          <textarea class="spine-thesis-input" id="spine-thesis-input-${idx}" rows="2" oninput="updateSpineThesisDraft(${idx}, this.value)">${escHtml(text)}</textarea>
          <button type="button" class="btn btn-xs" onclick="removeSpineThesisRow(${idx})" title="移除此条立论">✕</button>
        </div>`;
    }).join('');

    const chaptersHtml = orderedChapterIds.map((cid, idx) => {
      const chSpec = chaptersMap[cid] || {};
      const mustList = Array.isArray(chSpec.must_elaborate) ? chSpec.must_elaborate : [];
      const forbidList = Array.isArray(chSpec.forbid_repeat) ? chSpec.forbid_repeat : [];
      const thesisIds = Array.isArray(chSpec.thesis_ids) ? chSpec.thesis_ids : [];
      const chTake = takeaways[cid];
      const takeList = Array.isArray(chTake)
        ? chTake
        : (chTake && typeof chTake === 'object'
          ? (Array.isArray(chTake.bullets) ? chTake.bullets : (Array.isArray(chTake.takeaways) ? chTake.takeaways : (chTake.summary ? [chTake.summary] : [])))
          : (typeof chTake === 'string' && chTake.trim() ? [chTake.trim()] : []));
      if (!mustList.length && !forbidList.length && !takeList.length) return '';
      const chTitle = resolveChapterFriendlyTitle(cid);
      return `
        <details class="spine-ch-acc" ${idx < 2 ? 'open' : ''}>
          <summary class="spine-ch-summary">
            <span>${escHtml(chTitle)}</span>
            <span style="display:inline-flex;gap:5px;align-items:center;flex-wrap:wrap;">
              ${thesisIds.length ? `<span class="pill neutral">${escHtml(thesisIds.join(' / '))}</span>` : ''}
              <span class="pill ok">必须深化 ${mustList.length}</span>
              <span class="pill neutral">严禁重复 ${forbidList.length}</span>
            </span>
          </summary>
          <div class="spine-ch-cols">
            <div class="spine-col-box is-must">
              <div style="font-weight:700;margin-bottom:4px;">必须深化</div>
              ${mustList.length
                ? `<ul style="margin:0 0 0 15px;padding:0;">${mustList.map((m) => `<li>${escHtml(typeof m === 'string' ? m : (m.text || m.point || JSON.stringify(m)))}</li>`).join('')}</ul>`
                : '<span style="color:var(--ink-3);">（无额外指定）</span>'}
            </div>
            <div class="spine-col-box is-forbid">
              <div style="font-weight:700;margin-bottom:4px;color:var(--ink-2);">严禁重复</div>
              ${forbidList.length
                ? `<ul style="margin:0 0 0 15px;padding:0;">${forbidList.map((f) => `<li class="spine-forbid-item">${escHtml(typeof f === 'string' ? f : (f.text || f.point || JSON.stringify(f)))}</li>`).join('')}</ul>`
                : '<span style="color:var(--ink-3);">（无禁忌项）</span>'}
            </div>
          </div>
          ${takeList.length ? `<div class="spine-takeaway-strip"><strong>本章 3 句接力棒：</strong>${escHtml(takeList.join(' '))}</div>` : ''}
        </details>`;
    }).filter(Boolean).join('');

    $('modal-body').innerHTML = `
      <div class="spine-meta-strip" id="spine-meta-strip">
        <span style="display:inline-flex;gap:6px;align-items:center;flex-wrap:wrap;">
          <span class="pill ${isHumanLocked ? 'green' : 'ok'}" id="spine-lock-pill">${isHumanLocked ? '人工已锁定定调（波次写作严格遵循）' : 'AI 规划初稿（微调保存后自动锁定）'}</span>
          ${meta.model ? `<span class="pill neutral">${escHtml(meta.model)}</span>` : ''}
        </span>
        ${meta.updated_at ? `<span style="font-size:11.5px;color:var(--ink-3);">更新于 ${escHtml(formatShortTime(meta.updated_at))}</span>` : ''}
      </div>

      <div class="br-sec">
        <div class="br-sec-title">
          <span>全篇核心立论（可直接行内微调）</span>
          <button type="button" class="btn btn-xs" id="btn-spine-add-thesis" onclick="addSpineThesisRow()">＋ 新增立论</button>
        </div>
        <div id="spine-theses-list">${thesesHtml || '<div class="empty-hint">暂无核心立论，可点击右上角新增。</div>'}</div>
        ${terms.length ? `<div class="spine-terms-strip"><span style="font-size:11.5px;color:var(--ink-3);font-weight:600;">术语锁定：</span>${terms.map((t) => `<span class="pill neutral">${escHtml(typeof t === 'string' ? t : JSON.stringify(t))}</span>`).join('')}</div>` : ''}
      </div>

      <div class="br-sec">
        <div class="br-sec-title"><span>第 1–10 章分工边界（必须深化 vs 严禁重复）</span></div>
        <div id="spine-chapters-list">${chaptersHtml || '<div class="empty-hint">暂无章节分工边界记录。</div>'}</div>
      </div>`;

    $('modal-foot').innerHTML = `
      <button type="button" class="btn" id="btn-spine-regen" style="margin-right:auto;" onclick="regenerateArgumentSpine(true)">↻ 重新规划脊梁</button>
      <button type="button" class="btn" onclick="closeModal()">关闭</button>
      <button type="button" class="btn btn-dark" id="btn-spine-save" onclick="saveArgumentSpine()">保存并人工锁定</button>`;
  }

  function updateSpineThesisDraft(idx, val) {
    if (!STATE.argumentSpine || !Array.isArray(STATE.argumentSpine.core_theses)) return;
    const cur = STATE.argumentSpine.core_theses[idx];
    if (cur && typeof cur === 'object') {
      if ('thesis' in cur) cur.thesis = val;
      else if ('statement' in cur) cur.statement = val;
      else cur.text = val;
    } else {
      STATE.argumentSpine.core_theses[idx] = val;
    }
  }

  function addSpineThesisRow() {
    if (!STATE.argumentSpine) STATE.argumentSpine = { core_theses: [], chapters: {} };
    if (!Array.isArray(STATE.argumentSpine.core_theses)) STATE.argumentSpine.core_theses = [];
    const nextIdx = STATE.argumentSpine.core_theses.length + 1;
    STATE.argumentSpine.core_theses.push({ id: `T${nextIdx}`, thesis: '' });
    renderArgumentSpineModal();
    setTimeout(() => $(`spine-thesis-input-${nextIdx - 1}`)?.focus(), 30);
  }

  function removeSpineThesisRow(idx) {
    if (!STATE.argumentSpine || !Array.isArray(STATE.argumentSpine.core_theses)) return;
    STATE.argumentSpine.core_theses.splice(idx, 1);
    renderArgumentSpineModal();
  }

  async function saveArgumentSpine() {
    if (!STATE.projectId || !STATE.argumentSpine) return;
    const btn = $('btn-spine-save');
    if (btn) { btn.disabled = true; btn.textContent = '保存锁定中…'; }
    try {
      const payloadSpine = { ...STATE.argumentSpine, edited_by: 'human' };
      const res = await apiFetch(projApi('argument-spine'), {
        method: 'PATCH',
        body: {
          spine_json: payloadSpine,
          spine: payloadSpine,
          edited_by: 'human',
        },
      });
      const parsed = normalizeArgumentSpineResponse(res);
      if (parsed.spine) STATE.argumentSpine = parsed.spine;
      STATE.argumentSpineMeta = { ...(STATE.argumentSpineMeta || {}), ...(parsed.meta || {}), edited_by: 'human' };
      renderArgumentSpineModal();
      toast('全篇论证脊梁已保存并人工锁定（后续波次写作将严格遵循）', 3800);
    } catch (err) {
      toast(`保存论证脊梁失败：${err.message}`, 3800);
      if (btn) { btn.disabled = false; btn.textContent = '保存并人工锁定'; }
    }
  }

  async function regenerateArgumentSpine(force = true) {
    if (!STATE.projectId) return;
    const btn = $('btn-spine-regen') || $('btn-spine-init-gen');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 规划中…'; }
    toast('正在基于核定指标与强条规划全篇论证脊梁…', 4500);
    try {
      const res = await apiFetch(projApi('argument-spine'), {
        method: 'POST',
        body: { force: Boolean(force) },
      });
      const parsed = normalizeArgumentSpineResponse(res);
      STATE.argumentSpine = parsed.spine;
      STATE.argumentSpineTakeaways = parsed.takeaways || {};
      STATE.argumentSpineMeta = parsed.meta || { edited_by: 'ai' };
      renderArgumentSpineModal();
      toast('全篇论证脊梁已重新规划完成', 3200);
    } catch (err) {
      toast(`规划论证脊梁失败：${err.message}`, 4000);
      if (btn) { btn.disabled = false; btn.textContent = '↻ 重新规划脊梁'; }
    }
  }

  async function jumpToCommentSuggestion(chapterId, blockId) {
    STATE.revisionMode = true;
    $('btn-rev-mode')?.classList.add('active');
    if (chapterId && chapterId !== STATE.activeChapterId) {
      await loadChapter(chapterId);
    } else if (STATE.view !== 'editor') {
      switchView('editor', { skipReload: true });
    }
    setStageFilter('all');
    setTimeout(() => {
      const el = (blockId && ($(`patch-${blockId}`) || $(`block-${blockId}`))) || null;
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        el.classList.add('flash-ring');
        setTimeout(() => el.classList.remove('flash-ring'), 1600);
      }
    }, 80);
  }

  function toggleAuditSection(sec, forceOpen = null) {
    const body = $(`audit-sec-${sec}`);
    const card = body ? body.closest('.audit-card') : null;
    if (!body) return;
    const willCollapse = forceOpen === true ? false : (forceOpen === false ? true : !body.classList.contains('collapsed'));
    body.classList.toggle('collapsed', willCollapse);
    if (card) card.classList.toggle('is-collapsed-card', willCollapse);
    STATE.auditExpandedOverride[sec] = !willCollapse;
  }

  function scrollToAuditCard(cardId, sec) {
    if (cardId === 'audit-quality-card' || cardId === 'audit-metamorphic-card') {
      const adv = $('audit-advanced-group');
      if (adv) adv.open = true;
    }
    if (sec) toggleAuditSection(sec, true);
    const el = $(cardId);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      el.classList.add('flash-ring');
      setTimeout(() => el.classList.remove('flash-ring'), 900);
    }
  }

  function applyAuditCardPriorityAndCollapse({ openLint, pendingIface, pendingComments, warnRubrics }) {
    const configs = [
      { sec: 'interfaces', cardId: 'audit-interfaces-card', hasAlert: pendingIface > 0, defaultOpen: pendingIface > 0, order: pendingIface > 0 ? 1 : 12 },
      { sec: 'lint', cardId: 'audit-lint-card', hasAlert: openLint > 0, defaultOpen: openLint > 0, order: openLint > 0 ? 2 : 11 },
      { sec: 'comments', cardId: 'audit-comments-card', hasAlert: pendingComments > 0, defaultOpen: pendingComments > 0, order: pendingComments > 0 ? 3 : 13 },
      { sec: 'rubrics', cardId: 'audit-rubrics-card', hasAlert: warnRubrics > 0, defaultOpen: warnRubrics > 0, order: warnRubrics > 0 ? 4 : 10 },
      { sec: 'metamorphic', cardId: 'audit-metamorphic-card', hasAlert: false, defaultOpen: false, order: null },
      { sec: 'quality', cardId: 'audit-quality-card', hasAlert: false, defaultOpen: false, order: null },
      { sec: 'unmapped', cardId: 'audit-unmapped-card', hasAlert: false, defaultOpen: false, order: 16 },
    ];

    configs.forEach((cfg) => {
      const card = $(cfg.cardId);
      const body = $(`audit-sec-${cfg.sec}`);
      if (card) {
        if (cfg.order !== null) card.style.order = String(cfg.order);
        card.classList.toggle('is-pinned-alert', cfg.hasAlert);
      }
      const userOverride = STATE.auditExpandedOverride[cfg.sec];
      const shouldOpen = userOverride !== undefined ? userOverride : cfg.defaultOpen;
      if (body) body.classList.toggle('collapsed', !shouldOpen);
      if (card) card.classList.toggle('is-collapsed-card', !shouldOpen);
    });

    const setAnchor = (key, cnt, isAlert) => {
      const cntEl = $(`acnt-${key}`);
      if (cntEl) {
        cntEl.textContent = String(cnt);
        cntEl.classList.toggle('is-zero', cnt === 0);
      }
      const btn = document.querySelector(`[data-audit-anchor="${key}"]`);
      if (btn) btn.classList.toggle('has-alert', Boolean(isAlert && cnt > 0));
    };
    setAnchor('lint', openLint, true);
    setAnchor('interfaces', pendingIface, true);
    setAnchor('comments', pendingComments, true);
  }

  async function runMetamorphicTests() {
    if (!STATE.projectId || STATE.isRunningMetamorphic) return;
    STATE.isRunningMetamorphic = true;
    const btn = $('btn-run-metamorphic');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 运行中...'; }
    try {
      const res = await apiFetch(projApi('audit/metamorphic'), { method: 'POST', body: {} });
      STATE.metamorphicResult = res;
      renderMetamorphicResult();
      const body = $('audit-sec-metamorphic');
      if (body) body.classList.remove('collapsed');
      toast(`蜕变测试完成：${res.passed ?? 0} / ${res.total ?? 0} 通过（未修改真实库）`);
    } catch (err) {
      toast(`运行蜕变测试失败：${err.message}`, 3500);
    } finally {
      STATE.isRunningMetamorphic = false;
      if (btn) { btn.disabled = false; btn.textContent = '▶ 运行蜕变测试'; }
    }
  }

  function renderMetamorphicResult() {
    const pill = $('meta-status-pill');
    const box = $('metamorphic-list-box');
    const res = STATE.metamorphicResult;
    if (!res) {
      if (pill) { pill.className = 'pill neutral'; pill.textContent = '待运行'; }
      if (box) {
        box.innerHTML = `<div class="empty-hint" style="padding:6px 4px;text-align:left;">纯内存沙箱扰动测试（绝不修改当前项目真实数据）：点击「▶ 运行蜕变测试」验证规模/造价/缺口逻辑单调性与强条门禁。</div>`;
      }
      return;
    }
    const passed = Number(res.passed || 0);
    const total = Number(res.total || (Array.isArray(res.cases) ? res.cases.length : 0));
    const allPass = total > 0 && passed === total;
    if (pill) {
      pill.className = `pill ${allPass ? 'green' : 'err'}`;
      pill.textContent = `${passed}/${total} ${allPass ? 'PASS' : 'FAIL'}`;
    }
    if (!box) return;
    const cases = Array.isArray(res.cases) ? res.cases : [];
    box.innerHTML = cases.map((c) => `
      <div class="meta-case ${c.passed ? 'pass' : 'fail'}">
        <div class="meta-case-head">
          <span><span class="pill neutral" style="font-size:11.5px;padding:1px 6px;">${escHtml(c.id || 'MT')}</span> <strong>${escHtml(c.name || '')}</strong></span>
          <span class="pill ${c.passed ? 'green' : 'err'}">${c.passed ? 'PASS' : 'FAIL'}</span>
        </div>
        <div class="meta-case-detail">
          ${c.perturbation ? `<div><strong>扰动：</strong>${escHtml(c.perturbation)}</div>` : ''}
          ${c.expected ? `<div><strong>预期：</strong>${escHtml(c.expected)}</div>` : ''}
          ${c.actual ? `<div><strong>实测：</strong>${escHtml(c.actual)}</div>` : ''}
          ${c.detail ? `<div style="color:var(--ink-3);margin-top:2px;">${escHtml(c.detail)}</div>` : ''}
        </div>
      </div>`).join('') || `<div class="empty-hint">无蜕变测试案例</div>`;
  }

  async function fetchQualityMetrics(showToast = false) {
    if (!STATE.projectId) return;
    try {
      const res = await apiFetch(projApi('metrics/quality'));
      STATE.qualityMetrics = res;
      renderQualityMetrics();
      if (showToast) toast('已刷新专家改动率与各章质量度量');
    } catch (err) {
      if (showToast) toast(`刷新质量度量失败：${err.message}`, 3500);
    }
  }

  function renderQualityMetrics() {
    const pill = $('quality-rate-pill');
    const box = $('quality-metrics-box');
    const m = STATE.qualityMetrics;
    if (!m) {
      if (pill) { pill.className = 'pill neutral'; pill.textContent = '-- 字/千字'; }
      if (box) box.innerHTML = `<div class="empty-hint" style="padding:6px 4px;text-align:left;">暂无专家改动率统计数据。</div>`;
      return;
    }

    const rate = Number(m.overall_edit_rate_per_1k ?? 0);
    if (pill) {
      pill.className = `pill ${rate <= 120 ? 'green' : (rate <= 300 ? 'ok' : 'warn')}`;
      pill.textContent = `${rate.toFixed(1)} 字/千字`;
    }
    if (!box) return;

    const editedBlocks = m.edited_blocks ?? 0;
    const totalAi = m.total_ai_blocks ?? 0;
    const lockedBlocks = m.locked_blocks ?? 0;
    const vPass = m.v1_v10_pass_rate !== undefined && m.v1_v10_pass_rate !== null
      ? (Number(m.v1_v10_pass_rate) <= 1 ? `${(Number(m.v1_v10_pass_rate) * 100).toFixed(0)}%` : `${Number(m.v1_v10_pass_rate).toFixed(0)}%`)
      : '100%';

    const perCh = Array.isArray(m.per_chapter) ? m.per_chapter : [];
    const activeChs = perCh.filter((c) => (c.ai_chars || 0) > 0 || (c.diff_chars || 0) > 0 || (c.locked_count || 0) > 0);
    const maxRate = Math.max(100, ...activeChs.map((c) => Number(c.edit_rate_per_1k || 0)));

    const barsHtml = activeChs.slice(0, 6).map((c) => {
      const r = Number(c.edit_rate_per_1k || 0);
      const pct = Math.min(100, Math.round((r / maxRate) * 100));
      return `
        <div class="quality-bar-row" style="cursor:pointer;" onclick="loadChapter('${escAttr(c.chapter_id)}')">
          <div class="quality-bar-top">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(c.chapter_id)} ${escHtml(c.title || '')}</span>
            <span style="white-space:nowrap;font-variant-numeric:tabular-nums;"><strong>${r.toFixed(1)}</strong>/千字 (${c.diff_chars || 0}字)</span>
          </div>
          <div class="quality-bar-track"><div class="quality-bar-fill ${r > 200 ? 'high' : ''}" style="width:${pct}%;"></div></div>
        </div>`;
    }).join('');

    const hints = Array.isArray(m.improvement_hints) ? m.improvement_hints : [];
    const hintsHtml = hints.length ? `
      <div class="quality-hints">
        <strong>质量优化提示：</strong><br/>
        ${hints.map((h) => `• ${escHtml(h)}`).join('<br/>')}
      </div>` : '';

    box.innerHTML = `
      <div class="quality-summary-grid">
        <div class="quality-stat">
          <span class="quality-stat-label">专家改动率</span>
          <span class="quality-stat-val">${rate.toFixed(1)} 字/千字</span>
        </div>
        <div class="quality-stat">
          <span class="quality-stat-label">已改动 AI 段</span>
          <span class="quality-stat-val">${editedBlocks} / ${totalAi}</span>
        </div>
        <div class="quality-stat">
          <span class="quality-stat-label">人工保护锁</span>
          <span class="quality-stat-val">${lockedBlocks} 段</span>
        </div>
        <div class="quality-stat">
          <span class="quality-stat-label">V1–V11 通过率</span>
          <span class="quality-stat-val">${escHtml(vPass)}</span>
        </div>
      </div>
      ${barsHtml || '<div style="font-size:11.5px;color:var(--ink-3);">人工编辑正文段落或接受修订后，各章改动率分布将实时更新。</div>'}
      ${hintsHtml}`;
  }

  function renderAuditPanel() {
    renderRequirementsAndComments();
    renderUnmappedNotesList();
    renderMetamorphicResult();
    renderQualityMetrics();
    // (a) V1-V10 Lint
    const findings = (STATE.lint && STATE.lint.findings) || [];
    const openFindings = findings.filter((f) => f.status !== 'fixed');
    const pill = $('lint-status-pill');
    if (pill) {
      pill.className = `pill ${openFindings.length === 0 ? 'green' : 'err'}`;
      pill.textContent = openFindings.length === 0 ? 'V1–V11 全绿通过' : `发现 ${openFindings.length} 处硬伤`;
    }

    const lintBox = $('lint-list-inline');
    if (lintBox) {
      if (!findings.length) {
        lintBox.innerHTML = `<div class="empty-hint" style="padding:10px 4px;">✓ V1–V11 确定性硬伤扫描 0 异常。</div>`;
      } else {
        lintBox.innerHTML = findings.map((f) => {
          const isFixed = f.status === 'fixed';
          return `
            <div class="gate-row" onclick="jumpToBlock('${escAttr(f.chapter_id || '')}','${escAttr(f.block_id || '')}')">
              <div style="min-width:0;flex:1;">
                <div>
                  <span class="pill ${isFixed ? 'green' : 'err'}" style="font-size:11.5px;padding:1px 6px;">${escHtml(f.rule_id || 'V')}</span>
                  <strong style="margin-left:4px;">${escHtml(f.title || f.rule_id)}</strong>
                </div>
                <div style="color:var(--ink-2);font-size:11.5px;margin-top:2px;">
                  ${escHtml(f.detail || '')}${f.matched_text ? ` · 命中「${escHtml(f.matched_text)}」` : ''}
                </div>
              </div>
              <span class="pill ${isFixed ? 'green' : 'warn'}">${isFixed ? '已修复' : (f.auto_fixable ? '可自动修' : '待核')}</span>
            </div>`;
        }).join('');
      }
    }
    const fixBtn = $('btn-fix-lint');
    if (fixBtn) {
      const autoCnt = openFindings.filter((f) => f.auto_fixable !== false).length;
      fixBtn.style.display = openFindings.length > 0 ? 'inline-flex' : 'none';
      fixBtn.textContent = `一键修复硬伤 (${autoCnt || openFindings.length})`;
    }

    // (b) Expert Review Rubrics
    const pinnedCnt = STATE.rubrics.filter((r) => r.is_team_pinned).length;
    if ($('rubric-count-pill')) $('rubric-count-pill').textContent = `${pinnedCnt} 条常驻`;

    const rubBox = $('review-checklist-box');
    if (rubBox) {
      if (!STATE.rubrics.length) {
        rubBox.innerHTML = `<div class="empty-hint" style="padding:10px;">暂无审校清单项，可在上方输入问题发起 AI 定向核查。</div>`;
      } else {
        rubBox.innerHTML = STATE.rubrics.map((item, idx) => {
          const stCls = item.status === 'ok' ? 'ok' : ((item.status === 'warn' || item.status === 'patch_ready') ? 'warn' : 'neutral');
          const stTxt = item.status === 'ok' ? '已达标' : (item.status === 'patch_ready' ? '待采纳建议卡' : (item.status === 'warn' ? '待补强' : '待核查'));
          const canPatch = Boolean(item.suggested_patch_html || item.suggested_fix);
          const delKey = `rub:${item.id}`;
          const isArmed = STATE.confirmDeleteKey === delKey;
          return `
            <div class="rubric-item ${item.status === 'ok' ? 'ok' : 'warn'}">
              <div class="rubric-item-head">
                <strong>${idx + 1}. ${escHtml(item.question)}</strong>
                <span class="pill ${stCls}">${stTxt}</span>
              </div>
              ${item.finding_detail ? `<div class="rubric-finding">${escHtml(item.finding_detail)}</div>` : ''}
              <div class="rubric-actions">
                <button class="btn btn-xs" id="btn-run-rubric-${escAttr(item.id)}" onclick="runExistingRubric('${escAttr(item.id)}')" title="调用 AI 对本条审校问题执行全篇核查">${item.status === 'pending' ? '▶ 运行 AI 审校' : '↻ 重跑 AI 审校'}</button>
                ${canPatch ? `<button class="btn btn-xs btn-slate" onclick="applyRubricPatch('${escAttr(item.id)}')">＋ 作为建议卡插入正文</button>` : ''}
                <button class="btn btn-xs ${item.is_team_pinned ? 'active-toggle' : ''}" onclick="togglePinRubric('${escAttr(item.id)}', ${!item.is_team_pinned})">
                  ${uiIco(item.is_team_pinned ? 'star-fill' : 'star', 'ui-ico-xs')} ${item.is_team_pinned ? '已存为团队常驻项' : '存为团队常驻项'}
                </button>
                <button class="btn btn-xs ${isArmed ? 'btn-del-confirm' : ''}" style="margin-left:auto;" onclick="deleteRubricItem('${escAttr(item.id)}','${escJsArg(item.question.slice(0, 18))}')" title="删除该审校项">${isArmed ? '确认删?' : uiIco('trash', 'ui-ico-xs')}</button>
              </div>
            </div>`;
        }).join('');
      }
    }

    // (c) Cross-Discipline Interface Contracts
    const pendingIface = STATE.interfaces.filter((x) => x.status !== 'signed').length;
    const ifcPill = $('iface-count-pill');
    if (ifcPill) {
      ifcPill.className = `pill ${pendingIface > 0 ? 'warn' : 'green'}`;
      ifcPill.textContent = pendingIface > 0 ? `${pendingIface} 待签认` : '全部已签认';
    }

    const ifcBox = $('interfaces-list-box');
    if (ifcBox) {
      if (!STATE.interfaces.length) {
        ifcBox.innerHTML = `<div class="empty-hint" style="padding:10px;">当前无跨专业接口变更条件单。</div>`;
      } else {
        ifcBox.innerHTML = STATE.interfaces.map((ifc) => {
          const signed = ifc.status === 'signed';
          return `
            <div class="rubric-item ${signed ? 'ok' : 'warn'}">
              <div class="rubric-item-head">
                <strong>${escHtml(ifc.from_discipline)}(${escHtml(ifc.from_chapter)}) → ${escHtml(ifc.to_discipline)}(${escHtml(ifc.to_chapter)})</strong>
                <span class="pill ${signed ? 'green' : 'warn'}">${signed ? '已签认' : '待签认'}</span>
              </div>
              <div class="rubric-finding">
                参数 <strong title="${escAttr(ifc.param_key)}">${escHtml((STATE.slotMap[ifc.param_key] && STATE.slotMap[ifc.param_key].label) || ifc.param_key)}</strong>：${escHtml(ifc.old_val)} → <strong>${escHtml(ifc.new_val)}</strong><br/>
                ${escHtml(ifc.impact_note || '')}
              </div>
                <div class="rubric-actions">
                  <button class="btn btn-xs" onclick="loadChapter('${escAttr(ifc.to_chapter || ifc.from_chapter)}')">定位章节</button>
                  ${signed
                    ? `<span style="font-size:11.5px;color:var(--ink-3);">签认人：${escHtml(ifc.signed_by || '专业负责人')}</span>`
                    : `<button class="btn btn-xs btn-terra" onclick="signInterfaceContract('${escAttr(ifc.id)}')">✓ 一键复核签认</button>`}
                </div>
              </div>`;
          }).join('');
      }
    }

    // [UI-03] Smart priority ordering & 1-line collapse for empty/all-green modules
    const openRequirements = (STATE.requirements || []).filter((r) => {
      const s = String(r.status || 'open').toLowerCase();
      return s !== 'resolved' && s !== 'wontfix';
    }).length;
    const pendingLegacyComments = (STATE.importedComments || []).filter((c) => {
      const s = String(c.status || '').toLowerCase();
      return s !== 'accepted' && s !== 'dismissed';
    }).length;
    const pendingComments = openRequirements + pendingLegacyComments;
    const warnRubrics = (STATE.rubrics || []).filter((r) => r.status === 'warn' || r.status === 'patch_ready').length;
    const hasMetaResult = Boolean(STATE.metamorphicResult && Array.isArray(STATE.metamorphicResult.cases) && STATE.metamorphicResult.cases.length);
    const hasQualityEdits = Boolean(STATE.qualityMetrics && Number(STATE.qualityMetrics.edited_blocks || 0) > 0);
    applyAuditCardPriorityAndCollapse({
      openLint: openFindings.length,
      pendingIface,
      pendingComments,
      warnRubrics,
      hasMetaResult,
      hasQualityEdits,
    });
  }

  async function runLintScan(opts = {}) {
    const btn = $('btn-run-lint');
    if (btn && !opts.silent) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 扫描中...'; }
    try {
      const res = await apiFetch(projApi('audit/lint'), { method: 'POST', body: {} });
      STATE.lint = res;
      renderAuditPanel();
      renderVitals();
      renderEditor();
      if (!opts.silent) {
        const openCnt = (res.summary && res.summary.open) || 0;
        toast(`V1–V11 扫描完成（${res.elapsed_ms ?? 8}ms）：${openCnt === 0 ? '全部通过' : `检出 ${openCnt} 处待处理`}`);
      }
    } catch (err) {
      if (!opts.silent) toast(`机检扫描失败：${err.message}`, 3500);
    } finally {
      if (btn && !opts.silent) { btn.disabled = false; btn.textContent = '立即复扫'; }
    }
  }

  async function fixAllLintIssues() {
    const btn = $('btn-fix-lint');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 修复中...'; }
    try {
      const res = await apiFetch(projApi('audit/lint/fix-all'), { method: 'POST', body: {} });
      STATE.lint = { findings: res.findings || [], summary: res.summary || { open: 0, pass: true } };
      await Promise.all([
        refreshChaptersSummary(),
        loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
        fetchProvenance(),
        fetchQualityMetrics(false),
      ]);
      renderAuditPanel();
      renderVitals();
      const lockedSug = Array.isArray(res.locked_suggested_blocks) ? res.locked_suggested_blocks.length : 0;
      if (lockedSug > 0) {
        STATE.revisionMode = true;
        $('btn-rev-mode')?.classList.add('active');
        toast(`已修复 ${res.fixed_count || 0} 处硬伤，并为 ${lockedSug} 个 锁定段生成红绿修订建议卡`, 4500);
      } else {
        toast(`已一键修复 ${res.fixed_count || 0} 处确定性硬伤（0 模型成本）`);
      }
    } catch (err) {
      toast(`一键修复失败：${err.message}`, 3500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '一键修复硬伤'; }
    }
  }

  async function addCustomReviewItem() {
    const inp = $('custom-review-q');
    const q = (inp ? inp.value : '').trim();
    if (!q) { toast('请输入自定义专家审校问题'); return; }
    const btn = $('btn-add-rubric');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 核查中...'; }
    try {
      const res = await apiFetch(projApi('audit/rubrics'), {
        method: 'POST',
        body: { question: q, category: '专家自定义', run_ai: true, is_team_pinned: false },
      });
      if (res && res.rubric) {
        STATE.rubrics.unshift(res.rubric);
      }
      if (inp) inp.value = '';
      renderAuditPanel();
      toast('已完成自定义审校核查，可点击 存为团队常驻项供后续项目复用');
    } catch (err) {
      toast(`新增审校项失败：${err.message}`, 3500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'AI 核查'; }
    }
  }

  async function togglePinRubric(rubricId, pinned) {
    try {
      const res = await apiFetch(projApi(`audit/rubrics/${encodeURIComponent(rubricId)}/pin`), {
        method: 'POST',
        body: { pinned },
      });
      if (res && res.rubric) {
        const idx = STATE.rubrics.findIndex((r) => r.id === rubricId);
        if (idx >= 0) STATE.rubrics[idx] = res.rubric;
      }
      renderAuditPanel();
      toast(pinned
        ? `已存为团队常驻项${res.yaml_synced ? '并同步至团队审校模板' : ''}，新建项目自动继承！`
        : '已取消团队常驻标记');
    } catch (err) {
      toast(`常驻设置失败：${err.message}`, 3500);
    }
  }

  async function runExistingRubric(rubricId) {
    const btn = $(`btn-run-rubric-${rubricId}`);
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 核查中…'; }
    toast('正在调用 AI 对该审校问题执行定向核查…', 4500);
    try {
      const res = await apiFetch(projApi(`audit/rubrics/${encodeURIComponent(rubricId)}/run`), {
        method: 'POST',
        body: {},
      });
      if (res && res.rubric) {
        const idx = STATE.rubrics.findIndex((r) => r.id === rubricId);
        if (idx >= 0) STATE.rubrics[idx] = res.rubric;
      }
      renderAuditPanel();
      toast('AI 审校核查完成');
    } catch (err) {
      toast(`运行 AI 审校失败：${err.message}`, 3500);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function deleteRubricItem(rubricId, label) {
    armOrExecuteDelete(`rub:${rubricId}`, label || rubricId, async () => {
      try {
        await apiFetch(projApi(`audit/rubrics/${encodeURIComponent(rubricId)}`), { method: 'DELETE' });
        STATE.rubrics = STATE.rubrics.filter((r) => r.id !== rubricId);
        renderAuditPanel();
        toast('已删除该审校条目');
      } catch (err) {
        toast(`删除审校项失败：${err.message}`, 3500);
      }
    }, renderAuditPanel);
  }

  async function applyRubricPatch(rubricId) {
    try {
      const res = await apiFetch(projApi(`audit/rubrics/${encodeURIComponent(rubricId)}/apply-patch`), {
        method: 'POST',
        body: {},
      });
      if (res && res.rubric) {
        const idx = STATE.rubrics.findIndex((r) => r.id === rubricId);
        if (idx >= 0) STATE.rubrics[idx] = res.rubric;
      }
      renderAuditPanel();
      const targetCh = (res && (res.chapter_id || (res.block && res.block.chapter_id))) || STATE.activeChapterId;
      const targetBid = (res && (res.block_id || (res.block && res.block.id))) || '';
      STATE.revisionMode = true;
      $('btn-rev-mode')?.classList.add('active');
      await Promise.all([
        refreshChaptersSummary(),
        fetchProvenance(),
      ]);
      if (targetCh) {
        await loadChapter(targetCh);
        if (targetBid && res && res.suggestion) {
          const blk = STATE.blocks.find((b) => b.id === targetBid);
          if (blk && !blk.suggestion) {
            blk.suggestion = res.suggestion;
            renderEditor();
          }
        }
        await jumpToPatchCard(targetCh, targetBid);
      }
      toast('已将审校补强作为红绿建议卡插入正文');
    } catch (err) {
      toast(`插入补强建议卡失败：${err.message}`, 3500);
    }
  }

  function openNewInterfaceModal() {
    if (!STATE.projectId) return;
    const chOpts = (STATE.chapters.length ? STATE.chapters : [
      { id: 'ch04', num: 4, title: '项目选址与要素保障' },
      { id: 'ch05', num: 5, title: '项目建设方案' },
      { id: 'ch07', num: 7, title: '投融资与财务方案' },
    ]).map((c) => `<option value="${escAttr(c.id)}">第${escHtml(c.num)}章 ${escHtml(c.title)}</option>`).join('');
    $('modal-title').textContent = '＋ 新建跨专业接口条件单';
    $('modal-body').innerHTML = `
      <div class="cover-form-grid">
        <div class="form-field">
          <label for="ifc-from-disc">提资专业 *</label>
          <input id="ifc-from-disc" type="text" placeholder="如：暖通 / 建筑 / 结构" />
        </div>
        <div class="form-field">
          <label for="ifc-from-ch">提资章节</label>
          <select id="ifc-from-ch">${chOpts}</select>
        </div>
        <div class="form-field">
          <label for="ifc-to-disc">接收复核专业 *</label>
          <input id="ifc-to-disc" type="text" placeholder="如：电气 / 造价 / 给排水" />
        </div>
        <div class="form-field">
          <label for="ifc-to-ch">接收章节</label>
          <select id="ifc-to-ch">${chOpts}</select>
        </div>
        <div class="form-field">
          <label for="ifc-param-key">关联参数/条件名</label>
          <input id="ifc-param-key" type="text" placeholder="如：热泵总装机负荷" />
        </div>
        <div class="form-field">
          <label for="ifc-val-change">数值变更（旧 → 新）</label>
          <div style="display:flex;gap:6px;">
            <input id="ifc-old-val" type="text" placeholder="旧值(可选)" />
            <input id="ifc-new-val" type="text" placeholder="新值(如 520 kW)" />
          </div>
        </div>
      </div>
      <div class="form-field">
        <label for="ifc-impact-note">接口校核要求 / 影响说明 *</label>
        <input id="ifc-impact-note" type="text" placeholder="如：请电气专业复核变配电室变压器容量及预留电缆沟截面" />
      </div>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-terra" id="btn-submit-new-ifc" onclick="submitNewInterface()">✓ 创建跨专业接口单</button>`;
    openModal();
    if ($('ifc-from-ch')) $('ifc-from-ch').value = STATE.activeChapterId || 'ch05';
    if ($('ifc-to-ch')) $('ifc-to-ch').value = STATE.activeChapterId || 'ch05';
  }

  async function submitNewInterface() {
    const from_discipline = ($('ifc-from-disc')?.value || '').trim();
    const to_discipline = ($('ifc-to-disc')?.value || '').trim();
    const impact_note = ($('ifc-impact-note')?.value || '').trim();
    if (!from_discipline || !to_discipline || !impact_note) {
      toast('请填写提资专业、接收专业与影响说明');
      return;
    }
    const btn = $('btn-submit-new-ifc');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 提交中…'; }
    try {
      await apiFetch(projApi('interfaces'), {
        method: 'POST',
        body: {
          from_discipline,
          from_chapter: $('ifc-from-ch')?.value || STATE.activeChapterId || 'ch05',
          to_discipline,
          to_chapter: $('ifc-to-ch')?.value || STATE.activeChapterId || 'ch05',
          param_key: ($('ifc-param-key')?.value || '').trim() || '专业接口条件',
          old_val: ($('ifc-old-val')?.value || '').trim(),
          new_val: ($('ifc-new-val')?.value || '').trim(),
          impact_note,
        },
      });
      closeModal();
      await Promise.all([refreshInterfaces(), fetchProvenance()]);
      renderVitals();
      toast(`已登记跨专业接口单：${from_discipline} → ${to_discipline}`);
    } catch (err) {
      toast(`创建接口单失败：${err.message}`, 3500);
      if (btn) { btn.disabled = false; btn.textContent = '✓ 创建跨专业接口单'; }
    }
  }

  async function signInterfaceContract(interfaceId) {
    try {
      const res = await apiFetch(projApi(`interfaces/${encodeURIComponent(interfaceId)}/sign`), {
        method: 'POST',
        body: { signed_by: '专业负责人', note: '已复核下游容量与指标一致' },
      });
      if (res && res.interface) {
        const idx = STATE.interfaces.findIndex((x) => x.id === interfaceId);
        if (idx >= 0) STATE.interfaces[idx] = res.interface;
      }
      renderAuditPanel();
      renderEditor();
      renderLeftRail();
      renderVitals();
      renderProgressView();
      if (STATE.preWriteChecklistOpen) renderPreWriteChecklistModal();
      fetchProvenance();
      toast('跨专业接口条件单已复核签认');
    } catch (err) {
      toast(`签认失败：${err.message}`, 3500);
    }
  }

  /* ----- RIGHT TAB 4: DUAL-CORE BLIND REVIEW (strong reasoning model) ----- */

  function renderBlindReview() {
    const root = $('blind-results-root');
    if (!root) return;
    const strongModel = getStrongModelName();
    const rev = STATE.blindReview;
    if ($('blind-model-pill')) {
      $('blind-model-pill').textContent = (rev && rev.model) ? rev.model : strongModel;
    }
    if (!rev) {
      root.innerHTML = `<div class="info-card empty-hint">尚未执行双核独立盲审。点击上方「启动独立盲审」调用 ${escHtml(strongModel)} 进行独立合规核查。</div>`;
      return;
    }
    const items = Array.isArray(rev.items) ? rev.items : [];
    root.innerHTML = `
      <div class="info-card">
        <h4>
          <span>复核结论汇总</span>
          <span class="pill ok">${escHtml(rev.chapter_id || '全篇')} · ${items.length} 条意见</span>
        </h4>
        <div class="quote-box" style="margin-bottom:0;">${escHtml(rev.summary || '独立盲审已完成。')}</div>
      </div>
      ${items.map((it, idx) => {
        const sev = String(it.severity || '').toLowerCase();
        const isPass = sev === 'ok' || sev === 'pass' || String(it.verdict || '').includes('通过');
        const pCls = isPass ? 'green' : (sev === 'high' || sev === 'error' ? 'err' : 'warn');
        const refLabel = it.standard_code
          ? `${it.standard_code}${it.clause_no ? ` §${it.clause_no}` : ''}`
          : (it.clause_code || '');
        const headLabel = it.title || refLabel || it.chapter_id || '合规项';
        const canInsert = Boolean(!isPass || it.suggested_patch_html || it.suggested_fix);
        const jumpCh = (it.chapter_id && /^ch\d{2}$/i.test(String(it.chapter_id).trim()))
          ? String(it.chapter_id).trim()
          : ((rev.chapter_id && /^ch\d{2}$/i.test(String(rev.chapter_id).trim())) ? String(rev.chapter_id).trim() : '');
        return `
          <div class="info-card">
            <h4>
              <span>${idx + 1}. ${escHtml(headLabel)}</span>
              <span class="pill ${pCls}">${escHtml(it.verdict || it.severity || '复核意见')}</span>
            </h4>
            ${refLabel ? `<div style="margin-bottom:6px;"><span class="cite-pill" onclick="inspectRef('${escJsArg(refLabel)}')">§ ${escHtml(refLabel)}</span></div>` : ''}
            <div style="font-size:12px;color:var(--ink-2);line-height:1.62;margin-bottom:8px;">${escHtml(it.detail || it.finding || it.finding_detail || '')}</div>
            ${(it.suggested_patch_html || it.suggested_fix) ? `<div class="diff-add" style="font-size:12px;margin-bottom:8px;">${it.suggested_patch_html || escHtml(it.suggested_fix)}</div>` : ''}
            <div class="rubric-actions">
              ${jumpCh ? `<button class="btn btn-xs" onclick="jumpToBlock('${escAttr(jumpCh)}','${escAttr(it.block_id || '')}')">定位正文</button>` : ''}
              ${canInsert ? `<button class="btn btn-xs btn-slate" id="btn-blind-patch-${idx}" onclick="insertBlindVerdictSuggestion(${idx})">${it._patched_block_id ? '✓ 已生成建议卡（点击定位）' : '＋ 作为建议卡插入正文'}</button>` : ''}
            </div>
          </div>`;
      }).join('')}`;
  }

  async function runBlindReview() {
    if (STATE.isRunningBlind) return;
    STATE.isRunningBlind = true;
    const btn = $('btn-run-blind');
    const strongModel = getStrongModelName();
    const badge = formatModelBadge(strongModel);
    if (btn) { btn.disabled = true; btn.innerHTML = `<span class="spinner"></span> ${escHtml(badge.label)} 盲审中...`; }
    const scope = $('blind-scope-select')?.value || 'current';
    const chapter_id = scope === 'current' ? STATE.activeChapterId : null;
    toast(`正在调用 ${strongModel} 执行无写作上下文独立盲审...`, 5000);
    try {
      const res = await apiFetch(projApi('audit/blind-review'), {
        method: 'POST',
        body: { chapter_id },
      });
      STATE.blindReview = (res && res.review) || null;
      renderBlindReview();
      toast('双核独立盲审完成！');
    } catch (err) {
      toast(`独立盲审失败：${err.message}`, 4000);
    } finally {
      STATE.isRunningBlind = false;
      if (btn) { btn.disabled = false; btn.textContent = '启动独立盲审'; }
    }
  }

  async function insertBlindVerdictSuggestion(itemIdx) {
    const rev = STATE.blindReview;
    const item = rev && rev.items && rev.items[itemIdx];
    if (!item) return;

    const btn = $(`btn-blind-patch-${itemIdx}`);
    if (item._patched_block_id && item._patched_chapter_id) {
      STATE.revisionMode = true;
      $('btn-rev-mode')?.classList.add('active');
      await jumpToPatchCard(item._patched_chapter_id, item._patched_block_id);
      return;
    }

    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> 生成修订建议中…';
    }

    const parsed = parseCitationTarget(
      [item.standard_code, item.clause_no ? `§${item.clause_no}` : '', item.clause_code, item.title, item.detail].filter(Boolean).join(' '),
      { code: item.standard_code, clause: item.clause_no }
    );
    const targetChapter = item.chapter_id || (rev && rev.chapter_id && rev.chapter_id !== 'all' ? rev.chapter_id : null) || STATE.activeChapterId || 'ch01';
    const payload = {
      chapter_id: targetChapter,
      block_id: item.block_id || undefined,
      finding_title: item.title || item.clause_code || item.verdict || '双核盲审合规复核意见',
      finding_detail: item.detail || item.finding_detail || item.summary || '',
      suggested_fix: item.suggested_fix || item.suggested_patch_html || undefined,
      standard_code: item.standard_code || parsed.code || undefined,
      clause_no: item.clause_no || parsed.clause || undefined,
    };

    try {
      const res = await apiFetch(projApi('audit/blind-review/apply-patch'), {
        method: 'POST',
        body: payload,
      });
      const outChapterId = (res && res.chapter_id) || targetChapter;
      const outBlockId = (res && res.block_id) || item.block_id || '';
      const outSug = (res && res.suggestion) || null;

      STATE.revisionMode = true;
      $('btn-rev-mode')?.classList.add('active');
      await loadChapter(outChapterId);
      if (outBlockId && outSug) {
        const blk = STATE.blocks.find((b) => b.id === outBlockId);
        if (blk && !blk.suggestion) {
          blk.suggestion = outSug;
          renderEditor();
        }
      }

      item._patched_block_id = outBlockId;
      item._patched_chapter_id = outChapterId;
      renderBlindReview();

      await jumpToPatchCard(outChapterId, outBlockId);
      toast(`已在「${(res && res.block_title) || outBlockId || outChapterId}」生成红绿修订建议卡${res && res.locked ? '（锁定段安全保护）' : ''}`, 4200);
    } catch (err) {
      toast(`生成盲审建议卡失败：${err.message}`, 4000);
      if (btn) {
        btn.disabled = false;
        btn.textContent = '＋ 作为建议卡插入正文';
      }
    }
  }

  async function jumpToPatchCard(chapterId, blockId) {
    if (chapterId && chapterId !== STATE.activeChapterId) {
      await loadChapter(chapterId);
    } else if (STATE.view !== 'editor') {
      switchView('editor', { skipReload: true });
    }
    setStageFilter('all');
    setTimeout(() => {
      const el = (blockId && ($(`patch-${blockId}`) || $(`block-${blockId}`))) || null;
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        el.classList.add('flash-ring');
        setTimeout(() => el.classList.remove('flash-ring'), 1600);
      }
    }, 80);
  }

  /* ==================== 14 SLASH COMMANDS (EDITOR + COPILOT) ==================== */

  const SLASH_COMMANDS = [
    { grp: '一、取证与查依据', cmd: '/查依据', desc: '检索三源规范/政策/红头文件并插入引文' },
    { grp: '一、取证与查依据', cmd: '/核现行', desc: '扫描废止旧标准（V10）并打开审校台一键升级现行 GB 55xxx' },
    { grp: '一、取证与查依据', cmd: '/查出处', desc: '查看当前参数与结论的客户原件页码及摘录' },
    { grp: '二、控口径与算账', cmd: '/插参数', desc: '展开参数对照条或插入蓝色联动参数芯片' },
    { grp: '二、控口径与算账', cmd: '/比差异', desc: '打开提资文件抽取清单与历史差异裁决台' },
    { grp: '二、控口径与算账', cmd: '/重算', desc: '0.1s 自动重算全篇指标与投资' },
    { grp: '三、写作、留白与锁定', cmd: '/留白', desc: '定位待补资料留白卡（诚实留白防编造）' },
    { grp: '三、写作、留白与锁定', cmd: '/精简', desc: '无损收起当前段落为领导摘要视图（保留原表）' },
    { grp: '三、写作、留白与锁定', cmd: '/展开', desc: '秒级无损展开当前段落完整正文与详表' },
    { grp: '三、写作、留白与锁定', cmd: '/扩写', desc: 'AI 扩写补强当前段落并生成段顶建议卡（保留表格与芯片）' },
    { grp: '三、写作、留白与锁定', cmd: '/锁定', desc: '锁定/解锁当前人工润色段（防 AI 覆盖）' },
    { grp: '四、审校、提资与协同', cmd: '/审校', desc: '触发 V1–V11 机检并打开统一审校台' },
    { grp: '四、审校、提资与协同', cmd: '/提资单', desc: '生成并导出发给甲方的补充提资与确认单' },
    { grp: '四、审校、提资与协同', cmd: '/接口单', desc: '查看与签认跨专业接口条件单' },
  ];

  function renderSlashMenu(filter = '', left = 320, top = 160) {
    const menu = $('slash-menu');
    if (!menu) return;
    const q = filter.trim().toLowerCase();
    const list = SLASH_COMMANDS.filter((c) => !q || (c.cmd + c.desc).toLowerCase().includes(q));
    STATE.slashFilteredCmds = list;
    STATE.slashActiveIdx = 0;
    if (!list.length) { closeSlashMenu(); return; }
    let html = '';
    let lastGrp = '';
    list.forEach((c, idx) => {
      if (c.grp !== lastGrp) { html += `<div class="slash-grp">${escHtml(c.grp)}</div>`; lastGrp = c.grp; }
      html += `
        <div class="slash-item ${idx === 0 ? 'active' : ''}" data-slash-idx="${idx}" onmousedown="event.preventDefault()" onclick="runSlashFromUi('${escAttr(c.cmd)}')">
          <span class="slash-cmd">${escHtml(c.cmd)}</span>
          <span class="slash-desc">${escHtml(c.desc)}</span>
        </div>`;
    });
    menu.innerHTML = html;
    menu.style.left = Math.max(12, Math.min(left, window.innerWidth - 356)) + 'px';
    menu.style.top = Math.max(60, Math.min(top, window.innerHeight - 396)) + 'px';
    menu.classList.add('open');
  }

  function updateSlashMenuSelection() {
    const menu = $('slash-menu');
    if (!menu) return;
    menu.querySelectorAll('.slash-item').forEach((el) => {
      const idx = Number(el.getAttribute('data-slash-idx'));
      const active = idx === STATE.slashActiveIdx;
      el.classList.toggle('active', active);
      if (active) el.scrollIntoView({ block: 'nearest' });
    });
  }

  function closeSlashMenu() {
    $('slash-menu')?.classList.remove('open');
    STATE.slashFilteredCmds = [];
    STATE.slashActiveIdx = 0;
  }

  function openSlashMenuAtRect(rect) {
    if (!rect || (rect.left === 0 && rect.top === 0 && rect.bottom === 0 && rect.width === 0)) {
      renderSlashMenu('', 360, 140);
      return;
    }
    renderSlashMenu('', rect.left, rect.bottom + 8);
  }

  function openSlashMenuAtBtn(ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const el = ev && (ev.currentTarget || ev.target);
    const r = el && el.getBoundingClientRect ? el.getBoundingClientRect() : null;
    openSlashMenuAtRect(r);
  }

  function openSlashMenuFromBubble(ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const el = ev && (ev.currentTarget || ev.target);
    const r = el && el.getBoundingClientRect ? el.getBoundingClientRect() : null;
    closeSelBubble();
    openSlashMenuAtRect(r);
  }

  function handleChatSlash(inp) {
    const v = String(inp.value || '').trimStart();
    // [v1.0.3 P0] Close slash palette as soon as whitespace follows the command so arguments are never swallowed!
    if (v.startsWith('/') && !/\s/.test(v)) {
      const r = inp.getBoundingClientRect();
      renderSlashMenu(v, r.left - 10, r.top - 380);
    } else {
      closeSlashMenu();
    }
  }

  function runSlashFromUi(raw) {
    closeSlashMenu();
    const inp = $('chat-input');
    if (inp && inp.value.startsWith('/')) inp.value = '';
    const trimmed = String(raw || '').trim();
    const m = trimmed.match(/^(\/\S+)(?:\s+([\s\S]*))?$/);
    if (m) {
      runSlashCommand(m[1], (m[2] || '').trim());
    } else if (trimmed) {
      runSlashCommand(trimmed, '');
    }
  }

  async function runSlashCommand(cmd, arg = '') {
    closeSlashMenu();
    // 1. Call real backend `/ai/slash` for full auditability & backend effects
    let backendRes = null;
    try {
      backendRes = await apiFetch(projApi('ai/slash'), {
        method: 'POST',
        body: {
          cmd,
          arg,
          chapter_id: STATE.activeChapterId,
          block_id: STATE.activeBlockId,
        },
      });
    } catch (err) {
      toast(`命令 ${cmd} 后端执行提示：${err.message}`, 3000);
    }

    const actObj = (backendRes && backendRes.action && typeof backendRes.action === 'object') ? backendRes.action : null;

    // 2. Execute concrete live UI action paired with backend result (ZERO duplicate API calls!)
    switch (cmd) {
      case '/查依据':
        if (arg) {
          switchView('refs', { skipReload: true });
          if ($('ref-search')) $('ref-search').value = arg;
          await fetchRefs();
        } else {
          openQuickRefModal();
        }
        break;
      case '/核现行':
        switchRightTab('audit');
        if (backendRes && backendRes.ok && backendRes.data && Array.isArray(backendRes.data.findings)) {
          STATE.lint = backendRes.data;
          renderAuditPanel();
          renderVitals();
          renderEditor();
        } else {
          await runLintScan({ silent: true });
        }
        break;
      case '/查出处': {
        const blk = STATE.blocks.find((b) => b.id === STATE.activeBlockId);
        const key = (actObj && actObj.slot_key)
          || ((arg && STATE.slotMap[arg]) ? arg : null)
          || (blk && Array.isArray(blk.slot_keys) && blk.slot_keys[0])
          || Object.keys(STATE.slotMap)[0];
        if (key) inspectSlot(key);
        else toast('当前暂无可查出处的工程参数');
        break;
      }
      case '/插参数': {
        if (actObj && actObj.type === 'open_slot_picker') {
          openSlotPickerPopover();
          break;
        }
        if (backendRes && (backendRes.locked || (actObj && actObj.type === 'refresh_block'))) {
          STATE.revisionMode = true;
          $('btn-rev-mode')?.classList.add('active');
          const destCh = (actObj && actObj.chapter_id) || STATE.activeChapterId;
          const destBlk = (actObj && actObj.block_id) || STATE.activeBlockId;
          await loadChapter(destCh, { skipViewSwitch: true });
          await jumpToPatchCard(destCh, destBlk);
          toast(backendRes.message || '当前段落已人工锁定（V7 保护），已在段顶生成参数芯片修订建议卡', 4200);
          break;
        }
        const chipHtml = actObj && actObj.html;
        const slotKey = (actObj && actObj.slot_key) || (arg && STATE.slotMap[arg] ? arg : null);
        if (!arg && !chipHtml && !slotKey) {
          openSlotPickerPopover();
          break;
        }
        if (chipHtml || slotKey) {
          await insertSlotChipIntoActiveBlock(slotKey || '', chipHtml || '');
          break;
        }
        openSlotPickerPopover();
        break;
      }
      case '/比差异':
        openNextPendingDiff();
        break;
      case '/重算':
        if (backendRes && backendRes.ok) {
          const d = (backendRes.data && typeof backendRes.data === 'object') ? backendRes.data : {};
          const changed = (d.changed_slots || backendRes.changed_slots || []).map((x) => x.slot_key || x);
          STATE.changedSlotKeys = new Set(changed);
          if (Array.isArray(backendRes.slots) || Array.isArray(d.slots)) {
            applySlotsPayload(Array.isArray(backendRes.slots) ? backendRes : d);
          } else {
            await fetchSlots();
          }
          await Promise.all([
            loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
            refreshInterfaces(),
            fetchStandardTables(),
            fetchProvenance(),
            fetchSchemes(),
          ]);
          renderParamsTable();
          renderFactStrip();
          renderVitals();
          renderEditor();
          toast(backendRes.message || '✓ 自动核算引擎重算完成');
        } else {
          await triggerRecalc();
        }
        break;
      case '/留白':
        await Promise.all([
          refreshChaptersSummary(),
          loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
        ]);
        await jumpToNextPending();
        break;
      case '/精简':
        if (backendRes && backendRes.ok === false) {
          toast(backendRes.llm_error || backendRes.message || '摘要视图切换失败', 4000);
        } else if (backendRes && backendRes.ok) {
          await loadChapter((actObj && actObj.chapter_id) || STATE.activeChapterId, { skipViewSwitch: true });
          toast(backendRes.message || '✓ 已无损收起为领导摘要视图（原稿与表格已保留）');
        } else if (STATE.activeBlockId) {
          await toggleBlockCollapse(STATE.activeBlockId, true);
        } else if (STATE.blocks.length) {
          await toggleBlockCollapse(STATE.blocks[0].id, true);
        }
        break;
      case '/展开':
        if (backendRes && backendRes.ok === false) {
          toast(backendRes.llm_error || backendRes.message || '展开正文失败', 4000);
        } else if (backendRes && backendRes.ok) {
          await loadChapter((actObj && actObj.chapter_id) || STATE.activeChapterId, { skipViewSwitch: true });
          toast(backendRes.message || '✓ 已无损展开完整正文与详表');
        } else if (STATE.activeBlockId) {
          await toggleBlockCollapse(STATE.activeBlockId, false);
        } else if (STATE.blocks.length) {
          await toggleBlockCollapse(STATE.blocks[0].id, false);
        }
        break;
      case '/扩写':
        if (backendRes && backendRes.ok === false) {
          toast(backendRes.llm_error || backendRes.message || 'AI 扩写失败', 4000);
        } else if (backendRes && backendRes.ok) {
          STATE.revisionMode = true;
          $('btn-rev-mode')?.classList.add('active');
          const destCh = (actObj && actObj.chapter_id) || STATE.activeChapterId;
          const destBlk = (actObj && actObj.block_id) || STATE.activeBlockId;
          await loadChapter(destCh, { skipViewSwitch: true });
          await jumpToPatchCard(destCh, destBlk);
          toast(backendRes.message || '✓ 已生成 AI 扩写补强修订建议卡（保留原表格与参数芯片）', 4200);
        } else {
          toast('AI 扩写服务暂不可用，请稍后重试', 3500);
        }
        break;
      case '/锁定':
        if (backendRes && backendRes.ok) {
          await Promise.all([
            loadChapter(STATE.activeChapterId, { skipViewSwitch: true }),
            fetchProvenance(),
          ]);
          if (STATE.rightTab === 'inspector' && STATE.provActiveCat === 'other') {
            renderOtherProvenance();
          }
          toast(backendRes.message || '✓ 已切换段落锁定状态');
        } else {
          toggleActiveBlockLock();
        }
        break;
      case '/审校':
        switchRightTab('audit');
        if (backendRes && backendRes.ok && backendRes.data && backendRes.data.summary) {
          STATE.lint = backendRes.data;
          renderAuditPanel();
          renderVitals();
          renderEditor();
          toast(backendRes.message || '✓ V1–V11 机检完成');
        } else {
          await runLintScan();
        }
        break;
      case '/提资单':
        openDataRequestModal();
        break;
      case '/接口单':
        switchRightTab('audit');
        $('audit-interfaces-card')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        toast('已定位至跨专业接口条件单');
        break;
      default:
        if (backendRes && backendRes.message) toast(backendRes.message);
        break;
    }

    if (backendRes && backendRes.message) {
      const slashActions = Array.isArray(backendRes.actions) && backendRes.actions.length
        ? backendRes.actions
        : (actObj && actObj.label ? [actObj] : []);
      STATE.chatMessages.push({ role: 'user', content: `${cmd}${arg ? ' ' + arg : ''}` });
      STATE.chatMessages.push({
        role: 'assistant',
        content: backendRes.message,
        meta: { model: 'slash', actions: slashActions },
      });
      renderChatStream();
    }
  }

  function handleSlashBackendEffect(slashRes) {
    if (!slashRes || !slashRes.cmd) return;
    if (slashRes.cmd === '/重算') triggerRecalc();
    if (slashRes.cmd === '/审校' || slashRes.cmd === '/核现行') { switchRightTab('audit'); runLintScan({ silent: true }); }
    if (slashRes.cmd === '/比差异') openNextPendingDiff();
    if (slashRes.cmd === '/提资单') openDataRequestModal();
  }

  /* ==================== MODALS: QUICK REF (⌘K), DATA REQUEST, EXPORT ==================== */

  function openQuickRefModal() {
    $('modal-title').textContent = '快速检索规范与政策并插入正文 (⌘K)';
    $('modal-body').innerHTML = `
      <input id="qref-input" class="search-input" style="width:100%;margin-bottom:12px;"
             placeholder="输入关键字即时检索本地规范库（如 304号大纲、绿建三星、1309号、抗震744号、GB 50099）..."
             oninput="renderQuickRefList()" />
      <div id="qref-list"></div>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">关闭</button>
      <button class="btn btn-dark" onclick="closeModal();switchView('refs')">进入三源规范与政策库</button>`;
    openModal();
    renderQuickRefList();
    setTimeout(() => $('qref-input')?.focus(), 40);
  }

  async function renderQuickRefList() {
    const q = ($('qref-input')?.value || '').trim();
    const box = $('qref-list');
    if (!box) return;
    try {
      const graphParams = new URLSearchParams();
      if (q) graphParams.set('q', q);
      else if (STATE.activeChapterId) graphParams.set('chapter_id', STATE.activeChapterId);
      graphParams.set('limit', '5');

      const [refsRes, graphRes] = await Promise.allSettled([
        apiFetch(projApi(`refs${q ? '?q=' + encodeURIComponent(q) : ''}`)),
        apiFetch(projApi(`refs/graph?${graphParams.toString()}`)),
      ]);
      const list = (refsRes.status === 'fulfilled' && refsRes.value && refsRes.value.refs) || [];
      const gClauses = (graphRes.status === 'fulfilled' && graphRes.value && Array.isArray(graphRes.value.clauses)) ? graphRes.value.clauses : [];
      indexRefs(list);

      const graphHtml = gClauses.length ? `
        <div style="font-size:11.5px;font-weight:700;color:var(--tone-slate-deep);margin-bottom:6px;">
          标准条款图谱精准命中（${gClauses.length} 条${graphRes.value && graphRes.value.latency_ms !== undefined ? ` · ${graphRes.value.latency_ms}ms` : ''}）
        </div>
        ${gClauses.slice(0, 5).map((cl) => {
          const code = cl.standard_code || cl.code || '';
          const cno = cl.clause_no || cl.clause || '';
          const mod = formatModalityBadge(cl.modality);
          const pg = formatPdfPages(cl.pdf_pages);
          return `
            <div class="std-card" style="margin-bottom:7px;border-left:3px solid var(--tone-slate);" onclick="closeModal();inspectClauseGraph('${escJsArg(code)}','${escJsArg(cno)}')">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:3px;flex-wrap:wrap;">
                <strong>${escHtml(code)}${cno ? ` §${escHtml(cno)}` : ''}</strong>
                <div style="display:flex;gap:4px;align-items:center;">
                  ${mod ? `<span class="modality-pill ${mod.cls}">${escHtml(mod.label.split(' ')[0])}</span>` : ''}
                  ${pg ? `<span class="pill neutral">${escHtml(pg)}</span>` : ''}
                  <button class="btn btn-xs btn-slate" onclick="event.stopPropagation();insertClauseCitationToChapter('${escJsArg(code)}','${escJsArg(cno)}','${escJsArg((cl.text || '').slice(0, 120))}');closeModal()">＋ 插入条款</button>
                </div>
              </div>
              ${cl.business_path ? `<div style="font-size:11.5px;color:var(--tone-slate-deep);margin-bottom:2px;">${escHtml(String(cl.business_path).replace(/\s*(?:->|→)\s*/g, ' › '))}</div>` : ''}
              <div style="font-size:12px;color:var(--ink-2);">${escHtml((cl.text || cl.normalized_text_candidate || '').slice(0, 140))}</div>
            </div>`;
        }).join('')}` : '';

      const refsHtml = list.slice(0, 10).map((r) => `
        <div class="std-card" style="margin-bottom:8px;" onclick="closeModal();inspectRef('${escAttr(r.id)}')">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px;flex-wrap:wrap;">
            <strong>${escHtml(r.code || '')} · ${escHtml(r.title || '')}</strong>
            <div style="display:flex;gap:5px;">
              ${r.status === 'superseded' ? '<span class="pill err">已废止</span>' : '<span class="pill green">现行</span>'}
              <button class="btn btn-xs btn-slate" onclick="event.stopPropagation();insertRefIntoCurrentChapter('${escAttr(r.id)}');closeModal()">＋ 插入正文</button>
            </div>
          </div>
          <div style="font-size:12px;color:var(--ink-2);">${escHtml(r.summary || (r.full_text || '').slice(0, 150))}</div>
        </div>`).join('');

      box.innerHTML = (graphHtml + refsHtml) || `<div class="empty-hint">未命中相关依据</div>`;
    } catch (err) {
      box.innerHTML = `<div class="empty-hint">检索失败：${escHtml(err.message)}</div>`;
    }
  }

  async function openDataRequestModal() {
    $('modal-title').textContent = '客户《补充提资与口径确认单》';
    $('modal-body').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在汇总缺料留白与冲突项...</div>`;
    $('modal-foot').innerHTML = `<button class="btn" onclick="closeModal()">关闭</button>`;
    openModal();
    try {
      const res = await apiFetch(projApi('export/data-request?format=json'));
      const items = (res && res.items) || [];
      const md = (res && res.markdown) || '';
      window.__w1212_last_dr_md = md;

      $('modal-body').innerHTML = items.length ? `
        <table class="legora-table" style="border:1px solid var(--glass-border);border-radius:10px;overflow:hidden;">
          <thead><tr><th>优先级</th><th>类型</th><th>需补充或确认事项</th><th>影响章节</th></tr></thead>
          <tbody>
            ${items.map((it) => {
              const score = it.priority_score ?? it.score ?? 1;
              const chs = it.impact_chapters || it.chapters || it.chapter;
              const chText = Array.isArray(chs) ? (chs.length ? chs.join('、') : '-') : (chs || '-');
              return `
              <tr>
                <td><span class="pill ${it.priority === 'P0' || score >= 4 ? 'err' : 'warn'}">${escHtml(it.priority || `权重 ${score}`)}</span></td>
                <td>${escHtml(it.kind || it.type || '待补充')}</td>
                <td><strong>${escHtml(it.title || it.label || it.description || '')}</strong>${it.detail ? `<div style="font-size:11.5px;color:var(--ink-2);">${escHtml(it.detail)}</div>` : ''}</td>
                <td style="font-size:12px;color:var(--ink-2);">${escHtml(chText)}</td>
              </tr>`;
            }).join('')}
          </tbody>
        </table>` : `<div class="info-card">✓ 当前无缺失资料或未决冲突项，无需补充提资。</div>`;

      $('modal-foot').innerHTML = `
        <button class="btn" onclick="closeModal()">关闭</button>
        <button class="btn" onclick="copyLastDataRequest()">复制 Markdown</button>
        <button class="btn" onclick="downloadBinary(projApi('export/data-request?format=md'), '补充提资单.md')">下载 .md</button>
        <button class="btn btn-dark" onclick="downloadBinary(projApi('export/data-request?format=docx'), '补充提资单.docx')">下载 Word (.docx)</button>`;
    } catch (err) {
      $('modal-body').innerHTML = `<div class="info-card">加载提资单失败：${escHtml(err.message)}</div>`;
    }
  }

  async function copyTextSafe(text) {
    const str = String(text || '');
    if (!str) return false;
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(str);
        return true;
      } catch (_) {}
    }
    try {
      const ta = document.createElement('textarea');
      ta.value = str;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      ta.style.top = '0';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  async function copyLastDataRequest() {
    const txt = window.__w1212_last_dr_md || '';
    if (!txt) {
      toast('当前无提资单 Markdown 内容可复制');
      return;
    }
    const ok = await copyTextSafe(txt);
    toast(ok ? '✓ 已复制提资单 Markdown 到剪贴板' : '复制失败，请手动下载 .md 文件');
  }

  function openExportModal() {
    const { pendingDiffs, pendingBlocks, openLints, pendingInterfaces } = computePendingCounts();
    const pname = STATE.project ? STATE.project.name : '可研报告';
    const v = STATE.vitals || {};
    const pm = getPackMeta(STATE.project && STATE.project.pack_id);
    const primaryScale = v.primary_scale_label || formatValWithUnit(v[pm.primarySlot], pm.primaryUnit);
    const schemesCnt = (STATE.schemesData && Array.isArray(STATE.schemesData.schemes)) ? STATE.schemesData.schemes.length : 0;
    const sheetLabel = schemesCnt > 0
      ? `8-Sheet 真公式（T1–T5 + 敏感性 + 08_多方案比选分析）`
      : `7-Sheet 真公式（T1–T5 + 敏感性矩阵）`;
    const isReview = STATE.exportMode === 'review';
    const modeBadge = isReview
      ? '<span class="pill warn">内部校审版（含三级校审追溯表）</span>'
      : '<span class="pill green">送审清洁版（含图表目录·隐去内部留白）</span>';
    $('modal-title').textContent = `导出报批交付件 · ${pname}`;
    $('modal-body').innerHTML = `
      ${(openLints > 0 || pendingDiffs > 0) ? `
        <div class="blank-card" style="margin-top:0;margin-bottom:12px;">
          <div class="blank-head">
            <div class="blank-title">当前尚有 ${openLints} 处 V1–V11 硬伤 / ${pendingDiffs} 处文件差异待处理</div>
            <button class="btn btn-sm btn-terra" onclick="closeModal();switchRightTab('audit')">去统一审校台处理 →</button>
          </div>
        </div>` : ''}
      <div class="skel-box">
        <div class="skel-row"><span><strong>1. 政府报批 Word 详稿（.docx）</strong>：${escHtml(pname)}可行性研究报告.docx</span>${modeBadge}</div>
        <div class="skel-row"><span><strong>2. 公式版财务评价底稿（.xlsx）</strong>：${escHtml(sheetLabel)}</span><span class="pill ok">${schemesCnt > 0 ? '8-Sheet Live' : '7-Sheet Live'}</span></div>
        <div class="skel-row"><span><strong>3. 一键报批归档包（.zip）</strong>：Word + Excel + 提资单 + 审校简报 + 图表原图</span><span class="pill green">完整归档</span></div>
        <div class="skel-row"><span><strong>核心口径</strong>：${escHtml(primaryScale)} · ${formatNum(v.total_area)}m² · 总投资 ${formatNum(v.total_investment)}万元</span><span class="pill ok">项目统一基准参数同步</span></div>
        <div class="skel-row"><span><strong>质量状态</strong>：硬伤 ${openLints} 处 · 留白 ${pendingBlocks} 处 · 接口单待签 ${pendingInterfaces} 项</span><span class="pill ${(openLints + pendingBlocks + pendingInterfaces) === 0 ? 'green' : 'warn'}">${(openLints + pendingBlocks + pendingInterfaces) === 0 ? '全绿就绪' : '可先导预览'}</span></div>
      </div>`;
    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn" onclick="closeModal();openExportSettingsModal()">报批封面与排版设置</button>
      <button class="btn" onclick="closeModal();triggerDocxCommentsImport()">导入修订版 Word (.docx)</button>
      <button class="btn btn-slate" onclick="closeModal();exportDeliverable('xlsx')">导出公式版 Excel</button>
      <button class="btn btn-terra" onclick="closeModal();exportDeliverable('zip')">一键归档包 (.zip)</button>
      <button class="btn btn-dark" onclick="closeModal();exportDeliverable('docx')">导出报批 Word (.docx)</button>`;
    openModal();
  }

  async function openExportSettingsModal() {
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    const pname = STATE.project ? STATE.project.name : '可研报告';
    $('modal-title').textContent = `报批封面与排版设置 · ${pname}`;
    $('modal-body').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在加载当前项目封面与排版配置...</div>`;
    $('modal-foot').innerHTML = `<button class="btn" onclick="closeModal()">取消</button>`;
    openModal({ wide: true });

    let cfg = STATE.exportSettings || {};
    try {
      const [expRes] = await Promise.all([
        apiFetch(projApi('settings/export')).catch(() => null),
        fetchSecurityMode().catch(() => null),
      ]);
      if (expRes) {
        cfg = (expRes && (expRes.settings || expRes)) || {};
        STATE.exportSettings = cfg;
      }
    } catch (_) {
      // Keep cached/default values if endpoint not yet populated
    }

    const clientOrg = cfg.client_org || '';
    const authorOrg = cfg.author_org || '';
    const qualGrade = cfg.qualification_grade || '';
    const projectCode = cfg.project_code || '';
    const reportDate = cfg.report_date || '';
    const typo = cfg.typography_preset === 'modern_yahei' ? 'modern_yahei' : 'gov_fangsong';
    const defMode = (STATE.exportMode === 'review' || STATE.exportMode === 'clean')
      ? STATE.exportMode
      : (cfg.default_export_mode === 'review' ? 'review' : 'clean');
    STATE.exportMode = defMode;
    syncExportModeUi();

    $('modal-body').innerHTML = `
      <p style="font-size:12px;color:var(--ink-2);margin-bottom:12px;">
        配置政府报批 Word 封面页眉、编制单位资信、公文排版字体与默认导出模式。保存后，下次导出 <strong>.docx</strong> 或 <strong>.zip 归档包</strong> 将自动生效：
      </p>
      <div class="cover-form-grid">
        <div class="form-field">
          <label for="exp-set-client-org">委托单位 (client_org)</label>
          <input id="exp-set-client-org" type="text" value="${escAttr(clientOrg)}" placeholder="如：北京市丰台区教育委员会" oninput="updateExportCoverPreview()" />
        </div>
        <div class="form-field">
          <label for="exp-set-author-org">编制单位 (author_org)</label>
          <input id="exp-set-author-org" type="text" value="${escAttr(authorOrg)}" placeholder="如：1212zz 智能工程咨询研究院" oninput="updateExportCoverPreview()" />
        </div>
        <div class="form-field">
          <label for="exp-set-qual-grade">工程咨询资信等级 (qualification_grade)</label>
          <input id="exp-set-qual-grade" type="text" value="${escAttr(qualGrade)}" placeholder="如：工程咨询单位甲级资信（建筑）" oninput="updateExportCoverPreview()" />
        </div>
        <div class="form-field">
          <label for="exp-set-project-code">项目编号 (project_code)</label>
          <input id="exp-set-project-code" type="text" value="${escAttr(projectCode)}" placeholder="如：FT-LZ-2026-001" oninput="updateExportCoverPreview()" />
        </div>
        <div class="form-field">
          <label for="exp-set-report-date">报告编制日期 (report_date)</label>
          <input id="exp-set-report-date" type="text" value="${escAttr(reportDate)}" placeholder="如：2026年12月" oninput="updateExportCoverPreview()" />
        </div>
        <div class="form-field">
          <label for="exp-set-typography">公文排版风格 (typography_preset)</label>
          <select id="exp-set-typography" onchange="selectTypographyPreset(this.value)">
            <option value="gov_fangsong" ${typo === 'gov_fangsong' ? 'selected' : ''}>仿宋公文体（仿宋_GB2312 / 黑体 · 政府报批标准）</option>
            <option value="modern_yahei" ${typo === 'modern_yahei' ? 'selected' : ''}>现代商务体（微软雅黑 · 汇报审阅版）</option>
          </select>
        </div>
      </div>

      <div class="form-field" style="margin-top:2px;">
        <label for="exp-set-default-mode">默认 Word 导出模式 (default_export_mode)</label>
        <input type="hidden" id="exp-set-default-mode" value="${escAttr(defMode)}" />
        <div class="export-mode-bar" style="margin-top:4px;">
          <button type="button" class="export-mode-btn ${defMode === 'clean' ? 'active' : ''}" id="expmode-modal-clean" onclick="setExportMode('clean')">送审清洁版（隐藏内部留白 + 含图表目录）</button>
          <button type="button" class="export-mode-btn ${defMode === 'review' ? 'active' : ''}" id="expmode-modal-review" onclick="setExportMode('review')">内部校审版（保留留白 + 附三级校审追溯表）</button>
        </div>
      </div>

      <div class="typo-cards">
        <button type="button" class="typo-card ${typo === 'gov_fangsong' ? 'active' : ''}" id="typo-card-gov_fangsong" onclick="selectTypographyPreset('gov_fangsong')">
          <div class="typo-card-title">仿宋公文体（gov_fangsong）</div>
          <div class="typo-card-sub">正文仿宋_GB2312 + 标题黑体，严守政府投资可研报批公文规范</div>
        </button>
        <button type="button" class="typo-card ${typo === 'modern_yahei' ? 'active' : ''}" id="typo-card-modern_yahei" onclick="selectTypographyPreset('modern_yahei')">
          <div class="typo-card-title">现代商务体（modern_yahei）</div>
          <div class="typo-card-sub">正文与标题统一微软雅黑，高屏显清晰度，适合专题汇报与评审</div>
        </button>
      </div>

      <div class="form-field" style="margin-top:12px;">
        <label>数据安全与联网策略（系统安全地板：${escHtml((SECURITY_MODE_META[STATE.systemSecurityFloor] || SECURITY_MODE_META.cloud_sanitized).label)}）</label>
        <div class="sec-cards-grid">
          ${Object.entries(SECURITY_MODE_META).map(([mk, mm]) => {
            const effMode = effectiveSecurityMode();
            const disabled = (SECURITY_MODE_RANK[mk] ?? 0) < (SECURITY_MODE_RANK[STATE.systemSecurityFloor] ?? 0);
            return `
              <button type="button" class="sec-card ${effMode === mk ? 'active' : ''}" id="sec-card-${mk}" ${disabled ? 'disabled title="受系统安全地板限制，不可降级"' : ''} onclick="selectSecurityModeInSettings('${mk}')">
                <div class="sec-card-title">${uiIco('shield', 'ui-ico-sm')} ${escHtml(mm.label)}</div>
                <div class="sec-card-sub">${escHtml(mm.desc)}</div>
              </button>`;
          }).join('')}
        </div>
      </div>

      <div class="form-field" style="margin-top:12px;">
        <div class="staff-roster-head">
          <label>编制人员名单（配置后自动在 Word 封面后生成规范签字页）</label>
          <button type="button" class="btn btn-xs" onclick="addStaffRosterRow()">＋ 添加编制人员</button>
        </div>
        <div class="staff-roster-table-wrap">
          <table class="staff-roster-table">
            <thead>
              <tr>
                <th>职责分工</th>
                <th>姓名</th>
                <th>职称</th>
                <th>执业资格证书号</th>
                <th style="width:40px;">操作</th>
              </tr>
            </thead>
            <tbody id="exp-staff-roster-tbody">
              ${(Array.isArray(cfg.staff_roster) && cfg.staff_roster.length)
                ? cfg.staff_roster.map((item) => buildStaffRosterRowHtml(item)).join('')
                : `<tr class="staff-roster-empty-row"><td colspan="5">暂未配置编制人员（点击右上角「＋ 添加编制人员」按需添加，留空则导出时跳过签字页）</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>

      <div class="cover-preview-box" id="cover-preview-box"></div>`;

    STATE.settingsPendingSecurityMode = effectiveSecurityMode();

    $('modal-foot').innerHTML = `
      <button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-slate" id="btn-save-export-docx" onclick="saveExportSettings({ exportAfter: true })">保存并导出 Word</button>
      <button class="btn btn-dark" id="btn-save-export-settings" onclick="saveExportSettings()">✓ 保存设置</button>`;

    updateExportCoverPreview();
  }

  function selectTypographyPreset(preset) {
    const val = preset === 'modern_yahei' ? 'modern_yahei' : 'gov_fangsong';
    const sel = $('exp-set-typography');
    if (sel) sel.value = val;
    $('typo-card-gov_fangsong')?.classList.toggle('active', val === 'gov_fangsong');
    $('typo-card-modern_yahei')?.classList.toggle('active', val === 'modern_yahei');
    updateExportCoverPreview();
  }

  function updateExportCoverPreview() {
    const box = $('cover-preview-box');
    if (!box) return;
    const pname = STATE.project ? STATE.project.name : '可行性研究报告';
    const clientOrg = ($('exp-set-client-org')?.value || '').trim() || '（待填委托单位）';
    const authorOrg = ($('exp-set-author-org')?.value || '').trim() || '（待填编制单位）';
    const qualGrade = ($('exp-set-qual-grade')?.value || '').trim() || '（待填咨询资信等级）';
    const projectCode = ($('exp-set-project-code')?.value || '').trim() || '待编项目号';
    const reportDate = ($('exp-set-report-date')?.value || '').trim() || '2026年12月';
    const typo = $('exp-set-typography')?.value || 'gov_fangsong';
    const typoLabel = typo === 'modern_yahei' ? '微软雅黑 · 现代商务体' : '仿宋_GB2312 / 黑体 · 政府报批公文体';
    const fontFamily = typo === 'modern_yahei'
      ? '"PingFang SC", "Microsoft YaHei", sans-serif'
      : '"FangSong", "STFangsong", "Songti SC", serif';

    box.innerHTML = `
      <div class="cover-preview-header">
        <span>页眉预览：${escHtml(pname)}可行性研究报告 · ${escHtml(projectCode)}</span>
        <span class="pill ok">${escHtml(typoLabel)}</span>
      </div>
      <div style="font-family:${fontFamily};">
        <div style="text-align:right;font-size:11.5px;color:var(--ink-3);">项目编号：${escHtml(projectCode)}</div>
        <div class="cover-preview-title">${escHtml(pname)}<br/>可行性研究报告</div>
        <div class="cover-preview-meta">
          <div><strong>委托单位：</strong>${escHtml(clientOrg)}</div>
          <div><strong>编制单位：</strong>${escHtml(authorOrg)}</div>
          <div><strong>资信等级：</strong>${escHtml(qualGrade)}</div>
          <div><strong>编制日期：</strong>${escHtml(reportDate)}</div>
        </div>
      </div>`;
  }

  const STAFF_ROSTER_ROLES = ['公司领导', '部门负责人', '项目审核人', '项目负责人', '主要编制人员'];

  function buildStaffRosterRowHtml(item = {}) {
    const roleVal = String(item.role || '主要编制人员').trim();
    const roleOptions = STAFF_ROSTER_ROLES.includes(roleVal)
      ? STAFF_ROSTER_ROLES
      : [roleVal, ...STAFF_ROSTER_ROLES];
    return `
      <tr class="staff-roster-row">
        <td>
          <select class="staff-role-input">
            ${roleOptions.map((r) => `<option value="${escAttr(r)}" ${r === roleVal ? 'selected' : ''}>${escHtml(r)}</option>`).join('')}
          </select>
        </td>
        <td><input type="text" class="staff-name-input" value="${escAttr(item.name || '')}" placeholder="姓名" /></td>
        <td><input type="text" class="staff-title-input" value="${escAttr(item.title || '')}" placeholder="如：高级工程师" /></td>
        <td><input type="text" class="staff-cert-input" value="${escAttr(item.cert_no || '')}" placeholder="如：咨登2024xxxx" /></td>
        <td style="text-align:center;">
          <button type="button" class="btn btn-xs blk-action-ghost" onclick="removeStaffRosterRow(this)" title="移除此行">${uiIco('trash', 'ui-ico-xs')}</button>
        </td>
      </tr>`;
  }

  function addStaffRosterRow(preset = {}) {
    const tbody = $('exp-staff-roster-tbody');
    if (!tbody) return;
    tbody.querySelector('.staff-roster-empty-row')?.remove();
    const existingCnt = tbody.querySelectorAll('tr.staff-roster-row').length;
    const defaultRole = preset.role || STAFF_ROSTER_ROLES[Math.min(existingCnt, STAFF_ROSTER_ROLES.length - 1)];
    tbody.insertAdjacentHTML('beforeend', buildStaffRosterRowHtml({ ...preset, role: defaultRole }));
  }

  function removeStaffRosterRow(btn) {
    const tr = btn && btn.closest('tr.staff-roster-row');
    const tbody = tr && tr.parentElement;
    if (tr) tr.remove();
    if (tbody && !tbody.querySelector('tr.staff-roster-row')) {
      tbody.innerHTML = `<tr class="staff-roster-empty-row"><td colspan="5">暂未配置编制人员（点击右上角「＋ 添加编制人员」按需添加，留空则导出时跳过签字页）</td></tr>`;
    }
  }

  function collectStaffRosterFromModal() {
    const rows = document.querySelectorAll('#exp-staff-roster-tbody tr.staff-roster-row');
    const out = [];
    rows.forEach((tr) => {
      const role = (tr.querySelector('.staff-role-input')?.value || '').trim();
      const name = (tr.querySelector('.staff-name-input')?.value || '').trim();
      const title = (tr.querySelector('.staff-title-input')?.value || '').trim();
      const cert_no = (tr.querySelector('.staff-cert-input')?.value || '').trim();
      if (name || title || cert_no) {
        out.push({ role: role || '主要编制人员', name, title, cert_no });
      }
    });
    return out;
  }

  async function saveExportSettings(opts = {}) {
    if (!STATE.projectId || STATE.isSavingExportSettings) return;
    STATE.isSavingExportSettings = true;
    const btn = $('btn-save-export-settings');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 保存中…'; }

    const payload = {
      client_org: ($('exp-set-client-org')?.value || '').trim(),
      author_org: ($('exp-set-author-org')?.value || '').trim(),
      qualification_grade: ($('exp-set-qual-grade')?.value || '').trim(),
      project_code: ($('exp-set-project-code')?.value || '').trim(),
      report_date: ($('exp-set-report-date')?.value || '').trim(),
      typography_preset: ($('exp-set-typography')?.value || 'gov_fangsong'),
      default_export_mode: ($('exp-set-default-mode')?.value || STATE.exportMode || 'clean'),
      staff_roster: collectStaffRosterFromModal(),
    };

    try {
      const res = await apiFetch(projApi('settings/export'), {
        method: 'PATCH',
        body: payload,
      });
      STATE.exportSettings = (res && (res.settings || res)) || payload;
      const nextSec = STATE.settingsPendingSecurityMode;
      if (nextSec && SECURITY_MODE_META[nextSec] && nextSec !== effectiveSecurityMode()) {
        try {
          const secRes = await apiFetch(projApi('security-mode'), {
            method: 'PATCH',
            body: { security_mode: nextSec },
          });
          if (secRes && secRes.security_mode) STATE.securityMode = secRes.security_mode;
          if (secRes && secRes.system_floor) STATE.systemSecurityFloor = secRes.system_floor;
          syncSecurityModeUi();
        } catch (secErr) {
          toast(`安全模式更新受限：${secErr.message}`, 3600);
        }
      }
      toast('报批封面、排版与安全策略已保存！', 3800);
      if (opts.exportAfter) {
        closeModal();
        exportDeliverable('docx');
      } else {
        closeModal();
      }
    } catch (err) {
      toast(`保存封面设置失败：${err.message}`, 4000);
    } finally {
      STATE.isSavingExportSettings = false;
      if (btn) { btn.disabled = false; btn.textContent = '✓ 保存设置'; }
    }
  }

  async function openSnapshotsModal() {
    if (!STATE.projectId) {
      toast('请先选择项目');
      return;
    }
    const pname = STATE.project ? STATE.project.name : STATE.projectId;
    STATE.confirmRestoreId = null;
    $('modal-title').textContent = `版本快照与安全回滚 · ${pname}`;
    $('modal-body').innerHTML = `<div class="loading-card"><span class="spinner"></span> 正在加载版本快照历史...</div>`;
    $('modal-foot').innerHTML = `<button class="btn" onclick="closeModal()">关闭</button>`;
    openModal({ wide: true });
    await refreshSnapshotsModal();
  }

  async function refreshSnapshotsModal() {
    try {
      const res = await apiFetch(projApi('snapshots'));
      STATE.snapshots = (res && Array.isArray(res.snapshots)) ? res.snapshots : [];
      renderSnapshotsModal();
    } catch (err) {
      $('modal-body').innerHTML = `<div class="info-card">加载版本快照失败：${escHtml(err.message)}</div>`;
    }
  }

  function renderSnapshotsModal() {
    const triggerBadges = {
      manual: ['ok', '人工快照'],
      auto_wave: ['green', '波次自动'],
      auto_diff: ['warn', '裁决前备份'],
      pre_restore: ['neutral', '回滚前保护'],
    };

    const listHtml = STATE.snapshots.length ? STATE.snapshots.map((snap) => {
      const [bCls, bTxt] = triggerBadges[snap.trigger_type] || ['neutral', snap.trigger_type || '快照'];
      const sum = snap.summary || {};
      const sumParts = [];
      if (sum.primary_scale_label) sumParts.push(sum.primary_scale_label);
      if (sum.total_investment !== undefined && sum.total_investment !== null) sumParts.push(`总投资 ${formatNum(sum.total_investment)}万`);
      if (sum.slots_count !== undefined) sumParts.push(`${sum.slots_count} 项参数`);
      if (sum.blocks_count !== undefined) sumParts.push(`${sum.blocks_count} 正文段`);
      const diffData = STATE.snapshotDiffCache[snap.id];
      const isConfirming = STATE.confirmRestoreId === snap.id;

      let diffHtml = '';
      if (diffData) {
        const sDiffs = Array.isArray(diffData.slot_diffs) ? diffData.slot_diffs : [];
        const bDiffs = Array.isArray(diffData.block_diffs) ? diffData.block_diffs : [];
        if (!sDiffs.length && !bDiffs.length) {
          diffHtml = `<div class="snap-diff-box" id="snap-diff-${escAttr(snap.id)}">✓ 当前项目参数与正文段落与该快照完全一致（0 处差异）。</div>`;
        } else {
          diffHtml = `
            <div class="snap-diff-box" id="snap-diff-${escAttr(snap.id)}">
              ${sDiffs.length ? `
                <div class="snap-diff-sec">
                  <strong>工程参数差异 (${sDiffs.length})</strong>
                  ${sDiffs.map((sd) => `
                    <div class="snap-diff-row">
                      <span><strong>${escHtml(sd.label || sd.slot_key)}</strong> <code>${escHtml(sd.slot_key)}</code></span>
                      <span>
                        <span class="pill ok">快照：${escHtml(formatValWithUnit(sd.snap_val, sd.unit))}</span>
                        →
                        <span class="pill warn">当前：${escHtml(formatValWithUnit(sd.current_val, sd.unit))}</span>
                      </span>
                    </div>`).join('')}
                </div>` : ''}
              ${bDiffs.length ? `
                <div class="snap-diff-sec">
                  <strong>正文段落差异 (${bDiffs.length})</strong>
                  ${bDiffs.map((bd) => {
                    const stCls = bd.status === 'added' ? 'green' : (bd.status === 'removed' ? 'err' : 'warn');
                    const stTxt = bd.status === 'added' ? '当前新增' : (bd.status === 'removed' ? '当前已删' : '内容变动');
                    const diffLines = Array.isArray(bd.diff_lines) ? bd.diff_lines : [];
                    const removedLines = Array.isArray(bd.removed_lines) ? bd.removed_lines : [];
                    const addedLines = Array.isArray(bd.added_lines) ? bd.added_lines : [];
                    let proseDiffHtml = '';
                    if (diffLines.length) {
                      const shown = diffLines.slice(0, 24);
                      proseDiffHtml = `<div class="snap-diff-lines">${shown.map((ln) => {
                        const s = String(ln || '');
                        const cls = s.startsWith('+') && !s.startsWith('+++')
                          ? 'add'
                          : (s.startsWith('-') && !s.startsWith('---') ? 'del' : (s.startsWith('@@') ? 'hunk' : 'ctx'));
                        return `<div class="snap-diff-line ${cls}">${escHtml(s)}</div>`;
                      }).join('')}${diffLines.length > 24 ? `<div class="snap-diff-line hunk">… 另有 ${diffLines.length - 24} 行变动</div>` : ''}</div>`;
                    } else if (removedLines.length || addedLines.length) {
                      proseDiffHtml = `<div class="snap-diff-lines">${removedLines.slice(0, 10).map((ln) => `<div class="snap-diff-line del">- ${escHtml(ln)}</div>`).join('')}${addedLines.slice(0, 10).map((ln) => `<div class="snap-diff-line add">+ ${escHtml(ln)}</div>`).join('')}</div>`;
                    }
                    return `
                      <div class="snap-diff-block-item">
                        <div class="snap-diff-row">
                          <span>${escHtml(bd.chapter_id || '')} · <strong>${escHtml(bd.title || bd.block_id)}</strong></span>
                          <span style="display:inline-flex;gap:5px;align-items:center;">
                            <span class="pill ${stCls}">${stTxt}</span>
                            <span style="color:var(--ink-3);font-size:11.5px;">快照 ${bd.snap_chars ?? 0}字 → 当前 ${bd.current_chars ?? 0}字</span>
                          </span>
                        </div>
                        ${proseDiffHtml}
                      </div>`;
                  }).join('')}
                </div>` : ''}
            </div>`;
        }
      }

      const confirmHtml = isConfirming ? `
        <div class="snap-confirm-bar">
          <span>确认回滚至「${escHtml(snap.label || snap.id)}」？系统会先自动创建 <code>pre_restore</code> 安全快照。</span>
          <div style="display:flex;gap:6px;">
            <button class="btn btn-xs" onclick="cancelRestoreSnapshot()">取消</button>
            <button class="btn btn-xs btn-terra" id="btn-confirm-restore-${escAttr(snap.id)}" onclick="confirmRestoreSnapshot('${escAttr(snap.id)}')">✓ 确认回滚</button>
          </div>
        </div>` : '';

      return `
        <div class="snap-card" id="snap-card-${escAttr(snap.id)}">
          <div class="snap-card-top">
            <strong style="font-size:13px;">${escHtml(snap.label || snap.id)}</strong>
            <span class="pill ${bCls}">${escHtml(bTxt)}</span>
          </div>
          <div class="snap-card-meta">
            <span>${escHtml(snap.created_at || '')}</span>
            ${sumParts.map((sp) => `<span class="pill neutral">${escHtml(sp)}</span>`).join('')}
          </div>
          <div class="snap-card-actions">
            <button class="btn btn-xs" onclick="toggleSnapshotDiff('${escAttr(snap.id)}')">${diffData ? '收起差异' : '对比差异'}</button>
            <button class="btn btn-xs btn-slate" onclick="requestRestoreSnapshot('${escAttr(snap.id)}')">↺ 一键回滚</button>
          </div>
          ${confirmHtml}
          ${diffHtml}
        </div>`;
    }).join('') : `<div class="info-card empty-hint">暂无历史快照。点击上方「保存当前快照」记录基线，或在波次生成/文件裁决时自动留痕。</div>`;

    $('modal-body').innerHTML = `
      <div class="snap-create-row">
        <input id="snap-label-input" placeholder="输入快照备注，如：v1-专家评审前基线" onkeydown="if(event.key==='Enter'){createManualSnapshot();}" />
        <button class="btn btn-dark" id="btn-create-snap" onclick="createManualSnapshot()">保存当前快照</button>
      </div>
      <div class="snap-safety-note">
        安全保障：每次点击「↺ 一键回滚」都会先自动保存 <code>pre_restore</code> 保护快照，再原子恢复参数与正文并触发 0.1s 重算，绝不丢失当前成果。
      </div>
      <div class="snap-list" id="snapshots-list-root">${listHtml}</div>`;

    $('modal-foot').innerHTML = `
      <button class="btn" onclick="refreshSnapshotsModal()">↻ 刷新列表</button>
      <button class="btn btn-dark" onclick="closeModal()">关闭</button>`;
  }

  async function createManualSnapshot() {
    const inp = $('snap-label-input');
    const label = (inp ? inp.value : '').trim() || `手动快照 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`;
    const btn = $('btn-create-snap');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 保存中...'; }
    try {
      await apiFetch(projApi('snapshots'), {
        method: 'POST',
        body: { label, trigger_type: 'manual' },
      });
      if (inp) inp.value = '';
      STATE.snapshotDiffCache = {};
      await refreshSnapshotsModal();
      toast(`已保存版本快照：${label}`);
    } catch (err) {
      toast(`保存快照失败：${err.message}`, 3500);
      if (btn) { btn.disabled = false; btn.textContent = '保存当前快照'; }
    }
  }

  async function toggleSnapshotDiff(sid) {
    if (STATE.snapshotDiffCache[sid]) {
      delete STATE.snapshotDiffCache[sid];
      renderSnapshotsModal();
      return;
    }
    try {
      const res = await apiFetch(projApi(`snapshots/${encodeURIComponent(sid)}/diff`));
      STATE.snapshotDiffCache[sid] = res;
      renderSnapshotsModal();
    } catch (err) {
      toast(`对比快照差异失败：${err.message}`, 3500);
    }
  }

  function requestRestoreSnapshot(sid) {
    STATE.confirmRestoreId = sid;
    renderSnapshotsModal();
  }

  function cancelRestoreSnapshot() {
    STATE.confirmRestoreId = null;
    renderSnapshotsModal();
  }

  async function confirmRestoreSnapshot(sid) {
    const btn = $(`btn-confirm-restore-${sid}`);
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> 回滚中...'; }
    try {
      const res = await apiFetch(projApi(`snapshots/${encodeURIComponent(sid)}/restore`), {
        method: 'POST',
        body: {},
      });
      STATE.confirmRestoreId = null;
      STATE.snapshotDiffCache = {};
      await loadProjectWorkspace();
      await refreshSnapshotsModal();
      toast(`↺ 已安全回滚至快照（已自动生成保护快照 ${res.safety_snapshot_id || 'pre_restore'}）`, 3600);
    } catch (err) {
      toast(`回滚快照失败：${err.message}`, 3500);
      if (btn) { btn.disabled = false; btn.textContent = '✓ 确认回滚'; }
    }
  }

  function openModal(opts = {}) {
    const dlg = $('modal-dialog');
    if (dlg) {
      dlg.classList.toggle('modal-wide', Boolean(opts && opts.wide));
      dlg.classList.toggle('modal-rt', Boolean(opts && opts.rt));
    }
    $('modal-bg')?.classList.add('open');
  }
  function closeModal() {
    STATE.preWriteChecklistOpen = false;
    STATE.pendingExportGate = null;
    $('modal-dialog')?.classList.remove('modal-wide');
    $('modal-dialog')?.classList.remove('modal-rt');
    $('modal-bg')?.classList.remove('open');
  }

  function toggleMoreActionsMenu(ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    closeProjectMenu();
    closeExportMenu();
    $('more-actions-menu')?.classList.toggle('open');
  }

  function closeMoreActionsMenu() {
    $('more-actions-menu')?.classList.remove('open');
  }

  /* ==================== NAVIGATION, TOOLBARS & SELECTION BUBBLE ==================== */

  function switchView(v, opts = {}) {
    const prevView = STATE.view;
    STATE.view = v;
    closePopover();
    ['editor', 'params', 'refs', 'progress'].forEach((k) => {
      $(`view-${k}`)?.classList.toggle('active', k === v);
      $(`vtab-${k}`)?.classList.toggle('active', k === v);
    });
    const isEditor = v === 'editor';
    const plateActive = isPlateModeEnabled();
    // [UI-01] Hide .ws-toolbar cleanly on non-editor views
    $('ws-toolbar')?.classList.toggle('ws-toolbar-hidden', !isEditor);
    $('word-ribbon')?.classList.toggle('open', !plateActive && isEditor && STATE.ribbonOpen);
    $('plate-fixed-toolbar-slot')?.classList.toggle('plate-toolbar-hidden', !plateActive || !isEditor || STATE.plateToolbarOpen === false);
    $('plate-find-bar-slot')?.classList.toggle('plate-toolbar-hidden', !plateActive || !isEditor);
    $('lens-bar')?.classList.toggle('open', isEditor && STATE.lensOpen);
    $('fact-strip')?.classList.toggle('open', isEditor && STATE.factStripOpen);

    // [UI-10] Auto-collapse right rail on params view (+316–348px horizontal room) & restore on leave
    const grid = $('body-grid');
    if (grid && !STATE.focusMode) {
      if (v === 'params' && prevView !== 'params') {
        STATE.rightCollapsedBeforeParams = grid.classList.contains('right-collapsed');
        grid.classList.add('right-collapsed');
      } else if (v !== 'params' && prevView === 'params') {
        if (STATE.rightCollapsedBeforeParams === false) {
          grid.classList.remove('right-collapsed');
        }
        STATE.rightCollapsedBeforeParams = null;
      }
    }

    if (!opts.skipReload) {
      if (v === 'params') {
        renderParamsTable();
        fetchStandardTables();
        fetchStandardCharts();
        fetchSchemes();
      }
      if (v === 'refs') {
        if (!STATE.refPrecedence) fetchRefPrecedence();
        else renderRefsPrecedenceBar();
        if (!STATE.normWatch) fetchNormWatch();
        else syncNormWatchAlertChip();
        fetchRefs();
      }
      if (v === 'progress') {
        syncDraftModeUi();
        fetchWaveStatus(false);
        fetchPrecedentBar();
      }
    }
  }

  function setStageFilter(st) {
    STATE.stageFilter = st;
    ['all', 'pending', 'ready'].forEach((k) => $(`seg-${k}`)?.classList.toggle('active', k === st));
    if (STATE.view !== 'editor') switchView('editor', { skipReload: true });
    renderEditor();
  }

  function setStdLens(refId) {
    STATE.stdLens = refId;
    STATE.stdLensBlocks = null;
    renderLensBar();
    renderEditor();
    if (refId !== 'all') {
      inspectRef(refId);
      toast(`已按「${refId}」聚焦匹配段落并展开约束溯源`);
    }
  }

  function toggleWordRibbon() {
    if (isPlateModeEnabled()) {
      const slot = $('plate-fixed-toolbar-slot');
      const nextOpen = slot ? slot.classList.contains('plate-toolbar-hidden') : !STATE.plateToolbarOpen;
      STATE.plateToolbarOpen = nextOpen;
      if (nextOpen && STATE.view !== 'editor') switchView('editor', { skipReload: true });
      if (slot) slot.classList.toggle('plate-toolbar-hidden', !nextOpen);
      $('btn-ribbon-toggle')?.classList.toggle('active-toggle', nextOpen);
      return;
    }
    STATE.ribbonOpen = false;
    $('word-ribbon')?.classList.remove('open');
    $('btn-ribbon-toggle')?.classList.remove('active-toggle');
  }

  function toggleFocusMode(force = null) {
    const grid = $('body-grid');
    const next = force === null ? !STATE.focusMode : Boolean(force);
    if (next === STATE.focusMode) return;
    STATE.focusMode = next;
    if (next) {
      if (STATE.view !== 'editor') switchView('editor', { skipReload: true });
      STATE.railsBeforeFocus = {
        left: grid ? grid.classList.contains('left-collapsed') : false,
        right: grid ? grid.classList.contains('right-collapsed') : false,
      };
      grid?.classList.add('left-collapsed', 'right-collapsed');
      document.body.classList.add('focus-writing');
      $('btn-focus-mode')?.classList.add('active-toggle');
      toast('已进入专注写作模式（按 Esc 或点右上角退出）', 2200);
    } else {
      document.body.classList.remove('focus-writing');
      $('btn-focus-mode')?.classList.remove('active-toggle');
      if (grid && STATE.railsBeforeFocus) {
        grid.classList.toggle('left-collapsed', STATE.railsBeforeFocus.left);
        grid.classList.toggle('right-collapsed', STATE.railsBeforeFocus.right);
      }
      STATE.railsBeforeFocus = null;
    }
  }

  async function saveActiveBlockNow() {
    if (isPlateModeEnabled()) {
      await flushPlateDirtyBeforeNav();
      toast('已保存当前正文修改', 1800);
      return;
    }
    const bid = resolveSelectionBlockId();
    if (bid) {
      const bodyEl = $(`block-body-${bid}`);
      if (bodyEl) {
        STATE.userEditedBlocks.add(bid);
        await handleBlockBlur(bid, bodyEl);
        return;
      }
    }
    toast('当前正文已是最新已保存状态', 1800);
  }

  function openSlashMenuSmart() {
    const activeBlkEl = STATE.activeBlockId ? $(`block-${STATE.activeBlockId}`) : null;
    if (activeBlkEl) {
      const r = activeBlkEl.getBoundingClientRect();
      renderSlashMenu('', Math.max(24, Math.min(r.left + 28, window.innerWidth - 360)), Math.max(76, Math.min(r.top + 48, window.innerHeight - 360)));
      return;
    }
    renderSlashMenu('', Math.max(24, Math.round(window.innerWidth / 2 - 172)), 132);
  }

  function toggleLensBar() {
    STATE.lensOpen = !STATE.lensOpen;
    if (STATE.lensOpen && STATE.view !== 'editor') switchView('editor', { skipReload: true });
    $('lens-bar')?.classList.toggle('open', STATE.lensOpen);
    $('btn-lens-toggle')?.classList.toggle('active-toggle', STATE.lensOpen);
    renderLensBar();
  }

  function toggleRevisionMode() {
    STATE.revisionMode = !STATE.revisionMode;
    $('btn-rev-mode')?.classList.toggle('active', STATE.revisionMode);
    renderEditor();
    toast(STATE.revisionMode ? '已显示红绿修订建议卡' : '已切换清洁视图');
  }

  function toggleLeftRail() { $('body-grid')?.classList.toggle('left-collapsed'); }
  function toggleRightRail() {
    STATE.rightCollapsedBeforeParams = null;
    $('body-grid')?.classList.toggle('right-collapsed');
  }

  function focusCopilotTab() {
    const grid = $('body-grid');
    const isCollapsed = grid && grid.classList.contains('right-collapsed');
    if (isCollapsed || STATE.rightTab !== 'assistant') {
      switchRightTab('assistant');
    } else {
      toggleRightRail();
    }
  }

  function resolveSelectionBlockId() {
    const sel = window.getSelection();
    if (sel && sel.anchorNode) {
      const el = sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement;
      const body = el && el.closest ? el.closest('.block-body') : null;
      if (body && body.getAttribute('data-block-id')) {
        return body.getAttribute('data-block-id');
      }
      const blk = el && el.closest ? el.closest('.block') : null;
      if (blk && blk.getAttribute('data-block-id')) {
        return blk.getAttribute('data-block-id');
      }
    }
    return STATE.activeBlockId;
  }

  function lockSelectedBlock() {
    const bid = resolveSelectionBlockId();
    if (!bid) {
      toast('请先点击或选中一个正文段落');
      return;
    }
    STATE.activeBlockId = bid;
    toggleBlockLock(bid);
  }

  function saveEditorSelection() {
    const sel = window.getSelection();
    const ed = $('editor-root');
    if (sel && sel.rangeCount > 0 && ed && sel.anchorNode && ed.contains(sel.anchorNode)) {
      STATE.savedRange = sel.getRangeAt(0).cloneRange();
      const bid = resolveSelectionBlockId();
      if (bid) STATE.activeBlockId = bid;
    }
  }

  function restoreEditorSelection() {
    if (!STATE.savedRange) return false;
    try {
      const sel = window.getSelection();
      if (!sel) return false;
      sel.removeAllRanges();
      sel.addRange(STATE.savedRange);
      return true;
    } catch (_) {
      return false;
    }
  }

  async function applyHeadingFormat(tag) {
    if (!tag) return;
    const restored = restoreEditorSelection();
    const bid = resolveSelectionBlockId();
    const activeBlk = bid ? STATE.blocks.find((b) => b.id === bid) : null;
    if (activeBlk && activeBlk.is_collapsed) {
      toast('当前段落处于精简折叠态，请先点击「/展开」再排版或编辑', 3600);
      return;
    }
    if (!restored && bid) {
      const bodyEl = $(`block-body-${bid}`);
      if (bodyEl) bodyEl.focus();
    }
    await execFormat('formatBlock', `<${String(tag).replace(/[<>]/g, '')}>`);
  }

  async function execFormat(cmd, val = null) {
    if (isPlateModeEnabled()) {
      const targetBid = STATE.activeBlockId || (STATE.blocks[0] && STATE.blocks[0].id);
      const targetBlk = targetBid ? STATE.blocks.find((b) => b.id === targetBid) : null;
      if (targetBlk && targetBlk.is_collapsed) {
        toast('当前段落处于精简折叠态，请先点击「/展开」再排版或编辑', 3600);
        return;
      }
      const map = {
        bold: ['bold', null],
        italic: ['italic', null],
        underline: ['underline', null],
        justifyLeft: ['align', 'left'],
        justifyCenter: ['align', 'center'],
        justifyRight: ['align', 'right'],
        insertUnorderedList: ['ul', null],
        insertOrderedList: ['ol', null],
        formatBlock: ['heading', String(val || 'p').replace(/[<>]/g, '').toLowerCase()],
      };
      const mapped = map[cmd];
      if (mapped && targetBid) {
        window.PlateBlockBridge.exec(targetBid, mapped[0], mapped[1]);
        return;
      }
    }
    let bid = resolveSelectionBlockId();
    const ed = $('editor-root');
    const sel = window.getSelection();
    const selInEditor = Boolean(sel && sel.rangeCount > 0 && ed && sel.anchorNode && ed.contains(sel.anchorNode));
    if (!selInEditor) {
      const restored = restoreEditorSelection();
      if (restored) {
        bid = resolveSelectionBlockId();
      } else if (bid) {
        const preBlk = STATE.blocks.find((b) => b.id === bid);
        if (preBlk && preBlk.is_collapsed) {
          toast('当前段落处于精简折叠态，请先点击「/展开」再排版或编辑', 3600);
          return;
        }
        const bodyEl = $(`block-body-${bid}`);
        if (bodyEl) {
          bodyEl.focus();
          const range = document.createRange();
          range.selectNodeContents(bodyEl);
          const s = window.getSelection();
          if (s) { s.removeAllRanges(); s.addRange(range); }
        }
      }
    }

    if (!bid) {
      toast('请先点击或选中一个正文段落后再应用格式');
      return;
    }
    const activeBlk = STATE.blocks.find((b) => b.id === bid);
    if (activeBlk && activeBlk.is_collapsed) {
      toast('当前段落处于精简折叠态，请先点击「/展开」再排版或编辑', 3600);
      return;
    }
    const bodyEl = $(`block-body-${bid}`);
    if (!bodyEl) return;

    const beforeHtml = sanitizeBlockHtmlForSave(bodyEl.innerHTML);
    let ok = false;
    try {
      ok = document.execCommand(cmd, false, val);
    } catch (_) {
      ok = false;
    }
    const afterHtml = sanitizeBlockHtmlForSave(bodyEl.innerHTML);

    if (!ok && afterHtml === beforeHtml) {
      toast('未检测到可应用的选区格式，请先选中正文文字');
      return;
    }

    if (afterHtml !== beforeHtml) {
      STATE.dirtySnapshots[bid] = afterHtml;
      STATE.userEditedBlocks.delete(bid);
      try {
        const res = await apiFetch(projApi(`blocks/${encodeURIComponent(bid)}`), {
          method: 'PATCH',
          body: { html_content: afterHtml },
        });
        if (res && res.block) replaceLocalBlock(res.block);
        const blkEl = $(`block-${bid}`);
        if (blkEl && res && res.block && res.block.locked) {
          blkEl.classList.add('human-locked');
          const badge = blkEl.querySelector('.lock-badge');
          if (badge) {
            badge.classList.remove('is-unlocked');
            badge.classList.add('locked', 'is-locked');
            badge.innerHTML = `${uiIco('lock', 'ui-ico-xs')}<span>已锁定</span>`;
          }
        }
        fetchQualityMetrics(false);
        fetchProvenance();
        toast('已应用排版格式并实时保存');
      } catch (err) {
        toast(`保存排版格式失败：${err.message}`, 3500);
      }
    } else {
      STATE.userEditedBlocks.add(bid);
      toast('已应用排版格式');
    }
  }

  async function jumpToBlock(chapterId, blockId, opts = {}) {
    const rawCh = String(chapterId || '').trim();
    const validCh = /^ch\d{2}$/i.test(rawCh) ? rawCh : '';
    if (validCh && (opts.forceReload || validCh !== STATE.activeChapterId)) {
      await loadChapter(validCh, { targetBlockId: blockId || undefined });
    } else if (STATE.view !== 'editor') {
      switchView('editor', { skipReload: true });
    }
    setStageFilter('all');
    if (blockId) {
      setActiveBlock(blockId);
      syncOutlineActiveBlock(blockId, { scrollOutline: true });
    }
    setTimeout(() => {
      if (blockId) {
        scrollBlockIntoViewSmooth(blockId, { lockMs: 600, pulse: true });
      }
    }, 60);
  }

  async function jumpToNextPending() {
    const counts = computePendingCounts();
    if (counts.preWriteBlockers > 0) {
      openPreWriteChecklistModal({ clearContinuation: true });
      return;
    }
    const curInvBlk = (STATE.blocks || []).find((b) => b && b.claim_status === 'claim_invalidated');
    if (curInvBlk) {
      await jumpToBlock(STATE.activeChapterId, curInvBlk.id);
      return;
    }
    const chWithInv = (STATE.chapters || []).find((c) => Number(c.invalidated_claims_count || c.invalidated_blocks || 0) > 0);
    if (chWithInv) {
      await loadChapter(chWithInv.id);
      const invBlk = (STATE.blocks || []).find((b) => b && b.claim_status === 'claim_invalidated');
      if (invBlk) {
        await jumpToBlock(chWithInv.id, invBlk.id);
        return;
      }
    }
    const chWithPending = STATE.chapters.find((c) => (c.pending_blocks || 0) > 0);
    if (chWithPending) {
      await loadChapter(chWithPending.id);
      const pendingBlk = STATE.blocks.find((b) => b.stage === 'pending' || b.claim_status === 'claim_invalidated');
      if (pendingBlk) {
        await jumpToBlock(chWithPending.id, pendingBlk.id);
        return;
      }
    }
    toast('当前全篇 0 处待处理项！');
  }

  function closeSelBubble() {
    $('sel-bubble')?.classList.remove('open');
  }

  function bindGlobalEvents() {
    bindOutlineScrollSpy();
    // [RACE-01 / #9 C-02] Best-effort keepalive flush + localStorage mirror + true unsaved leave guard
    window.addEventListener('beforeunload', (ev) => {
      flushDirtyKeepaliveOnUnload();
      if (isPlateModeEnabled() && window.PlateBlockBridge && typeof window.PlateBlockBridge.flushAllDirty === 'function') {
        try { window.PlateBlockBridge.flushAllDirty(); } catch (_) {}
      }
      releaseBlockPresence(STATE.presenceProjectId, STATE.presenceBlockId, true);
      const hasUnsaved = (STATE.userEditedBlocks && STATE.userEditedBlocks.size > 0)
        || (STATE.failedSaves && STATE.failedSaves.size > 0);
      if (hasUnsaved) {
        ev.preventDefault();
        ev.returnValue = '';
      }
    });

    // Prevent mousedown on atomic SlotChip / CitationPill from focusing/blurring parent contenteditable
    document.addEventListener('mousedown', (e) => {
      const atomic = e.target.closest ? e.target.closest('.slot-chip, .cite-pill') : null;
      if (atomic && $('editor-root')?.contains(atomic)) {
        e.preventDefault();
      }
    });

    // Listen for WorkDSH host acknowledgement for native experts navigation
    window.addEventListener('message', (ev) => {
      const data = ev && ev.data;
      if (data && data.type === '1212zz:navigate-experts-ack' && data.handled) {
        STATE.nativeExpertsAcked = true;
        toast('已切换至 WorkDSH 原生 1212zz 专家面板');
      }
    });

    // Auto-save inline HTML table cell edits via bubbling focusout (DOM blur doesn't bubble from nested td!)
    document.addEventListener('focusout', (e) => {
      const cell = e.target && e.target.closest ? e.target.closest('td.editable-cell, th.editable-cell') : null;
      if (!cell) return;
      const bodyEl = cell.closest('.block-body');
      if (!bodyEl || !$('editor-root')?.contains(bodyEl)) return;
      const bid = bodyEl.getAttribute('data-block-id');
      if (!bid) return;
      const nextEl = e.relatedTarget;
      if (nextEl && bodyEl.contains(nextEl)) return;
      if (STATE.userEditedBlocks.has(bid)) {
        handleBlockBlur(bid, bodyEl);
      }
    });

    // Delegated click handler: 0ms immediate fused SlotPopover on SlotChip click & CitationPill -> 约束
    document.addEventListener('click', (e) => {
      const chip = e.target.closest ? e.target.closest('.slot-chip') : null;
      if (chip && $('editor-root')?.contains(chip)) {
        const key = chip.getAttribute('data-slot-key');
        if (key) openSlotPopover({ target: chip, stopPropagation: () => e.stopPropagation() }, key);
        return;
      }
      const cite = e.target.closest ? e.target.closest('.cite-pill') : null;
      if (cite && $('editor-root')?.contains(cite)) {
        const refId = cite.getAttribute('data-ref-id') || '';
        const refCode = cite.getAttribute('data-ref-code') || '';
        const clauseNo = cite.getAttribute('data-clause-no') || '';
        const rawText = cite.textContent.trim();
        const key = refId || refCode || rawText;
        if (key) inspectRef(key, { code: refCode || undefined, clause: clauseNo || undefined, rawText });
        return;
      }

      const pop = $('slot-popover');
      if (pop && pop.classList.contains('open') && !pop.contains(e.target)) closePopover();
      const spop = $('slot-picker-popover');
      if (spop && spop.classList.contains('open') && !spop.contains(e.target) && !$('btn-ribbon-insert-slot')?.contains(e.target) && !$('plate-fixed-toolbar')?.contains(e.target)) closeSlotPickerPopover();
      const sm = $('slash-menu');
      if (sm && sm.classList.contains('open') && !sm.contains(e.target) && !$('plate-fixed-toolbar')?.contains(e.target) && !(e.target && e.target.closest && e.target.closest('.plate-floating-bar'))) closeSlashMenu();
      const pm = $('proj-menu');
      if (pm && pm.classList.contains('open') && !pm.contains(e.target) && !$('proj-switcher')?.contains(e.target)) closeProjectMenu();
      const em = $('export-menu');
      if (em && em.classList.contains('open') && !em.contains(e.target) && !$('export-switcher')?.contains(e.target)) closeExportMenu();
      const mm = $('more-actions-menu');
      if (mm && mm.classList.contains('open') && !mm.contains(e.target) && !$('more-actions-switcher')?.contains(e.target)) closeMoreActionsMenu();
    });

    // Floating text-selection formatting bubble in editor + save selection Range
    document.addEventListener('mouseup', (e) => {
      if (e && e.target && e.target.closest && e.target.closest('#sel-bubble, #slash-menu, #slot-picker-popover, #word-ribbon, .plate-block-shell, .plate-fixed-toolbar, .plate-floating-bar')) {
        return;
      }
      setTimeout(() => {
        if (isPlateModeEnabled()) {
          closeSelBubble();
          return;
        }
        const sel = window.getSelection();
        const txt = sel ? sel.toString().trim() : '';
        const ed = $('editor-root');
        if (sel && sel.rangeCount > 0 && ed && sel.anchorNode && ed.contains(sel.anchorNode)) {
          saveEditorSelection();
        }
        if (txt.length > 1 && ed && sel.anchorNode && ed.contains(sel.anchorNode)) {
          const r = sel.getRangeAt(0).getBoundingClientRect();
          const b = $('sel-bubble');
          if (b && r.width > 0) {
            b.style.left = Math.max(16, Math.min(r.left + r.width / 2 - 155, window.innerWidth - 330)) + 'px';
            b.style.top = Math.max(66, r.top - 46) + 'px';
            b.classList.add('open');
            return;
          }
        }
        closeSelBubble();
      }, 15);
    });

    // `/` trigger inside contenteditable blocks: strip stray `/` cleanly so paragraph is NOT corrupted or false-locked!
    document.addEventListener('keyup', (e) => {
      if (e.target && e.target.closest && e.target.closest('.plate-block-shell')) return;
      if (e.key === '/' && e.target && e.target.isContentEditable) {
        const sel = window.getSelection();
        const rect = sel && sel.rangeCount ? sel.getRangeAt(0).getBoundingClientRect() : e.target.getBoundingClientRect();
        // Remove the literal `/` just typed at caret
        if (sel && sel.rangeCount > 0 && sel.isCollapsed && sel.anchorNode && sel.anchorNode.nodeType === 3) {
          const txtNode = sel.anchorNode;
          const off = sel.anchorOffset;
          if (off > 0 && txtNode.textContent[off - 1] === '/') {
            txtNode.deleteData(off - 1, 1);
            const r = document.createRange();
            r.setStart(txtNode, off - 1);
            r.collapse(true);
            sel.removeAllRanges();
            sel.addRange(r);
          }
        }
        const bodyEl = e.target.closest ? e.target.closest('.block-body') : null;
        if (bodyEl) {
          const bid = bodyEl.getAttribute('data-block-id');
          if (bid && sanitizeBlockHtmlForSave(bodyEl.innerHTML) === (STATE.dirtySnapshots[bid] ?? '')) {
            STATE.userEditedBlocks.delete(bid);
          }
        }
        renderSlashMenu('', rect.left || 360, (rect.bottom || 220) + 8);
      }
    });

    // Global keyboard shortcuts: Cmd/Ctrl+K -> Quick Ref, Slash menu arrows, Escape -> Close Overlays
    document.addEventListener('keydown', (e) => {
      const sm = $('slash-menu');
      if (sm && sm.classList.contains('open') && STATE.slashFilteredCmds.length && document.activeElement !== $('chat-input')) {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          STATE.slashActiveIdx = (STATE.slashActiveIdx + 1) % STATE.slashFilteredCmds.length;
          updateSlashMenuSelection();
          return;
        }
        if (e.key === 'ArrowUp') {
          e.preventDefault();
          STATE.slashActiveIdx = (STATE.slashActiveIdx - 1 + STATE.slashFilteredCmds.length) % STATE.slashFilteredCmds.length;
          updateSlashMenuSelection();
          return;
        }
        if (e.key === 'Enter') {
          e.preventDefault();
          const picked = STATE.slashFilteredCmds[STATE.slashActiveIdx];
          if (picked) runSlashFromUi(picked.cmd);
          return;
        }
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        openQuickRefModal();
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        saveActiveBlockNow();
      } else if ((e.metaKey || e.ctrlKey) && e.key === '/') {
        e.preventDefault();
        openSlashMenuSmart();
      } else if ((e.metaKey || e.ctrlKey) && e.key === '[') {
        e.preventDefault();
        toggleLeftRail();
      } else if ((e.metaKey || e.ctrlKey) && e.key === ']') {
        e.preventDefault();
        toggleRightRail();
      } else if (e.key === 'Escape') {
        if (window.StandardGraphAtlas && window.StandardGraphAtlas.isOpen()) {
          window.StandardGraphAtlas.close();
          return;
        }
        const hadOpenOverlay = $('modal-bg')?.classList.contains('open')
          || $('slot-popover')?.classList.contains('open')
          || $('slot-picker-popover')?.classList.contains('open')
          || $('slash-menu')?.classList.contains('open')
          || $('proj-menu')?.classList.contains('open')
          || $('export-menu')?.classList.contains('open')
          || $('more-actions-menu')?.classList.contains('open');
        closeModal();
        closePopover();
        closeSlotPickerPopover();
        closeSlashMenu();
        closeProjectMenu();
        closeExportMenu();
        closeMoreActionsMenu();
        closeSelBubble();
        if (!hadOpenOverlay && STATE.focusMode) {
          toggleFocusMode(false);
        }
      }
    });
  }

  /* ==================== EXPOSE HANDLERS TO HTML ONCLICK ==================== */

  Object.assign(window, {
    projApi,
    downloadBinary,
    selectProject,
    deleteProjectItem,
    toggleProjectMenu,
    closeProjectMenu,
    toggleExportMenu,
    closeExportMenu,
    toggleMoreActionsMenu,
    closeMoreActionsMenu,
    toggleFocusMode,
    saveActiveBlockNow,
    openSlashMenuSmart,
    setDiffFilterMode,
    batchSetDiffDecisions,
    submitAllPendingFileDiffs,
    toggleRefsPacksBar,
    toggleRefsPrecBar,
    scrollToAuditCard,
    setExportMode,
    exportDeliverable,
    fetchExportReadiness,
    openExportReadinessGateModal,
    toggleExportGateProceedBtn,
    proceedExportFromGate,
    exportAsReviewFromGate,
    goFixExportBlocker,
    openNewProjectModal,
    handleNewProjPackChange,
    submitNewProject,
    cloneDemoProject,
    importMockMaterials,
    openNativeExperts,
    switchView,
    switchLeftTab,
    switchRightTab,
    toggleLeftRail,
    toggleRightRail,
    focusCopilotTab,
    toggleFolder,
    deleteFileItem,
    loadChapter,
    toggleChapterOutline,
    jumpToOutlineBlock,
    syncOutlineActiveBlock,
    setStageFilter,
    setStdLens,
    toggleWordRibbon,
    toggleLensBar,
    toggleFactStrip,
    toggleRevisionMode,
    saveEditorSelection,
    applyHeadingFormat,
    execFormat,
    lockSelectedBlock,
    triggerProjectFileUpload,
    openUploadScopeModal,
    triggerUploadModalFilePicker,
    handleUploadModalFilesAdded,
    removeUploadDraftFile,
    setUploadDraftFolder,
    setUploadScopeMode,
    toggleScopeChapter,
    toggleScopeSubsection,
    confirmUploadWithScope,
    handleProjectFilesSelected,
    openNextPendingDiff,
    openFileDiffModal,
    openBatchFileDiffModal,
    switchBatchDiffFile,
    setDiffDecision,
    submitFileDiffDecisions,
    setActiveBlock,
    markBlockEdited,
    handleBlockBlur,
    inlineTableAddRow,
    inlineTableDelRow,
    saveInlineTableNow,
    toggleBlockLock,
    toggleActiveBlockLock,
    batchLockChapter,
    toggleBlockCollapse,
    deleteBlockItem,
    aiRewriteBlankBlock,
    acceptSuggestion,
    dismissSuggestion,
    fillBlankSlot,
    openAddBlockModal,
    submitNewBlock,
    setDraftMode,
    triggerWriteCurrentChapter,
    openSlotPopover,
    closePopover,
    openSlotPickerPopover,
    closeSlotPickerPopover,
    renderSlotPickerList,
    insertSlotChipIntoActiveBlock,
    fetchSlots,
    fetchImportedComments,
    applyPopoverEdit,
    updateSlotValue,
    toggleSlotLock,
    triggerRecalc,
    freezeAllSlots,
    unfreezeAllSlots,
    toggleFreezeAllSlots,
    switchParamsSubTab,
    fetchStandardTables,
    fetchStandardCharts,
    fetchSchemes,
    toggleSchemeBuilder,
    startEditScheme,
    cancelSchemeBuilder,
    handleSchemeOverrideInput,
    submitSchemeForm,
    toggleRecommendScheme,
    deleteSchemeItem,
    insertSchemesToChapter,
    setRefCat,
    debouncedRefSearch,
    fetchRefs,
    fetchRefPrecedence,
    selectPrecedenceChapter,
    filterRefsByPrunedStandard,
    fetchRefsGraphPreview,
    renderRefsPacksBar,
    exportJsonlPackZip,
    deleteJsonlPack,
    triggerUnifiedRefUpload,
    handleUnifiedRefFileSelected,
    routeUnifiedRefFile,
    openJsonlImportScopeModal,
    confirmJsonlImportWithScope,
    openRefPdfRouteModal,
    setRefRouteMode,
    confirmRefPdfRoute,
    redirectStagedStandardZipToRefs,
    sniffStandardZipPack,
    openStandardKnowledgeAtlas,
    triggerJsonlPackUpload,
    handleJsonlPackSelected,
    triggerPolicyFileUpload,
    handlePolicyFileSelected,
    triggerWebPolicySearch,
    toggleAdoptRef,
    insertRefIntoCurrentChapter,
    insertClauseCitationToChapter,
    startAllWaves,
    runSingleChapterFromProgress,
    fetchWaveStatus,
    sendQuick,
    executeCopilotAction,
    handleChatKeydown,
    handleChatSlash,
    sendChat,
    stopChatStream,
    askCopilotAboutSelection,
    showContextSummary,
    fetchProvenance,
    switchProvenanceTab,
    popProvHistory,
    inspectFactProvenance,
    inspectDerived,
    drillToUpstreamSlot,
    drillToStandardRef,
    highlightAffectedBlocks,
    clearStdLens,
    renderOtherProvenance,
    signInterfaceFromProvenance,
    inspectRef,
    inspectClauseGraph,
    inspectSlot,
    applyInspectorSlotEdit,
    triggerDocxCommentsImport,
    handleDocxCommentsSelected,
    jumpToCommentSuggestion,
    toggleAuditSection,
    runMetamorphicTests,
    fetchQualityMetrics,
    runLintScan,
    fixAllLintIssues,
    addCustomReviewItem,
    runExistingRubric,
    deleteRubricItem,
    togglePinRubric,
    applyRubricPatch,
    openNewInterfaceModal,
    submitNewInterface,
    signInterfaceContract,
    runBlindReview,
    insertBlindVerdictSuggestion,
    jumpToPatchCard,
    openSlashMenuAtBtn,
    openSlashMenuFromBubble,
    runSlashFromUi,
    openQuickRefModal,
    renderQuickRefList,
    openDataRequestModal,
    copyLastDataRequest,
    openExportModal,
    openExportSettingsModal,
    selectTypographyPreset,
    updateExportCoverPreview,
    saveExportSettings,
    openSnapshotsModal,
    refreshSnapshotsModal,
    createManualSnapshot,
    toggleSnapshotDiff,
    requestRestoreSnapshot,
    cancelRestoreSnapshot,
    confirmRestoreSnapshot,
    closeModal,
    openPreWriteChecklistModal,
    resolvePreWriteSlot,
    resolvePreWriteInterface,
    continuePendingWriteFromChecklist,
    showUploadProgressModal,
    updateUploadProgress,
    closeUploadProgressModal,
    openChartLightbox,
    jumpToBlock,
    jumpToNextPending,
    closeSelBubble,
    restoreLocalBlockDraft,
    dismissLocalBlockDraft,
    retryFailedSaves,
    forceOverwriteConflict,
    adoptServerConflict,
    copyConflictToClipboard,
    openSecurityAuditModal,
    selectSecurityModeInSettings,
    cancelBlastRadiusModal,
    confirmBlastRadiusCommit,
    reverifyInvalidatedBlock,
    toggleNormWatchAlertFilter,
    triggerNormWatchRecheck,
    reloadPacksInNewProjectModal,
    openWordRoundtripModal,
    switchRoundtripTab,
    toggleRoundtripItem,
    batchToggleRoundtripItems,
    toggleRoundtripOption,
    setRoundtripCommentPriority,
    submitWordRoundtripApply,
    triggerExcelSemanticImport,
    handleExcelSemanticSelected,
    openExcelIngestModal,
    toggleExcelDiffRow,
    toggleAllExcelDiffRows,
    submitExcelCommitDiff,
    toggleAddRequirementForm,
    submitNewRequirement,
    updateRequirementStatus,
    deleteRequirementItem,
    toggleAddUnmappedForm,
    submitNewUnmappedNote,
    insertUnmappedNoteToChapter,
    archiveUnmappedNote,
    openArgumentSpineModal,
    updateSpineThesisDraft,
    addSpineThesisRow,
    removeSpineThesisRow,
    saveArgumentSpine,
    regenerateArgumentSpine,
    applyCopilotSuggestionFromChat,
    selectNewProjMode,
    openDefendedChallengesModal,
    addStaffRosterRow,
    removeStaffRosterRow,
    fetchPrecedentBar,
    handlePrecedentBindingChange,
    triggerPrecedentDocxUpload,
    handlePrecedentDocxSelected,
    setUploadImportMode,
    fetchMediaAssets,
    triggerMediaUpload,
    handleMediaFileSelected,
    previewMediaAsset,
    insertMediaAssetToChapter,
    deleteMediaAssetItem,
    toggleSourceLens,
    setSourceLensFilter,
    openReusableModulesModal,
    insertReusableModule,
  });

  document.addEventListener('DOMContentLoaded', initApp);
})();
