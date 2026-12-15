/**
 * Lossless HTML <-> Plate v53 Slate AST Codec
 * Strictly enforces backend contract (#261 & #265):
 *  - Flat <span class="slot-chip" data-slot-key="...">text</span> (NO nested spans!)
 *  - Flat <span class="cite-pill" data-ref-id="..." ...>text</span>
 *  - Flat <span class="blank-inline" data-blank="true" ...>text</span>
 *  - True semantic <ul>/<ol>/<li> (classic lists)
 *  - Tables preserving class="scheme-compare-table", thead/tbody, colspan/rowspan (>= 2)
 *  - Callout, Toggle (<details>/<summary>), Math (plate-math / plate-equation), Code, Blockquote, Marks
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
  code_block: 'code_block',
  code_line: 'code_line',
  ul: 'ul',
  ol: 'ol',
  li: 'li',
  lic: 'lic',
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
  // 3 custom feasibility domain inline-void nodes
  slot_chip: 'slot_chip',
  cite_pill: 'cite_pill',
  blank_inline: 'blank_inline',
} as const;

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

function formatSlotDisplay(slotKey: string, fallbackText: string, slotMap?: Record<string, SlotRecord>): string {
  const s = slotMap && slotMap[slotKey];
  if (!s) return cleanInlineText(fallbackText || slotKey);
  const isMissing = s.value === null || s.value === undefined || s.value === '' || s.status === 'missing';
  if (isMissing) return `待补充(${s.label || slotKey})`;
  const unit = String(s.unit || '').trim();
  const cleanUnit = (!unit || unit === '无' || unit === '-' || unit === '—') ? '' : unit;
  const valStr = typeof s.value === 'number'
    ? (Number.isInteger(s.value) ? s.value.toLocaleString('en-US') : Number(s.value.toFixed(2)).toLocaleString('en-US'))
    : String(s.value);
  return cleanUnit ? `${valStr} ${cleanUnit}` : valStr;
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

function deserializeInlineNodes(parent: Node, marks: MarkContext): any[] {
  const out: any[] = [];
  parent.childNodes.forEach((child) => {
    if (child.nodeType === 3) {
      const txt = cleanInlineText(child.textContent || '');
      if (txt) out.push(makeTextLeaf(txt, marks));
      return;
    }
    if (child.nodeType !== 1) return;
    const el = child as Element;
    const tag = el.tagName.toLowerCase();

    if (el.getAttribute('data-editor-chrome') === '1' || tag === 'script' || tag === 'style') {
      return;
    }

    // 1. Custom Domain Void Nodes
    if (tag === 'span') {
      const cls = el.className || '';
      const slotKey = el.getAttribute('data-slot-key') || '';
      if (cls.includes('slot-chip') || slotKey) {
        out.push({
          type: NODE_TYPES.slot_chip,
          slotKey: slotKey || cleanInlineText(el.textContent || ''),
          fallbackText: cleanInlineText(el.textContent || ''),
          children: [{ text: '' }],
        });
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
          slotKey: el.getAttribute('data-missing-slot') || el.getAttribute('data-slot-key') || '',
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
    }

    if (tag === 'br') {
      out.push(makeTextLeaf('\n', marks));
      return;
    }

    if (tag === 'a') {
      const href = el.getAttribute('href') || '';
      const children = ensureInlineChildren(deserializeInlineNodes(el, marks));
      out.push({
        type: NODE_TYPES.a,
        url: href,
        children,
      });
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
    if (st.color) nextMarks.color = st.color;
    if (st['background-color']) nextMarks.backgroundColor = st['background-color'];
    if (st['font-size']) nextMarks.fontSize = st['font-size'];
    if (st['font-family']) nextMarks.fontFamily = st['font-family'];
    if (st['font-weight'] === 'bold' || Number(st['font-weight']) >= 600) nextMarks.bold = true;
    if (st['font-style'] === 'italic') nextMarks.italic = true;
    if ((st['text-decoration'] || '').includes('underline')) nextMarks.underline = true;
    if ((st['text-decoration'] || '').includes('line-through')) nextMarks.strikethrough = true;

    out.push(...deserializeInlineNodes(el, nextMarks));
  });
  return out;
}

function attachBlockStyleProps(node: any, el: Element): any {
  const st = parseStyleProps(el);
  if (st['text-align'] && ['left', 'center', 'right', 'justify'].includes(st['text-align'])) {
    if (st['text-align'] !== 'left') node.align = st['text-align'];
  }
  if (st['line-height']) {
    node.lineHeight = st['line-height'];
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

      // Parse cell block children or inline children wrapped in <p>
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

function deserializeList(listEl: Element, ordered: boolean): any {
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
        const tmp = document.createElement('span');
        tmp.appendChild(ch.cloneNode(true));
        inlineParts.push(...deserializeInlineNodes(tmp, {}));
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

    if (el.getAttribute('data-editor-chrome') === '1' || tag === 'script' || tag === 'style') {
      return;
    }

    // Unwrap legacy inline-table wrapper transparently
    if (el.getAttribute('data-editor-table-wrap') === '1' || el.classList.contains('inline-table-wrap')) {
      flushInlines();
      blocks.push(...deserializeContainerChildren(el));
      return;
    }

    // Inline element directly inside container -> accumulate into paragraph
    if (['span', 'strong', 'b', 'em', 'i', 'u', 's', 'del', 'sup', 'sub', 'code', 'a', 'br', 'mark'].includes(tag)) {
      const tmp = document.createElement('div');
      tmp.appendChild(el.cloneNode(true));
      pendingInlines.push(...deserializeInlineNodes(tmp, {}));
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
      blocks.push({
        type: NODE_TYPES.toggle,
        open: el.hasAttribute('open'),
        summaryText: sumEl ? cleanInlineText(sumEl.textContent || '') : '折叠详情',
        children: sumChildren,
      });
      // Preserve body paragraphs cleanly right beneath toggle heading
      if (bodyBlocks.length) blocks.push(...bodyBlocks);
      return;
    }

    if (tag === 'figure' || tag === 'img') {
      const imgEl = tag === 'img' ? el : el.querySelector('img');
      if (imgEl) {
        const capEl = tag === 'figure' ? el.querySelector('figcaption') : null;
        blocks.push({
          type: NODE_TYPES.img,
          url: imgEl.getAttribute('src') || '',
          caption: capEl ? [{ text: cleanInlineText(capEl.textContent || '') }] : undefined,
          children: [{ text: '' }],
        });
        return;
      }
    }

    if (tag === 'div') {
      const cls = el.className || '';
      if (cls.includes('plate-callout') || el.hasAttribute('data-plate-callout')) {
        const inner = deserializeInlineNodes(el, {});
        blocks.push({
          type: NODE_TYPES.callout,
          icon: el.getAttribute('data-icon') || '💡',
          children: ensureInlineChildren(inner),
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
  const holder = document.createElement('div');
  holder.innerHTML = raw;
  const nodes = deserializeContainerChildren(holder);
  if (!nodes.length) {
    return ensureIds([{ type: NODE_TYPES.p, children: [{ text: '' }] }]);
  }
  return ensureIds(nodes);
}

/* ==================== PLATE AST -> CANONICAL HTML SERIALIZER ==================== */

function serializeLeaf(leaf: any): string {
  // Skip rejected/deleted Track Changes suggestion text if marked as deletion
  if (leaf.suggestion && leaf.suggestionDeletion) return '';
  let txt = cleanInlineText(String(leaf.text || ''));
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
  if (leaf.color) styles.push(`color:${leaf.color}`);
  if (leaf.backgroundColor) styles.push(`background-color:${leaf.backgroundColor}`);
  if (leaf.fontSize) styles.push(`font-size:${leaf.fontSize}`);
  if (leaf.fontFamily) styles.push(`font-family:${leaf.fontFamily}`);
  if (styles.length) {
    html = `<span style="${escAttr(styles.join(';'))}">${html}</span>`;
  }
  return html;
}

function blockStyleAttr(node: any): string {
  const styles: string[] = [];
  if (node.align && ['center', 'right', 'justify'].includes(node.align)) {
    styles.push(`text-align:${node.align}`);
  }
  if (node.lineHeight && String(node.lineHeight) !== 'normal') {
    styles.push(`line-height:${node.lineHeight}`);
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
      return `<span class="slot-chip" data-slot-key="${escAttr(sk)}">${escHtml(disp)}</span>`;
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
      const url = String(node.url || '').trim();
      const inner = serializeChildren(node.children, slotMap, meta);
      return `<a href="${escAttr(url)}" target="_blank" rel="noopener">${inner}</a>`;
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
      const icon = String(node.icon || '💡');
      return `<div class="plate-callout" data-plate-callout="true" data-icon="${escAttr(icon)}"><p>${serializeChildren(node.children, slotMap, meta)}</p></div>`;
    }

    case NODE_TYPES.toggle: {
      const inner = serializeChildren(node.children, slotMap, meta);
      return `<details class="plate-toggle"${node.open ? ' open' : ''}><summary>${inner}</summary></details>`;
    }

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

    case NODE_TYPES.table:
      return serializeTable(node, slotMap, meta);

    case NODE_TYPES.column_group: {
      const cols = (node.children || [])
        .map((col: any) => `<div class="plate-column">${serializeChildren(col.children, slotMap, meta)}</div>`)
        .join('');
      return `<div class="plate-columns">${cols}</div>`;
    }

    case NODE_TYPES.img: {
      const url = String(node.url || '').trim();
      const cap = Array.isArray(node.caption)
        ? node.caption.map((x: any) => cleanInlineText(String(x.text || ''))).join('')
        : '';
      return cap
        ? `<figure class="plate-figure"><img src="${escAttr(url)}" alt="${escAttr(cap)}" /><figcaption>${escHtml(cap)}</figcaption></figure>`
        : `<figure class="plate-figure"><img src="${escAttr(url)}" alt="" /></figure>`;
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
