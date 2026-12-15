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
} from 'lucide-react';
import { usePlateWorkbench } from '../context';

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

export function CalloutElement(props: any) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  const icon = props.element?.icon || '💡';
  const icons = ['💡', '⚠️', '📌', '✅', '📏'];

  const cycleIcon = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (readOnly) return;
    const next = icons[(icons.indexOf(icon) + 1) % icons.length];
    const path = editor.api.findPath(props.element);
    if (path) editor.tf.setNodes({ icon: next } as any, { at: path });
  };

  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-callout-el" data-plate-callout="true">
        <button
          type="button"
          className="plate-callout-icon"
          contentEditable={false}
          onClick={cycleIcon}
          title="点击切换提示框图标"
        >
          {icon}
        </button>
        <div className="plate-callout-body">{props.children}</div>
      </PlateElement>
    </DraggableBlockWrapper>
  );
}

export function ToggleElement(props: any) {
  const [open, setOpen] = useState(Boolean(props.element?.open ?? true));
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-toggle-el">
        <button
          type="button"
          className="plate-toggle-btn"
          contentEditable={false}
          onClick={(e) => {
            e.preventDefault();
            setOpen((v) => !v);
          }}
        >
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <div className={`plate-toggle-text ${open ? 'is-open' : 'is-closed'}`}>{props.children}</div>
      </PlateElement>
    </DraggableBlockWrapper>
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

/* ==================== TABLES WITH MERGE / SPLIT / ROW / COL TOOLBAR ==================== */

function TableActionToolbar({ element }: { element: any }) {
  const editor = useEditorRef();
  const readOnly = useReadOnly();
  let canMerge = false;
  let canSplit = false;
  try {
    const ms = useTableMergeState();
    canMerge = Boolean(ms?.canMerge);
    canSplit = Boolean(ms?.canSplit);
  } catch (_) {}

  if (readOnly) return null;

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
      else if (op === 'split') tf.table?.unmerge?.();
      else if (op === 'delTable') tf.remove?.table?.();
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
        title="合并框选单元格 (colspan/rowspan)"
      >
        <Merge size={11} /> 合并单元格
      </button>
      <button
        type="button"
        className={`ptb-btn ${canSplit ? 'ptb-accent' : ''}`}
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
    return tex;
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
  const rendered = useMemo(() => renderKatexSafe(tex || 'x', false), [tex]);

  return (
    <PlateElement
      {...props}
      as="span"
      attributes={{ ...props.attributes, contentEditable: false }}
      className="plate-inline-math"
      title={readOnly ? tex : `行内公式：${tex}（点击修改）`}
      onClick={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        if (readOnly) return;
        const next = window.prompt('编辑 LaTeX 行内公式：', tex);
        if (next !== null && next.trim()) {
          const path = editor.api.findPath(props.element);
          if (path) editor.tf.setNodes({ texExpression: next.trim() } as any, { at: path });
        }
      }}
    >
      <span dangerouslySetInnerHTML={{ __html: rendered }} />
      {props.children}
    </PlateElement>
  );
}

export function LinkElement(props: any) {
  const url = String(props.element?.url || '#');
  return (
    <PlateElement
      {...props}
      as="a"
      attributes={{
        ...props.attributes,
        href: url,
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
      📅 {d}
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
  const url = String(props.element?.url || '');
  return (
    <DraggableBlockWrapper element={props.element}>
      <PlateElement {...props} className="plate-img-wrap">
        <figure contentEditable={false} className="plate-figure-el">
          {url ? <img src={url} alt="" className="plate-img" /> : <div className="plate-img-empty">图片占位</div>}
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
        📑 文内小节目录（导出 Word 时自动生成规范目录）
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

  // Detect Plate suggestion marks (both official suggestion_<id> and custom suggestionInsertion/Deletion)
  const sugKey = Object.keys(leaf || {}).find((k) => k.startsWith('suggestion_'));
  const sugObj = sugKey ? leaf[sugKey] : null;
  const isDel = Boolean(leaf?.suggestionDeletion || sugObj?.type === 'remove');
  const isIns = Boolean(leaf?.suggestionInsertion || sugObj?.type === 'insert' || (!isDel && leaf?.suggestion));

  const acceptOne = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (readOnly) return;
    const path = editor.api.findPath(leaf);
    if (!path) return;
    if (isDel) {
      editor.tf.removeNodes({ at: path });
    } else {
      const unsetProps: Record<string, any> = {
        suggestion: null,
        suggestionInsertion: null,
        suggestionDeletion: null,
      };
      if (sugKey) unsetProps[sugKey] = null;
      editor.tf.unsetNodes(Object.keys(unsetProps), { at: path });
    }
  };

  const rejectOne = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (readOnly) return;
    const path = editor.api.findPath(leaf);
    if (!path) return;
    if (isIns) {
      editor.tf.removeNodes({ at: path });
    } else {
      const unsetProps: Record<string, any> = {
        suggestion: null,
        suggestionInsertion: null,
        suggestionDeletion: null,
      };
      if (sugKey) unsetProps[sugKey] = null;
      editor.tf.unsetNodes(Object.keys(unsetProps), { at: path });
    }
  };

  return (
    <PlateLeaf
      {...props}
      className={`plate-sug-leaf ${isDel ? 'is-del' : 'is-ins'}`}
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
  if (leaf?.color) st.color = leaf.color;
  if (leaf?.backgroundColor) st.backgroundColor = leaf.backgroundColor;
  if (leaf?.fontSize) st.fontSize = leaf.fontSize;
  if (leaf?.fontFamily) st.fontFamily = leaf.fontFamily;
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
