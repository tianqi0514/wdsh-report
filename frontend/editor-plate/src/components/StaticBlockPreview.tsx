import React, { useMemo, useRef } from 'react';
import katex from 'katex';
import { MessageSquare } from 'lucide-react';
import {
  deserializeHtmlToPlate,
  escHtml,
  NODE_TYPES,
  sanitizeCssColor,
  sanitizeCssFontFamily,
  sanitizeCssFontSize,
  sanitizeImageUrl,
  sanitizeLinkUrl,
} from '../htmlCodec';
import { usePlateWorkbench } from '../context';
import { BlockDiscussionsStrip } from './DiscussionPopover';
import type { BlockRecord, SlotRecord } from '../types';

function formatLiveSlot(
  slot: SlotRecord | undefined,
  fallbackText: string,
  slotKey: string
): { text: string; isMissing: boolean; tooltip: string } {
  if (!slot) {
    return {
      text: fallbackText || slotKey,
      isMissing: false,
      tooltip: `${slotKey}（单击查全链路溯源 / 双击就地微编辑）`,
    };
  }
  const isMissing =
    slot.value === null ||
    slot.value === undefined ||
    String(slot.value).trim() === '' ||
    slot.status === 'missing';
  const unitRaw = String(slot.unit || '').trim();
  const unit = !unitRaw || unitRaw === '无' || unitRaw === '-' || unitRaw === '—' ? '' : unitRaw;
  let text = '';
  if (isMissing) {
    text = `待补充(${slot.label || slotKey})`;
  } else {
    const valStr =
      typeof slot.value === 'number'
        ? Number.isInteger(slot.value)
          ? slot.value.toLocaleString('en-US')
          : Number(slot.value.toFixed(2)).toLocaleString('en-US')
        : String(slot.value);
    text = unit ? `${valStr} ${unit}` : valStr;
  }
  return {
    text,
    isMissing,
    tooltip: `${slot.label || slotKey} · 来源：${slot.source_file || '计算派生'}（单击查全链路溯源 / 双击就地微编辑）`,
  };
}

function renderKatexStatic(tex: string, displayMode: boolean): string {
  try {
    return katex.renderToString(tex || 'x', {
      displayMode,
      throwOnError: false,
      strict: false,
    });
  } catch {
    return escHtml(tex);
  }
}

function highlightSearchText(text: string, query: string): React.ReactNode {
  if (!query) return text;
  const qLower = query.toLowerCase();
  const hay = text.toLowerCase();
  if (!hay.includes(qLower)) return text;
  const parts: React.ReactNode[] = [];
  let from = 0;
  let idx = 0;
  while (from < text.length) {
    const pos = hay.indexOf(qLower, from);
    if (pos === -1) {
      parts.push(text.slice(from));
      break;
    }
    if (pos > from) parts.push(text.slice(from, pos));
    parts.push(
      <mark key={`fh_${idx++}`} className="plate-find-hit">
        {text.slice(pos, pos + query.length)}
      </mark>
    );
    from = pos + query.length;
  }
  return parts;
}

function blockStyle(node: any): React.CSSProperties | undefined {
  const st: React.CSSProperties = {};
  if (node?.align) st.textAlign = node.align;
  if (node?.lineHeight) st.lineHeight = node.lineHeight;
  if (node?.indent) st.paddingLeft = `${Number(node.indent) * 24}px`;
  return Object.keys(st).length ? st : undefined;
}

export const StaticBlockPreview = React.memo(function StaticBlockPreview({
  block,
  htmlOverride,
}: {
  block: BlockRecord;
  htmlOverride?: string;
}) {
  const {
    slotMap,
    changedSlotKeys,
    callbacks,
    activateBlock,
    setActiveDiscussionId,
    findOpen,
    findQuery,
  } = usePlateWorkbench();
  const slotClickTimerRef = useRef<number | null>(null);
  const locked = Boolean(block.locked);
  const effectiveHtml = htmlOverride !== undefined ? htmlOverride : (block.html_content || '');

  const ast = useMemo(() => deserializeHtmlToPlate(effectiveHtml), [effectiveHtml]);
  const activeQuery = findOpen && findQuery ? findQuery : '';

  const renderLeaf = (leaf: any, key: string): React.ReactNode => {
    const txt = String(leaf.text || '');
    if (!txt) return null;
    const pieces = txt.split('\n');
    let content: React.ReactNode =
      pieces.length > 1
        ? pieces.map((seg, i) => (
            <React.Fragment key={`${key}_nl_${i}`}>
              {i > 0 && <br />}
              {highlightSearchText(seg, activeQuery)}
            </React.Fragment>
          ))
        : highlightSearchText(txt, activeQuery);

    if (leaf.code) content = <code className="plate-inline-code">{content}</code>;
    if (leaf.superscript) content = <sup>{content}</sup>;
    if (leaf.subscript) content = <sub>{content}</sub>;
    if (leaf.strikethrough) content = <s>{content}</s>;
    if (leaf.underline) content = <u>{content}</u>;
    if (leaf.italic) content = <em>{content}</em>;
    if (leaf.bold) content = <strong>{content}</strong>;

    const st: React.CSSProperties = {};
    const c = sanitizeCssColor(leaf.color);
    const bg = sanitizeCssColor(leaf.backgroundColor);
    const fs = sanitizeCssFontSize(leaf.fontSize);
    const ff = sanitizeCssFontFamily(leaf.fontFamily);
    if (c) st.color = c;
    if (bg) st.backgroundColor = bg;
    if (fs) st.fontSize = fs;
    if (ff) st.fontFamily = ff;

    const commentKey = Object.keys(leaf || {}).find((k) => k.startsWith('comment_'));
    const discId = commentKey ? commentKey.replace(/^comment_/, '') : String(leaf?.commentId || '');
    if (leaf.comment || discId) {
      return (
        <span
          key={key}
          className="plate-comment-leaf"
          style={Object.keys(st).length ? st : undefined}
          onClick={(e) => {
            if (discId) {
              e.stopPropagation();
              setActiveDiscussionId(discId);
            }
          }}
        >
          {content}
          <MessageSquare size={10} className="plate-comment-ico" />
        </span>
      );
    }

    if (Object.keys(st).length) {
      return (
        <span key={key} style={st}>
          {content}
        </span>
      );
    }
    return <React.Fragment key={key}>{content}</React.Fragment>;
  };

  const renderNode = (node: any, key: string): React.ReactNode => {
    if (!node) return null;
    if (typeof node.text === 'string') return renderLeaf(node, key);
    const kids = Array.isArray(node.children)
      ? node.children.map((ch: any, idx: number) => renderNode(ch, `${key}_${idx}`))
      : null;

    switch (node.type) {
      case NODE_TYPES.slot_chip: {
        const sk = String(node.slotKey || '');
        const slot = slotMap[sk];
        const isUpdated = changedSlotKeys.has(sk);
        const { text, isMissing, tooltip } = formatLiveSlot(slot, String(node.fallbackText || ''), sk);
        const cls = ['slot-chip', isMissing ? 'missing' : '', isUpdated ? 'updated' : '']
          .filter(Boolean)
          .join(' ');
        return (
          <span
            key={key}
            className={cls}
            data-slot-key={sk}
            data-locked={node.slotLocked ? 'true' : undefined}
            title={tooltip}
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              const rect = e.currentTarget.getBoundingClientRect();
              if (slotClickTimerRef.current) window.clearTimeout(slotClickTimerRef.current);
              slotClickTimerRef.current = window.setTimeout(() => {
                slotClickTimerRef.current = null;
                callbacks.onSlotClick?.(sk, rect);
              }, 210);
            }}
            onDoubleClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              if (slotClickTimerRef.current) {
                window.clearTimeout(slotClickTimerRef.current);
                slotClickTimerRef.current = null;
              }
              callbacks.onSlotDblClick?.(sk, e.currentTarget.getBoundingClientRect());
            }}
          >
            {text}
          </span>
        );
      }

      case NODE_TYPES.cite_pill: {
        const refId = String(node.refId || '');
        const refCode = String(node.refCode || '');
        const clauseNo = String(node.clauseNo || '');
        const label = String(node.label || refCode || refId || '规范依据');
        return (
          <span
            key={key}
            className="cite-pill"
            data-ref-id={refId || undefined}
            data-ref-code={refCode || undefined}
            data-clause-no={clauseNo || undefined}
            title="点击在右侧展开标准条款图谱与受影响段落透镜"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              callbacks.onCiteClick?.({ refId, refCode, clauseNo, rawText: label });
            }}
          >
            {label}
          </span>
        );
      }

      case NODE_TYPES.blank_inline: {
        const sk = String(node.slotKey || '');
        const label = String(node.label || '待补充');
        return (
          <span
            key={key}
            className="blank-inline"
            data-blank="true"
            data-missing-slot={sk || undefined}
            onClick={(e) => {
              if (sk) {
                e.preventDefault();
                e.stopPropagation();
                callbacks.onSlotDblClick?.(sk, e.currentTarget.getBoundingClientRect());
              }
            }}
          >
            {label}
          </span>
        );
      }

      case NODE_TYPES.blank_block:
        return (
          <div
            key={key}
            className="blank-block plate-blank-block"
            data-blank-type={node.blankType || undefined}
            data-slot-key={node.slotKey || undefined}
          >
            <div className="plate-blank-block-tag">
              🟠 缺料留白区{node.slotKey ? ` · ${node.slotKey}` : ''}
              {node.blankType ? ` (${node.blankType})` : ''}
            </div>
            <div className="plate-blank-block-body">{kids}</div>
          </div>
        );

      case NODE_TYPES.p:
        return <p key={key} className="plate-p" style={blockStyle(node)}>{kids}</p>;
      case NODE_TYPES.h2:
        return <h2 key={key} className="plate-h2" style={blockStyle(node)}>{kids}</h2>;
      case NODE_TYPES.h3:
        return <h3 key={key} className="plate-h3" style={blockStyle(node)}>{kids}</h3>;
      case NODE_TYPES.h4:
        return <h4 key={key} className="plate-h4" style={blockStyle(node)}>{kids}</h4>;
      case NODE_TYPES.blockquote:
        return <blockquote key={key} className="plate-blockquote" style={blockStyle(node)}>{kids}</blockquote>;
      case NODE_TYPES.hr:
        return <hr key={key} className="plate-hr" />;

      case NODE_TYPES.callout:
        return (
          <div key={key} className="plate-callout-el" data-plate-callout="true">
            <span className="plate-callout-icon">{node.icon || '💡'}</span>
            <div className="plate-callout-body">{kids}</div>
          </div>
        );

      case NODE_TYPES.toggle:
        return (
          <details key={key} className="plate-toggle-el plate-static-details" open={Boolean(node.open ?? true)}>
            {Array.isArray(node.children) && node.children[0]?.type === NODE_TYPES.toggle_summary ? (
              <>
                <summary className="plate-toggle-summary">
                  {(node.children[0].children || []).map((c: any, i: number) => renderNode(c, `${key}_s_${i}`))}
                </summary>
                <div className="plate-toggle-content">
                  {node.children.slice(1).map((c: any, i: number) => renderNode(c, `${key}_b_${i}`))}
                </div>
              </>
            ) : (
              <summary className="plate-toggle-summary">{kids}</summary>
            )}
          </details>
        );

      case NODE_TYPES.code_block:
        return (
          <pre key={key} className="plate-code-block">
            <code>
              {(node.children || []).map((ln: any, i: number) => (
                <div key={`${key}_cl_${i}`} className="plate-code-line">
                  {(ln.children || []).map((t: any) => String(t.text || '')).join('')}
                </div>
              ))}
            </code>
          </pre>
        );

      case NODE_TYPES.ul:
        return <ul key={key} className="plate-ul">{kids}</ul>;
      case NODE_TYPES.ol:
        return <ol key={key} className="plate-ol">{kids}</ol>;
      case NODE_TYPES.li:
        return <li key={key} className="plate-li">{kids}</li>;
      case NODE_TYPES.lic:
        return <span key={key} className="plate-lic">{kids}</span>;

      case NODE_TYPES.todo_list:
        return <ul key={key} className="plate-todo-list">{kids}</ul>;
      case NODE_TYPES.todo_item:
      case 'action_item': {
        const checked = Boolean(node.checked);
        return (
          <li key={key} className={`plate-todo-item ${checked ? 'is-checked' : ''}`} data-checked={checked ? 'true' : 'false'}>
            <span className="plate-todo-check-wrap">
              <input type="checkbox" className="plate-todo-checkbox" checked={checked} readOnly />
            </span>
            <span className="plate-todo-label">{kids}</span>
          </li>
        );
      }

      case NODE_TYPES.table: {
        const tblCls = node.tableClass ? `plate-table ${node.tableClass}` : 'plate-table';
        return (
          <div key={key} className="plate-table-wrap">
            <div className="plate-table-scroll">
              <table className={tblCls}>
                <tbody>
                  {(node.children || []).map((tr: any, rIdx: number) => (
                    <tr key={`${key}_r_${rIdx}`} className="plate-tr">
                      {(tr.children || []).map((cell: any, cIdx: number) => {
                        const Tag = cell.type === NODE_TYPES.th ? 'th' : 'td';
                        const cs = Number(cell.colSpan || 1);
                        const rs = Number(cell.rowSpan || 1);
                        return (
                          <Tag
                            key={`${key}_c_${rIdx}_${cIdx}`}
                            className={cell.type === NODE_TYPES.th ? 'plate-th' : 'plate-td'}
                            colSpan={cs > 1 ? cs : undefined}
                            rowSpan={rs > 1 ? rs : undefined}
                            data-preview-row={rIdx}
                            data-preview-col={cIdx}
                          >
                            {(cell.children || []).map((cc: any, i: number) => renderNode(cc, `${key}_cc_${rIdx}_${cIdx}_${i}`))}
                          </Tag>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        );
      }

      case NODE_TYPES.column_group:
        return <div key={key} className="plate-columns-el">{kids}</div>;
      case NODE_TYPES.column:
        return <div key={key} className="plate-column-el" style={{ width: node.width || '50%' }}>{kids}</div>;

      case NODE_TYPES.equation:
        return (
          <div
            key={key}
            className="plate-equation-el plate-equation-preview"
            dangerouslySetInnerHTML={{ __html: renderKatexStatic(String(node.texExpression || ''), true) }}
          />
        );
      case NODE_TYPES.inline_equation:
        return (
          <span
            key={key}
            className="plate-inline-math"
            dangerouslySetInnerHTML={{ __html: renderKatexStatic(String(node.texExpression || ''), false) }}
          />
        );

      case NODE_TYPES.a: {
        const safeUrl = sanitizeLinkUrl(node.url);
        if (!safeUrl) return <span key={key} className="plate-link-invalid">{kids}</span>;
        return (
          <a
            key={key}
            href={safeUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="plate-link"
            onClick={(e) => e.stopPropagation()}
          >
            {kids}
          </a>
        );
      }

      case NODE_TYPES.img: {
        const safeUrl = sanitizeImageUrl(node.url);
        if (!safeUrl) return null;
        return (
          <figure key={key} className="plate-figure-el">
            <img src={safeUrl} alt="" className="plate-img" loading="lazy" />
          </figure>
        );
      }

      case NODE_TYPES.date:
        return <span key={key} className="plate-date-pill">📅 {String(node.date || '')}</span>;
      case NODE_TYPES.mention:
        return <span key={key} className="plate-mention-pill">@{String(node.value || '')}</span>;
      case NODE_TYPES.toc:
        return <div key={key} className="plate-toc-box">📑 文内小节目录</div>;

      default:
        return <div key={key}>{kids}</div>;
    }
  };

  const handleActivateClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    if (target && target.closest('.slot-chip, .cite-pill, .blank-inline, a, .plate-disc-strip, summary')) {
      return;
    }
    let tableCell: { row: number; col: number } | null = null;
    const td = target?.closest('td, th') as HTMLElement | null;
    if (td && td.hasAttribute('data-preview-row') && td.hasAttribute('data-preview-col')) {
      tableCell = {
        row: parseInt(td.getAttribute('data-preview-row') || '0', 10),
        col: parseInt(td.getAttribute('data-preview-col') || '0', 10),
      };
    }
    activateBlock(block.id, { focus: true, tableCell });
  };

  return (
    <div
      className={`plate-scope plate-block-shell plate-lazy-preview ${locked ? 'is-locked-readonly' : ''}`}
      data-plate-preview="1"
      data-plate-block-id={block.id}
      onClick={handleActivateClick}
      title={locked ? '已锁定段落（点击激活查看）' : '点击进入实时富文本编辑'}
    >
      <div className="plate-editable-area plate-static-area">
        {ast.map((n, idx) => renderNode(n, `st_${block.id}_${idx}`))}
      </div>
      <BlockDiscussionsStrip blockId={block.id} />
    </div>
  );
});
