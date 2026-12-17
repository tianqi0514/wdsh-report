/* ============================================================================
 * 1212zz-可研智写工作台 — Cinema-Grade Offline Interactive SVG Standard Knowledge Graph Atlas
 * 100% Pure Offline Vanilla JS + Inline SVG (ZERO external CDNs, ZERO D3/Cytoscape)
 * Mounts:
 *   1. Inline Mini Flow Preview Card (`renderInlineMiniCard`) -> right-rail 📏 约束 & 规范与政策
 *   2. Fullscreen Cinema Interactive Atlas Modal (`open` / `close`) -> 94vw × 88vh
 *      - Mode A: 🌐 全景标准星图 (Constellation)
 *      - Mode B: 🎯 条款精读拓扑 (4-Column Layered DAG)
 *      - Wheel zoom (0.45x–2.4x), pointer drag pan, hover spotlight, layer filters, glass drawer
 * ============================================================================ */
(() => {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';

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

  function trunc(str, maxLen) {
    const s = String(str || '').trim();
    if (!s) return '';
    return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
  }

  function normalizeCode(code) {
    return String(code || '').replace(/\s+/g, ' ').trim().toUpperCase();
  }

  function isMandatoryModality(mod) {
    const m = String(mod || '').toUpperCase();
    return m === 'MANDATORY' || m === 'PROHIBITED' || m.includes('强') || m.includes('严禁') || m.includes('必须');
  }

  function formatModalityInfo(mod) {
    const m = String(mod || '').toUpperCase();
    if (m === 'MANDATORY' || m.includes('强')) return { label: '强制条文', short: '强条', cls: 'mandatory', color: '#FF6B4A' };
    if (m === 'PROHIBITED' || m.includes('严禁')) return { label: '严禁条文', short: '严禁', cls: 'mandatory', color: '#F43F5E' };
    if (m === 'REQUIRED' || m.includes('应')) return { label: '严格要求', short: '严格', cls: 'required', color: '#F59E0B' };
    if (m === 'RECOMMENDED' || m.includes('宜')) return { label: '推荐做法', short: '推荐', cls: 'recommended', color: '#6FA3B8' };
    if (m === 'PERMITTED' || m.includes('可')) return { label: '允许做法', short: '允许', cls: 'permitted', color: '#34D399' };
    if (m === 'DEFINITION') return { label: '术语定义', short: '定义', cls: 'neutral', color: '#94A3B8' };
    return { label: mod ? String(mod) : '规范条文', short: '条款', cls: 'neutral', color: '#7DA2B3' };
  }

  function formatScopeInfo(scope) {
    const sc = String(scope || 'builtin').toLowerCase();
    if (sc === 'global') return { icon: '🌐', label: '全局共享', color: '#34D399', cls: 'global' };
    if (sc === 'project') return { icon: '📁', label: '项目专属', color: '#F59E6C', cls: 'project' };
    return { icon: '📦', label: '内置基线', color: '#7DA2B3', cls: 'builtin' };
  }

  function classifyStandardTierColor(std) {
    const code = normalizeCode(std.standard_code || std.code || std.label || '');
    const tier = String(std.tier || '').toLowerCase();
    const scope = String(std.scope || '').toLowerCase();
    if (std.status === 'superseded') return { stroke: '#F43F5E', fill: 'rgba(244,63,94,0.16)', glow: 'url(#sg-glow-red)', badge: '已废止', accent: '#FB7185' };
    if (/^GB\s*55\d{3}/.test(code) || tier.includes('full_mandatory') || tier.includes('全文强')) {
      return { stroke: '#F5B841', fill: 'rgba(245,184,65,0.14)', glow: 'url(#sg-glow-gold)', badge: '全文强规', accent: '#FCD34D' };
    }
    if (/^DB\d+|^DGJ|^DBJ/.test(code) || tier.includes('local') || tier.includes('地方')) {
      return { stroke: '#E87A52', fill: 'rgba(232,122,82,0.15)', glow: 'url(#sg-glow-terra)', badge: '地方标准', accent: '#F59E6C' };
    }
    if (scope === 'project' || scope === 'global') {
      return { stroke: '#34D399', fill: 'rgba(52,211,153,0.14)', glow: 'url(#sg-glow-emerald)', badge: scope === 'global' ? '全局热导' : '项目热导', accent: '#6EE7B7' };
    }
    return { stroke: '#6FA3B8', fill: 'rgba(111,163,184,0.15)', glow: 'url(#sg-glow-slate)', badge: '现行国标', accent: '#93C5D8' };
  }

  function formatPages(pages) {
    if (!pages) return '';
    if (Array.isArray(pages)) {
      const clean = pages.filter((p) => p !== null && p !== undefined && p !== '');
      if (!clean.length) return '';
      return clean.length === 1 ? `P.${clean[0]}` : `P.${clean[0]}–${clean[clean.length - 1]}`;
    }
    return `P.${pages}`;
  }

  /* ==================== ATLAS STATE ==================== */

  const ATLAS = {
    open: false,
    mode: 'constellation',      // 'constellation' | 'topology'
    filter: 'all',              // 'all' | 'mandatory' | 'formula_table' | 'supersedes'
    focusCode: '',
    focusClauseNo: '',
    selectedNodeId: null,
    hoveredNodeId: null,

    // Pan & Zoom state
    scale: 1,
    tx: 0,
    ty: 0,
    isDragging: false,
    dragMoved: false,
    dragStartX: 0,
    dragStartY: 0,
    dragOriginTx: 0,
    dragOriginTy: 0,
    vbWidth: 1280,
    vbHeight: 760,

    // Normalized dataset + current rendered layout
    model: null,
    layout: null,
    adjMap: new Map(),
    edgeMap: new Map(),
    nodeMap: new Map(),
    callbacks: {},
  };

  /* ==================== DATA NORMALIZATION (100% COMPATIBLE WITH #378 + FALLBACKS) ==================== */

  // [R-E-02] & [R-U-03] Built-in Chinese slot/formula label lookup (0 raw English slot_key on Atlas canvas)
  const BUILTIN_SLOT_CN_LABELS = {
    project_name: '项目名称',
    project_unit_name: '项目单位名称',
    project_unit_responsibility: '项目单位职责',
    school_type: '办学类型',
    site_area: '项目总用地面积',
    land_area: '建设用地面积',
    gross_floor_area: '总建筑面积',
    total_area: '总建筑面积',
    above_ground_area: '地上建筑面积',
    underground_area: '地下建筑面积',
    far: '容积率',
    floor_area_ratio: '容积率',
    building_density: '建筑密度',
    green_rate: '绿地率',
    green_ratio: '绿地率',
    building_height: '建筑控制高度',
    class_count: '办学规模',
    student_count: '在校生人数',
    total_students: '在校生总人数',
    staff_count: '教职工编制',
    bed_count: '编制床位数',
    researcher_count: '科研人员规模',
    parking_spaces: '机动车停车位',
    civil_defense_parking: '人防停车位',
    civil_defense_area: '配建人防面积',
    total_investment: '估算总投资',
    total_inv: '估算总投资',
    eng_cost: '工程费用',
    engineering_cost: '建筑安装工程费',
    other_cost: '工程建设其他费',
    reserve_cost: '基本预备费',
    renewable_ratio: '可再生能源占比',
    renewable_investment: '新能源专项投资',
    hvac_gshp_load_kw: '地源热泵冷热负荷',
    seismic_intensity: '抗震设防烈度',
    geotech_bearing: '地基承载力特征值',
    impervious_area: '硬化汇水面积',
    rainwater_volume: '雨水调蓄容积',
    annual_runoff_control_rate: '年径流总量控制率',
    classroom_area: '普通教室面积',
    corridor_width: '疏散走道净宽',
    evacuation_distance: '最大安全疏散距离',
  };

  function buildSlotLookup(ctx) {
    const map = {};
    const addEntry = (key, raw) => {
      const k = String(key || '').trim();
      if (!k) return;
      if (typeof raw === 'string') {
        map[k] = { label: raw, value: null, unit: '' };
      } else if (raw && typeof raw === 'object') {
        map[k] = {
          label: String(raw.label || raw.cn || raw.name || '').trim() || (map[k] && map[k].label) || '',
          value: raw.value !== undefined ? raw.value : (map[k] ? map[k].value : null),
          unit: String(raw.unit || '').trim() || (map[k] && map[k].unit) || '',
        };
      }
    };
    if (ctx && ctx.slotLabelMap && typeof ctx.slotLabelMap === 'object') {
      Object.entries(ctx.slotLabelMap).forEach(([k, v]) => addEntry(k, v));
    }
    if (ctx && ctx.slotMap && typeof ctx.slotMap === 'object') {
      Object.entries(ctx.slotMap).forEach(([k, v]) => addEntry(k, v));
    }
    if (ctx && Array.isArray(ctx.slots)) {
      ctx.slots.forEach((s) => {
        if (s && s.slot_key) addEntry(s.slot_key, s);
      });
    }
    return map;
  }

  function resolveSlotCnLabel(slotKey, model) {
    const k = String(slotKey || '').trim();
    if (!k) return '联动工程参数';
    const lookup = (model && model.slotLookup) || (ATLAS.model && ATLAS.model.slotLookup) || {};
    if (lookup[k] && lookup[k].label) return lookup[k].label;
    const low = k.toLowerCase();
    if (BUILTIN_SLOT_CN_LABELS[low]) return BUILTIN_SLOT_CN_LABELS[low];
    if (/[\u4e00-\u9fa5]/.test(k)) return k;
    return '工程联动参数';
  }

  function resolveSlotValueSubtitle(slotKey, model) {
    const k = String(slotKey || '').trim();
    const lookup = (model && model.slotLookup) || (ATLAS.model && ATLAS.model.slotLookup) || {};
    const info = lookup[k];
    if (info && info.value !== null && info.value !== undefined && String(info.value).trim() !== '') {
      const num = Number(info.value);
      const valStr = (!Number.isNaN(num) && Number.isFinite(num) && typeof info.value !== 'boolean')
        ? (Math.abs(num) >= 1000 ? num.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : String(Math.round(num * 100) / 100))
        : String(info.value);
      const u = info.unit && info.unit !== '无' && info.unit !== '-' ? ` ${info.unit}` : '';
      return `当前：${trunc(valStr + u, 14)}`;
    }
    return '联动工程参数';
  }

  function formatFormulaCanvasSubtitle(fm, model) {
    if (!fm) return '规范定量核验公式';
    const hint = String(fm.project_eval_hint || '').trim();
    if (hint && /[\u4e00-\u9fa5]/.test(hint)) {
      return trunc(hint, 16);
    }
    const cnExpr = String(fm.cn_expression || fm.description || '').trim();
    if (cnExpr && /[\u4e00-\u9fa5]/.test(cnExpr) && !/[a-zA-Z]+_[a-zA-Z0-9_]+/.test(cnExpr)) {
      return trunc(cnExpr, 16);
    }
    const expr = String(fm.expression || fm.linear_expression || fm.formula || '').trim();
    if (expr && /[\u4e00-\u9fa5]/.test(expr) && !/[a-zA-Z]+_[a-zA-Z0-9_]+/.test(expr)) {
      return trunc(expr, 16);
    }
    const vars = Array.isArray(fm.variables) ? fm.variables : [];
    const varLabels = vars
      .map((v) => {
        if (v && v.slot_key) return resolveSlotCnLabel(v.slot_key, model);
        const m = String((v && (v.meaning || v.desc)) || '').trim();
        return /[\u4e00-\u9fa5]/.test(m) ? m : '';
      })
      .filter(Boolean);
    const uniq = Array.from(new Set(varLabels));
    if (uniq.length) {
      return trunc(`联动：${uniq.slice(0, 2).join('、')}`, 16);
    }
    if (vars.length > 0) {
      return `含 ${vars.length} 项定量参数`;
    }
    return '点击查看公式与变量';
  }

  function normalizeAtlasModel(graphData, ctx = {}) {
    const gd = graphData && typeof graphData === 'object' ? graphData : {};
    const rawAtlas = gd.atlas && typeof gd.atlas === 'object' ? gd.atlas : null;
    const loadedPacks = Array.isArray(gd.loaded_packs) ? gd.loaded_packs : [];
    const clauses = Array.isArray(gd.clauses) ? gd.clauses : [];
    const prec = ctx.precedence && typeof ctx.precedence === 'object' ? ctx.precedence : {};
    const chaptersCtx = Array.isArray(ctx.chapters) ? ctx.chapters : [];
    const project = ctx.project && typeof ctx.project === 'object' ? ctx.project : {};
    const vitals = ctx.vitals && typeof ctx.vitals === 'object' ? ctx.vitals : {};

    // Project center node
    const projLabel = (rawAtlas && rawAtlas.project_node && rawAtlas.project_node.label)
      || project.name
      || '当前可研项目';
    let projSub = (rawAtlas && rawAtlas.project_node && rawAtlas.project_node.subtitle) || '';
    if (!projSub) {
      const parts = [];
      if (vitals.primary_label && vitals.primary_val) parts.push(`${vitals.primary_val}${vitals.primary_unit || ''}`);
      if (vitals.total_area) parts.push(`${Math.round(Number(vitals.total_area)).toLocaleString('zh-CN')}m²`);
      if (vitals.total_investment) {
        const inv = Number(vitals.total_investment);
        parts.push(inv >= 10000 ? `${(inv / 10000).toFixed(2)}亿` : `${Math.round(inv)}万`);
      }
      projSub = parts.join(' · ') || project.pack_id || '标准规范图谱包';
    }

    // Standards map (merge rawAtlas.standards + loaded_packs + clause standards)
    const stdByCode = new Map();
    const upsertStd = (s) => {
      const code = String(s.standard_code || s.code || s.label || '').trim();
      if (!code) return null;
      const key = normalizeCode(code);
      const prev = stdByCode.get(key) || {};
      const merged = {
        id: s.id || prev.id || `std:${key}`,
        standard_code: code,
        slug: s.slug || prev.slug || '',
        title: s.title || s.standard_title || prev.title || code,
        scope: s.scope || prev.scope || 'builtin',
        tier: s.tier || prev.tier || '',
        status: s.status || prev.status || 'active',
        clauses_count: s.clauses_count ?? prev.clauses_count ?? 0,
        rules_count: s.rules_count ?? prev.rules_count ?? 0,
        mandatory_count: s.mandatory_count ?? prev.mandatory_count ?? 0,
        formulas_count: s.formulas_count ?? prev.formulas_count ?? 0,
        tables_count: s.tables_count ?? prev.tables_count ?? 0,
        relations_count: s.relations_count ?? prev.relations_count ?? 0,
        can_delete: s.can_delete ?? prev.can_delete ?? false,
      };
      stdByCode.set(key, merged);
      return merged;
    };

    loadedPacks.forEach(upsertStd);
    if (rawAtlas && Array.isArray(rawAtlas.standards)) {
      rawAtlas.standards.forEach(upsertStd);
    }
    clauses.forEach((c) => {
      const code = c.standard_code || c.code || '';
      if (code && !stdByCode.has(normalizeCode(code))) {
        upsertStd({ standard_code: code, title: c.standard_title || code, scope: c.scope || 'builtin' });
      }
    });

    // Supersedes list (merge rawAtlas.supersedes + precedence.supersedes)
    const supersedes = [];
    const supSeen = new Set();
    const pushSup = (item) => {
      if (!item || typeof item !== 'object') return;
      const oldCode = String(item.old_code || item.superseded || item.replaces || item.source_code || '').trim();
      const newCode = String(item.new_code || item.active || item.replacement || item.target_code || item.code || '').trim();
      if (!oldCode || !newCode) return;
      const k = `${normalizeCode(oldCode)}->${normalizeCode(newCode)}`;
      if (supSeen.has(k)) return;
      supSeen.add(k);
      supersedes.push({
        id: item.id || `sup:${k}`,
        old_code: oldCode,
        old_title: item.old_title || item.old_name || '',
        new_code: newCode,
        new_title: item.new_title || item.new_name || '',
        reason: item.reason || item.note || '现行全文强制工程建设规范替代旧版条文',
      });
    };
    if (rawAtlas && Array.isArray(rawAtlas.supersedes)) rawAtlas.supersedes.forEach(pushSup);
    if (Array.isArray(prec.supersedes)) prec.supersedes.forEach(pushSup);

    // Local overrides national notes
    const localOverrides = [];
    const ovRaw = Array.isArray(prec.local_overrides_national) ? prec.local_overrides_national : [];
    ovRaw.forEach((it) => {
      if (it && typeof it === 'object') localOverrides.push(it);
    });

    // Clauses map (merge rawAtlas.clauses + gd.clauses deduplicated by code+clause_no, keeping rich details!)
    const clauseById = new Map();
    const clauseKeyToId = new Map();
    const upsertClause = (cl, idx) => {
      const code = String(cl.standard_code || cl.code || '').trim();
      const cno = String(cl.clause_no || cl.clause || '').replace(/^§/, '').trim();
      const dedupeKey = code && cno ? `${normalizeCode(code)}::${cno}` : '';
      const existingId = dedupeKey ? clauseKeyToId.get(dedupeKey) : null;
      const cid = existingId || cl.id || cl.rule_id || `cl:${normalizeCode(code)}:${cno || idx}`;
      if (dedupeKey && !existingId) clauseKeyToId.set(dedupeKey, cid);
      const prev = clauseById.get(cid) || {};
      const merged = {
        ...prev,
        ...cl,
        id: cid,
        standard_code: code || prev.standard_code || '',
        standard_title: cl.standard_title || prev.standard_title || '',
        clause_no: cno || prev.clause_no || '',
        title: cl.title || cl.clause_title || prev.title || '',
        text: cl.text || cl.body_text || cl.normalized_text_candidate || cl.summary || prev.text || '',
        summary: cl.summary || prev.summary || '',
        modality: cl.modality || prev.modality || '',
        pdf_pages: (Array.isArray(cl.pdf_pages) && cl.pdf_pages.length) ? cl.pdf_pages : (prev.pdf_pages || []),
        business_path: cl.business_path || prev.business_path || '',
        explains: Array.isArray(cl.explains) && cl.explains.length ? cl.explains : (prev.explains || []),
        tables: Array.isArray(cl.tables) && cl.tables.length ? cl.tables : (prev.tables || []),
        formulas: Array.isArray(cl.formulas) && cl.formulas.length ? cl.formulas : (prev.formulas || []),
        conditions: Array.isArray(cl.conditions) && cl.conditions.length ? cl.conditions : (prev.conditions || []),
        exceptions: Array.isArray(cl.exceptions) && cl.exceptions.length ? cl.exceptions : (prev.exceptions || []),
        report_sections: Array.isArray(cl.report_sections) && cl.report_sections.length
          ? cl.report_sections
          : (Array.isArray(cl.chapters) && cl.chapters.length ? cl.chapters : (prev.report_sections || [])),
        check_slots: Array.isArray(cl.check_slots) && cl.check_slots.length ? cl.check_slots : (prev.check_slots || []),
      };
      clauseById.set(cid, merged);
      if (merged.standard_code && !stdByCode.has(normalizeCode(merged.standard_code))) {
        upsertStd({ standard_code: merged.standard_code, title: merged.standard_title || merged.standard_code });
      }
      return merged;
    };

    if (rawAtlas && Array.isArray(rawAtlas.clauses)) rawAtlas.clauses.forEach(upsertClause);
    clauses.forEach(upsertClause);

    // Formulas & Tables (merge rawAtlas.formulas/tables + embedded inside clauses)
    const formulasById = new Map();
    const tablesById = new Map();
    const upsertFormula = (f, parentClause) => {
      if (!f || typeof f !== 'object') return null;
      const fid = f.id || f.formula_id || `fm:${parentClause ? parentClause.id : 'g'}:${formulasById.size}`;
      const prev = formulasById.get(fid) || {};
      const merged = {
        ...prev,
        ...f,
        id: fid,
        name: f.name || f.title || prev.name || '定量计算公式',
        expression: f.linear_expression || f.expression || f.formula || prev.expression || '',
        variables: Array.isArray(f.variables) ? f.variables : (prev.variables || []),
        project_eval_hint: f.project_eval_hint || prev.project_eval_hint || '',
        standard_code: f.standard_code || (parentClause && parentClause.standard_code) || prev.standard_code || '',
        clause_no: f.clause_no || (parentClause && parentClause.clause_no) || prev.clause_no || '',
        clause_id: f.clause_id || (parentClause && parentClause.id) || prev.clause_id || '',
      };
      formulasById.set(fid, merged);
      return merged;
    };
    const upsertTable = (t, parentClause) => {
      if (!t || typeof t !== 'object') return null;
      const tid = t.id || t.table_id || `tb:${parentClause ? parentClause.id : 'g'}:${tablesById.size}`;
      const prev = tablesById.get(tid) || {};
      const merged = {
        ...prev,
        ...t,
        id: tid,
        table_no: t.table_no || t.code || prev.table_no || '',
        title: t.title || t.name || prev.title || '规范附表',
        headers: Array.isArray(t.headers) ? t.headers : (prev.headers || []),
        rows: Array.isArray(t.rows) ? t.rows : (prev.rows || []),
        standard_code: t.standard_code || (parentClause && parentClause.standard_code) || prev.standard_code || '',
        clause_no: t.clause_no || (parentClause && parentClause.clause_no) || prev.clause_no || '',
        clause_id: t.clause_id || (parentClause && parentClause.id) || prev.clause_id || '',
      };
      tablesById.set(tid, merged);
      return merged;
    };

    if (rawAtlas && Array.isArray(rawAtlas.formulas)) rawAtlas.formulas.forEach((f) => upsertFormula(f, null));
    if (rawAtlas && Array.isArray(rawAtlas.tables)) rawAtlas.tables.forEach((t) => upsertTable(t, null));
    clauseById.forEach((cl) => {
      (cl.formulas || []).forEach((f) => upsertFormula(f, cl));
      (cl.tables || []).forEach((t) => upsertTable(t, cl));
    });

    // Chapters map (merge rawAtlas.chapters + ctx.chapters + chapter_pruning_map)
    const chapterById = new Map();
    const upsertCh = (ch) => {
      if (!ch) return;
      const rawId = typeof ch === 'string' ? ch : (ch.chapter_id || ch.id || '');
      const cid = String(rawId).replace(/^ch:/i, '').trim().toLowerCase();
      if (!cid) return;
      const prev = chapterById.get(cid) || {};
      const rawTitle = (typeof ch === 'object' && (ch.title || ch.label)) || prev.title || cid;
      const cleanTitle = String(rawTitle).replace(/^第?\d+章\s*[·\s]*/, '').replace(/^CH\d+\s*[·\s]*/i, '').trim() || rawTitle;
      chapterById.set(cid, {
        id: cid,
        num: (typeof ch === 'object' && ch.num) || prev.num || String(cid).replace(/^ch0?/, ''),
        title: cleanTitle,
        priority_standards: (typeof ch === 'object' && Array.isArray(ch.priority_standards))
          ? ch.priority_standards
          : (prev.priority_standards || []),
      });
    };
    chaptersCtx.forEach(upsertCh);
    if (rawAtlas && Array.isArray(rawAtlas.chapters)) rawAtlas.chapters.forEach(upsertCh);
    if (prec.chapter_pruning_map && typeof prec.chapter_pruning_map === 'object') {
      Object.entries(prec.chapter_pruning_map).forEach(([cid, info]) => {
        const pStds = Array.isArray(info && info.priority_standards)
          ? info.priority_standards.map((x) => (typeof x === 'string' ? x : (x.code || x.standard_code || ''))).filter(Boolean)
          : [];
        upsertCh({ id: cid, priority_standards: pStds });
      });
    }

    const standardsList = Array.from(stdByCode.values());
    const clausesList = Array.from(clauseById.values());
    const formulasList = Array.from(formulasById.values());
    const tablesList = Array.from(tablesById.values());
    const chaptersList = Array.from(chapterById.values()).sort((a, b) => String(a.id).localeCompare(String(b.id)));

    const rawStats = (rawAtlas && rawAtlas.stats) || {};
    const stats = {
      standards: rawStats.standards ?? standardsList.length,
      clauses: rawStats.clauses ?? Math.max(clausesList.length, loadedPacks.reduce((s, p) => s + Number(p.clauses_count || 0), 0)),
      mandatory: rawStats.mandatory ?? Math.max(
        clausesList.filter((c) => isMandatoryModality(c.modality)).length,
        loadedPacks.reduce((s, p) => s + Number(p.mandatory_count || 0), 0)
      ),
      formulas: rawStats.formulas ?? Math.max(formulasList.length, loadedPacks.reduce((s, p) => s + Number(p.formulas_count || 0), 0)),
      tables: rawStats.tables ?? Math.max(tablesList.length, loadedPacks.reduce((s, p) => s + Number(p.tables_count || 0), 0)),
      edges: rawStats.edges ?? (rawAtlas && Array.isArray(rawAtlas.edges) ? rawAtlas.edges.length : 0),
      latency_ms: gd.latency_ms,
    };

    const slotLookup = buildSlotLookup(ctx || {});

    return {
      projectNode: { id: 'project:root', label: projLabel, subtitle: projSub, vitals },
      standards: standardsList,
      stdByCode,
      clauses: clausesList,
      formulas: formulasList,
      tables: tablesList,
      chapters: chaptersList,
      supersedes,
      localOverrides,
      rawEdges: (rawAtlas && Array.isArray(rawAtlas.edges)) ? rawAtlas.edges : [],
      loadedPacks,
      slotLookup,
      stats,
    };
  }

  /* ==================== INLINE MINI FLOW PREVIEW CARD (136px OBSIDIAN GLASS) ==================== */

  function renderInlineMiniCard(opts = {}) {
    const stdCode = String(opts.standardCode || opts.code || '标准知识图谱').trim();
    const clauseNo = String(opts.clauseNo || '').replace(/^§/, '').trim();
    const clauseLabel = clauseNo ? `§${clauseNo}` : `${opts.clausesCount || 0} 条核心条款`;
    const isMand = Boolean(opts.isMandatory);
    const evParts = [];
    if (opts.explainsCount) evParts.push(`说明×${opts.explainsCount}`);
    if (opts.formulasCount) evParts.push(`公式×${opts.formulasCount}`);
    if (opts.tablesCount) evParts.push(`附表×${opts.tablesCount}`);
    const evLabel = evParts.length ? evParts.slice(0, 2).join(' · ') : '说明 / 附表 / 公式';
    const chLabel = opts.chapterLabel || (Array.isArray(opts.chapters) && opts.chapters.length ? opts.chapters.slice(0, 2).join(' / ') : '全篇绑定章节');
    const mode = opts.mode || (opts.standardCode ? 'topology' : 'constellation');
    const focusArg = escAttr(opts.standardCode || opts.code || '');
    const clauseArg = escAttr(clauseNo);
    const uid = `sgm${Math.random().toString(36).slice(2, 7)}`;

    return `
      <div class="sg-mini-card" data-sg-open-atlas="1" data-sg-mode="${escAttr(mode)}" data-sg-code="${focusArg}" data-sg-clause="${clauseArg}">
        <div class="sg-mini-head">
          <span class="sg-mini-badge">
            <span class="sg-mini-pulse"></span>
            <span>标准知识图谱拓扑</span>
          </span>
          <button type="button" class="sg-mini-expand-btn" data-sg-open-atlas="1" data-sg-mode="${escAttr(mode)}" data-sg-code="${focusArg}" data-sg-clause="${clauseArg}">
            ✨ 展开全景图谱 ⤢
          </button>
        </div>
        <svg class="sg-mini-svg" viewBox="0 0 420 92" preserveAspectRatio="xMidYMid meet" role="img" aria-label="标准知识图谱迷你流光预览">
          <defs>
            <pattern id="${uid}-grid" width="14" height="14" patternUnits="userSpaceOnUse">
              <circle cx="1.5" cy="1.5" r="0.8" fill="rgba(148,184,205,0.22)" />
            </pattern>
            <linearGradient id="${uid}-e1" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stop-color="#F5B841" />
              <stop offset="100%" stop-color="${isMand ? '#FF6B4A' : '#6FA3B8'}" />
            </linearGradient>
            <linearGradient id="${uid}-e2" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stop-color="${isMand ? '#FF6B4A' : '#6FA3B8'}" />
              <stop offset="100%" stop-color="#34D399" />
            </linearGradient>
            <linearGradient id="${uid}-e3" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stop-color="#34D399" />
              <stop offset="100%" stop-color="#A78BFA" />
            </linearGradient>
            <filter id="${uid}-glow" x="-30%" y="-30%" width="160%" height="160%">
              <feGaussianBlur stdDeviation="2.2" result="blur" />
              <feMerge><feMergeNode in="blur" /><feMergeNode in="SourceGraphic" /></feMerge>
            </filter>
          </defs>
          <rect x="0" y="0" width="420" height="92" rx="10" fill="url(#${uid}-grid)" />

          <!-- Animated glowing Bezier flow lines -->
          <path d="M 96 46 C 110 46, 114 46, 126 46" stroke="url(#${uid}-e1)" stroke-width="2" fill="none" stroke-dasharray="4 4" class="sg-flow-dash" filter="url(#${uid}-glow)" />
          <path d="M 206 46 C 222 46, 222 28, 236 28" stroke="url(#${uid}-e2)" stroke-width="1.8" fill="none" stroke-dasharray="4 4" class="sg-flow-dash" />
          <path d="M 206 46 C 222 46, 222 66, 236 66" stroke="url(#${uid}-e2)" stroke-width="1.8" fill="none" stroke-dasharray="4 4" class="sg-flow-dash" />
          <path d="M 322 28 C 334 28, 336 46, 344 46" stroke="url(#${uid}-e3)" stroke-width="1.6" fill="none" stroke-dasharray="4 4" class="sg-flow-dash" />
          <path d="M 322 66 C 334 66, 336 46, 344 46" stroke="url(#${uid}-e3)" stroke-width="1.6" fill="none" stroke-dasharray="4 4" class="sg-flow-dash" />

          <!-- Node 1: Standard -->
          <g transform="translate(8, 27)">
            <rect width="88" height="38" rx="9" fill="rgba(245,184,65,0.14)" stroke="#F5B841" stroke-width="1.2" />
            <text x="8" y="15" font-size="8.5" fill="#FCD34D" font-weight="700">📘 规范本体</text>
            <text x="8" y="29" font-size="9.5" fill="#F8FAFC" font-weight="600">${escHtml(trunc(stdCode, 11))}</text>
          </g>

          <!-- Node 2: Focal Clause -->
          <g transform="translate(126, 27)">
            ${isMand ? '<rect x="-3" y="-3" width="86" height="44" rx="11" fill="none" stroke="#FF6B4A" stroke-width="1.2" class="sg-pulse-ring" />' : ''}
            <rect width="80" height="38" rx="9" fill="${isMand ? 'rgba(255,107,74,0.18)' : 'rgba(111,163,184,0.18)'}" stroke="${isMand ? '#FF6B4A' : '#6FA3B8'}" stroke-width="1.3" />
            <text x="8" y="15" font-size="8.5" fill="${isMand ? '#FCA5A5' : '#BAE6FD'}" font-weight="700">${isMand ? '🔴 强制条款' : '§ 关联条款'}</text>
            <text x="8" y="29" font-size="9.5" fill="#F8FAFC" font-weight="600">${escHtml(trunc(clauseLabel, 10))}</text>
          </g>

          <!-- Node 3a & 3b: Evidence (Formula/Table & Commentary) -->
          <g transform="translate(236, 12)">
            <rect width="86" height="30" rx="8" fill="rgba(52,211,153,0.14)" stroke="#34D399" stroke-width="1.1" />
            <text x="8" y="19" font-size="9" fill="#D1FAE5" font-weight="600">🧮 ${escHtml(trunc(evLabel, 10))}</text>
          </g>
          <g transform="translate(236, 50)">
            <rect width="86" height="30" rx="8" fill="rgba(111,163,184,0.14)" stroke="#7DA2B3" stroke-width="1.1" />
            <text x="8" y="19" font-size="9" fill="#E0F2FE" font-weight="600">💬 条文说明 / 附表</text>
          </g>

          <!-- Node 4: Chapters -->
          <g transform="translate(344, 27)">
            <rect width="68" height="38" rx="9" fill="rgba(167,139,250,0.16)" stroke="#A78BFA" stroke-width="1.2" />
            <text x="7" y="15" font-size="8.5" fill="#DDD6FE" font-weight="700">📑 适用章节</text>
            <text x="7" y="29" font-size="9.2" fill="#F8FAFC" font-weight="600">${escHtml(trunc(chLabel, 8))}</text>
          </g>
        </svg>
      </div>`;
  }

  /* ==================== 2D BOUNDING-BOX COLLISION RELAXATION (ZERO NODE OVERLAP) ==================== */

  function relaxCollisions(nodes, bounds, lockedKinds = new Set(['project', 'chapter'])) {
    const padX = 16;
    const padY = 12;
    const minX = bounds.minX;
    const maxX = bounds.maxX;
    const minY = bounds.minY;
    const maxY = bounds.maxY;

    const getHalf = (n) => ({
      hw: (n.w ? n.w / 2 : (n.r || 50)) + padX / 2,
      hh: (n.h ? n.h / 2 : (n.r || 50)) + padY / 2,
    });

    for (let iter = 0; iter < 28; iter++) {
      let moved = false;
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const a = nodes[i];
          const b = nodes[j];
          const lockA = lockedKinds.has(a.kind);
          const lockB = lockedKinds.has(b.kind);
          if (lockA && lockB) continue;

          const ha = getHalf(a);
          const hb = getHalf(b);
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const ox = (ha.hw + hb.hw) - Math.abs(dx);
          const oy = (ha.hh + hb.hh) - Math.abs(dy);

          if (ox > 0 && oy > 0) {
            moved = true;
            // Push apart along the axis of least penetration
            let px = 0;
            let py = 0;
            if (ox < oy * 1.35) {
              px = (dx >= 0 ? 1 : -1) * (ox * 0.55 + 1);
            } else {
              py = (dy >= 0 ? 1 : -1) * (oy * 0.55 + 1);
            }
            if (!lockA && !lockB) {
              a.x -= px * 0.5;
              a.y -= py * 0.5;
              b.x += px * 0.5;
              b.y += py * 0.5;
            } else if (lockA) {
              b.x += px;
              b.y += py;
            } else {
              a.x -= px;
              a.y -= py;
            }
          }
        }
      }
      // Clamp movable nodes inside safe stage bounds
      nodes.forEach((n) => {
        if (lockedKinds.has(n.kind)) return;
        const hw = n.w ? n.w / 2 : (n.r || 48);
        const hh = n.h ? n.h / 2 : (n.r || 48);
        n.x = Math.max(minX + hw, Math.min(maxX - hw, n.x));
        n.y = Math.max(minY + hh, Math.min(maxY - hh, n.y));
      });
      if (!moved) break;
    }
  }

  /* ==================== GRAPH LAYOUT ENGINE: MODE A (CONSTELLATION) ==================== */

  function buildConstellationLayout(model, filter) {
    const W = 1360;
    const H = 820;
    const cx = W / 2;
    const cy = H / 2;

    const nodes = [];
    const edges = [];
    const nodeIdx = new Map();

    const addNode = (n) => {
      if (nodeIdx.has(n.id)) return nodeIdx.get(n.id);
      nodes.push(n);
      nodeIdx.set(n.id, n);
      return n;
    };
    const addEdge = (e) => {
      if (!nodeIdx.has(e.source) || !nodeIdx.has(e.target)) return;
      const eid = e.id || `${e.source}__${e.target}__${e.type}`;
      if (edges.some((x) => x.id === eid)) return;
      edges.push({ ...e, id: eid });
    };

    // Dedicated ultra-clean 2-column Interceptor Matrix when filter === 'supersedes'
    if (filter === 'supersedes' && model.supersedes.length) {
      const sups = model.supersedes.slice(0, 8);
      const mh = Math.max(600, sups.length * 76 + 140);
      const mw = 1140;
      const gap = Math.min(76, (mh - 150) / Math.max(1, sups.length));
      const startY = (mh - (sups.length - 1) * gap) / 2;

      sups.forEach((sp, i) => {
        const y = startY + i * gap;
        const oldId = `sup_old:${normalizeCode(sp.old_code)}`;
        const nk = normalizeCode(sp.new_code);
        const stdObj = model.stdByCode.get(nk) || {
          id: `std:${nk}`,
          standard_code: sp.new_code,
          title: sp.new_title || sp.new_code,
          scope: 'builtin',
          tier: 'full_mandatory',
        };
        const newId = stdObj.id || `std:${nk}`;
        const style = classifyStandardTierColor(stdObj);
        const sc = formatScopeInfo(stdObj.scope);

        addNode({
          id: oldId,
          kind: 'superseded',
          x: 265,
          y,
          w: 260,
          h: 48,
          label: `✕ ${trunc(sp.old_code, 22)}`,
          subtitle: trunc(sp.old_title || '已废止旧标准 · V10 自动拦截', 22),
          data: sp,
        });
        addNode({
          id: newId,
          kind: 'standard',
          x: 845,
          y,
          w: 276,
          h: 50,
          label: `✓ ${trunc(stdObj.standard_code, 22)}`,
          subtitle: `${sc.icon} ${trunc(stdObj.title, 20)}`,
          style,
          scopeInfo: sc,
          data: stdObj,
        });
        addEdge({
          source: oldId,
          target: newId,
          type: 'SUPERSEDES',
          label: 'V10 自动替代',
          color: '#F43F5E',
          dashed: true,
        });
      });

      return {
        width: mw,
        height: mh,
        nodes,
        edges,
        columnHeaders: [
          { x: 265, label: '✕ 已废止 / 被替代旧标准' },
          { x: 845, label: '✓ 现行全文强规自动接管' },
        ],
      };
    }

    // 1. Center Project Hub Star (r=64 with generous typography room)
    addNode({
      id: model.projectNode.id,
      kind: 'project',
      x: cx,
      y: cy,
      r: 64,
      label: trunc(model.projectNode.label, 9),
      subtitle: trunc(model.projectNode.subtitle, 16),
      data: model.projectNode,
    });

    // Standards Ring 1 (evenly spaced around clean center ellipse)
    const visibleStds = model.standards.slice(0, 10);
    const stdCount = Math.max(1, visibleStds.length);
    const rx1 = stdCount <= 5 ? 235 : 265;
    const ry1 = stdCount <= 5 ? 166 : 186;

    const stdPos = new Map();
    visibleStds.forEach((std, idx) => {
      // Slight angle offset (-90deg + 10deg) keeps 5-star balanced horizontally
      const angle = (-Math.PI / 2) + (idx * 2 * Math.PI) / stdCount;
      const sx = cx + rx1 * Math.cos(angle);
      const sy = cy + ry1 * Math.sin(angle);
      const style = classifyStandardTierColor(std);
      const sc = formatScopeInfo(std.scope);
      const nid = std.id || `std:${normalizeCode(std.standard_code)}`;
      addNode({
        id: nid,
        kind: 'standard',
        x: sx,
        y: sy,
        w: 174,
        h: 48,
        angle,
        label: trunc(std.standard_code, 18),
        subtitle: `${sc.icon} ${std.clauses_count ? `${std.clauses_count}条` : style.badge}${std.formulas_count ? ` · ${std.formulas_count}式` : ''}`,
        style,
        scopeInfo: sc,
        data: std,
      });
      stdPos.set(normalizeCode(std.standard_code), { id: nid, x: sx, y: sy, angle });
      addEdge({
        source: model.projectNode.id,
        target: nid,
        type: 'APPLIES_STANDARD',
        label: style.badge,
        color: style.stroke,
      });
    });

    // 2. Active Superseded Arcs (only for loaded standards so arcs stay crisp & meaningful; click ⚠ 新旧替代 to view full matrix)
    const linkedSups = model.supersedes.filter((sp) => stdPos.has(normalizeCode(sp.new_code))).slice(0, 3);
    linkedSups.forEach((sp, idx) => {
      const targetInfo = stdPos.get(normalizeCode(sp.new_code));
      const a = targetInfo.angle + (idx % 2 === 0 ? -0.32 : 0.32);
      const ox = cx + (rx1 + 195) * Math.cos(a);
      const oy = cy + (ry1 + 135) * Math.sin(a);
      const oldId = `sup_old:${normalizeCode(sp.old_code)}`;
      addNode({
        id: oldId,
        kind: 'superseded',
        x: ox,
        y: oy,
        w: 158,
        h: 40,
        label: `✕ ${trunc(sp.old_code, 15)}`,
        subtitle: '已废止 · 强规替代',
        data: sp,
      });
      addEdge({
        source: oldId,
        target: targetInfo.id,
        type: 'SUPERSEDES',
        label: '替代旧标',
        color: '#F43F5E',
        dashed: true,
      });
    });

    // 3. Outer Ring 2: Balanced Key Clauses + Formulas + Tables (strictly capped per standard + 360° spread!)
    const clausesPool = model.clauses.filter((cl) => {
      if (filter === 'mandatory') return isMandatoryModality(cl.modality);
      if (filter === 'formula_table') return (cl.formulas && cl.formulas.length) || (cl.tables && cl.tables.length);
      return true;
    });
    const sortedClauses = [...clausesPool].sort((a, b) => {
      const sa = (isMandatoryModality(a.modality) ? 4 : 0) + ((a.formulas && a.formulas.length) ? 2 : 0) + ((a.tables && a.tables.length) ? 1 : 0);
      const sb = (isMandatoryModality(b.modality) ? 4 : 0) + ((b.formulas && b.formulas.length) ? 2 : 0) + ((b.tables && b.tables.length) ? 1 : 0);
      return sb - sa;
    });

    // Build per-standard balanced buckets (max 3-4 children per standard so constellation is airy & symmetrical!)
    const bucketByStd = new Map();
    const pushToBucket = (stdKey, entry, limit) => {
      if (!bucketByStd.has(stdKey)) bucketByStd.set(stdKey, []);
      const arr = bucketByStd.get(stdKey);
      if (arr.length < limit) arr.push(entry);
    };

    const maxPerStd = filter === 'all' ? 3 : 4;
    sortedClauses.forEach((cl) => {
      const sk = normalizeCode(cl.standard_code);
      if (!stdPos.has(sk)) return;
      const clLimit = filter === 'formula_table' ? 1 : 2;
      const curCl = (bucketByStd.get(sk) || []).filter((e) => e.kind === 'clause').length;
      if (curCl < clLimit) pushToBucket(sk, { kind: 'clause', item: cl, stdKey: sk }, maxPerStd);
    });

    if (filter === 'all' || filter === 'formula_table') {
      model.formulas.forEach((fm) => {
        const sk = normalizeCode(fm.standard_code);
        if (!stdPos.has(sk)) return;
        const curFm = (bucketByStd.get(sk) || []).filter((e) => e.kind === 'formula').length;
        if (curFm < (filter === 'formula_table' ? 2 : 1)) pushToBucket(sk, { kind: 'formula', item: fm, stdKey: sk }, maxPerStd);
      });
      model.tables.forEach((tb) => {
        const sk = normalizeCode(tb.standard_code);
        if (!stdPos.has(sk)) return;
        const curTb = (bucketByStd.get(sk) || []).filter((e) => e.kind === 'table').length;
        if (curTb < (filter === 'formula_table' ? 2 : 1)) pushToBucket(sk, { kind: 'table', item: tb, stdKey: sk }, maxPerStd);
      });
    }

    const rx2 = 468;
    const ry2 = 316;
    const sectorSpan = (2 * Math.PI) / stdCount;

    bucketByStd.forEach((entries, stdKey) => {
      const parent = stdPos.get(stdKey);
      if (!parent || !entries.length) return;
      const spread = Math.min(sectorSpan * 0.78, Math.max(0.32, (entries.length - 1) * 0.34));
      entries.forEach((entry, i) => {
        const offset = entries.length === 1 ? 0 : (-spread / 2 + (i * spread) / (entries.length - 1));
        const a = parent.angle + offset;
        const nx = cx + rx2 * Math.cos(a);
        const ny = cy + ry2 * Math.sin(a);

        if (entry.kind === 'clause') {
          const cl = entry.item;
          const mod = formatModalityInfo(cl.modality);
          addNode({
            id: cl.id,
            kind: 'clause',
            x: nx,
            y: ny,
            w: 156,
            h: 38,
            label: `${trunc(cl.standard_code, 10)} §${trunc(cl.clause_no, 6)}`,
            subtitle: trunc(cl.title || cl.summary || cl.text, 12),
            isMandatory: isMandatoryModality(cl.modality),
            modInfo: mod,
            data: cl,
          });
          addEdge({
            source: parent.id,
            target: cl.id,
            type: isMandatoryModality(cl.modality) ? 'MANDATORY_CLAUSE' : 'CONTAINS_CLAUSE',
            label: isMandatoryModality(cl.modality) ? '强制条文' : '核心条文',
            color: mod.color,
          });
        } else if (entry.kind === 'formula') {
          const fm = entry.item;
          addNode({
            id: fm.id,
            kind: 'formula',
            x: nx,
            y: ny,
            w: 162,
            h: 38,
            label: `🧮 ${trunc(fm.name || '计算公式', 11)}`,
            subtitle: formatFormulaCanvasSubtitle(fm, model),
            hasHint: Boolean(fm.project_eval_hint),
            data: fm,
          });
          const srcId = (fm.clause_id && nodeIdx.has(fm.clause_id)) ? fm.clause_id : parent.id;
          addEdge({ source: srcId, target: fm.id, type: 'USES_FORMULA', label: '计算公式', color: '#34D399' });
        } else if (entry.kind === 'table') {
          const tb = entry.item;
          addNode({
            id: tb.id,
            kind: 'table',
            x: nx,
            y: ny,
            w: 156,
            h: 36,
            label: `📊 ${trunc(tb.table_no || '规范附表', 12)}`,
            subtitle: trunc(tb.title, 12),
            data: tb,
          });
          const srcId = (tb.clause_id && nodeIdx.has(tb.clause_id)) ? tb.clause_id : parent.id;
          addEdge({ source: srcId, target: tb.id, type: 'USES_TABLE', label: '引用附表', color: '#38BDF8' });
        }
      });
    });

    // 4. Outer Chapter Constellation Rails (CH01–CH05 Left Arc, CH06–CH10 Right Arc)
    const chList = model.chapters.slice(0, 10);
    const leftCh = chList.slice(0, Math.ceil(chList.length / 2));
    const rightCh = chList.slice(Math.ceil(chList.length / 2));

    const placeChapterArc = (arr, side) => {
      arr.forEach((ch, idx) => {
        const t = arr.length <= 1 ? 0.5 : idx / (arr.length - 1);
        const y = 148 + t * (H - 296);
        const arch = Math.sin(t * Math.PI) * 28;
        const x = side === 'left' ? (82 - arch * 0.4) : (W - 82 + arch * 0.4);
        const chNodeId = `ch:${ch.id}`;
        addNode({
          id: chNodeId,
          kind: 'chapter',
          x,
          y,
          w: 118,
          h: 34,
          label: `${String(ch.id || '').toUpperCase()}`,
          subtitle: trunc(ch.title, 7),
          data: ch,
        });
      });
    };
    placeChapterArc(leftCh, 'left');
    placeChapterArc(rightCh, 'right');

    // Connect Clauses & Priority Standards -> Chapters (cleanly matching raw "ch05" or "ch:ch05")
    nodes.forEach((n) => {
      if (n.kind === 'clause' && n.data && Array.isArray(n.data.report_sections)) {
        n.data.report_sections.slice(0, 2).forEach((sec) => {
          const m = String(sec || '').match(/ch\d{2}/i);
          if (!m) return;
          const chId = `ch:${m[0].toLowerCase()}`;
          if (nodeIdx.has(chId)) {
            addEdge({ source: n.id, target: chId, type: 'SUPPORTS_REPORT_SECTION', label: '适用章节', color: '#A78BFA', subtle: true });
          }
        });
      }
    });

    chList.forEach((ch) => {
      const chNodeId = `ch:${ch.id}`;
      const hasIncoming = edges.some((e) => e.target === chNodeId);
      if (!hasIncoming && Array.isArray(ch.priority_standards)) {
        ch.priority_standards.slice(0, 2).forEach((sc) => {
          const st = stdPos.get(normalizeCode(sc));
          if (st) {
            addEdge({ source: st.id, target: chNodeId, type: 'SUPPORTS_REPORT_SECTION', label: '适用章节', color: '#8B5CF6', subtle: true });
          }
        });
      }
    });

    // Run 2D collision relaxation so ZERO cards ever overlap!
    relaxCollisions(nodes, { minX: 162, maxX: W - 162, minY: 46, maxY: H - 46 }, new Set(['project', 'chapter', 'standard']));

    return {
      width: W,
      height: H,
      nodes,
      edges,
      orbitRings: [
        { cx, cy, rx: rx1, ry: ry1, label: '核心标准环' },
        { cx, cy, rx: rx2, ry: ry2, label: '强条 · 公式 · 附表环' },
      ],
    };
  }

  /* ==================== GRAPH LAYOUT ENGINE: MODE B (4-COLUMN CLAUSE TOPOLOGY) ==================== */

  function buildTopologyLayout(model, focusCode, focusClauseNo, filter) {
    const W = 1220;
    const nodes = [];
    const edges = [];
    const nodeIdx = new Map();

    const addNode = (n) => {
      if (nodeIdx.has(n.id)) return nodeIdx.get(n.id);
      nodes.push(n);
      nodeIdx.set(n.id, n);
      return n;
    };
    const addEdge = (e) => {
      if (!nodeIdx.has(e.source) || !nodeIdx.has(e.target)) return;
      const eid = e.id || `${e.source}__${e.target}__${e.type}`;
      if (edges.some((x) => x.id === eid)) return;
      edges.push({ ...e, id: eid });
    };

    // Resolve focal standard
    let targetCode = focusCode;
    if (!targetCode && model.standards.length) {
      targetCode = model.standards[0].standard_code;
    }
    const targetNorm = normalizeCode(targetCode);
    const focalStd = model.stdByCode.get(targetNorm)
      || model.standards.find((s) => normalizeCode(s.standard_code).includes(targetNorm))
      || model.standards[0]
      || { id: 'std:default', standard_code: targetCode || '当前标准', title: targetCode || '标准条款图谱', scope: 'builtin' };

    const activeNorm = normalizeCode(focalStd.standard_code);

    // Collect focal standard's clauses (fallback to all loaded clauses if none match code)
    let focalClauses = model.clauses.filter((c) => normalizeCode(c.standard_code) === activeNorm);
    if (!focalClauses.length) focalClauses = [...model.clauses];

    if (filter === 'mandatory') {
      const mOnly = focalClauses.filter((c) => isMandatoryModality(c.modality));
      if (mOnly.length) focalClauses = mOnly;
    } else if (filter === 'formula_table') {
      const ftOnly = focalClauses.filter((c) => (c.formulas && c.formulas.length) || (c.tables && c.tables.length));
      if (ftOnly.length) focalClauses = ftOnly;
    }

    // Sort requested clause first, then mandatory, then formula/table richness
    const normReqClause = String(focusClauseNo || '').replace(/^§/, '').trim();
    focalClauses.sort((a, b) => {
      const am = normReqClause && String(a.clause_no || '').replace(/^§/, '').trim() === normReqClause ? 100 : 0;
      const bm = normReqClause && String(b.clause_no || '').replace(/^§/, '').trim() === normReqClause ? 100 : 0;
      const sa = am + (isMandatoryModality(a.modality) ? 10 : 0) + ((a.formulas && a.formulas.length) ? 4 : 0) + ((a.tables && a.tables.length) ? 2 : 0);
      const sb = bm + (isMandatoryModality(b.modality) ? 10 : 0) + ((b.formulas && b.formulas.length) ? 4 : 0) + ((b.tables && b.tables.length) ? 2 : 0);
      return sb - sa;
    });

    const visibleClauses = focalClauses.slice(0, 8);

    // Pre-collect Column 3 evidence items & Column 4 chapters/slots
    const col3Items = [];
    const col4Map = new Map();

    visibleClauses.forEach((cl) => {
      const clFms = Array.isArray(cl.formulas) && cl.formulas.length
        ? cl.formulas
        : model.formulas.filter((f) => f.clause_id === cl.id || (normalizeCode(f.standard_code) === activeNorm && f.clause_no === cl.clause_no));
      const clTbs = Array.isArray(cl.tables) && cl.tables.length
        ? cl.tables
        : model.tables.filter((t) => t.clause_id === cl.id || (normalizeCode(t.standard_code) === activeNorm && t.clause_no === cl.clause_no));
      const clExp = Array.isArray(cl.explains) ? cl.explains : [];
      const clCond = [...(cl.conditions || []), ...(cl.exceptions || [])];

      clFms.slice(0, 2).forEach((fm, idx) => {
        col3Items.push({ kind: 'formula', id: fm.id || `fm:${cl.id}:${idx}`, parentId: cl.id, data: { ...fm, standard_code: cl.standard_code, clause_no: cl.clause_no, clause_id: cl.id } });
      });
      clTbs.slice(0, 2).forEach((tb, idx) => {
        col3Items.push({ kind: 'table', id: tb.id || `tb:${cl.id}:${idx}`, parentId: cl.id, data: { ...tb, standard_code: cl.standard_code, clause_no: cl.clause_no, clause_id: cl.id } });
      });
      if (clExp.length) {
        const expText = typeof clExp[0] === 'string' ? clExp[0] : (clExp[0].text || clExp[0].normalized_text_candidate || clExp[0].summary || '条文说明');
        col3Items.push({ kind: 'commentary', id: `exp:${cl.id}`, parentId: cl.id, data: { text: expText, all: clExp, clause: cl } });
      }
      if (clCond.length) {
        const cTxt = typeof clCond[0] === 'string' ? clCond[0] : (clCond[0].text || clCond[0].condition || '适用条件/例外');
        col3Items.push({ kind: 'condition', id: `cond:${cl.id}`, parentId: cl.id, data: { text: cTxt, all: clCond, clause: cl } });
      }

      // Column 4: bound report chapters + check_slots
      (cl.report_sections || []).slice(0, 3).forEach((sec) => {
        const m = String(sec || '').match(/ch\d{2}/i);
        const chKey = m ? m[0].toLowerCase() : String(sec || '').trim();
        if (!chKey) return;
        const chObj = model.chapters.find((c) => c.id === chKey) || { id: chKey, title: sec };
        const nid = `ch:${chKey}`;
        if (!col4Map.has(nid)) col4Map.set(nid, { kind: 'chapter', id: nid, data: chObj, parents: new Set() });
        col4Map.get(nid).parents.add(cl.id);
      });
      (cl.check_slots || []).slice(0, 2).forEach((slotKey) => {
        const sk = String(slotKey || '').trim();
        if (!sk) return;
        const nid = `slot:${sk}`;
        if (!col4Map.has(nid)) col4Map.set(nid, { kind: 'slot', id: nid, data: { slot_key: sk }, parents: new Set() });
        col4Map.get(nid).parents.add(cl.id);
      });
    });

    const col4Items = Array.from(col4Map.values()).slice(0, 10);
    const maxRows = Math.max(visibleClauses.length, Math.min(col3Items.length, 10), col4Items.length, 4);
    const H = Math.max(580, maxRows * 74 + 120);

    // Column X coordinates
    const xCol1 = 135;
    const xCol2 = 425;
    const xCol3 = 755;
    const xCol4 = 1065;

    // Col 1: Focal Standard + any Superseded Old Standard
    const stdStyle = classifyStandardTierColor(focalStd);
    const stdScope = formatScopeInfo(focalStd.scope);
    const stdNodeId = focalStd.id || `std:${activeNorm}`;
    const stdY = H / 2;

    addNode({
      id: stdNodeId,
      kind: 'standard',
      x: xCol1,
      y: stdY,
      w: 196,
      h: 64,
      label: trunc(focalStd.standard_code, 20),
      subtitle: trunc(focalStd.title, 18),
      style: stdStyle,
      scopeInfo: stdScope,
      data: focalStd,
    });

    // Superseded old standard(s) pointing into focalStd
    const relatedSups = model.supersedes.filter((s) => normalizeCode(s.new_code) === activeNorm || normalizeCode(s.old_code) === activeNorm);
    relatedSups.slice(0, 2).forEach((sp, i) => {
      const oldId = `sup_old:${normalizeCode(sp.old_code)}`;
      addNode({
        id: oldId,
        kind: 'superseded',
        x: xCol1,
        y: Math.max(96, stdY - 130 - i * 68),
        w: 184,
        h: 46,
        label: `✕ ${trunc(sp.old_code, 17)}`,
        subtitle: '已废止 · 由本标准替代',
        data: sp,
      });
      addEdge({
        source: oldId,
        target: stdNodeId,
        type: 'SUPERSEDES',
        label: '替代旧标',
        color: '#F43F5E',
        dashed: true,
      });
    });

    // Col 2: Clauses
    const clGap = Math.min(82, (H - 130) / Math.max(1, visibleClauses.length));
    const clStartY = (H - (visibleClauses.length - 1) * clGap) / 2;
    visibleClauses.forEach((cl, i) => {
      const y = clStartY + i * clGap;
      const mod = formatModalityInfo(cl.modality);
      addNode({
        id: cl.id,
        kind: 'clause',
        x: xCol2,
        y,
        w: 214,
        h: 52,
        label: `§${trunc(cl.clause_no || `#${i + 1}`, 10)} ${trunc(cl.title || mod.short, 10)}`,
        subtitle: trunc(cl.summary || cl.text, 18),
        isMandatory: isMandatoryModality(cl.modality),
        modInfo: mod,
        data: cl,
      });
      addEdge({
        source: stdNodeId,
        target: cl.id,
        type: isMandatoryModality(cl.modality) ? 'MANDATORY_CLAUSE' : 'CONTAINS_CLAUSE',
        label: isMandatoryModality(cl.modality) ? '强制条文' : '核心条款',
        color: mod.color,
      });
    });

    // Col 3: Evidence (Formula / Table / Commentary / Condition)
    const visCol3 = col3Items.slice(0, 10);
    const eGap = Math.min(68, (H - 120) / Math.max(1, visCol3.length));
    const eStartY = (H - (visCol3.length - 1) * eGap) / 2;
    visCol3.forEach((ev, i) => {
      const y = eStartY + i * eGap;
      if (ev.kind === 'formula') {
        addNode({
          id: ev.id,
          kind: 'formula',
          x: xCol3,
          y,
          w: 222,
          h: 48,
          label: `🧮 ${trunc(ev.data.name || '定量公式', 14)}`,
          subtitle: formatFormulaCanvasSubtitle(ev.data, model),
          hasHint: Boolean(ev.data.project_eval_hint),
          data: ev.data,
        });
        addEdge({ source: ev.parentId, target: ev.id, type: 'USES_FORMULA', label: '计算公式', color: '#34D399' });
      } else if (ev.kind === 'table') {
        addNode({
          id: ev.id,
          kind: 'table',
          x: xCol3,
          y,
          w: 222,
          h: 46,
          label: `📊 ${trunc(ev.data.table_no || '规范附表', 16)}`,
          subtitle: trunc(ev.data.title, 20),
          data: ev.data,
        });
        addEdge({ source: ev.parentId, target: ev.id, type: 'USES_TABLE', label: '引用附表', color: '#38BDF8' });
      } else if (ev.kind === 'commentary') {
        addNode({
          id: ev.id,
          kind: 'commentary',
          x: xCol3,
          y,
          w: 222,
          h: 44,
          label: '💬 条文说明',
          subtitle: trunc(ev.data.text, 22),
          data: ev.data,
        });
        addEdge({ source: ev.parentId, target: ev.id, type: 'EXPLAINS', label: '条文说明', color: '#6FA3B8', dashed: true });
      } else {
        addNode({
          id: ev.id,
          kind: 'condition',
          x: xCol3,
          y,
          w: 222,
          h: 44,
          label: '⚠ 适用条件 / 例外',
          subtitle: trunc(ev.data.text, 22),
          data: ev.data,
        });
        addEdge({ source: ev.parentId, target: ev.id, type: 'CONDITIONAL_ON', label: '条件/例外', color: '#F59E0B', dashed: true });
      }
    });

    // Col 4: Chapters & Linked Slots
    const c4Gap = Math.min(66, (H - 120) / Math.max(1, col4Items.length));
    const c4StartY = (H - (col4Items.length - 1) * c4Gap) / 2;
    col4Items.forEach((item, i) => {
      const y = c4StartY + i * c4Gap;
      if (item.kind === 'chapter') {
        addNode({
          id: item.id,
          kind: 'chapter',
          x: xCol4,
          y,
          w: 176,
          h: 44,
          label: `📑 ${String(item.data.id || '').toUpperCase()}`,
          subtitle: trunc(item.data.title, 12),
          data: item.data,
        });
      } else {
        const cnLabel = resolveSlotCnLabel(item.data.slot_key, model);
        const valSub = resolveSlotValueSubtitle(item.data.slot_key, model);
        addNode({
          id: item.id,
          kind: 'slot',
          x: xCol4,
          y,
          w: 176,
          h: 42,
          label: `⊞ ${trunc(cnLabel, 12)}`,
          subtitle: valSub,
          data: { ...item.data, cn_label: cnLabel, value_subtitle: valSub },
        });
      }
      item.parents.forEach((pid) => {
        // Prefer routing through evidence node if parent clause has one in col3, else direct from clause
        const viaEv = visCol3.find((ev) => ev.parentId === pid && (ev.kind === 'formula' || ev.kind === 'table'));
        addEdge({
          source: viaEv ? viaEv.id : pid,
          target: item.id,
          type: item.kind === 'chapter' ? 'SUPPORTS_REPORT_SECTION' : 'CHECK_SLOT',
          label: item.kind === 'chapter' ? '适用章节' : '校验参数',
          color: item.kind === 'chapter' ? '#A78BFA' : '#F59E6C',
          subtle: true,
        });
      });
    });

    return {
      width: W,
      height: H,
      nodes,
      edges,
      columnHeaders: [
        { x: xCol1, label: '01 · 规范本体' },
        { x: xCol2, label: '02 · 核心条款 / 强条' },
        { x: xCol3, label: '03 · 说明 · 附表 · 公式' },
        { x: xCol4, label: '04 · 适用章节 & 参数' },
      ],
    };
  }

  /* ==================== SVG RENDERER (GLOW FILTERS + SMOOTH BEZIER + SPOTLIGHT) ==================== */

  function computeEdgePath(src, tgt, mode) {
    if (mode === 'topology' || ATLAS.filter === 'supersedes') {
      const x1 = src.x + (src.w ? src.w / 2 : (src.r || 24));
      const y1 = src.y;
      const x2 = tgt.x - (tgt.w ? tgt.w / 2 : (tgt.r || 24));
      const y2 = tgt.y;
      const dx = Math.max(40, Math.abs(x2 - x1) * 0.48);
      return {
        d: `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`,
        mx: (x1 + x2) / 2,
        my: (y1 + y2) / 2 - 4,
      };
    }
    // Constellation smooth curved arc
    const dx = tgt.x - src.x;
    const dy = tgt.y - src.y;
    const dist = Math.hypot(dx, dy) || 1;
    const ux = dx / dist;
    const uy = dy / dist;
    const rSrc = src.kind === 'project' ? (src.r + 4) : 26;
    const rTgt = tgt.kind === 'project' ? (tgt.r + 4) : 26;
    const x1 = src.x + ux * Math.min(rSrc, dist * 0.35);
    const y1 = src.y + uy * Math.min(rSrc, dist * 0.35);
    const x2 = tgt.x - ux * Math.min(rTgt, dist * 0.35);
    const y2 = tgt.y - uy * Math.min(rTgt, dist * 0.35);
    const bend = Math.min(48, dist * 0.14);
    const cx = (x1 + x2) / 2 - uy * bend;
    const cy = (y1 + y2) / 2 + ux * bend;
    return {
      d: `M ${x1.toFixed(1)} ${y1.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`,
      mx: 0.25 * x1 + 0.5 * cx + 0.25 * x2,
      my: 0.25 * y1 + 0.5 * cy + 0.25 * y2,
    };
  }

  function renderSvgContent(layout, mode) {
    // Rebuild adjacency indexes for instant hover spotlight
    ATLAS.adjMap = new Map();
    ATLAS.nodeMap = new Map();
    ATLAS.edgeMap = new Map();
    layout.nodes.forEach((n) => {
      ATLAS.nodeMap.set(n.id, n);
      ATLAS.adjMap.set(n.id, { nodes: new Set([n.id]), edges: new Set() });
    });
    layout.edges.forEach((e) => {
      ATLAS.edgeMap.set(e.id, e);
      if (ATLAS.adjMap.has(e.source)) {
        ATLAS.adjMap.get(e.source).nodes.add(e.target);
        ATLAS.adjMap.get(e.source).edges.add(e.id);
      }
      if (ATLAS.adjMap.has(e.target)) {
        ATLAS.adjMap.get(e.target).nodes.add(e.source);
        ATLAS.adjMap.get(e.target).edges.add(e.id);
      }
    });

    const arrowForColor = (c) => {
      if (c === '#F43F5E') return 'url(#sg-arr-red)';
      if (c === '#F5B841') return 'url(#sg-arr-gold)';
      if (c === '#34D399') return 'url(#sg-arr-emerald)';
      if (c === '#FF6B4A' || c === '#E87A52' || c === '#F59E6C') return 'url(#sg-arr-terra)';
      if (c === '#A78BFA' || c === '#8B5CF6') return 'url(#sg-arr-violet)';
      return 'url(#sg-arr-slate)';
    };

    const orbitsHtml = Array.isArray(layout.orbitRings) ? layout.orbitRings.map((r) => `
      <ellipse cx="${r.cx}" cy="${r.cy}" rx="${r.rx}" ry="${r.ry}" fill="none" stroke="rgba(148,184,205,0.11)" stroke-width="1" stroke-dasharray="4 7" />
    `).join('') : '';

    const colHeadersHtml = Array.isArray(layout.columnHeaders) ? layout.columnHeaders.map((ch) => `
      <g transform="translate(${ch.x}, 28)">
        <rect x="-86" y="-12" width="172" height="24" rx="12" fill="rgba(255,255,255,0.05)" stroke="rgba(148,184,205,0.18)" stroke-width="1" />
        <text x="0" y="4" text-anchor="middle" font-size="11" font-weight="700" fill="#94B8CD" letter-spacing="0.4">${escHtml(ch.label)}</text>
      </g>
    `).join('') : '';

    const edgesHtml = layout.edges.map((e) => {
      const src = ATLAS.nodeMap.get(e.source);
      const tgt = ATLAS.nodeMap.get(e.target);
      if (!src || !tgt) return '';
      const geom = computeEdgePath(src, tgt, mode);
      const isSup = e.type === 'SUPERSEDES';
      const strokeW = isSup ? 2.2 : (e.subtle ? 1.15 : 1.65);
      const dashAttr = isSup ? 'stroke-dasharray="6 5"' : (e.dashed ? 'stroke-dasharray="4 4"' : '');
      const baseOp = isSup ? 0.92 : (e.subtle ? 0.42 : 0.68);
      const showLabel = isSup || mode === 'topology';
      return `
        <g class="sg-edge ${isSup ? 'is-supersede' : ''}" data-edge-id="${escAttr(e.id)}" data-src="${escAttr(e.source)}" data-tgt="${escAttr(e.target)}">
          <path d="${geom.d}" fill="none" stroke="${escAttr(e.color || '#6FA3B8')}" stroke-width="${strokeW}" stroke-opacity="${baseOp}" ${dashAttr} marker-end="${arrowForColor(e.color)}" class="sg-edge-path ${isSup ? 'sg-flow-dash' : ''}" />
          ${showLabel && e.label ? `
            <g class="sg-edge-label" transform="translate(${geom.mx.toFixed(1)}, ${geom.my.toFixed(1)})">
              <rect x="-26" y="-8" width="52" height="16" rx="8" fill="${isSup ? 'rgba(127,29,29,0.92)' : 'rgba(15,23,34,0.88)'}" stroke="${escAttr(e.color || '#6FA3B8')}" stroke-opacity="0.55" stroke-width="0.8" />
              <text x="0" y="3" text-anchor="middle" font-size="8.5" font-weight="600" fill="${isSup ? '#FECDD3' : '#CBD5E1'}">${escHtml(trunc(e.label, 6))}</text>
            </g>` : ''}
        </g>`;
    }).join('');

    const nodesHtml = layout.nodes.map((n) => {
      const selCls = ATLAS.selectedNodeId === n.id ? 'is-selected' : '';
      if (n.kind === 'project') {
        return `
          <g class="sg-node sg-node-project ${selCls}" data-node-id="${escAttr(n.id)}" transform="translate(${n.x.toFixed(1)}, ${n.y.toFixed(1)})">
            <circle r="${n.r + 14}" fill="url(#sg-proj-aura)" />
            <circle r="${n.r + 6}" fill="none" stroke="#F5B841" stroke-opacity="0.35" stroke-width="1.2" stroke-dasharray="3 5" class="sg-spin-slow" />
            <circle r="${n.r}" fill="url(#sg-proj-core)" stroke="#F5B841" stroke-width="2" filter="url(#sg-glow-gold)" />
            <text x="0" y="-12" text-anchor="middle" font-size="10" font-weight="700" fill="#FDE68A" letter-spacing="0.6">✦ 项目核心</text>
            <text x="0" y="6" text-anchor="middle" font-size="12.5" font-weight="800" fill="#FFFFFF">${escHtml(n.label)}</text>
            <text x="0" y="23" text-anchor="middle" font-size="9.5" fill="#CBD5E1">${escHtml(n.subtitle)}</text>
          </g>`;
      }

      const hw = (n.w || 150) / 2;
      const hh = (n.h || 42) / 2;
      let fill = 'rgba(20, 30, 43, 0.92)';
      let stroke = '#6FA3B8';
      let accent = '#93C5D8';
      let glowAttr = '';
      let extraPulse = '';

      if (n.kind === 'standard') {
        fill = 'rgba(17, 26, 38, 0.94)';
        stroke = n.style.stroke;
        accent = n.style.accent;
        glowAttr = `filter="${n.style.glow}"`;
      } else if (n.kind === 'superseded') {
        fill = 'rgba(69, 10, 22, 0.88)';
        stroke = '#F43F5E';
        accent = '#FDA4AF';
        glowAttr = 'filter="url(#sg-glow-red)"';
      } else if (n.kind === 'clause') {
        fill = n.isMandatory ? 'rgba(54, 18, 16, 0.92)' : 'rgba(18, 28, 40, 0.92)';
        stroke = n.modInfo.color;
        accent = n.isMandatory ? '#FCA5A5' : '#BAE6FD';
        if (n.isMandatory) {
          glowAttr = 'filter="url(#sg-glow-terra)"';
          extraPulse = `<rect x="${(-hw - 4).toFixed(1)}" y="${(-hh - 4).toFixed(1)}" width="${n.w + 8}" height="${n.h + 8}" rx="14" fill="none" stroke="#FF6B4A" stroke-width="1.3" class="sg-pulse-ring" />`;
        }
      } else if (n.kind === 'formula') {
        fill = 'rgba(12, 42, 34, 0.92)';
        stroke = '#34D399';
        accent = '#6EE7B7';
        if (n.hasHint) glowAttr = 'filter="url(#sg-glow-emerald)"';
      } else if (n.kind === 'table') {
        fill = 'rgba(14, 34, 50, 0.92)';
        stroke = '#38BDF8';
        accent = '#7DD3FC';
      } else if (n.kind === 'commentary') {
        fill = 'rgba(22, 33, 46, 0.9)';
        stroke = '#6FA3B8';
        accent = '#CBD5E1';
      } else if (n.kind === 'condition') {
        fill = 'rgba(46, 32, 12, 0.9)';
        stroke = '#F59E0B';
        accent = '#FDE68A';
      } else if (n.kind === 'chapter') {
        fill = 'rgba(34, 24, 58, 0.92)';
        stroke = '#A78BFA';
        accent = '#DDD6FE';
      } else if (n.kind === 'slot') {
        fill = 'rgba(48, 28, 18, 0.92)';
        stroke = '#F59E6C';
        accent = '#FDBA74';
      }

      return `
        <g class="sg-node sg-node-${escAttr(n.kind)} ${selCls}" data-node-id="${escAttr(n.id)}" transform="translate(${n.x.toFixed(1)}, ${n.y.toFixed(1)})">
          ${extraPulse}
          <rect class="sg-node-box" x="${(-hw).toFixed(1)}" y="${(-hh).toFixed(1)}" width="${n.w}" height="${n.h}" rx="11" fill="${fill}" stroke="${stroke}" stroke-width="${n.kind === 'standard' || n.isMandatory ? '1.6' : '1.15'}" ${n.kind === 'superseded' ? 'stroke-dasharray="5 3"' : ''} ${glowAttr} />
          <rect x="${(-hw + 1).toFixed(1)}" y="${(-hh + 6).toFixed(1)}" width="3.5" height="${Math.max(12, n.h - 12)}" rx="2" fill="${stroke}" />
          <text x="${(-hw + 12).toFixed(1)}" y="${n.subtitle ? -3 : 4}" font-size="${n.kind === 'standard' ? 11.5 : 10.5}" font-weight="700" fill="#F8FAFC">${escHtml(n.label)}</text>
          ${n.subtitle ? `<text x="${(-hw + 12).toFixed(1)}" y="12" font-size="9.2" fill="${accent}">${escHtml(n.subtitle)}</text>` : ''}
        </g>`;
    }).join('');

    return `
      <defs>
        <pattern id="sg-dot-grid" width="24" height="24" patternUnits="userSpaceOnUse">
          <circle cx="1.5" cy="1.5" r="0.95" fill="rgba(148,184,205,0.16)" />
        </pattern>
        <radialGradient id="sg-proj-aura" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="rgba(245,184,65,0.34)" />
          <stop offset="100%" stop-color="rgba(245,184,65,0)" />
        </radialGradient>
        <linearGradient id="sg-proj-core" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="#1E293B" />
          <stop offset="100%" stop-color="#0F172A" />
        </linearGradient>
        <filter id="sg-glow-gold" x="-30%" y="-30%" width="160%" height="160%">
          <feDropShadow dx="0" dy="0" stdDeviation="4" flood-color="#F5B841" flood-opacity="0.38" />
        </filter>
        <filter id="sg-glow-terra" x="-30%" y="-30%" width="160%" height="160%">
          <feDropShadow dx="0" dy="0" stdDeviation="4.5" flood-color="#FF6B4A" flood-opacity="0.45" />
        </filter>
        <filter id="sg-glow-slate" x="-25%" y="-25%" width="150%" height="150%">
          <feDropShadow dx="0" dy="0" stdDeviation="3" flood-color="#6FA3B8" flood-opacity="0.3" />
        </filter>
        <filter id="sg-glow-emerald" x="-30%" y="-30%" width="160%" height="160%">
          <feDropShadow dx="0" dy="0" stdDeviation="4" flood-color="#34D399" flood-opacity="0.4" />
        </filter>
        <filter id="sg-glow-red" x="-30%" y="-30%" width="160%" height="160%">
          <feDropShadow dx="0" dy="0" stdDeviation="4" flood-color="#F43F5E" flood-opacity="0.45" />
        </filter>
        <marker id="sg-arr-slate" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#6FA3B8" fill-opacity="0.85" />
        </marker>
        <marker id="sg-arr-gold" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#F5B841" fill-opacity="0.9" />
        </marker>
        <marker id="sg-arr-terra" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#FF6B4A" fill-opacity="0.9" />
        </marker>
        <marker id="sg-arr-emerald" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#34D399" fill-opacity="0.9" />
        </marker>
        <marker id="sg-arr-red" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#F43F5E" />
        </marker>
        <marker id="sg-arr-violet" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
          <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#A78BFA" fill-opacity="0.8" />
        </marker>
      </defs>
      <rect x="-2400" y="-1600" width="6000" height="4000" fill="url(#sg-dot-grid)" />
      <g id="sg-viewport-g" transform="translate(${ATLAS.tx.toFixed(1)}, ${ATLAS.ty.toFixed(1)}) scale(${ATLAS.scale.toFixed(3)})">
        ${orbitsHtml}
        ${colHeadersHtml}
        <g class="sg-edges-layer">${edgesHtml}</g>
        <g class="sg-nodes-layer">${nodesHtml}</g>
      </g>`;
  }

  /* ==================== RIGHT GLASS INSPECTOR DRAWER ==================== */

  function renderMiniTableHtml(tbl) {
    const headers = Array.isArray(tbl.headers) ? tbl.headers : [];
    const rows = Array.isArray(tbl.rows) ? tbl.rows : [];
    if (!headers.length && !rows.length) return '';
    return `
      <div class="sg-drawer-table-wrap">
        <table class="sg-drawer-table">
          ${headers.length ? `<thead><tr>${headers.map((h) => `<th>${escHtml(h)}</th>`).join('')}</tr></thead>` : ''}
          <tbody>
            ${rows.slice(0, 12).map((r) => {
              const cells = Array.isArray(r) ? r : Object.values(r || {});
              return `<tr>${cells.map((c) => `<td>${escHtml(c)}</td>`).join('')}</tr>`;
            }).join('')}
          </tbody>
        </table>
      </div>`;
  }

  function renderDrawer() {
    const drawer = document.getElementById('sg-atlas-drawer-body');
    if (!drawer || !ATLAS.model) return;
    const node = ATLAS.selectedNodeId ? ATLAS.nodeMap.get(ATLAS.selectedNodeId) : null;

    if (!node || node.kind === 'project') {
      const m = ATLAS.model;
      const stdPills = m.standards.slice(0, 10).map((s) => {
        const sc = formatScopeInfo(s.scope);
        return `
          <button type="button" class="sg-drawer-list-item" data-sg-focus-std="${escAttr(s.standard_code)}">
            <div style="min-width:0;flex:1;">
              <div class="sg-dli-title">${escHtml(s.standard_code)}</div>
              <div class="sg-dli-sub">${escHtml(trunc(s.title, 26))}</div>
            </div>
            <span class="sg-tag sg-tag-${sc.cls}">${sc.icon} ${sc.label}</span>
          </button>`;
      }).join('');

      const supHtml = m.supersedes.length ? `
        <div class="sg-drawer-sec">
          <div class="sg-drawer-sec-title">⚠ 新旧替代自动拦截 (${m.supersedes.length})</div>
          ${m.supersedes.slice(0, 5).map((sp) => `
            <div class="sg-sup-route-card" data-sg-focus-std="${escAttr(sp.new_code)}">
              <div class="sg-sup-route-top">
                <span class="sg-sup-old">✕ ${escHtml(sp.old_code)}</span>
                <span class="sg-sup-arrow">──▶</span>
                <span class="sg-sup-new">✓ ${escHtml(sp.new_code)}</span>
              </div>
              <div class="sg-sup-reason">${escHtml(sp.reason)}</div>
            </div>`).join('')}
        </div>` : '';

      drawer.innerHTML = `
        <div class="sg-drawer-hero">
          <div class="sg-drawer-kicker">✦ 项目标准图谱总览</div>
          <div class="sg-drawer-title">${escHtml(m.projectNode.label)}</div>
          <div class="sg-drawer-sub">${escHtml(m.projectNode.subtitle)}</div>
        </div>
        <div class="sg-drawer-kpi-grid">
          <div class="sg-dkpi"><span>生效标准</span><strong>${m.stats.standards}</strong></div>
          <div class="sg-dkpi"><span>强制条文</span><strong style="color:#FF6B4A;">${m.stats.mandatory}</strong></div>
          <div class="sg-dkpi"><span>定量公式</span><strong style="color:#34D399;">${m.stats.formulas}</strong></div>
          <div class="sg-dkpi"><span>规范附表</span><strong style="color:#38BDF8;">${m.stats.tables}</strong></div>
        </div>
        ${supHtml}
        <div class="sg-drawer-sec">
          <div class="sg-drawer-sec-title">📘 点击标准切入条款精读拓扑</div>
          <div class="sg-drawer-list">${stdPills || '<div class="sg-drawer-empty">暂无已载入标准图谱包</div>'}</div>
        </div>`;
      return;
    }

    if (node.kind === 'standard') {
      const s = node.data || {};
      const sc = formatScopeInfo(s.scope);
      const stdClauses = ATLAS.model.clauses.filter((c) => normalizeCode(c.standard_code) === normalizeCode(s.standard_code));
      drawer.innerHTML = `
        <div class="sg-drawer-hero">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span class="sg-drawer-kicker">📘 规范本体</span>
            <span class="sg-tag sg-tag-${sc.cls}">${sc.icon} ${sc.label}</span>
          </div>
          <div class="sg-drawer-title">${escHtml(s.standard_code)}</div>
          <div class="sg-drawer-sub">${escHtml(s.title || '')}</div>
        </div>
        <div class="sg-drawer-kpi-grid">
          <div class="sg-dkpi"><span>条款数</span><strong>${s.clauses_count || stdClauses.length}</strong></div>
          <div class="sg-dkpi"><span>强制条文</span><strong style="color:#FF6B4A;">${s.mandatory_count || stdClauses.filter((c) => isMandatoryModality(c.modality)).length}</strong></div>
          <div class="sg-dkpi"><span>计算公式</span><strong style="color:#34D399;">${s.formulas_count || 0}</strong></div>
          <div class="sg-dkpi"><span>规范附表</span><strong style="color:#38BDF8;">${s.tables_count || 0}</strong></div>
        </div>
        <div class="sg-drawer-actions">
          <button type="button" class="sg-act-btn sg-act-primary" data-sg-focus-std="${escAttr(s.standard_code)}">🎯 切入条款精读拓扑</button>
          ${s.slug ? `<button type="button" class="sg-act-btn" data-sg-export-slug="${escAttr(s.slug)}" data-sg-export-code="${escAttr(s.standard_code)}">⬇ 导出 .zip</button>` : ''}
        </div>
        <div class="sg-drawer-sec">
          <div class="sg-drawer-sec-title">§ 该标准核心条款 (${stdClauses.length})</div>
          <div class="sg-drawer-list">
            ${stdClauses.slice(0, 12).map((cl) => {
              const mod = formatModalityInfo(cl.modality);
              return `
                <button type="button" class="sg-drawer-list-item" data-sg-select-node="${escAttr(cl.id)}">
                  <div style="min-width:0;flex:1;">
                    <div class="sg-dli-title">§${escHtml(cl.clause_no || '')} ${escHtml(trunc(cl.title || cl.summary || cl.text, 20))}</div>
                    <div class="sg-dli-sub">${escHtml(trunc(cl.text, 38))}</div>
                  </div>
                  <span class="sg-tag sg-tag-${mod.cls}">${escHtml(mod.short)}</span>
                </button>`;
            }).join('') || '<div class="sg-drawer-empty">点击「切入条款精读拓扑」加载本标准完整条款树。</div>'}
          </div>
        </div>`;
      return;
    }

    if (node.kind === 'clause') {
      const cl = node.data || {};
      const mod = formatModalityInfo(cl.modality);
      const pg = formatPages(cl.pdf_pages);
      const fms = Array.isArray(cl.formulas) && cl.formulas.length
        ? cl.formulas
        : ATLAS.model.formulas.filter((f) => f.clause_id === cl.id || (normalizeCode(f.standard_code) === normalizeCode(cl.standard_code) && f.clause_no === cl.clause_no));
      const tbs = Array.isArray(cl.tables) && cl.tables.length
        ? cl.tables
        : ATLAS.model.tables.filter((t) => t.clause_id === cl.id || (normalizeCode(t.standard_code) === normalizeCode(cl.standard_code) && t.clause_no === cl.clause_no));
      const exps = Array.isArray(cl.explains) ? cl.explains : [];
      const conds = [...(cl.conditions || []), ...(cl.exceptions || [])];

      drawer.innerHTML = `
        <div class="sg-drawer-hero">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <span class="sg-tag sg-tag-${mod.cls}">${escHtml(mod.label)}</span>
            ${pg ? `<span class="sg-tag sg-tag-neutral">📄 ${escHtml(pg)}</span>` : ''}
          </div>
          <div class="sg-drawer-title">${escHtml(cl.standard_code)} §${escHtml(cl.clause_no || '')}</div>
          ${cl.business_path ? `<div class="sg-drawer-sub">${escHtml(String(cl.business_path).replace(/\s*(?:->|→)\s*/g, ' › '))}</div>` : ''}
        </div>
        <div class="sg-drawer-actions">
          <button type="button" class="sg-act-btn sg-act-terra" data-sg-insert-cite="1" data-sg-code="${escAttr(cl.standard_code)}" data-sg-clause="${escAttr(cl.clause_no || '')}" data-sg-excerpt="${escAttr(trunc(cl.text, 140))}">＋ 插入规范芯片到正文</button>
          ${ATLAS.mode === 'constellation' ? `<button type="button" class="sg-act-btn" data-sg-focus-std="${escAttr(cl.standard_code)}" data-sg-focus-clause="${escAttr(cl.clause_no || '')}">🎯 条款拓扑</button>` : ''}
        </div>
        <div class="sg-drawer-sec">
          <div class="sg-drawer-sec-title">📜 权威条文原文</div>
          <div class="sg-drawer-quote">${escHtml(cl.text || cl.summary || '暂无正文摘录')}</div>
        </div>
        ${fms.length ? `
          <div class="sg-drawer-sec">
            <div class="sg-drawer-sec-title">🧮 定量公式与本项目参考估算</div>
            ${fms.map((fm) => `
              <div class="sg-formula-card">
                <div class="sg-formula-name">${escHtml(fm.name || '计算公式')}</div>
                <div class="sg-formula-expr">${escHtml(fm.linear_expression || fm.expression || fm.formula || '')}</div>
                ${fm.project_eval_hint ? `<div class="sg-eval-hint">⚡ ${escHtml(fm.project_eval_hint)}</div>` : ''}
              </div>`).join('')}
          </div>` : ''}
        ${exps.length ? `
          <div class="sg-drawer-sec">
            <div class="sg-drawer-sec-title">💬 条文说明</div>
            ${exps.slice(0, 2).map((e) => `<div class="sg-drawer-note">${escHtml(typeof e === 'string' ? e : (e.text || e.normalized_text_candidate || e.summary || ''))}</div>`).join('')}
          </div>` : ''}
        ${tbs.length ? `
          <div class="sg-drawer-sec">
            <div class="sg-drawer-sec-title">📊 关联规范附表</div>
            ${tbs.slice(0, 2).map((tb) => `
              <div style="margin-bottom:8px;">
                <div style="font-size:11.5px;font-weight:700;color:#7DD3FC;margin-bottom:4px;">${escHtml(tb.table_no || '')} ${escHtml(tb.title || '')}</div>
                ${renderMiniTableHtml(tb)}
              </div>`).join('')}
          </div>` : ''}
        ${conds.length ? `
          <div class="sg-drawer-sec">
            <div class="sg-drawer-sec-title">⚠ 适用条件与例外</div>
            ${conds.slice(0, 3).map((c) => `<div class="sg-drawer-note">• ${escHtml(typeof c === 'string' ? c : (c.text || c.condition || ''))}</div>`).join('')}
          </div>` : ''}
        ${Array.isArray(cl.report_sections) && cl.report_sections.length ? `
          <div class="sg-drawer-sec">
            <div class="sg-drawer-sec-title">📑 绑定可研章节</div>
            <div class="sg-chip-row">
              ${cl.report_sections.map((sec) => {
                const m = String(sec || '').match(/ch\d{2}/i);
                return `<button type="button" class="sg-ch-pill" data-sg-jump-ch="${escAttr(m ? m[0].toLowerCase() : '')}">${escHtml(sec)} →</button>`;
              }).join('')}
            </div>
          </div>` : ''}`;
      return;
    }

    if (node.kind === 'formula') {
      const fm = node.data || {};
      const vars = Array.isArray(fm.variables) ? fm.variables : [];
      drawer.innerHTML = `
        <div class="sg-drawer-hero">
          <div class="sg-drawer-kicker">🧮 规范定量计算公式</div>
          <div class="sg-drawer-title">${escHtml(fm.name || '计算公式')}</div>
          <div class="sg-drawer-sub">${escHtml(fm.standard_code || '')}${fm.clause_no ? ` §${escHtml(fm.clause_no)}` : ''}</div>
        </div>
        <div class="sg-formula-card">
          <div class="sg-formula-expr">${escHtml(fm.linear_expression || fm.expression || fm.formula || '—')}</div>
          ${fm.project_eval_hint
            ? `<div class="sg-eval-hint">⚡ ${escHtml(fm.project_eval_hint)}</div>`
            : `<div class="sg-drawer-sub" style="margin-top:6px;">补充对应项目参数后将自动实时估算参考值</div>`}
        </div>
        ${vars.length ? `
          <div class="sg-drawer-sec">
            <div class="sg-drawer-sec-title">⊞ 公式变量映射</div>
            <div class="sg-drawer-list">
              ${vars.map((v) => `
                <div class="sg-var-row">
                  <code>${escHtml(v.symbol || v.name || '')}</code>
                  <span>${escHtml(v.meaning || v.desc || '')}${v.unit ? ` (${escHtml(v.unit)})` : ''}</span>
                  ${v.slot_key ? `<span class="sg-tag sg-tag-project">${escHtml(resolveSlotCnLabel(v.slot_key, ATLAS.model))}</span>` : ''}
                </div>`).join('')}
            </div>
          </div>` : ''}
        ${fm.standard_code ? `
          <div class="sg-drawer-actions">
            <button type="button" class="sg-act-btn sg-act-terra" data-sg-insert-cite="1" data-sg-code="${escAttr(fm.standard_code)}" data-sg-clause="${escAttr(fm.clause_no || '')}" data-sg-excerpt="${escAttr(`${fm.name || ''}：${fm.linear_expression || fm.expression || ''}`)}">＋ 插入规范芯片到正文</button>
          </div>` : ''}`;
      return;
    }

    if (node.kind === 'table') {
      const tb = node.data || {};
      drawer.innerHTML = `
        <div class="sg-drawer-hero">
          <div class="sg-drawer-kicker">📊 规范结构化附表</div>
          <div class="sg-drawer-title">${escHtml(tb.table_no || '规范附表')}</div>
          <div class="sg-drawer-sub">${escHtml(tb.title || '')}${tb.standard_code ? ` · ${escHtml(tb.standard_code)}` : ''}</div>
        </div>
        ${renderMiniTableHtml(tb) || '<div class="sg-drawer-empty">该附表暂无结构化行数据</div>'}
        ${tb.standard_code ? `
          <div class="sg-drawer-actions" style="margin-top:10px;">
            <button type="button" class="sg-act-btn sg-act-terra" data-sg-insert-cite="1" data-sg-code="${escAttr(tb.standard_code)}" data-sg-clause="${escAttr(tb.clause_no || '')}" data-sg-excerpt="${escAttr(`${tb.table_no || ''} ${tb.title || ''}`)}">＋ 插入规范芯片到正文</button>
          </div>` : ''}`;
      return;
    }

    if (node.kind === 'superseded') {
      const sp = node.data || {};
      drawer.innerHTML = `
        <div class="sg-drawer-hero">
          <span class="sg-tag sg-tag-mandatory">⚠ 已废止旧标 · V10 自动拦截</span>
          <div class="sg-drawer-title" style="margin-top:6px;">✕ ${escHtml(sp.old_code)}</div>
          <div class="sg-drawer-sub">${escHtml(sp.old_title || '已由现行工程建设通用规范替代')}</div>
        </div>
        <div class="sg-sup-route-card" data-sg-focus-std="${escAttr(sp.new_code)}">
          <div class="sg-sup-route-top">
            <span class="sg-sup-old">✕ ${escHtml(sp.old_code)}</span>
            <span class="sg-sup-arrow">──替代──▶</span>
            <span class="sg-sup-new">✓ ${escHtml(sp.new_code)}</span>
          </div>
          <div class="sg-sup-reason">${escHtml(sp.reason || '')}</div>
        </div>
        <div class="sg-drawer-actions">
          <button type="button" class="sg-act-btn sg-act-primary" data-sg-focus-std="${escAttr(sp.new_code)}">🎯 查看现行接管规范 ${escHtml(sp.new_code)}</button>
        </div>`;
      return;
    }

    if (node.kind === 'chapter') {
      const ch = node.data || {};
      const chClauses = ATLAS.model.clauses.filter((c) => Array.isArray(c.report_sections) && c.report_sections.some((s) => String(s).toLowerCase().includes(String(ch.id || '').toLowerCase())));
      drawer.innerHTML = `
        <div class="sg-drawer-hero">
          <div class="sg-drawer-kicker">📑 绑定可研报告章节</div>
          <div class="sg-drawer-title">${escHtml(String(ch.id || '').toUpperCase())} · ${escHtml(ch.title || '')}</div>
        </div>
        <div class="sg-drawer-actions">
          <button type="button" class="sg-act-btn sg-act-primary" data-sg-jump-ch="${escAttr(ch.id)}">✎ 前往编辑该章节 →</button>
        </div>
        <div class="sg-drawer-sec">
          <div class="sg-drawer-sec-title">本章关联规范条款 (${chClauses.length})</div>
          <div class="sg-drawer-list">
            ${chClauses.slice(0, 10).map((cl) => `
              <button type="button" class="sg-drawer-list-item" data-sg-select-node="${escAttr(cl.id)}">
                <div style="min-width:0;flex:1;">
                  <div class="sg-dli-title">${escHtml(cl.standard_code)} §${escHtml(cl.clause_no || '')}</div>
                  <div class="sg-dli-sub">${escHtml(trunc(cl.text, 34))}</div>
                </div>
              </button>`).join('') || '<div class="sg-drawer-empty">该章节关联本标准优先级规范。</div>'}
          </div>
        </div>`;
      return;
    }

    // Commentary / Condition / Slot fallback
    const d = node.data || {};
    const slotDesc = node.kind === 'slot'
      ? `${resolveSlotCnLabel(d.slot_key, ATLAS.model)}（${resolveSlotValueSubtitle(d.slot_key, ATLAS.model)}）`
      : (d.text || node.subtitle || '');
    drawer.innerHTML = `
      <div class="sg-drawer-hero">
        <div class="sg-drawer-kicker">${node.kind === 'slot' ? '⊞ 联动工程参数' : (node.kind === 'commentary' ? '💬 条文说明' : '⚠ 适用条件与例外')}</div>
        <div class="sg-drawer-title">${escHtml(node.label)}</div>
      </div>
      <div class="sg-drawer-quote">${escHtml(slotDesc)}</div>
      ${d.clause ? `
        <div class="sg-drawer-actions" style="margin-top:10px;">
          <button type="button" class="sg-act-btn sg-act-terra" data-sg-insert-cite="1" data-sg-code="${escAttr(d.clause.standard_code)}" data-sg-clause="${escAttr(d.clause.clause_no || '')}" data-sg-excerpt="${escAttr(trunc(d.clause.text, 140))}">＋ 插入所属条款芯片到正文</button>
        </div>` : ''}`;
  }

  /* ==================== SPOTLIGHT + PAN/ZOOM CONTROLLER ==================== */

  function applySpotlight(hoverId) {
    const svg = document.getElementById('sg-atlas-svg');
    if (!svg) return;
    ATLAS.hoveredNodeId = hoverId || null;
    const allNodes = svg.querySelectorAll('.sg-node');
    const allEdges = svg.querySelectorAll('.sg-edge');

    if (!hoverId || !ATLAS.adjMap.has(hoverId)) {
      allNodes.forEach((el) => el.classList.remove('is-spotlight', 'is-dimmed'));
      allEdges.forEach((el) => el.classList.remove('is-spotlight', 'is-dimmed'));
      return;
    }
    const adj = ATLAS.adjMap.get(hoverId);
    allNodes.forEach((el) => {
      const nid = el.getAttribute('data-node-id');
      const hit = adj.nodes.has(nid);
      el.classList.toggle('is-spotlight', hit);
      el.classList.toggle('is-dimmed', !hit);
    });
    allEdges.forEach((el) => {
      const eid = el.getAttribute('data-edge-id');
      const hit = adj.edges.has(eid);
      el.classList.toggle('is-spotlight', hit);
      el.classList.toggle('is-dimmed', !hit);
    });
  }

  function applyTransform() {
    const g = document.getElementById('sg-viewport-g');
    if (g) g.setAttribute('transform', `translate(${ATLAS.tx.toFixed(1)}, ${ATLAS.ty.toFixed(1)}) scale(${ATLAS.scale.toFixed(3)})`);
    const zoomLbl = document.getElementById('sg-zoom-pct');
    if (zoomLbl) zoomLbl.textContent = `${Math.round(ATLAS.scale * 100)}%`;
  }

  function fitCanvas() {
    const stage = document.getElementById('sg-atlas-stage');
    if (!stage || !ATLAS.layout) return;
    const rect = stage.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    // Compute ACTUAL rendered node bounding box so NO node (e.g., CH01–CH05) can ever clip on any edge!
    const nodes = Array.isArray(ATLAS.layout.nodes) ? ATLAS.layout.nodes : [];
    let minX = 0;
    let minY = 0;
    let maxX = ATLAS.layout.width || 1280;
    let maxY = ATLAS.layout.height || 760;
    if (nodes.length) {
      minX = Infinity;
      minY = Infinity;
      maxX = -Infinity;
      maxY = -Infinity;
      nodes.forEach((n) => {
        const hw = n.w ? n.w / 2 : (n.r || 54);
        const hh = n.h ? n.h / 2 : (n.r || 54);
        if (n.x - hw < minX) minX = n.x - hw;
        if (n.x + hw > maxX) maxX = n.x + hw;
        if (n.y - hh < minY) minY = n.y - hh;
        if (n.y + hh > maxY) maxY = n.y + hh;
      });
      if (Array.isArray(ATLAS.layout.columnHeaders) && ATLAS.layout.columnHeaders.length) {
        minY = Math.min(minY, 8);
      }
    }
    const contentW = Math.max(120, maxX - minX);
    const contentH = Math.max(120, maxY - minY);
    const padTop = 58;
    const padBottom = 56;
    const padSide = 30;
    const availW = Math.max(220, rect.width - padSide * 2);
    const availH = Math.max(200, rect.height - padTop - padBottom);
    const scaleX = availW / contentW;
    const scaleY = availH / contentH;
    ATLAS.scale = Math.max(0.42, Math.min(1.15, Math.min(scaleX, scaleY)));
    ATLAS.tx = padSide + (availW - contentW * ATLAS.scale) / 2 - minX * ATLAS.scale;
    ATLAS.ty = padTop + (availH - contentH * ATLAS.scale) / 2 - minY * ATLAS.scale;
    applyTransform();
  }

  function zoomBy(factor, pivotX, pivotY) {
    const stage = document.getElementById('sg-atlas-stage');
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    const px = pivotX !== undefined ? pivotX : rect.width / 2;
    const py = pivotY !== undefined ? pivotY : rect.height / 2;
    const nextScale = Math.max(0.45, Math.min(2.4, ATLAS.scale * factor));
    const ratio = nextScale / ATLAS.scale;
    ATLAS.tx = px - (px - ATLAS.tx) * ratio;
    ATLAS.ty = py - (py - ATLAS.ty) * ratio;
    ATLAS.scale = nextScale;
    applyTransform();
  }

  /* ==================== MODAL SHELL + EVENT BINDING ==================== */

  function ensureModalDom() {
    let modal = document.getElementById('sg-atlas-modal');
    if (modal) return modal;

    modal = document.createElement('div');
    modal.id = 'sg-atlas-modal';
    modal.className = 'sg-atlas-overlay';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-label', '全景标准知识图谱');
    modal.innerHTML = `
      <div class="sg-atlas-shell">
        <header class="sg-atlas-head">
          <div class="sg-atlas-head-left">
            <span class="sg-atlas-logo">✦</span>
            <div>
              <div class="sg-atlas-title">标准知识图谱全景引擎</div>
              <div class="sg-atlas-metrics" id="sg-atlas-metrics">正在构建图谱…</div>
            </div>
          </div>

          <div class="sg-atlas-mode-switch" role="tablist">
            <button type="button" class="sg-mode-btn active" id="sg-mode-constellation" data-sg-set-mode="constellation">🌐 全景标准星图</button>
            <button type="button" class="sg-mode-btn" id="sg-mode-topology" data-sg-set-mode="topology">🎯 条款精读拓扑</button>
          </div>

          <div class="sg-atlas-head-right">
            <select id="sg-atlas-std-select" class="sg-std-select" title="切换聚焦标准"></select>
            <button type="button" class="sg-drawer-toggle-btn" id="sg-drawer-toggle" title="展开/收起条款详情抽屉">详情 ▸</button>
            <button type="button" class="sg-close-btn" id="sg-atlas-close" title="关闭 (Esc)">✕ 关闭</button>
          </div>
        </header>

        <div class="sg-atlas-body">
          <div class="sg-atlas-stage" id="sg-atlas-stage">
            <div class="sg-filter-bar" id="sg-filter-bar">
              <button type="button" class="sg-filter-pill active" data-sg-filter="all">全部节点</button>
              <button type="button" class="sg-filter-pill" data-sg-filter="mandatory">🔴 仅强制条文</button>
              <button type="button" class="sg-filter-pill" data-sg-filter="formula_table">🧮 公式与附表</button>
              <button type="button" class="sg-filter-pill" data-sg-filter="supersedes">⚠ 新旧替代</button>
            </div>

            <svg id="sg-atlas-svg" class="sg-atlas-svg" xmlns="${SVG_NS}"></svg>

            <div class="sg-zoom-dock">
              <button type="button" class="sg-zoom-btn" id="sg-zoom-out" title="缩小">−</button>
              <span class="sg-zoom-pct" id="sg-zoom-pct">100%</span>
              <button type="button" class="sg-zoom-btn" id="sg-zoom-in" title="放大">＋</button>
              <span class="sg-dock-sep"></span>
              <button type="button" class="sg-zoom-btn sg-zoom-txt" id="sg-zoom-fit" title="适应画布">⊞ 适应</button>
              <button type="button" class="sg-zoom-btn sg-zoom-txt" id="sg-zoom-reset" title="重置视图">↺ 重置</button>
            </div>

            <button type="button" class="sg-legend-toggle-btn" id="sg-legend-toggle" title="显示或隐藏节点图例">图例 ▾</button>
            <div class="sg-legend-bar" id="sg-legend-bar">
              <span><i style="background:#F5B841;"></i>全文强规</span>
              <span><i style="background:#E87A52;"></i>地方标准</span>
              <span><i style="background:#6FA3B8;"></i>现行国标</span>
              <span><i style="background:#FF6B4A;"></i>强制条文</span>
              <span><i style="background:#34D399;"></i>公式/新标</span>
              <span><i style="background:#38BDF8;"></i>规范附表</span>
              <span><i style="background:#F43F5E;"></i>替代旧标</span>
            </div>
          </div>

          <aside class="sg-atlas-drawer" id="sg-atlas-drawer">
            <div class="sg-drawer-mobile-head">
              <span>节点详情与权威原文</span>
              <button type="button" class="sg-close-btn" id="sg-drawer-close" style="padding:3px 10px;">✕ 收起</button>
            </div>
            <div class="sg-atlas-drawer-body" id="sg-atlas-drawer-body"></div>
          </aside>
        </div>
      </div>`;

    document.body.appendChild(modal);

    // Backdrop click closes modal
    modal.addEventListener('click', (e) => {
      if (e.target === modal) close();
    });

    // Header & button delegation
    modal.addEventListener('click', (e) => {
      const target = e.target;
      if (!target || !target.closest) return;

      if (target.closest('#sg-atlas-close')) {
        close();
        return;
      }
      if (target.closest('#sg-drawer-toggle')) {
        const dr = document.getElementById('sg-atlas-drawer');
        if (dr) dr.classList.toggle('drawer-open');
        return;
      }
      if (target.closest('#sg-drawer-close')) {
        const dr = document.getElementById('sg-atlas-drawer');
        if (dr) dr.classList.remove('drawer-open');
        return;
      }
      if (target.closest('#sg-legend-toggle')) {
        const lg = document.getElementById('sg-legend-bar');
        if (lg) lg.classList.toggle('legend-open');
        return;
      }
      const modeBtn = target.closest('[data-sg-set-mode]');
      if (modeBtn) {
        setMode(modeBtn.getAttribute('data-sg-set-mode'));
        return;
      }
      const filterBtn = target.closest('[data-sg-filter]');
      if (filterBtn) {
        setFilter(filterBtn.getAttribute('data-sg-filter'));
        return;
      }
      if (target.closest('#sg-zoom-in')) { zoomBy(1.2); return; }
      if (target.closest('#sg-zoom-out')) { zoomBy(0.83); return; }
      if (target.closest('#sg-zoom-fit')) { fitCanvas(); return; }
      if (target.closest('#sg-zoom-reset')) {
        ATLAS.selectedNodeId = null;
        ATLAS.filter = 'all';
        syncControlsUi();
        renderStage({ fit: true });
        renderDrawer();
        return;
      }

      // Drawer interactive actions
      const focusStdBtn = target.closest('[data-sg-focus-std]');
      if (focusStdBtn) {
        const code = focusStdBtn.getAttribute('data-sg-focus-std') || '';
        const cl = focusStdBtn.getAttribute('data-sg-focus-clause') || '';
        focusStandardTopology(code, cl);
        return;
      }
      const selNodeBtn = target.closest('[data-sg-select-node]');
      if (selNodeBtn) {
        selectNode(selNodeBtn.getAttribute('data-sg-select-node'));
        return;
      }
      const insertBtn = target.closest('[data-sg-insert-cite]');
      if (insertBtn) {
        const code = insertBtn.getAttribute('data-sg-code') || '';
        const cl = insertBtn.getAttribute('data-sg-clause') || '';
        const ex = insertBtn.getAttribute('data-sg-excerpt') || '';
        close();
        if (typeof ATLAS.callbacks.onInsertCitation === 'function') {
          ATLAS.callbacks.onInsertCitation(code, cl, ex);
        } else if (typeof window.insertClauseCitationToChapter === 'function') {
          window.insertClauseCitationToChapter(code, cl, ex);
        }
        return;
      }
      const jumpChBtn = target.closest('[data-sg-jump-ch]');
      if (jumpChBtn) {
        const chId = jumpChBtn.getAttribute('data-sg-jump-ch');
        if (chId) {
          close();
          if (typeof ATLAS.callbacks.onJumpChapter === 'function') {
            ATLAS.callbacks.onJumpChapter(chId);
          } else if (typeof window.loadChapter === 'function') {
            window.loadChapter(chId);
          }
        }
        return;
      }
      const exportBtn = target.closest('[data-sg-export-slug]');
      if (exportBtn) {
        const slug = exportBtn.getAttribute('data-sg-export-slug');
        const code = exportBtn.getAttribute('data-sg-export-code') || slug;
        if (slug && typeof ATLAS.callbacks.onExportPack === 'function') {
          ATLAS.callbacks.onExportPack(slug, code);
        } else if (slug && typeof window.exportJsonlPackZip === 'function') {
          window.exportJsonlPackZip(slug, code);
        }
        return;
      }
    });

    // Standard switcher dropdown
    const stdSel = modal.querySelector('#sg-atlas-std-select');
    if (stdSel) {
      stdSel.addEventListener('change', (e) => {
        const val = e.target.value;
        if (val) {
          focusStandardTopology(val, '');
        } else {
          setMode('constellation');
        }
      });
    }

    // SVG Stage pan, wheel zoom, hover spotlight, click & double-click
    const stage = modal.querySelector('#sg-atlas-stage');
    const svg = modal.querySelector('#sg-atlas-svg');

    stage.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = stage.getBoundingClientRect();
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      zoomBy(factor, e.clientX - rect.left, e.clientY - rect.top);
    }, { passive: false });

    stage.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      if (e.target && e.target.closest && e.target.closest('.sg-filter-bar, .sg-zoom-dock, .sg-legend-bar, .sg-legend-toggle-btn')) return;
      ATLAS.isDragging = true;
      ATLAS.dragMoved = false;
      ATLAS.dragStartX = e.clientX;
      ATLAS.dragStartY = e.clientY;
      ATLAS.dragOriginTx = ATLAS.tx;
      ATLAS.dragOriginTy = ATLAS.ty;
      stage.classList.add('is-grabbing');
    });

    window.addEventListener('pointermove', (e) => {
      if (!ATLAS.isDragging) return;
      const dx = e.clientX - ATLAS.dragStartX;
      const dy = e.clientY - ATLAS.dragStartY;
      if (Math.abs(dx) > 4 || Math.abs(dy) > 4) ATLAS.dragMoved = true;
      ATLAS.tx = ATLAS.dragOriginTx + dx;
      ATLAS.ty = ATLAS.dragOriginTy + dy;
      applyTransform();
    });

    window.addEventListener('pointerup', () => {
      if (!ATLAS.isDragging) return;
      ATLAS.isDragging = false;
      stage.classList.remove('is-grabbing');
    });

    svg.addEventListener('pointerover', (e) => {
      const nodeEl = e.target && e.target.closest ? e.target.closest('.sg-node') : null;
      if (nodeEl) {
        applySpotlight(nodeEl.getAttribute('data-node-id'));
      }
    });

    svg.addEventListener('pointerout', (e) => {
      const nodeEl = e.target && e.target.closest ? e.target.closest('.sg-node') : null;
      if (nodeEl) {
        const rel = e.relatedTarget && e.relatedTarget.closest ? e.relatedTarget.closest('.sg-node') : null;
        if (!rel || rel !== nodeEl) applySpotlight(null);
      }
    });

    svg.addEventListener('click', (e) => {
      if (ATLAS.dragMoved) return;
      const nodeEl = e.target && e.target.closest ? e.target.closest('.sg-node') : null;
      if (nodeEl) {
        selectNode(nodeEl.getAttribute('data-node-id'), { openDrawer: true });
      } else {
        const dr = document.getElementById('sg-atlas-drawer');
        if (dr) dr.classList.remove('drawer-open');
      }
    });

    svg.addEventListener('dblclick', (e) => {
      const nodeEl = e.target && e.target.closest ? e.target.closest('.sg-node') : null;
      if (!nodeEl) return;
      const nid = nodeEl.getAttribute('data-node-id');
      const node = ATLAS.nodeMap.get(nid);
      if (node && node.kind === 'standard' && ATLAS.mode === 'constellation') {
        focusStandardTopology(node.data.standard_code, '');
      }
    });

    window.addEventListener('resize', () => {
      if (ATLAS.open) fitCanvas();
    });

    return modal;
  }

  function syncControlsUi() {
    const mConst = document.getElementById('sg-mode-constellation');
    const mTopo = document.getElementById('sg-mode-topology');
    if (mConst) mConst.classList.toggle('active', ATLAS.mode === 'constellation');
    if (mTopo) mTopo.classList.toggle('active', ATLAS.mode === 'topology');

    document.querySelectorAll('#sg-filter-bar .sg-filter-pill').forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-sg-filter') === ATLAS.filter);
    });

    const stdSel = document.getElementById('sg-atlas-std-select');
    if (stdSel && ATLAS.model) {
      const opts = [
        `<option value="">🌐 全景标准星图 (${ATLAS.model.standards.length} 本)</option>`,
        ...ATLAS.model.standards.map((s) => `<option value="${escAttr(s.standard_code)}" ${normalizeCode(ATLAS.focusCode) === normalizeCode(s.standard_code) && ATLAS.mode === 'topology' ? 'selected' : ''}>🎯 ${escHtml(s.standard_code)} · ${escHtml(trunc(s.title, 14))}</option>`),
      ];
      stdSel.innerHTML = opts.join('');
    }

    const metricsEl = document.getElementById('sg-atlas-metrics');
    if (metricsEl && ATLAS.model) {
      const st = ATLAS.model.stats;
      const lat = st.latency_ms !== undefined && st.latency_ms !== null ? ` · ⚡ ${st.latency_ms}ms` : '';
      metricsEl.textContent = `${st.standards} 本标准 · ${st.clauses} 条条款 · ${st.mandatory} 条强条 · ${st.formulas} 个公式 · ${st.tables} 张附表${lat}`;
    }
  }

  function selectNode(nodeId, opts = {}) {
    ATLAS.selectedNodeId = nodeId || null;
    const svg = document.getElementById('sg-atlas-svg');
    if (svg) {
      svg.querySelectorAll('.sg-node').forEach((el) => {
        el.classList.toggle('is-selected', el.getAttribute('data-node-id') === ATLAS.selectedNodeId);
      });
    }
    renderDrawer();
    if (opts.openDrawer && ATLAS.selectedNodeId) {
      const dr = document.getElementById('sg-atlas-drawer');
      if (dr) dr.classList.add('drawer-open');
    }
  }

  function renderStage(opts = {}) {
    const svg = document.getElementById('sg-atlas-svg');
    if (!svg || !ATLAS.model) return;
    ATLAS.layout = ATLAS.mode === 'topology'
      ? buildTopologyLayout(ATLAS.model, ATLAS.focusCode, ATLAS.focusClauseNo, ATLAS.filter)
      : buildConstellationLayout(ATLAS.model, ATLAS.filter);

    svg.innerHTML = renderSvgContent(ATLAS.layout, ATLAS.mode);
    if (opts.fit) {
      requestAnimationFrame(() => fitCanvas());
    } else {
      applyTransform();
    }
  }

  function setMode(mode) {
    ATLAS.mode = mode === 'topology' ? 'topology' : 'constellation';
    if (ATLAS.mode === 'topology' && !ATLAS.focusCode && ATLAS.model && ATLAS.model.standards.length) {
      ATLAS.focusCode = ATLAS.model.standards[0].standard_code;
    }
    syncControlsUi();
    renderStage({ fit: true });
    renderDrawer();
  }

  function setFilter(filter) {
    ATLAS.filter = filter || 'all';
    syncControlsUi();
    renderStage({ fit: true });
  }

  async function focusStandardTopology(standardCode, clauseNo = '') {
    ATLAS.focusCode = standardCode || '';
    ATLAS.focusClauseNo = clauseNo || '';
    ATLAS.mode = 'topology';

    // If caller registered a live fetcher, pull full clauses for this standard
    if (standardCode && typeof ATLAS.callbacks.onFetchStandardGraph === 'function') {
      try {
        const fresh = await ATLAS.callbacks.onFetchStandardGraph(standardCode, clauseNo);
        if (fresh) {
          // Merge fresh clauses into existing model without losing loaded_packs/standards
          const mergedGd = {
            ...fresh,
            loaded_packs: (fresh.loaded_packs && fresh.loaded_packs.length) ? fresh.loaded_packs : (ATLAS.model ? ATLAS.model.loadedPacks : []),
          };
          const prevCtx = ATLAS.callbacks._lastCtx || {};
          ATLAS.model = normalizeAtlasModel(mergedGd, prevCtx);
        }
      } catch (_) {}
    }

    syncControlsUi();
    renderStage({ fit: true });

    // Auto-select focal clause or focal standard in drawer
    if (clauseNo && ATLAS.layout) {
      const targetCl = ATLAS.layout.nodes.find((n) => n.kind === 'clause' && String(n.data.clause_no || '').replace(/^§/, '') === String(clauseNo).replace(/^§/, ''));
      if (targetCl) ATLAS.selectedNodeId = targetCl.id;
    } else if (standardCode && ATLAS.layout) {
      const targetStd = ATLAS.layout.nodes.find((n) => n.kind === 'standard' && normalizeCode(n.data.standard_code) === normalizeCode(standardCode));
      if (targetStd) ATLAS.selectedNodeId = targetStd.id;
    }
    selectNode(ATLAS.selectedNodeId);
  }

  function open(opts = {}) {
    const modal = ensureModalDom();
    if (opts.callbacks) {
      ATLAS.callbacks = { ...ATLAS.callbacks, ...opts.callbacks };
    }
    if (opts.ctx) {
      ATLAS.callbacks._lastCtx = opts.ctx;
    }
    if (opts.graphData) {
      ATLAS.model = normalizeAtlasModel(opts.graphData, opts.ctx || ATLAS.callbacks._lastCtx || {});
    }
    if (!ATLAS.model) {
      ATLAS.model = normalizeAtlasModel({}, opts.ctx || {});
    }

    ATLAS.mode = opts.mode === 'topology' ? 'topology' : 'constellation';
    ATLAS.filter = opts.filter || 'all';
    ATLAS.focusCode = opts.focusCode || '';
    ATLAS.focusClauseNo = opts.focusClauseNo || '';
    ATLAS.selectedNodeId = null;
    ATLAS.open = true;

    modal.classList.add('open');
    const dr = document.getElementById('sg-atlas-drawer');
    if (dr) dr.classList.remove('drawer-open');
    const lg = document.getElementById('sg-legend-bar');
    if (lg) lg.classList.remove('legend-open');
    syncControlsUi();
    renderStage({ fit: true });

    if (ATLAS.mode === 'topology' && ATLAS.focusCode) {
      const targetCl = ATLAS.focusClauseNo && ATLAS.layout.nodes.find((n) => n.kind === 'clause' && String(n.data.clause_no || '').replace(/^§/, '') === String(ATLAS.focusClauseNo).replace(/^§/, ''));
      const targetStd = ATLAS.layout.nodes.find((n) => n.kind === 'standard' && normalizeCode(n.data.standard_code) === normalizeCode(ATLAS.focusCode));
      ATLAS.selectedNodeId = (targetCl && targetCl.id) || (targetStd && targetStd.id) || null;
    }
    selectNode(ATLAS.selectedNodeId);
  }

  function close() {
    ATLAS.open = false;
    const modal = document.getElementById('sg-atlas-modal');
    if (modal) modal.classList.remove('open');
  }

  function isOpen() {
    return Boolean(ATLAS.open);
  }

  // Global delegated click hook for any `.sg-mini-card` or `[data-sg-open-atlas]` trigger
  document.addEventListener('click', (e) => {
    const trigger = e.target && e.target.closest ? e.target.closest('[data-sg-open-atlas]') : null;
    if (!trigger) return;
    e.preventDefault();
    e.stopPropagation();
    const mode = trigger.getAttribute('data-sg-mode') || 'constellation';
    const code = trigger.getAttribute('data-sg-code') || '';
    const clause = trigger.getAttribute('data-sg-clause') || '';
    if (typeof window.openStandardKnowledgeAtlas === 'function') {
      window.openStandardKnowledgeAtlas({ mode, focusCode: code, focusClauseNo: clause });
    }
  });

  window.StandardGraphAtlas = {
    open,
    close,
    isOpen,
    setMode,
    setFilter,
    fitCanvas,
    focusStandardTopology,
    renderInlineMiniCard,
    normalizeAtlasModel,
  };
})();
