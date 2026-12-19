import React, { useMemo, useState } from 'react';
import { PlateElement, PlateLeaf, useEditorRef, useReadOnly } from 'platejs/react';
import { useDndNode } from '@platejs/dnd';
import { useTableMergeState } from '@platejs/table/react';
import katex from 'katex';
import {
  GripVertical,
  Plus,
  Minus,
  Merge,
  Split,
  Trash2,
  ChevronRight,
  ChevronDown,
  Sigma,
  MessageSquare,
  Check,
  X,
  Info,
  AlertTriangle,
  Bookmark,
  CheckCircle2,
  Ruler,
  Calendar,
  ListTree,
} from 'lucide-react';
import { usePlateWorkbench } from '../context';
import {
  escHtml,
  NODE_TYPES,
  sanitizeCssColor,
  sanitizeCssFontFamily,
  sanitizeCssFontSize,
  sanitizeImageUrl,
  sanitizeLinkUrl,
} from '../htmlCodec';

/* ==================== BLOCK WRAPPER WITH 6-DOT DND HANDLE ==================== */

function DraggableBlockWrapper({
  element,
  children,
  className = '',
}: {
  element: any;
  children: React.ReactNode;
  className?: string;
}) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const nodeRef = React.useRef<HTMLDivElement>(null);

  let isDragging = false;
  let isOver = false;
  let dragRef: any = null;
  try {
    const dnd = useDndNode({
      element,
      nodeRef,
    });
    isDragging = Boolean(dnd.isDragging);
    isOver = Boolean(dnd.isOver);
    dragRef = dnd.dragRef;
  } catch (_) {
    // Graceful when outside DndProvider or nested
  }

  return (
    <div
      ref={nodeRef}
      className={`plate-dnd-block ${isDragging ? 'is-dragging' : ''} ${isOver ? 'drop-bottom' : ''} ${className}`}
      data-plate-block-id={element?.id || ''}
    >
      {!readOnly && (
        <span
          ref={dragRef}
          className="plate-drag-handle"
          contentEditable={false}
          title="拖拽调整块顺序（点击选中整块）"
          onMouseDown={(e) => {
            e.stopPropagation();
          }}
        >
          <GripVertical size={13} />
        </span>
      )}
      <div className="plate-dnd-content">{children}</div>
    </div>
  );
}

/* ==================== BASIC BLOCKS ==================== */

function getBlockInlineStyle(element: any): React.CSSProperties {
  const st: React.CSSProperties = {};
  if (element?.align) st.textAlign = element.align;
  if (element?.lineHeight) st.lineHeight = element.lineHeight;
  if (element?.indent) st.paddingLeft = `${Number(element.indent) * 24}px`;
  return st;
}

export function ParagraphElement(props: any) {
  const isTopLevel = props.path && props.path.length === 1;
  const inner = (
    <PlateElement {...props} as="p" className="plate-p" style={getBlockInlineStyle(props.element)}>
      {props.children}
    </PlateElement>
  );
  return isTopLevel ? <DraggableBlockWrapper element={props.element}>{inner}</DraggableBlockWrapper> : inner;
}

export function H2Element(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="h2" className="plate-h2" style={getBlockInlineStyle(props.element)}>
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function H3Element(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="h3" className="plate-h3" style={getBlockInlineStyle(props.element)}>
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function H4Element(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="h4" className="plate-h4" style={getBlockInlineStyle(props.element)}>
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function BlockquoteElement(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="blockquote" className="plate-blockquote" style={getBlockInlineStyle(props.element)}>
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function HrElement(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-hr-wrap">
        <div contentEditable={false}>
          <hr className="plate-hr" />
        </div>
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

/* ==================== CALLOUT, TOGGLE, CODE, COLUMNS ==================== */

const CALLOUT_ICON_KEYS = ['info', 'warn', 'pin', 'check', 'rule'] as const;

function normalizeCalloutIconKey(raw: unknown): string {
  const s = String(raw || '').trim();
  if ((CALLOUT_ICON_KEYS as readonly string[]).includes(s)) return s;
  if (s.includes('warn') || s.codePointAt(0) === 0x26a0) return 'warn';
  if (s.includes('pin') || s.codePointAt(0) === 0x1f4cc) return 'pin';
  if (s.includes('check') || s.codePointAt(0) === 0x2705) return 'check';
  if (s.includes('rule') || s.codePointAt(0) === 0x1f4cf) return 'rule';
  return 'info';
}

function renderCalloutIcon(key: string) {
  switch (key) {
    case 'warn': return <AlertTriangle size={14} />;
    case 'pin': return <Bookmark size={14} />;
    case 'check': return <CheckCircle2 size={14} />;
    case 'rule': return <Ruler size={14} />;
    default: return <Info size={14} />;
  }
}

export function CalloutElement(props: any) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const iconKey = normalizeCalloutIconKey(props.element?.icon);

  const cycleIcon = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (readOnly) return;
    const idx = CALLOUT_ICON_KEYS.indexOf(iconKey as any);
    const next = CALLOUT_ICON_KEYS[(idx + 1) % CALLOUT_ICON_KEYS.length];
    const path = editor.api.findPath(props.element);
    if (path) editor.tf.setNodes({ icon: next } as any, { at: path });
  };

  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-callout-el" data-plate-callout="true" data-icon={iconKey}>
        <button
          type="button"
          className="plate-callout-icon"
          contentEditable={false}
          onClick={cycleIcon}
          title="点击切换提示框图标"
        >
          {renderCalloutIcon(iconKey)}
        </button>
        <div className="plate-callout-body">{props.children}</div>
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function ToggleElement(props: any) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const [open, setOpen] = useState(Boolean(props.element?.open ?? true));

  const handleToggle = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const next = !open;
    setOpen(next);
    if (!readOnly) {
      try {
        const path = editor.api.findPath(props.element);
        if (path) editor.tf.setNodes({ open: next } as any, { at: path });
      } catch (_) {}
    }
  };

  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className={`plate-toggle-el ${open ? 'is-open' : 'is-closed'}`}>
        <button
          type="button"
          className="plate-toggle-btn"
          contentEditable={false}
          data-editor-chrome="1"
          onClick={handleToggle}
          title={open ? '收起折叠详情' : '展开折叠详情'}
        >
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <div className="plate-toggle-content">{props.children}</div>
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function ToggleSummaryElement(props: any) {
  return (
    <PlateElement {...props} as="div" className="plate-toggle-summary">
      {props.children}
    </PlateElement>
  );
}

export function CodeBlockElement(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="pre" className="plate-code-block">
        <code>{props.children}</code>
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function CodeLineElement(props: any) {
  return (
    <PlateElement {...props} as="div" className="plate-code-line">
      {props.children}
    </PlateElement>
  );
}

export function ColumnGroupElement(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-columns-el">
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function ColumnElement(props: any) {
  return (
    <PlateElement
      {...props}
      className="plate-column-el"
      style={{ width: props.element?.width || '50%' }}
    >
      {props.children}
    </PlateElement>
  );
}

/* ==================== LISTS (CLASSIC SEMANTIC UL/OL/LI) ==================== */

export function UlElement(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="ul" className="plate-ul">
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function OlElement(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="ol" className="plate-ol">
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function LiElement(props: any) {
  return (
    <PlateElement {...props} as="li" className="plate-li">
      {props.children}
    </PlateElement>
  );
}

export function LicElement(props: any) {
  return (
    <PlateElement {...props} as="span" className="plate-lic">
      {props.children}
    </PlateElement>
  );
}

export function TodoListElement(props: any) {
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} as="ul" className="plate-todo-list">
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function TodoItemElement(props: any) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const checked = Boolean(props.element?.checked);

  return (
    <PlateElement
      {...props}
      as="li"
      className={`plate-todo-item ${checked ? 'is-checked' : ''}`}
      attributes={{
        ...props.attributes,
        'data-checked': checked ? 'true' : 'false',
      }}
    >
      <span className="plate-todo-check-wrap" contentEditable={false}>
        <input
          type="checkbox"
          className="plate-todo-checkbox"
          checked={checked}
          disabled={readOnly}
          onChange={(e) => {
            if (readOnly) return;
            const next = e.target.checked;
            try {
              const path = editor.api.findPath(props.element);
              if (path) editor.tf.setNodes({ checked: next } as any, { at: path });
            } catch (_) {}
          }}
        />
      </span>
      <span className="plate-todo-label">{props.children}</span>
    </PlateElement>
  );
}

/* ==================== TABLES WITH MERGE / SPLIT / ROW / COL TOOLBAR ==================== */

function countTableCellsAndMerged(tableNode: any): { total: number; merged: number } {
  let total = 0;
  let merged = 0;
  for (const tr of tableNode?.children || []) {
    for (const c of tr?.children || []) {
      total += 1;
      if (Number(c?.colSpan || 1) > 1 || Number(c?.rowSpan || 1) > 1) merged += 1;
    }
  }
  return { total, merged };
}

export function splitTableCellRobust(editor: any, tableElement?: any): boolean {
  if (!editor) return false;
  const tf = editor.tf as any;

  // Locate target table index in top-level children
  const findTargetTableIdx = (): number => {
    const kids = editor.children || [];
    if (tableElement) {
      const byRef = kids.findIndex((n: any) => n === tableElement || (tableElement.id && n?.id === tableElement.id));
      if (byRef !== -1) return byRef;
    }
    if (editor.selection?.anchor?.path?.length) {
      const topIdx = editor.selection.anchor.path[0];
      if (kids[topIdx]?.type === NODE_TYPES.table) return topIdx;
    }
    return kids.findIndex((n: any) => n?.type === NODE_TYPES.table && countTableCellsAndMerged(n).merged > 0);
  };

  const tblIdx = findTargetTableIdx();
  if (tblIdx === -1) return false;
  const tblNode = editor.children[tblIdx];
  const before = countTableCellsAndMerged(tblNode);
  if (before.merged === 0) return false;

  // 1. Try official @platejs/table v53 API: tf.table.split()
  try {
    if (typeof tf.table?.split === 'function') {
      tf.table.split();
      const afterNode = editor.children[tblIdx];
      const after = countTableCellsAndMerged(afterNode);
      if (after.total !== before.total || after.merged < before.merged) {
        return true;
      }
    }
  } catch (_) {}

  // 2. Find focused merged cell OR first merged cell in this table, select it, and retry tf.table.split()
  let targetRow = -1;
  let targetCell = -1;
  if (editor.selection?.anchor?.path && editor.selection.anchor.path[0] === tblIdx && editor.selection.anchor.path.length >= 3) {
    const r = editor.selection.anchor.path[1];
    const c = editor.selection.anchor.path[2];
    const cand = tblNode.children?.[r]?.children?.[c];
    if (cand && (Number(cand.colSpan || 1) > 1 || Number(cand.rowSpan || 1) > 1)) {
      targetRow = r;
      targetCell = c;
    }
  }
  if (targetRow === -1) {
    const rows = tblNode.children || [];
    for (let r = 0; r < rows.length && targetRow === -1; r += 1) {
      const cells = rows[r]?.children || [];
      for (let c = 0; c < cells.length; c += 1) {
        if (Number(cells[c]?.colSpan || 1) > 1 || Number(cells[c]?.rowSpan || 1) > 1) {
          targetRow = r;
          targetCell = c;
          break;
        }
      }
    }
  }
  if (targetRow === -1 || targetCell === -1) return false;

  try {
    const startPt = editor.api.start([tblIdx, targetRow, targetCell]);
    if (startPt) {
      tf.select(startPt);
      if (typeof tf.table?.split === 'function') {
        tf.table.split();
        const afterNode = editor.children[tblIdx];
        const after = countTableCellsAndMerged(afterNode);
        if (after.total !== before.total || after.merged < before.merged) {
          return true;
        }
      }
    }
  } catch (_) {}

  // 3. Deterministic AST split fallback (handles colSpan >= 2 and rowSpan >= 2 reliably with Undo support!)
  try {
    const clonedTable = JSON.parse(JSON.stringify(editor.children[tblIdx]));
    const rows: any[] = clonedTable.children || [];
    const row = rows[targetRow];
    if (!row || !Array.isArray(row.children) || !row.children[targetCell]) return false;
    const cell = row.children[targetCell];
    const cs = Math.max(1, Number(cell.colSpan || 1));
    const rs = Math.max(1, Number(cell.rowSpan || 1));
    if (cs <= 1 && rs <= 1) return false;

    const cellType = cell.type === NODE_TYPES.th ? NODE_TYPES.th : NODE_TYPES.td;
    let logicalCol = 0;
    for (let i = 0; i < targetCell; i += 1) {
      logicalCol += Math.max(1, Number(row.children[i]?.colSpan || 1));
    }

    delete cell.colSpan;
    delete cell.rowSpan;
    const makeEmptyCell = (t: string) => ({
      type: t,
      children: [{ type: NODE_TYPES.p, children: [{ text: '' }] }],
    });

    // Expand horizontally in the same row
    if (cs > 1) {
      const extra: any[] = [];
      for (let k = 1; k < cs; k += 1) extra.push(makeEmptyCell(cellType));
      row.children.splice(targetCell + 1, 0, ...extra);
    }

    // Expand vertically into subsequent rows spanned by rowSpan
    for (let r = targetRow + 1; r < Math.min(rows.length, targetRow + rs); r += 1) {
      const nextRow = rows[r];
      if (!nextRow || !Array.isArray(nextRow.children)) continue;
      let acc = 0;
      let insertAt = nextRow.children.length;
      for (let idx = 0; idx < nextRow.children.length; idx += 1) {
        if (acc >= logicalCol) {
          insertAt = idx;
          break;
        }
        acc += Math.max(1, Number(nextRow.children[idx]?.colSpan || 1));
      }
      const extra: any[] = [];
      for (let k = 0; k < cs; k += 1) extra.push(makeEmptyCell(NODE_TYPES.td));
      nextRow.children.splice(insertAt, 0, ...extra);
    }

    tf.withoutNormalizing(() => {
      tf.removeNodes({ at: [tblIdx] });
      tf.insertNodes(clonedTable, { at: [tblIdx] });
    });
    return true;
  } catch (_) {
    return false;
  }
}

function TableActionToolbar({ element }: { element: any }) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const { activeBlockId, handlesRef, callbacks } = usePlateWorkbench();
  let canMerge = false;
  let canSplit = false;
  try {
    const ms = useTableMergeState();
    canMerge = Boolean(ms?.canMerge);
    canSplit = Boolean(ms?.canSplit);
  } catch (_) {}
  const hasMergedInTable = countTableCellsAndMerged(element).merged > 0;
  const effectiveCanSplit = canSplit || hasMergedInTable;

  if (readOnly) return null;

  const scheduleFlush = () => {
    setTimeout(() => {
      const h = (activeBlockId && handlesRef.current.get(activeBlockId)) || null;
      if (h) {
        h.flushSave();
      } else {
        handlesRef.current.forEach((handle) => {
          if (handle.isDirty()) handle.flushSave();
        });
      }
    }, 45);
  };

  const runTableOp = (op: string) => (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    try {
      const tf = (editor.tf as any);
      if (op === 'addRow') tf.insert?.tableRow?.();
      else if (op === 'delRow') tf.remove?.tableRow?.();
      else if (op === 'addCol') tf.insert?.tableColumn?.();
      else if (op === 'delCol') tf.remove?.tableColumn?.();
      else if (op === 'merge') tf.table?.merge?.();
      else if (op === 'split') {
        const ok = splitTableCellRobust(editor, element);
        if (!ok) {
          callbacks.onNotify?.('当前表格暂无已合并的单元格可拆分');
          return;
        }
      } else if (op === 'delTable') tf.remove?.table?.();
      scheduleFlush();
    } catch (_) {}
  };

  return (
    <div className="plate-table-toolbar" contentEditable={false} data-editor-chrome="1">
      <span className="plate-table-badge">表格工具</span>
      <button type="button" className="ptb-btn" onMouseDown={runTableOp('addRow')} title="下方插入行">
        <Plus size={11} /> 行
      </button>
      <button type="button" className="ptb-btn" onMouseDown={runTableOp('delRow')} title="删除当前行">
        <Minus size={11} /> 行
      </button>
      <button type="button" className="ptb-btn" onMouseDown={runTableOp('addCol')} title="右侧插入列">
        <Plus size={11} /> 列
      </button>
      <button type="button" className="ptb-btn" onMouseDown={runTableOp('delCol')} title="删除当前列">
        <Minus size={11} /> 列
      </button>
      <span className="ptb-sep" />
      <button
        type="button"
        className={`ptb-btn ${canMerge ? 'ptb-accent' : ''}`}
        onMouseDown={runTableOp('merge')}
        title="合并框选单元格"
      >
        <Merge size={11} /> 合并单元格
      </button>
      <button
        type="button"
        className={`ptb-btn ${effectiveCanSplit ? 'ptb-accent' : ''}`}
        onMouseDown={runTableOp('split')}
        title="拆分已合并单元格"
      >
        <Split size={11} /> 拆分
      </button>
      <button type="button" className="ptb-btn ptb-danger" onMouseDown={runTableOp('delTable')} title="删除整张表格">
        <Trash2 size={11} />
      </button>
    </div>
  );
}

export function TableElement(props: any) {
  const tableCls = props.element?.tableClass ? `plate-table ${props.element.tableClass}` : 'plate-table';
  return (
    <DraggableBlockWrapper element={props.element} className="plate-table-block">
      <PlateElement {...props} className="plate-table-wrap">
        <TableActionToolbar element={props.element} />
        <div className="plate-table-scroll">
          <table className={tableCls}>
            <tbody>{props.children}</tbody>
          </table>
        </div>
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function TableRowElement(props: any) {
  return (
    <PlateElement {...props} as="tr" className="plate-tr">
      {props.children}
    </PlateElement>
  );
}

export function TableCellElement(props: any) {
  const isHeader = props.element?.type === 'th';
  const colSpan = Number(props.element?.colSpan || 1);
  const rowSpan = Number(props.element?.rowSpan || 1);
  return (
    <PlateElement
      {...props}
      as={isHeader ? 'th' : 'td'}
      className={isHeader ? 'plate-th' : 'plate-td'}
      attributes={{
        ...props.attributes,
        colSpan: colSpan > 1 ? colSpan : undefined,
        rowSpan: rowSpan > 1 ? rowSpan : undefined,
      }}
    >
      {props.children}
    </PlateElement>
  );
}

/* ==================== MATH (KATEX LOCAL OFFLINE), LINK, DATE, MENTION, MEDIA, TOC ==================== */

function renderKatexSafe(tex: string, displayMode: boolean): string {
  try {
    return katex.renderToString(tex || 'E = mc^2', {
      displayMode,
      throwOnError: false,
      strict: false,
    });
  } catch {
    return escHtml(tex);
  }
}

export function EquationElement(props: any) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const tex = String(props.element?.texExpression || '');
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(tex);
  const rendered = useMemo(() => renderKatexSafe(tex || 'S = \\sum_{i=1}^{n} A_i', true), [tex]);

  const commit = () => {
    const path = editor.api.findPath(props.element);
    if (path) editor.tf.setNodes({ texExpression: draft.trim() || tex } as any, { at: path });
    setEditing(false);
  };

  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-equation-el">
        <div contentEditable={false}>
          {editing && !readOnly ? (
            <div className="plate-math-editor">
              <span className="plate-math-tag"><Sigma size={12} /> LaTeX 块公式</span>
              <input
                type="text"
                className="plate-math-input"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
                  if (e.key === 'Enter') commit();
                  if (e.key === 'Escape') setEditing(false);
                }}
                autoFocus
                placeholder="如：FIRR = 6.8\\%, \\quad A = \\frac{P}{n}"
              />
              <button type="button" className="ptb-btn ptb-accent" onClick={commit}>确定</button>
            </div>
          ) : (
            <div
              className="plate-equation-preview"
              onClick={() => {
                if (!readOnly) {
                  setDraft(tex);
                  setEditing(true);
                }
              }}
              title={readOnly ? '工程数学公式' : '点击编辑 LaTeX 工程公式'}
              dangerouslySetInnerHTML={{ __html: rendered }}
            />
          )}
        </div>
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function InlineEquationElement(props: any) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const tex = String(props.element?.texExpression || '');
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(tex);
  const rendered = useMemo(() => renderKatexSafe(tex || 'x', false), [tex]);

  const commit = () => {
    const cleaned = draft.trim();
    if (cleaned) {
      const path = editor.api.findPath(props.element);
      if (path) editor.tf.setNodes({ texExpression: cleaned } as any, { at: path });
    }
    setEditing(false);
  };

  return (
    <PlateElement
      {...props}
      as="span"
      className="plate-inline-math"
      attributes={{
        ...props.attributes,
        contentEditable: false,
        title: readOnly ? tex : `行内公式：${tex}（点击修改）`,
        onClick: (e: React.MouseEvent) => {
          e.preventDefault();
          e.stopPropagation();
          if (readOnly || editing) return;
          setDraft(tex);
          setEditing(true);
        },
      }}
    >
      {editing && !readOnly ? (
        <span
          className="plate-inline-math-edit"
          onClick={(e) => e.stopPropagation()}
          onMouseDown={(e) => e.stopPropagation()}
        >
          <input
            type="text"
            className="plate-inline-math-input"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
              if (e.key === 'Enter') {
                e.preventDefault();
                commit();
              } else if (e.key === 'Escape') {
                e.preventDefault();
                setEditing(false);
              }
            }}
            autoFocus
          />
          <button type="button" className="ptb-btn ptb-accent" onClick={commit}>确定</button>
        </span>
      ) : (
        <span dangerouslySetInnerHTML={{ __html: rendered }} />
      )}
      {props.children}
    </PlateElement>
  );
}

export function LinkElement(props: any) {
  const safeUrl = sanitizeLinkUrl(props.element?.url);
  if (!safeUrl) {
    return (
      <PlateElement {...props} as="span" className="plate-link-invalid">
        {props.children}
      </PlateElement>
    );
  }
  return (
    <PlateElement
      {...props}
      as="a"
      attributes={{
        ...props.attributes,
        href: safeUrl,
        target: '_blank',
        rel: 'noopener noreferrer',
      }}
      className="plate-link"
    >
      {props.children}
    </PlateElement>
  );
}

export function DateElement(props: any) {
  const d = String(props.element?.date || new Date().toISOString().slice(0, 10));
  return (
    <PlateElement
      {...props}
      as="span"
      attributes={{ ...props.attributes, contentEditable: false }}
      className="plate-date-pill"
    >
      <Calendar size={12} style={{ verticalAlign: -1.5, marginRight: 3 }} />{d}
      {props.children}
    </PlateElement>
  );
}

export function MentionElement(props: any) {
  const v = String(props.element?.value || '专业负责人');
  return (
    <PlateElement
      {...props}
      as="span"
      attributes={{ ...props.attributes, contentEditable: false }}
      className="plate-mention-pill"
    >
      @{v}
      {props.children}
    </PlateElement>
  );
}

export function ImageElement(props: any) {
  const safeUrl = sanitizeImageUrl(props.element?.url);
  const capText = Array.isArray(props.element?.caption)
    ? props.element.caption.map((x: any) => String(x?.text || '')).join('').trim()
    : '';
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-img-wrap">
        <figure contentEditable={false} className="plate-figure-el" data-asset-id={props.element?.assetId || undefined}>
          {safeUrl ? <img src={safeUrl} alt={capText} className="plate-img" /> : <div className="plate-img-empty">图片占位</div>}
          {capText ? <figcaption className="plate-figcaption">{capText}</figcaption> : null}
        </figure>
        {props.children}
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function TocElement(props: any) {
  return (
    <PlateElement {...props} className="plate-toc-el">
      <div contentEditable={false} className="plate-toc-box">
        <ListTree size={13} style={{ verticalAlign: -2, marginRight: 5 }} />文内小节目录（导出 Word 时自动生成规范目录）
      </div>
      {props.children}
    </PlateElement>
  );
}

/* ==================== COLLABORATION LEAVES: TRACK CHANGES (SUGGESTION) & COMMENT & FIND ==================== */

export function SuggestionLeaf(props: any) {
  const { leaf, children } = props;
  const editor = useEditorRef();
  const readOnly = useReadOnly();

  // Detect Plate suggestion marks (official suggestion_<id> + custom suggestionInsertion/Deletion)
  const sugKeys = Object.keys(leaf || {}).filter((k) => k.startsWith('suggestion_'));
  const isDel = Boolean(leaf?.suggestionDeletion || sugKeys.some((k) => leaf[k]?.type === 'remove'));
  const isIns = Boolean(leaf?.suggestionInsertion || sugKeys.some((k) => leaf[k]?.type === 'insert') || (!isDel && leaf?.suggestion));

  const runWithoutSuggestions = (fn: () => void) => {
    const prev = editor.getOption?.({ key: 'suggestion' } as any, 'isSuggesting');
    try {
      editor.setOption?.({ key: 'suggestion' } as any, 'isSuggesting', false);
      fn();
    } finally {
      try {
        editor.setOption?.({ key: 'suggestion' } as any, 'isSuggesting', Boolean(prev));
      } catch (_) {}
    }
  };

  const acceptOne = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (readOnly) return;
    const path = editor.api.findPath(leaf);
    if (!path) return;
    runWithoutSuggestions(() => {
      if (isDel) {
        editor.tf.removeNodes({ at: path });
      } else {
        const unsetKeys = ['suggestion', 'suggestionData', 'suggestionInsertion', 'suggestionDeletion', ...sugKeys];
        editor.tf.unsetNodes(unsetKeys, { at: path });
      }
    });
  };

  const rejectOne = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (readOnly) return;
    const path = editor.api.findPath(leaf);
    if (!path) return;
    runWithoutSuggestions(() => {
      if (isIns) {
        editor.tf.removeNodes({ at: path });
      } else {
        const unsetKeys = ['suggestion', 'suggestionData', 'suggestionInsertion', 'suggestionDeletion', ...sugKeys];
        editor.tf.unsetNodes(unsetKeys, { at: path });
      }
    });
  };

  return (
    <PlateLeaf
      {...props}
      className={`plate-sug-leaf ${isDel ? 'is-del plate-sug-del' : 'is-ins plate-sug-ins'}`}
      title={isDel ? '修订建议（删除）— 悬停可接受/拒绝' : '修订建议（新增）— 悬停可接受/拒绝'}
    >
      {children}
      {!readOnly && (
        <span className="plate-sug-actions" contentEditable={false}>
          <button type="button" className="psug-ok" onMouseDown={acceptOne} title="接受此条修订">
            <Check size={10} />
          </button>
          <button type="button" className="psug-no" onMouseDown={rejectOne} title="拒绝此条修订">
            <X size={10} />
          </button>
        </span>
      )}
    </PlateLeaf>
  );
}

export function CommentLeaf(props: any) {
  const { leaf, children } = props;
  const { setActiveDiscussionId } = usePlateWorkbench();
  const commentKey = Object.keys(leaf || {}).find((k) => k.startsWith('comment_'));
  const discId = commentKey ? commentKey.replace(/^comment_/, '') : String(leaf?.commentId || '');

  return (
    <PlateLeaf
      {...props}
      className="plate-comment-leaf"
      title="行内批注（点击查看讨论线程）"
      onClick={(e: React.MouseEvent) => {
        if (discId) {
          e.stopPropagation();
          setActiveDiscussionId(discId);
        }
      }}
    >
      {children}
      <MessageSquare size={10} className="plate-comment-ico" />
    </PlateLeaf>
  );
}

export function StyledLeaf(props: any) {
  const { leaf, children } = props;
  const st: React.CSSProperties = {};
  const safeColor = sanitizeCssColor(leaf?.color);
  const safeBg = sanitizeCssColor(leaf?.backgroundColor);
  const safeFs = sanitizeCssFontSize(leaf?.fontSize);
  const safeFf = sanitizeCssFontFamily(leaf?.fontFamily);
  if (safeColor) st.color = safeColor;
  if (safeBg) st.backgroundColor = safeBg;
  if (safeFs) st.fontSize = safeFs;
  if (safeFf) st.fontFamily = safeFf;
  const isFind = Boolean(leaf?.findReplace);

  let content = children;
  if (leaf?.bold) content = <strong>{content}</strong>;
  if (leaf?.italic) content = <em>{content}</em>;
  if (leaf?.underline) content = <u>{content}</u>;
  if (leaf?.strikethrough) content = <s>{content}</s>;
  if (leaf?.superscript) content = <sup>{content}</sup>;
  if (leaf?.subscript) content = <sub>{content}</sub>;
  if (leaf?.code) content = <code className="plate-inline-code">{content}</code>;

  return (
    <PlateLeaf {...props} style={st} className={isFind ? 'plate-find-hit' : undefined}>
      {content}
    </PlateLeaf>
  );
}
