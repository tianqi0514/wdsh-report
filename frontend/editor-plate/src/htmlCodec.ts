/**
 * Lossless HTML <-> Plate v53 Slate AST Codec
 * Strictly enforces backend contract (#261, #265, #291, #293):
 *  - Inert DOMParser-only HTML parsing (ZERO live DOM innerHTML XSS vectors!)
 *  - Strict URL allowlists (<a> href, <img> src) + strict CSS value sanitizers
 *  - Flat <span class="slot-chip" data-slot-key="...">text</span> (supports legacy data-slot & data-locked)
 *  - Flat <span class="cite-pill" data-ref-id="..." ...>text</span>
 *  - Flat <span class="blank-inline" data-blank="true" ...>text</span>
 *  - Block <div class="blank-block" data-blank-type="..." data-slot-key="...">...</div>
 *  - Preserved <span class="plate-comment-leaf" data-comment-id="...">...</span>
 *  - True nested <details class="plate-toggle"><summary>...</summary>...</details>
 *  - True semantic <ul>/<ol>/<li> AND <ul class="plate-todo-list"><li data-checked="..."><input type="checkbox" /><span>...</span></li></ul>
 *  - Tables preserving class="scheme-compare-table", thead/tbody, colspan/rowspan (>= 2)
 *  - Callout, Math (plate-math / plate-equation), Code, Blockquote, Marks
 *  - Strips \u200B/\uFEFF, data-slate-*, data-plate-*, contenteditable, editable-cell, [data-editor-chrome="1"]
 */

import type { SlotRecord } from './types';

export const NODE_TYPES = {
  p: 'p',
  h2: 'h2',
  h3: 'h3',
  h4: 'h4',
  blockquote: 'blockquote',
  callout: 'callout',
  toggle: 'toggle',
  toggle_summary: 'toggle_summary',
  code_block: 'code_block',
  code_line: 'code_line',
  ul: 'ul',
  ol: 'ol',
  li: 'li',
  lic: 'lic',
  todo_list: 'todo_list',
  todo_item: 'todo_item',
  table: 'table',
  tr: 'tr',
  th: 'th',
  td: 'td',
  hr: 'hr',
  a: 'a',
  img: 'img',
  equation: 'equation',
  inline_equation: 'inline_equation',
  column_group: 'column_group',
  column: 'column',
  date: 'date',
  mention: 'mention',
  toc: 'toc',
  // Feasibility engineering domain nodes
  slot_chip: 'slot_chip',
  cite_pill: 'cite_pill',
  blank_inline: 'blank_inline',
  blank_block: 'blank_block',
} as const;

const DANGEROUS_TAGS = new Set([
  'script',
  'style',
  'iframe',
  'object',
  'embed',
  'applet',
  'svg',
  'math',
  'form',
  'noscript',
  'template',
  'link',
  'meta',
  'base',
]);

export function escHtml(s: unknown): string {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function escAttr(s: unknown): string {
  return escHtml(s).replace(/'/g, '&#39;');
}

export function stripZeroWidth(s: string): string {
  return s.replace(/[\u200B\uFEFF]/g, '');
}

function cleanInlineText(s: string): string {
  return stripZeroWidth(s);
}

/* ==================== STRICT URL & CSS SANITIZERS (P0 XSS DEFENSE) ==================== */

function stripControlChars(raw: unknown): string {
  return String(raw ?? '').replace(/[\u0000-\u001F\u007F]/g, '').trim();
}

export function sanitizeLinkUrl(raw: unknown): string {
  const s = stripControlChars(raw);
  if (!s) return '';
  // Allow only https:, http:, mailto:, tel:, fragment #, or same-origin relative path /... (block //protocol-relative)
  if (/^(?:https?:\/\/|mailto:|tel:|#|\/(?!\/))/i.test(s)) {
    return s;
  }
  return '';
}

export function sanitizeImageUrl(raw: unknown): string {
  const s = stripControlChars(raw);
  if (!s) return '';
  // Allow https://..., http://..., same-origin /... (block //), or raster base64 data:image/(png|jpeg|jpg|gif|webp) ONLY (block svg, html, javascript)
  if (
    /^https?:\/\/[^\s"'<>]+$/i.test(s)
    || /^\/(?!\/)[^\s"'<>]*$/.test(s)
    || /^data:image\/(?:png|jpeg|jpg|gif|webp);base64,[A-Za-z0-9+/=\s]+$/i.test(s)
  ) {
    return s;
  }
  return '';
}

export function sanitizeCssColor(raw: unknown): string {
  const s = stripControlChars(raw);
  if (!s) return '';
  if (/[;<>'"\\]|url\s*\(|expression\s*\(|javascript:/i.test(s)) return '';
  if (/^#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(s)) return s;
  if (/^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)$/i.test(s)) return s;
  if (/^hsla?\(\s*\d{1,3}(?:deg)?\s*,\s*\d{1,3}%\s*,\s*\d{1,3}%(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)$/i.test(s)) return s;
  if (/^[a-z]{3,20}$/i.test(s)) return s;
  return '';
}

export function sanitizeCssFontSize(raw: unknown): string {
  const s = stripControlChars(raw);
  if (!s) return '';
  if (/^\d{1,3}(?:\.\d{1,2})?(?:px|pt|em|rem|%)$/i.test(s)) return s;
  return '';
}

export function sanitizeCssFontFamily(raw: unknown): string {
  const s = stripControlChars(raw);
  if (!s || s.length > 120) return '';
  if (/[;<>\\]|url\s*\(|expression\s*\(|javascript:/i.test(s)) return '';
  if (/^[a-zA-Z0-9\u4e00-\u9fa5\s,'"-]+$/.test(s)) return s;
  return '';
}

export function sanitizeCssLineHeight(raw: unknown): string {
  const s = stripControlChars(raw);
  if (!s) return '';
  if (/^(?:normal|\d{1,2}(?:\.\d{1,2})?(?:px|em|rem|%)?)$/i.test(s)) return s;
  return '';
}

export function parseHtmlInert(raw: string): Element | null {
  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(`<div>${raw}</div>`, 'text/html');
    return doc.body.firstElementChild;
  } catch {
    return null;
  }
}

export function formatSlotDisplayValue(
  slot: SlotRecord | undefined,
  fallbackText: string,
  slotKey: string
): { text: string; isMissing: boolean; tooltip: string } {
  if (!slot) {
    return {
      text: cleanInlineText(fallbackText || slotKey),
      isMissing: false,
      tooltip: `${slotKey}（点击编辑参数或查看全链路溯源）`,
    };
  }
  const isMissing =
    slot.value === null ||
    slot.value === undefined ||
    String(slot.value).trim() === '' ||
    slot.status === 'missing' ||
    slot.status === 'waived';
  const unitRaw = String(slot.unit || '').trim();
  const unitLow = unitRaw.toLowerCase();
  const unit =
    !unitRaw ||
    unitRaw === '无' ||
    unitRaw === '-' ||
    unitRaw === '—' ||
    unitRaw === '–' ||
    unitRaw === '/' ||
    unitRaw === '无量纲' ||
    unitLow === 'none' ||
    unitLow === 'null' ||
    unitLow === 'n/a'
      ? ''
      : unitRaw;

  let text = '';
  if (isMissing) {
    text = `待补充(${slot.label || slotKey})`;
  } else {
    const effKey = String(slotKey || slot.slot_key || '').trim().toLowerCase();
    let rawVal: number | string = slot.value as any;
    if (unit === '%' && !effKey.endsWith('_pct')) {
      const numVal =
        typeof rawVal === 'number'
          ? rawVal
          : typeof rawVal === 'string' && /^-?\d+(?:\.\d+)?$/.test(rawVal.trim())
            ? Number(rawVal.trim())
            : NaN;
      if (Number.isFinite(numVal) && Math.abs(numVal) > 0 && Math.abs(numVal) < 1) {
        rawVal = Math.round(numVal * 10000) / 100;
      }
    }
    const valStr =
      typeof rawVal === 'number'
        ? Number.isInteger(rawVal)
          ? rawVal.toLocaleString('en-US')
          : Number(rawVal.toFixed(2)).toLocaleString('en-US')
        : String(rawVal);
    text = unit && !valStr.endsWith(unit) ? `${valStr} ${unit}` : valStr;
  }

  return {
    text,
    isMissing,
    tooltip: `${slot.label || slotKey} · 来源：${slot.source_file || '自动核算'}（点击编辑参数或查看全链路溯源）`,
  };
}

function formatSlotDisplay(slotKey: string, fallbackText: string, slotMap?: Record<string, SlotRecord>): string {
  const s = slotMap && slotMap[slotKey];
  return formatSlotDisplayValue(s, fallbackText, slotKey).text;
}

/* ==================== HTML -> PLATE AST DESERIALIZER ==================== */

interface MarkContext {
  bold?: boolean;
  italic?: boolean;
  underline?: boolean;
  strikethrough?: boolean;
  superscript?: boolean;
  subscript?: boolean;
  code?: boolean;
  color?: string;
  backgroundColor?: string;
  fontSize?: string;
  fontFamily?: string;
  comment?: boolean;
  commentId?: string;
}

function makeTextLeaf(text: string, marks: MarkContext): any {
  const leaf: any = { text: cleanInlineText(text) };
  if (marks.bold) leaf.bold = true;
  if (marks.italic) leaf.italic = true;
  if (marks.underline) leaf.underline = true;
  if (marks.strikethrough) leaf.strikethrough = true;
  if (marks.superscript) leaf.superscript = true;
  if (marks.subscript) leaf.subscript = true;
  if (marks.code) leaf.code = true;
  if (marks.color) leaf.color = marks.color;
  if (marks.backgroundColor) leaf.backgroundColor = marks.backgroundColor;
  if (marks.fontSize) leaf.fontSize = marks.fontSize;
  if (marks.fontFamily) leaf.fontFamily = marks.fontFamily;
  if (marks.comment || marks.commentId) {
    leaf.comment = true;
    if (marks.commentId) {
      leaf.commentId = marks.commentId;
      leaf[`comment_${marks.commentId}`] = true;
    }
  }
  return leaf;
}

function ensureInlineChildren(nodes: any[]): any[] {
  const out: any[] = [];
  for (const n of nodes) {
    if (!n) continue;
    if (typeof n.text === 'string') {
      out.push(n);
    } else if (
      n.type === NODE_TYPES.slot_chip ||
      n.type === NODE_TYPES.cite_pill ||
      n.type === NODE_TYPES.blank_inline ||
      n.type === NODE_TYPES.a ||
      n.type === NODE_TYPES.inline_equation ||
      n.type === NODE_TYPES.date ||
      n.type === NODE_TYPES.mention
    ) {
      out.push(n);
    } else if (Array.isArray(n.children)) {
      out.push(...ensureInlineChildren(n.children));
    }
  }
  if (!out.length) return [{ text: '' }];
  return out;
}

function parseStyleProps(el: Element): Record<string, string> {
  const out: Record<string, string> = {};
  const styleAttr = el.getAttribute('style') || '';
  for (const part of styleAttr.split(';')) {
    const idx = part.indexOf(':');
    if (idx <= 0) continue;
    const k = part.slice(0, idx).trim().toLowerCase();
    const v = part.slice(idx + 1).trim();
    if (k && v) out[k] = v;
  }
  return out;
}

function deserializeSingleInlineNode(child: Node, marks: MarkContext, out: any[]): void {
  if (child.nodeType === 3) {
    const txt = cleanInlineText(child.textContent || '');
    if (txt) out.push(makeTextLeaf(txt, marks));
    return;
  }
  if (child.nodeType !== 1) return;
  const el = child as Element;
  const tag = el.tagName.toLowerCase();

  if (el.getAttribute('data-editor-chrome') === '1' || DANGEROUS_TAGS.has(tag)) {
    return;
  }

  // 1. Custom Domain Void Nodes & Inline Comment Highlights
  if (tag === 'span') {
    const cls = el.className || '';
    const slotKey = el.getAttribute('data-slot-key') || el.getAttribute('data-slot') || '';
    if (cls.includes('slot-chip') || slotKey) {
      const rawLocked = el.getAttribute('data-locked');
      const slotLocked = el.hasAttribute('data-locked') && rawLocked !== 'false' && rawLocked !== '0';
      const node: any = {
        type: NODE_TYPES.slot_chip,
        slotKey: slotKey || cleanInlineText(el.textContent || ''),
        fallbackText: cleanInlineText(el.textContent || ''),
        children: [{ text: '' }],
      };
      if (slotLocked) node.slotLocked = true;
      out.push(node);
      return;
    }
    if (cls.includes('cite-pill') || el.hasAttribute('data-ref-id') || el.hasAttribute('data-ref-code')) {
      out.push({
        type: NODE_TYPES.cite_pill,
        refId: el.getAttribute('data-ref-id') || '',
        refCode: el.getAttribute('data-ref-code') || el.getAttribute('data-code') || '',
        clauseNo: el.getAttribute('data-clause-no') || el.getAttribute('data-clause') || '',
        label: cleanInlineText(el.textContent || ''),
        children: [{ text: '' }],
      });
      return;
    }
    if (cls.includes('blank-inline') || el.getAttribute('data-blank') === 'true') {
      out.push({
        type: NODE_TYPES.blank_inline,
        slotKey: el.getAttribute('data-missing-slot') || el.getAttribute('data-slot-key') || el.getAttribute('data-slot') || '',
        label: cleanInlineText(el.textContent || '待补充'),
        children: [{ text: '' }],
      });
      return;
    }
    if (cls.includes('plate-math') || el.hasAttribute('data-tex')) {
      out.push({
        type: NODE_TYPES.inline_equation,
        texExpression: el.getAttribute('data-tex') || cleanInlineText(el.textContent || ''),
        children: [{ text: '' }],
      });
      return;
    }
    if (cls.includes('plate-date') || el.hasAttribute('data-date')) {
      out.push({
        type: NODE_TYPES.date,
        date: el.getAttribute('data-date') || cleanInlineText(el.textContent || ''),
        children: [{ text: '' }],
      });
      return;
    }
    if (cls.includes('plate-mention') || el.hasAttribute('data-mention')) {
      out.push({
        type: NODE_TYPES.mention,
        value: el.getAttribute('data-mention') || cleanInlineText(el.textContent || '').replace(/^@/, ''),
        children: [{ text: '' }],
      });
      return;
    }
    if (cls.includes('plate-comment-leaf') || el.hasAttribute('data-comment-id')) {
      const nextMarks: MarkContext = {
        ...marks,
        comment: true,
        commentId: el.getAttribute('data-comment-id') || marks.commentId || '',
      };
      out.push(...deserializeInlineNodes(el, nextMarks));
      return;
    }
  }

  if (tag === 'br') {
    out.push(makeTextLeaf('\n', marks));
    return;
  }

  if (tag === 'a') {
    const safeUrl = sanitizeLinkUrl(el.getAttribute('href') || '');
    const children = ensureInlineChildren(deserializeInlineNodes(el, marks));
    if (!safeUrl) {
      // Unwrap unsafe/javascript: links cleanly to plain inline children
      out.push(...children);
      return;
    }
    out.push({
      type: NODE_TYPES.a,
      url: safeUrl,
      children,
    });
    return;
  }

  // Strip raw inline <img> safely if unsafe src (or skip inline img)
  if (tag === 'img' || tag === 'input') {
    return;
  }

  const nextMarks: MarkContext = { ...marks };
  if (tag === 'strong' || tag === 'b') nextMarks.bold = true;
  if (tag === 'em' || tag === 'i') nextMarks.italic = true;
  if (tag === 'u') nextMarks.underline = true;
  if (tag === 's' || tag === 'del' || tag === 'strike') nextMarks.strikethrough = true;
  if (tag === 'sup') nextMarks.superscript = true;
  if (tag === 'sub') nextMarks.subscript = true;
  if (tag === 'code') nextMarks.code = true;
  if (tag === 'mark') nextMarks.backgroundColor = '#FEF08A';

  const st = parseStyleProps(el);
  const safeColor = sanitizeCssColor(st.color);
  const safeBg = sanitizeCssColor(st['background-color']);
  const safeFs = sanitizeCssFontSize(st['font-size']);
  const safeFf = sanitizeCssFontFamily(st['font-family']);
  if (safeColor) nextMarks.color = safeColor;
  if (safeBg) nextMarks.backgroundColor = safeBg;
  if (safeFs) nextMarks.fontSize = safeFs;
  if (safeFf) nextMarks.fontFamily = safeFf;
  if (st['font-weight'] === 'bold' || Number(st['font-weight']) >= 600) nextMarks.bold = true;
  if (st['font-style'] === 'italic') nextMarks.italic = true;
  if ((st['text-decoration'] || '').includes('underline')) nextMarks.underline = true;
  if ((st['text-decoration'] || '').includes('line-through')) nextMarks.strikethrough = true;

  out.push(...deserializeInlineNodes(el, nextMarks));
}

function deserializeInlineNodes(parent: Node, marks: MarkContext): any[] {
  const out: any[] = [];
  parent.childNodes.forEach((child) => {
    deserializeSingleInlineNode(child, marks, out);
  });
  return out;
}

function attachBlockStyleProps(node: any, el: Element): any {
  const st = parseStyleProps(el);
  if (st['text-align'] && ['left', 'center', 'right', 'justify'].includes(st['text-align'])) {
    if (st['text-align'] !== 'left') node.align = st['text-align'];
  }
  const safeLh = sanitizeCssLineHeight(st['line-height']);
  if (safeLh) {
    node.lineHeight = safeLh;
  }
  return node;
}

function deserializeTable(tblEl: Element): any {
  const rows: any[] = [];
  const rawClass = (tblEl.getAttribute('class') || '').trim();
  const tableClass = rawClass.includes('scheme-compare-table') ? 'scheme-compare-table' : '';

  const trList: Element[] = [];
  const collectTrs = (container: Element) => {
    Array.from(container.children).forEach((ch) => {
      const t = ch.tagName.toLowerCase();
      if (t === 'tr') trList.push(ch);
      else if (t === 'thead' || t === 'tbody' || t === 'tfoot') collectTrs(ch);
    });
  };
  collectTrs(tblEl);

  for (const trEl of trList) {
    const cells: any[] = [];
    Array.from(trEl.children).forEach((cellEl) => {
      const ct = cellEl.tagName.toLowerCase();
      if (ct !== 'td' && ct !== 'th') return;
      const isHeader = ct === 'th' || Boolean(cellEl.closest('thead'));
      const colSpan = parseInt(cellEl.getAttribute('colspan') || '1', 10);
      const rowSpan = parseInt(cellEl.getAttribute('rowspan') || '1', 10);

      const blockChildren = deserializeContainerChildren(cellEl);
      const cellNode: any = {
        type: isHeader ? NODE_TYPES.th : NODE_TYPES.td,
        children: blockChildren.length ? blockChildren : [{ type: NODE_TYPES.p, children: [{ text: '' }] }],
      };
      if (Number.isFinite(colSpan) && colSpan > 1) cellNode.colSpan = colSpan;
      if (Number.isFinite(rowSpan) && rowSpan > 1) cellNode.rowSpan = rowSpan;
      cells.push(cellNode);
    });
    if (cells.length) {
      rows.push({ type: NODE_TYPES.tr, children: cells });
    }
  }

  if (!rows.length) {
    rows.push({
      type: NODE_TYPES.tr,
      children: [{ type: NODE_TYPES.td, children: [{ type: NODE_TYPES.p, children: [{ text: '' }] }] }],
    });
  }

  const node: any = { type: NODE_TYPES.table, children: rows };
  if (tableClass) node.tableClass = tableClass;
  return node;
}

function isTodoListElement(listEl: Element): boolean {
  if (listEl.classList.contains('plate-todo-list')) return true;
  const lis = Array.from(listEl.children).filter((c) => c.tagName.toLowerCase() === 'li');
  if (!lis.length) return false;
  return lis.some(
    (li) =>
      li.hasAttribute('data-checked') ||
      Boolean(li.querySelector(':scope > input[type="checkbox"]'))
  );
}

function deserializeTodoList(listEl: Element): any {
  const items: any[] = [];
  Array.from(listEl.children).forEach((liEl) => {
    if (liEl.tagName.toLowerCase() !== 'li') return;
    const cb = liEl.querySelector(':scope > input[type="checkbox"]') as HTMLInputElement | null;
    const attrChecked = liEl.getAttribute('data-checked');
    const checked =
      attrChecked === 'true' ||
      (attrChecked === null && Boolean(cb && (cb.checked || cb.hasAttribute('checked'))));

    const inlineParts: any[] = [];
    liEl.childNodes.forEach((ch) => {
      if (ch.nodeType === 1 && (ch as Element).tagName.toLowerCase() === 'input') {
        return;
      }
      if (ch.nodeType === 1 && (ch as Element).tagName.toLowerCase() === 'p') {
        inlineParts.push(...deserializeInlineNodes(ch, {}));
        return;
      }
      deserializeSingleInlineNode(ch, {}, inlineParts);
    });

    items.push({
      type: NODE_TYPES.todo_item,
      checked,
      children: ensureInlineChildren(inlineParts),
    });
  });

  if (!items.length) {
    items.push({ type: NODE_TYPES.todo_item, checked: false, children: [{ text: '' }] });
  }
  return {
    type: NODE_TYPES.todo_list,
    children: items,
  };
}

function deserializeList(listEl: Element, ordered: boolean): any {
  if (!ordered && isTodoListElement(listEl)) {
    return deserializeTodoList(listEl);
  }
  const items: any[] = [];
  Array.from(listEl.children).forEach((liEl) => {
    if (liEl.tagName.toLowerCase() !== 'li') return;
    const inlineParts: any[] = [];
    const nestedLists: any[] = [];
    liEl.childNodes.forEach((ch) => {
      if (ch.nodeType === 1) {
        const t = (ch as Element).tagName.toLowerCase();
        if (t === 'ul' || t === 'ol') {
          nestedLists.push(deserializeList(ch as Element, t === 'ol'));
          return;
        }
        if (t === 'p') {
          inlineParts.push(...deserializeInlineNodes(ch, {}));
          return;
        }
      }
      if (ch.nodeType === 3) {
        const txt = cleanInlineText(ch.textContent || '');
        if (txt.trim() || inlineParts.length) inlineParts.push(makeTextLeaf(txt, {}));
      } else if (ch.nodeType === 1) {
        deserializeSingleInlineNode(ch, {}, inlineParts);
      }
    });
    const lic = {
      type: NODE_TYPES.lic,
      children: ensureInlineChildren(inlineParts),
    };
    items.push({
      type: NODE_TYPES.li,
      children: [lic, ...nestedLists],
    });
  });

  if (!items.length) {
    items.push({ type: NODE_TYPES.li, children: [{ type: NODE_TYPES.lic, children: [{ text: '' }] }] });
  }
  return {
    type: ordered ? NODE_TYPES.ol : NODE_TYPES.ul,
    children: items,
  };
}

function deserializeContainerChildren(container: Element): any[] {
  const blocks: any[] = [];
  let pendingInlines: any[] = [];

  const flushInlines = () => {
    const meaningful = pendingInlines.filter((x) => {
      if (typeof x.text === 'string') return x.text.trim().length > 0;
      return true;
    });
    if (meaningful.length) {
      blocks.push({ type: NODE_TYPES.p, children: ensureInlineChildren(pendingInlines) });
    }
    pendingInlines = [];
  };

  container.childNodes.forEach((child) => {
    if (child.nodeType === 3) {
      const txt = cleanInlineText(child.textContent || '');
      if (txt.trim()) pendingInlines.push(makeTextLeaf(txt, {}));
      return;
    }
    if (child.nodeType !== 1) return;
    const el = child as Element;
    const tag = el.tagName.toLowerCase();

    if (el.getAttribute('data-editor-chrome') === '1' || DANGEROUS_TAGS.has(tag)) {
      return;
    }

    // Unwrap legacy inline-table wrapper transparently
    if (el.getAttribute('data-editor-table-wrap') === '1' || el.classList.contains('inline-table-wrap')) {
      flushInlines();
      blocks.push(...deserializeContainerChildren(el));
      return;
    }

    // Inline element directly inside container -> accumulate into paragraph (ZERO live DOM createElement!)
    if (['span', 'strong', 'b', 'em', 'i', 'u', 's', 'del', 'sup', 'sub', 'code', 'a', 'br', 'mark'].includes(tag)) {
      deserializeSingleInlineNode(el, {}, pendingInlines);
      return;
    }

    flushInlines();

    if (tag === 'p') {
      const node = attachBlockStyleProps(
        { type: NODE_TYPES.p, children: ensureInlineChildren(deserializeInlineNodes(el, {})) },
        el
      );
      blocks.push(node);
      return;
    }

    if (tag === 'h1' || tag === 'h2') {
      blocks.push(
        attachBlockStyleProps(
          { type: NODE_TYPES.h2, children: ensureInlineChildren(deserializeInlineNodes(el, {})) },
          el
        )
      );
      return;
    }
    if (tag === 'h3') {
      blocks.push(
        attachBlockStyleProps(
          { type: NODE_TYPES.h3, children: ensureInlineChildren(deserializeInlineNodes(el, {})) },
          el
        )
      );
      return;
    }
    if (tag === 'h4' || tag === 'h5' || tag === 'h6') {
      blocks.push(
        attachBlockStyleProps(
          { type: NODE_TYPES.h4, children: ensureInlineChildren(deserializeInlineNodes(el, {})) },
          el
        )
      );
      return;
    }

    if (tag === 'blockquote') {
      const inner = deserializeInlineNodes(el, {});
      blocks.push({
        type: NODE_TYPES.blockquote,
        children: ensureInlineChildren(inner),
      });
      return;
    }

    if (tag === 'ul' || tag === 'ol') {
      blocks.push(deserializeList(el, tag === 'ol'));
      return;
    }

    if (tag === 'table') {
      blocks.push(deserializeTable(el));
      return;
    }

    if (tag === 'hr') {
      blocks.push({ type: NODE_TYPES.hr, children: [{ text: '' }] });
      return;
    }

    if (tag === 'pre') {
      const text = stripZeroWidth(el.textContent || '');
      const lines = text.split('\n').map((ln) => ({
        type: NODE_TYPES.code_line,
        children: [{ text: ln }],
      }));
      blocks.push({
        type: NODE_TYPES.code_block,
        lang: el.getAttribute('data-lang') || 'text',
        children: lines.length ? lines : [{ type: NODE_TYPES.code_line, children: [{ text: '' }] }],
      });
      return;
    }

    if (tag === 'details') {
      const sumEl = el.querySelector(':scope > summary');
      const sumChildren = sumEl ? ensureInlineChildren(deserializeInlineNodes(sumEl, {})) : [{ text: '折叠详情' }];
      const bodyClone = el.cloneNode(true) as Element;
      const sumClone = bodyClone.querySelector(':scope > summary');
      if (sumClone) sumClone.remove();
      const bodyBlocks = deserializeContainerChildren(bodyClone);
      const summaryNode = {
        type: NODE_TYPES.toggle_summary,
        children: sumChildren,
      };
      blocks.push({
        type: NODE_TYPES.toggle,
        open: el.hasAttribute('open'),
        children: [summaryNode, ...bodyBlocks],
      });
      return;
    }

    if (tag === 'figure' || tag === 'img') {
      const imgEl = tag === 'img' ? el : el.querySelector('img');
      if (imgEl) {
        const safeSrc = sanitizeImageUrl(imgEl.getAttribute('src') || '');
        if (!safeSrc) return; // Strictly drop unsafe img src (XSS / javascript: / data:text/html)
        const capEl = tag === 'figure' ? el.querySelector('figcaption') : null;
        const capTxt = cleanInlineText((capEl && capEl.textContent) || imgEl.getAttribute('alt') || '');
        const assetId = (tag === 'figure' ? el.getAttribute('data-asset-id') : '') || '';
        const figNo = (tag === 'figure' ? el.getAttribute('data-fig-no') : '') || '';
        blocks.push({
          type: NODE_TYPES.img,
          url: safeSrc,
          assetId: assetId || undefined,
          figNo: figNo || undefined,
          caption: capTxt ? [{ text: capTxt }] : undefined,
          children: [{ text: '' }],
        });
        return;
      }
    }

    if (tag === 'div') {
      const cls = el.className || '';
      if (cls.includes('blank-block') || el.hasAttribute('data-blank-type')) {
        const blankType = el.getAttribute('data-blank-type') || '';
        const slotKey = el.getAttribute('data-slot-key') || el.getAttribute('data-slot') || el.getAttribute('data-missing-slot') || '';
        const innerBlocks = deserializeContainerChildren(el);
        blocks.push({
          type: NODE_TYPES.blank_block,
          blankType,
          slotKey,
          children: innerBlocks.length ? innerBlocks : [{ type: NODE_TYPES.p, children: [{ text: '' }] }],
        });
        return;
      }
      if (cls.includes('plate-callout') || el.hasAttribute('data-plate-callout')) {
        const inner = deserializeInlineNodes(el, {});
        blocks.push({
          type: NODE_TYPES.callout,
          icon: el.getAttribute('data-icon') || 'info',
          children: ensureInlineChildren(inner),
        });
        return;
      }
      if (cls.includes('table-conflict-banner') || cls.includes('verbatim-gap-note')) {
        const iconKind = cls.includes('table-conflict-banner') ? 'conflict' : 'gap';
        const parts: string[] = [];
        const walkCalloutText = (node: Element) => {
          const kids = Array.from(node.childNodes);
          for (const kn of kids) {
            if (kn.nodeType === Node.TEXT_NODE) {
              const t = (kn.textContent || '').replace(/\s+/g, ' ').trim();
              if (t) parts.push(t);
            } else if (kn.nodeType === Node.ELEMENT_NODE) {
              const ke = kn as Element;
              const kt = ke.tagName.toLowerCase();
              if (kt === 'li') {
                const liTxt = (ke.textContent || '').replace(/\s+/g, ' ').trim();
                if (liTxt) parts.push(`• ${liTxt}`);
              } else if (['p', 'div', 'h4', 'h5', 'strong'].includes(kt) && !ke.querySelector('li,p,div')) {
                const bt = (ke.textContent || '').replace(/\s+/g, ' ').trim();
                if (bt) parts.push(bt);
              } else {
                walkCalloutText(ke);
              }
            }
          }
        };
        walkCalloutText(el);
        const textOut = parts.join(' ｜ ') || cleanInlineText(el.textContent || '');
        blocks.push({
          type: NODE_TYPES.callout,
          icon: iconKind,
          children: ensureInlineChildren(textOut ? [{ text: textOut }] : []),
        });
        return;
      }
      if (cls.includes('plate-equation') || el.hasAttribute('data-tex')) {
        blocks.push({
          type: NODE_TYPES.equation,
          texExpression: el.getAttribute('data-tex') || cleanInlineText(el.textContent || ''),
          children: [{ text: '' }],
        });
        return;
      }
      if (cls.includes('plate-columns')) {
        const colEls = Array.from(el.children).filter((c) => c.classList.contains('plate-column'));
        if (colEls.length >= 2) {
          const width = `${Math.floor(100 / colEls.length)}%`;
          blocks.push({
            type: NODE_TYPES.column_group,
            children: colEls.map((c) => {
              const cBlocks = deserializeContainerChildren(c);
              return {
                type: NODE_TYPES.column,
                width,
                children: cBlocks.length ? cBlocks : [{ type: NODE_TYPES.p, children: [{ text: '' }] }],
              };
            }),
          });
          return;
        }
      }
      // Generic div: unwrap children
      const sub = deserializeContainerChildren(el);
      blocks.push(...sub);
      return;
    }

    // Fallback: treat unknown block tag as paragraph
    blocks.push({
      type: NODE_TYPES.p,
      children: ensureInlineChildren(deserializeInlineNodes(el, {})),
    });
  });

  flushInlines();
  return blocks;
}

export function deserializeHtmlToPlate(html: string): any[] {
  const raw = String(html || '').trim();
  const ensureIds = (list: any[]) =>
    list.map((n, idx) => (n && typeof n === 'object' && !n.id ? { ...n, id: `pn_${idx}_${Math.random().toString(36).slice(2, 7)}` } : n));
  if (!raw) {
    return ensureIds([{ type: NODE_TYPES.p, children: [{ text: '' }] }]);
  }
  const holder = parseHtmlInert(raw);
  if (!holder) {
    return ensureIds([{ type: NODE_TYPES.p, children: [{ text: cleanInlineText(raw) }] }]);
  }
  const nodes = deserializeContainerChildren(holder);
  if (!nodes.length) {
    return ensureIds([{ type: NODE_TYPES.p, children: [{ text: '' }] }]);
  }
  return ensureIds(nodes);
}

/* ==================== PLATE AST -> CANONICAL HTML SERIALIZER ==================== */

function serializeLeaf(leaf: any): string {
  // Skip deleted Track Changes suggestion text on finalized HTML output
  const isSugDel = Boolean(
    leaf.suggestionDeletion ||
      Object.keys(leaf || {}).some((k) => k.startsWith('suggestion_') && leaf[k]?.type === 'remove')
  );
  if (isSugDel) return '';
  const txt = cleanInlineText(String(leaf.text || ''));
  if (!txt) return '';
  let html = escHtml(txt).replace(/\n/g, '<br />');

  if (leaf.code) html = `<code>${html}</code>`;
  if (leaf.superscript) html = `<sup>${html}</sup>`;
  if (leaf.subscript) html = `<sub>${html}</sub>`;
  if (leaf.strikethrough) html = `<s>${html}</s>`;
  if (leaf.underline) html = `<u>${html}</u>`;
  if (leaf.italic) html = `<em>${html}</em>`;
  if (leaf.bold) html = `<strong>${html}</strong>`;

  const styles: string[] = [];
  const safeColor = sanitizeCssColor(leaf.color);
  const safeBg = sanitizeCssColor(leaf.backgroundColor);
  const safeFs = sanitizeCssFontSize(leaf.fontSize);
  const safeFf = sanitizeCssFontFamily(leaf.fontFamily);
  if (safeColor) styles.push(`color:${safeColor}`);
  if (safeBg) styles.push(`background-color:${safeBg}`);
  if (safeFs) styles.push(`font-size:${safeFs}`);
  if (safeFf) styles.push(`font-family:${safeFf}`);
  if (styles.length) {
    html = `<span style="${escAttr(styles.join(';'))}">${html}</span>`;
  }

  // Preserve inline comment highlight spans across reload (DEEP-V03)
  const commentKey = Object.keys(leaf || {}).find((k) => k.startsWith('comment_'));
  const discId = commentKey ? commentKey.replace(/^comment_/, '') : String(leaf?.commentId || '');
  if (leaf.comment || discId) {
    const idAttr = discId ? ` data-comment-id="${escAttr(discId)}"` : '';
    html = `<span class="plate-comment-leaf"${idAttr}>${html}</span>`;
  }
  return html;
}

function blockStyleAttr(node: any): string {
  const styles: string[] = [];
  if (node.align && ['center', 'right', 'justify'].includes(node.align)) {
    styles.push(`text-align:${node.align}`);
  }
  const safeLh = sanitizeCssLineHeight(node.lineHeight);
  if (safeLh && safeLh !== 'normal') {
    styles.push(`line-height:${safeLh}`);
  }
  return styles.length ? ` style="${escAttr(styles.join(';'))}"` : '';
}

function serializeChildren(
  children: any[],
  slotMap: Record<string, SlotRecord> | undefined,
  meta: { slotKeys: Set<string>; refIds: Set<string> }
): string {
  return (children || []).map((ch) => serializeNode(ch, slotMap, meta)).join('');
}

function serializeTable(
  node: any,
  slotMap: Record<string, SlotRecord> | undefined,
  meta: { slotKeys: Set<string>; refIds: Set<string> }
): string {
  const rows = Array.isArray(node.children) ? node.children : [];
  const headRows: string[] = [];
  const bodyRows: string[] = [];

  rows.forEach((tr: any, rowIdx: number) => {
    const cells = Array.isArray(tr.children) ? tr.children : [];
    const allTh = cells.length > 0 && cells.every((c: any) => c.type === NODE_TYPES.th);
    const cellsHtml = cells
      .map((cell: any) => {
        const tag = cell.type === NODE_TYPES.th ? 'th' : 'td';
        const attrs: string[] = [];
        const cs = Number(cell.colSpan || 1);
        const rs = Number(cell.rowSpan || 1);
        if (cs >= 2) attrs.push(`colspan="${cs}"`);
        if (rs >= 2) attrs.push(`rowspan="${rs}"`);

        const cChildren = Array.isArray(cell.children) ? cell.children : [];
        let inner = '';
        if (cChildren.length === 1 && cChildren[0]?.type === NODE_TYPES.p) {
          inner = serializeChildren(cChildren[0].children, slotMap, meta);
        } else {
          inner = serializeChildren(cChildren, slotMap, meta);
        }
        return `<${tag}${attrs.length ? ' ' + attrs.join(' ') : ''}>${inner}</${tag}>`;
      })
      .join('');

    const trHtml = `<tr>${cellsHtml}</tr>`;
    if (allTh && bodyRows.length === 0 && rowIdx === 0) {
      headRows.push(trHtml);
    } else {
      bodyRows.push(trHtml);
    }
  });

  const clsAttr = node.tableClass ? ` class="${escAttr(node.tableClass)}"` : '';
  const thead = headRows.length ? `<thead>${headRows.join('')}</thead>` : '';
  const tbody = bodyRows.length ? `<tbody>${bodyRows.join('')}</tbody>` : '';
  return `<table${clsAttr}>${thead}${tbody}</table>`;
}

function serializeNode(
  node: any,
  slotMap: Record<string, SlotRecord> | undefined,
  meta: { slotKeys: Set<string>; refIds: Set<string> }
): string {
  if (!node) return '';
  if (typeof node.text === 'string') {
    return serializeLeaf(node);
  }

  switch (node.type) {
    case NODE_TYPES.slot_chip: {
      const sk = String(node.slotKey || '').trim();
      if (sk) meta.slotKeys.add(sk);
      const disp = formatSlotDisplay(sk, String(node.fallbackText || sk), slotMap);
      const lockAttr = node.slotLocked ? ' data-locked="true"' : '';
      return `<span class="slot-chip" data-slot-key="${escAttr(sk)}"${lockAttr}>${escHtml(disp)}</span>`;
    }

    case NODE_TYPES.cite_pill: {
      const refId = String(node.refId || '').trim();
      const refCode = String(node.refCode || '').trim();
      const clauseNo = String(node.clauseNo || '').trim();
      const label = cleanInlineText(String(node.label || refCode || refId || '规范依据'));
      if (refId) meta.refIds.add(refId);
      const attrs = ['class="cite-pill"'];
      if (refId) attrs.push(`data-ref-id="${escAttr(refId)}"`);
      if (refCode) attrs.push(`data-ref-code="${escAttr(refCode)}"`);
      if (clauseNo) attrs.push(`data-clause-no="${escAttr(clauseNo)}"`);
      return `<span ${attrs.join(' ')}>${escHtml(label)}</span>`;
    }

    case NODE_TYPES.blank_inline: {
      const sk = String(node.slotKey || '').trim();
      const label = cleanInlineText(String(node.label || '待补充'));
      const attrs = ['class="blank-inline"', 'data-blank="true"'];
      if (sk) attrs.push(`data-missing-slot="${escAttr(sk)}"`);
      return `<span ${attrs.join(' ')}>${escHtml(label)}</span>`;
    }

    case NODE_TYPES.blank_block: {
      const attrs = ['class="blank-block"'];
      const bt = String(node.blankType || '').trim();
      const sk = String(node.slotKey || '').trim();
      if (bt) attrs.push(`data-blank-type="${escAttr(bt)}"`);
      if (sk) {
        attrs.push(`data-slot-key="${escAttr(sk)}"`);
        meta.slotKeys.add(sk);
      }
      return `<div ${attrs.join(' ')}>${serializeChildren(node.children, slotMap, meta)}</div>`;
    }

    case NODE_TYPES.inline_equation: {
      const tex = cleanInlineText(String(node.texExpression || ''));
      return `<span class="plate-math" data-tex="${escAttr(tex)}">${escHtml(tex)}</span>`;
    }

    case NODE_TYPES.equation: {
      const tex = cleanInlineText(String(node.texExpression || ''));
      return `<div class="plate-equation" data-tex="${escAttr(tex)}">${escHtml(tex)}</div>`;
    }

    case NODE_TYPES.date: {
      const d = cleanInlineText(String(node.date || ''));
      return `<span class="plate-date" data-date="${escAttr(d)}">${escHtml(d)}</span>`;
    }

    case NODE_TYPES.mention: {
      const v = cleanInlineText(String(node.value || ''));
      return `<span class="plate-mention" data-mention="${escAttr(v)}">@${escHtml(v)}</span>`;
    }

    case NODE_TYPES.a: {
      const safeUrl = sanitizeLinkUrl(node.url);
      const inner = serializeChildren(node.children, slotMap, meta);
      if (!safeUrl) return inner;
      return `<a href="${escAttr(safeUrl)}" target="_blank" rel="noopener">${inner}</a>`;
    }

    case NODE_TYPES.p: {
      const inner = serializeChildren(node.children, slotMap, meta);
      return `<p${blockStyleAttr(node)}>${inner}</p>`;
    }

    case NODE_TYPES.h2:
      return `<h2${blockStyleAttr(node)}>${serializeChildren(node.children, slotMap, meta)}</h2>`;
    case NODE_TYPES.h3:
      return `<h3${blockStyleAttr(node)}>${serializeChildren(node.children, slotMap, meta)}</h3>`;
    case NODE_TYPES.h4:
      return `<h4${blockStyleAttr(node)}>${serializeChildren(node.children, slotMap, meta)}</h4>`;

    case NODE_TYPES.blockquote:
      return `<blockquote><p>${serializeChildren(node.children, slotMap, meta)}</p></blockquote>`;

    case NODE_TYPES.callout: {
      const icon = String(node.icon || 'info');
      return `<div class="plate-callout" data-plate-callout="true" data-icon="${escAttr(icon)}"><p>${serializeChildren(node.children, slotMap, meta)}</p></div>`;
    }

    case NODE_TYPES.toggle: {
      const kids = Array.isArray(node.children) ? node.children : [];
      const firstIsSummary = kids.length > 0 && kids[0]?.type === NODE_TYPES.toggle_summary;
      const summaryHtml = firstIsSummary
        ? serializeChildren(kids[0].children, slotMap, meta)
        : serializeChildren(kids, slotMap, meta);
      const bodyHtml = firstIsSummary ? serializeChildren(kids.slice(1), slotMap, meta) : '';
      return `<details class="plate-toggle"${node.open ? ' open' : ''}><summary>${summaryHtml}</summary>${bodyHtml}</details>`;
    }

    case NODE_TYPES.toggle_summary:
      return serializeChildren(node.children, slotMap, meta);

    case NODE_TYPES.code_block: {
      const lang = String(node.lang || 'text');
      const code = (node.children || [])
        .map((ln: any) => (ln.children || []).map((t: any) => cleanInlineText(String(t.text || ''))).join(''))
        .join('\n');
      return `<pre data-lang="${escAttr(lang)}"><code>${escHtml(code)}</code></pre>`;
    }

    case NODE_TYPES.ul:
      return `<ul>${serializeChildren(node.children, slotMap, meta)}</ul>`;
    case NODE_TYPES.ol:
      return `<ol>${serializeChildren(node.children, slotMap, meta)}</ol>`;
    case NODE_TYPES.li:
      return `<li>${serializeChildren(node.children, slotMap, meta)}</li>`;
    case NODE_TYPES.lic:
      return serializeChildren(node.children, slotMap, meta);

    case NODE_TYPES.todo_list:
      return `<ul class="plate-todo-list">${serializeChildren(node.children, slotMap, meta)}</ul>`;
    case NODE_TYPES.todo_item:
    case 'action_item': {
      const checked = Boolean(node.checked);
      const inner = serializeChildren(node.children, slotMap, meta);
      return `<li data-checked="${checked ? 'true' : 'false'}"><input type="checkbox"${checked ? ' checked' : ''} /><span>${inner}</span></li>`;
    }

    case NODE_TYPES.table:
      return serializeTable(node, slotMap, meta);

    case NODE_TYPES.column_group: {
      const cols = (node.children || [])
        .map((col: any) => `<div class="plate-column">${serializeChildren(col.children, slotMap, meta)}</div>`)
        .join('');
      return `<div class="plate-columns">${cols}</div>`;
    }

    case NODE_TYPES.img: {
      const safeUrl = sanitizeImageUrl(node.url);
      if (!safeUrl) return '';
      const cap = Array.isArray(node.caption)
        ? node.caption.map((x: any) => cleanInlineText(String(x.text || ''))).join('')
        : '';
      const aidAttr = node.assetId ? ` data-asset-id="${escAttr(String(node.assetId))}"` : '';
      const figNoAttr = node.figNo ? ` data-fig-no="${escAttr(String(node.figNo))}"` : '';
      return cap
        ? `<figure class="report-figure plate-figure"${aidAttr}${figNoAttr}><img src="${escAttr(safeUrl)}" alt="${escAttr(cap)}" /><figcaption>${escHtml(cap)}</figcaption></figure>`
        : `<figure class="report-figure plate-figure"${aidAttr}${figNoAttr}><img src="${escAttr(safeUrl)}" alt="" /></figure>`;
    }

    case NODE_TYPES.hr:
      return '<hr />';

    case NODE_TYPES.toc:
      return '';

    default:
      if (Array.isArray(node.children)) {
        return `<p>${serializeChildren(node.children, slotMap, meta)}</p>`;
      }
      return '';
  }
}

export function serializePlateToHtml(
  nodes: any[],
  slotMap?: Record<string, SlotRecord>
): { html: string; slotKeys: string[]; refIds: string[] } {
  const meta = { slotKeys: new Set<string>(), refIds: new Set<string>() };
  const html = (nodes || [])
    .map((n) => serializeNode(n, slotMap, meta))
    .filter((s) => s !== '')
    .join('')
    .trim();
  return {
    html,
    slotKeys: Array.from(meta.slotKeys),
    refIds: Array.from(meta.refIds),
  };
}
