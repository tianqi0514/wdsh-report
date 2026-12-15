import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Plate, PlateContent, usePlateEditor } from 'platejs/react';
import { cleanDocx } from '@platejs/docx';
import { Sparkles, Bold, Italic, Underline, MessageSquarePlus, Lock, Slash, Check, X } from 'lucide-react';
import { buildFull34KitPlugins } from './plugins/editorKit';
import { deserializeHtmlToPlate, NODE_TYPES, serializePlateToHtml } from './htmlCodec';
import { AIMenuOverlay, type PlateAiTool } from './components/AIMenuOverlay';
import { BlockDiscussionsStrip } from './components/DiscussionPopover';
import { usePlateWorkbench, type PlateBlockHandle } from './context';
import type { BlockRecord, FormatState } from './types';

function readEditorFormatState(editor: any, locked: boolean, suggestionMode: boolean): FormatState {
  const marks = (editor?.api?.marks?.() || {}) as Record<string, any>;
  let blockType = 'p';
  let align = 'left';
  let lineHeight = '';
  let inTable = false;

  try {
    const entry = editor?.api?.above?.({ match: (n: any) => editor.api.isBlock(n) });
    if (entry && entry[0]) {
      const node = entry[0] as any;
      blockType = node.type || 'p';
      align = node.align || 'left';
      lineHeight = node.lineHeight ? String(node.lineHeight) : '';
    }
    inTable = Boolean(editor?.api?.some?.({ match: { type: 'table' } }));
  } catch (_) {}

  const history = editor?.history || { undos: [], redos: [] };
  return {
    bold: Boolean(marks.bold),
    italic: Boolean(marks.italic),
    underline: Boolean(marks.underline),
    strikethrough: Boolean(marks.strikethrough),
    superscript: Boolean(marks.superscript),
    subscript: Boolean(marks.subscript),
    code: Boolean(marks.code),
    blockType,
    align,
    lineHeight,
    fontSize: marks.fontSize ? String(marks.fontSize) : '',
    fontFamily: marks.fontFamily ? String(marks.fontFamily) : '',
    color: marks.color ? String(marks.color) : '',
    backgroundColor: marks.backgroundColor ? String(marks.backgroundColor) : '',
    inTable,
    suggestionMode,
    canUndo: Array.isArray(history.undos) && history.undos.length > 0,
    canRedo: Array.isArray(history.redos) && history.redos.length > 0,
    locked,
  };
}

function hasAnySuggestionMarks(nodes: any[]): boolean {
  const walk = (arr: any[]): boolean => {
    for (const n of arr || []) {
      if (!n) continue;
      if (typeof n.text === 'string') {
        if (n.suggestion || n.suggestionInsertion || n.suggestionDeletion) return true;
        if (Object.keys(n).some((k) => k.startsWith('suggestion_'))) return true;
      } else if (Array.isArray(n.children) && walk(n.children)) {
        return true;
      }
    }
    return false;
  };
  return walk(nodes);
}

function resolveAllSuggestionsInEditor(editor: any, accept: boolean): void {
  const walkAndTransform = (nodes: any[]): any[] => {
    const out: any[] = [];
    for (const n of nodes || []) {
      if (!n) continue;
      if (typeof n.text === 'string') {
        const sugKey = Object.keys(n).find((k) => k.startsWith('suggestion_'));
        const sugObj = sugKey ? n[sugKey] : null;
        const isDel = Boolean(n.suggestionDeletion || sugObj?.type === 'remove');
        const isIns = Boolean(n.suggestionInsertion || sugObj?.type === 'insert' || (!isDel && n.suggestion));
        if (isDel || isIns) {
          const dropNode = (accept && isDel) || (!accept && isIns);
          if (dropNode) continue;
          const clean: any = { ...n };
          delete clean.suggestion;
          delete clean.suggestionInsertion;
          delete clean.suggestionDeletion;
          if (sugKey) delete clean[sugKey];
          out.push(clean);
        } else {
          out.push(n);
        }
      } else if (Array.isArray(n.children)) {
        const nextChildren = walkAndTransform(n.children);
        out.push({
          ...n,
          children: nextChildren.length ? nextChildren : [{ text: '' }],
        });
      } else {
        out.push(n);
      }
    }
    return out;
  };

  const next = walkAndTransform(editor.children);
  editor.tf.setValue(next.length ? next : [{ type: NODE_TYPES.p, children: [{ text: '' }] }]);
}

function replaceTextInNodes(
  nodes: any[],
  find: string,
  replace: string,
  replaceAll: boolean
): { nodes: any[]; count: number } {
  let count = 0;
  const walk = (arr: any[]): any[] =>
    (arr || []).map((n) => {
      if (!n) return n;
      if (typeof n.text === 'string') {
        if (!replaceAll && count > 0) return n;
        if (!n.text.includes(find)) return n;
        if (replaceAll) {
          const parts = n.text.split(find);
          count += parts.length - 1;
          return { ...n, text: parts.join(replace) };
        }
        count += 1;
        return { ...n, text: n.text.replace(find, replace) };
      }
      if (Array.isArray(n.children)) {
        return { ...n, children: walk(n.children) };
      }
      return n;
    });
  return { nodes: walk(nodes), count };
}

export function PlateBlockEditor({ block }: { block: BlockRecord }) {
  const {
    projectId,
    chapterId,
    slotMap,
    callbacks,
    handlesRef,
    setActiveBlockId,
    setActiveFormat,
    addDiscussion,
    setActiveDiscussionId,
    setFindOpen,
    suggestionMode,
    setSuggestionMode,
  } = usePlateWorkbench();

  const locked = Boolean(block.locked);
  const initialNodes = useMemo(
    () => deserializeHtmlToPlate(block.html_content || ''),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [block.id]
  );

  const baselineHtmlRef = useRef<string>('');
  const lastServerHtmlRef = useRef<string>(block.html_content || '');
  const dirtyRef = useRef<boolean>(false);
  const suggestionModeRef = useRef<boolean>(suggestionMode);
  suggestionModeRef.current = suggestionMode;

  const [aiMenuOpen, setAiMenuOpen] = useState(false);
  const [aiInitialTool, setAiInitialTool] = useState<PlateAiTool>('edit');
  const [aiInitialPrompt, setAiInitialPrompt] = useState('');
  const [selectedText, setSelectedText] = useState('');
  const [floatRect, setFloatRect] = useState<{ left: number; top: number } | null>(null);
  const [hasSuggestions, setHasSuggestions] = useState(false);
  const [commentComposerOpen, setCommentComposerOpen] = useState(false);
  const [commentDraft, setCommentDraft] = useState('');
  const [commentAnchor, setCommentAnchor] = useState('');
  const commentSelectionRef = useRef<any>(null);
  const commentInputRef = useRef<HTMLInputElement>(null);

  const plugins = useMemo(
    () =>
      buildFull34KitPlugins({
        projectId,
        chapterId,
        blockId: block.id,
        locked,
      }),
    [projectId, chapterId, block.id, locked]
  );

  const editor = usePlateEditor({
    id: `plate-${projectId}-${block.id}`,
    plugins,
    value: initialNodes,
  }) as any;

  // Record clean serialized baseline right after mount so pure focus/blur NEVER fires false PATCH/lock!
  useEffect(() => {
    const { html } = serializePlateToHtml(editor.children, slotMap);
    baselineHtmlRef.current = html;
    lastServerHtmlRef.current = block.html_content || '';
    dirtyRef.current = false;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [block.id]);

  // Sync external server updates (e.g., AI write chapter, acceptSuggestion, recalc) when not dirty
  useEffect(() => {
    const serverHtml = block.html_content || '';
    if (serverHtml !== lastServerHtmlRef.current && !dirtyRef.current) {
      lastServerHtmlRef.current = serverHtml;
      const nextNodes = deserializeHtmlToPlate(serverHtml);
      try {
        editor.tf.setValue(nextNodes);
        const { html } = serializePlateToHtml(nextNodes, slotMap);
        baselineHtmlRef.current = html;
      } catch (_) {}
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [block.html_content]);

  // Keep SuggestionPlugin option synced with global Track Changes toggle
  useEffect(() => {
    try {
      editor.setOption({ key: 'suggestion' } as any, 'isSuggesting', suggestionMode);
    } catch (_) {}
  }, [editor, suggestionMode]);

  const flushSave = useCallback(async () => {
    if (!dirtyRef.current || locked) return;
    const { html, slotKeys, refIds } = serializePlateToHtml(editor.children, slotMap);
    if (html === baselineHtmlRef.current) {
      dirtyRef.current = false;
      callbacks.onDirtyChange?.(block.id, false);
      return;
    }
    dirtyRef.current = false;
    baselineHtmlRef.current = html;
    lastServerHtmlRef.current = html;
    callbacks.onDirtyChange?.(block.id, false);
    await callbacks.onSaveBlock?.(block.id, html, { slotKeys, refIds });
  }, [block.id, callbacks, editor, locked, slotMap]);

  const markDirtyAndSync = useCallback(() => {
    const { html } = serializePlateToHtml(editor.children, slotMap);
    const isNowDirty = html !== baselineHtmlRef.current;
    dirtyRef.current = isNowDirty;
    callbacks.onDirtyChange?.(block.id, isNowDirty);
    setHasSuggestions(hasAnySuggestionMarks(editor.children));
    setActiveFormat(readEditorFormatState(editor, locked, suggestionModeRef.current));
  }, [block.id, callbacks, editor, locked, setActiveFormat, slotMap]);

  const openAiMenu = useCallback(
    (initialTool?: string, initialPrompt?: string) => {
      let selTxt = '';
      try {
        if (editor.selection) {
          selTxt = editor.api.string(editor.selection) || '';
        }
      } catch (_) {}
      setSelectedText(selTxt.trim());
      setAiInitialTool((initialTool as PlateAiTool) || (selTxt.trim() ? 'edit' : 'generate'));
      setAiInitialPrompt(initialPrompt || '');
      setFloatRect(null);
      setAiMenuOpen(true);
    },
    [editor]
  );

  const addCommentOnSelection = useCallback(() => {
    let anchorText = '';
    try {
      if (editor.selection) {
        anchorText = (editor.api.string(editor.selection) || '').trim();
        commentSelectionRef.current = editor.selection;
      } else {
        commentSelectionRef.current = null;
      }
    } catch (_) {
      commentSelectionRef.current = null;
    }
    setCommentAnchor(anchorText || block.title || '');
    setCommentDraft('');
    setFloatRect(null);
    setCommentComposerOpen(true);
    setTimeout(() => commentInputRef.current?.focus(), 25);
  }, [block.title, editor]);

  const submitInlineComment = useCallback(() => {
    const text = commentDraft.trim();
    if (!text) return;
    const discId = `disc_${Date.now()}`;
    if (!locked && commentSelectionRef.current) {
      try {
        editor.tf.select(commentSelectionRef.current);
        editor.tf.addMark(`comment_${discId}`, true);
        editor.tf.addMark('comment', true);
      } catch (_) {}
    }
    addDiscussion({
      id: discId,
      blockId: block.id,
      anchorText: commentAnchor || block.title || '',
      resolved: false,
      comments: [
        {
          id: `cm_${Date.now()}`,
          author: '项目总工',
          text,
          createdAt: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
        },
      ],
    });
    setActiveDiscussionId(discId);
    setCommentDraft('');
    setCommentComposerOpen(false);
    callbacks.onNotify?.('✓ 已添加行内批注');
  }, [addDiscussion, block.id, block.title, callbacks, commentAnchor, commentDraft, editor, locked, setActiveDiscussionId]);

  const execCmd = useCallback(
    (cmd: string, payload?: any): boolean => {
      const tf = editor.tf as any;
      if (cmd === 'undo') {
        if (locked) {
          callbacks.onNotify?.('🔒 段落已锁定，请先解锁再撤销');
          return false;
        }
        try {
          editor.undo();
          markDirtyAndSync();
          return true;
        } catch {
          return false;
        }
      }
      if (cmd === 'redo') {
        if (locked) return false;
        try {
          editor.redo();
          markDirtyAndSync();
          return true;
        } catch {
          return false;
        }
      }
      if (cmd === 'ai:openMenu') {
        openAiMenu(payload?.tool || 'edit', payload?.prompt || '');
        return true;
      }

      if (locked) {
        callbacks.onNotify?.('🔒 当前段落已人工锁定（V7 保护），请先解锁后再编辑或插入');
        return false;
      }

      try {
        // Ensure selection exists inside editor when triggered from toolbar
        if (!editor.selection && editor.children.length > 0) {
          tf.select(editor.api.end([editor.children.length - 1]));
        }

        if (['bold', 'italic', 'underline', 'strikethrough', 'superscript', 'subscript', 'code'].includes(cmd)) {
          tf.toggleMark(cmd);
        } else if (cmd === 'color' || cmd === 'backgroundColor' || cmd === 'fontSize' || cmd === 'fontFamily') {
          if (payload) tf.addMark(cmd, payload);
          else tf.removeMark(cmd);
        } else if (cmd === 'heading') {
          const target = String(payload || 'p').toLowerCase();
          const type = ['p', 'h2', 'h3', 'h4', 'blockquote'].includes(target) ? target : 'p';
          tf.setNodes({ type });
        } else if (cmd === 'align') {
          const al = String(payload || 'left');
          tf.setNodes({ align: al === 'left' ? undefined : al });
        } else if (cmd === 'lineHeight') {
          tf.setNodes({ lineHeight: payload || undefined });
        } else if (cmd === 'ul' || cmd === 'ol') {
          if (tf.toggle?.list) {
            tf.toggle.list({ type: cmd });
          } else {
            tf.insertNodes({
              type: cmd,
              children: [{ type: NODE_TYPES.li, children: [{ type: NODE_TYPES.lic, children: [{ text: '列表项' }] }] }],
            });
          }
        } else if (cmd === 'table:insert') {
          if (tf.insert?.table) {
            tf.insert.table({ rowCount: 3, colCount: 3, header: true });
          } else {
            tf.insertNodes({
              type: NODE_TYPES.table,
              children: [
                {
                  type: NODE_TYPES.tr,
                  children: [
                    { type: NODE_TYPES.th, children: [{ type: NODE_TYPES.p, children: [{ text: '指标项' }] }] },
                    { type: NODE_TYPES.th, children: [{ type: NODE_TYPES.p, children: [{ text: '设计标准' }] }] },
                    { type: NODE_TYPES.th, children: [{ type: NODE_TYPES.p, children: [{ text: '本项目值' }] }] },
                  ],
                },
                {
                  type: NODE_TYPES.tr,
                  children: [
                    { type: NODE_TYPES.td, children: [{ type: NODE_TYPES.p, children: [{ text: '示例项' }] }] },
                    { type: NODE_TYPES.td, children: [{ type: NODE_TYPES.p, children: [{ text: '现行强条' }] }] },
                    { type: NODE_TYPES.td, children: [{ type: NODE_TYPES.p, children: [{ text: '满足要求' }] }] },
                  ],
                },
              ],
            });
          }
        } else if (cmd === 'table:mergeCells') {
          tf.table?.merge?.();
        } else if (cmd === 'table:splitCell') {
          tf.table?.unmerge?.();
        } else if (cmd === 'table:addRow') {
          tf.insert?.tableRow?.();
        } else if (cmd === 'table:delRow') {
          tf.remove?.tableRow?.();
        } else if (cmd === 'table:addCol') {
          tf.insert?.tableColumn?.();
        } else if (cmd === 'table:delCol') {
          tf.remove?.tableColumn?.();
        } else if (cmd === 'insert:callout') {
          tf.insertNodes({
            type: NODE_TYPES.callout,
            icon: '💡',
            children: [{ text: '核心合规提示：在此补充强条核验要点或专项审查结论。' }],
          });
        } else if (cmd === 'insert:toggle') {
          tf.insertNodes({
            type: NODE_TYPES.toggle,
            open: true,
            children: [{ text: '展开查看测算明细与补充说明' }],
          });
        } else if (cmd === 'insert:columns') {
          tf.insertNodes({
            type: NODE_TYPES.column_group,
            children: [
              { type: NODE_TYPES.column, width: '50%', children: [{ type: NODE_TYPES.p, children: [{ text: '左栏方案要点' }] }] },
              { type: NODE_TYPES.column, width: '50%', children: [{ type: NODE_TYPES.p, children: [{ text: '右栏经济对比' }] }] },
            ],
          });
        } else if (cmd === 'insert:equation') {
          tf.insertNodes({
            type: NODE_TYPES.equation,
            texExpression: 'FAR = \\frac{S_{\\text{地上}}}{A_{\\text{净用地}}} \\le 1.25',
            children: [{ text: '' }],
          });
        } else if (cmd === 'insert:link') {
          const url = window.prompt('请输入外部参考链接 URL（https://...）：', 'https://');
          if (!url || !url.trim()) return false;
          tf.insertNodes({
            type: NODE_TYPES.a,
            url: url.trim(),
            children: [{ text: url.trim() }],
          });
        } else if (cmd === 'insert:date') {
          tf.insertNodes({
            type: NODE_TYPES.date,
            date: new Date().toISOString().slice(0, 10),
            children: [{ text: '' }],
          });
        } else if (cmd === 'insert:hr') {
          tf.insertNodes({ type: NODE_TYPES.hr, children: [{ text: '' }] });
        } else if (cmd === 'insertSlotChip' && payload?.slotKey) {
          tf.insertNodes([
            {
              type: NODE_TYPES.slot_chip,
              slotKey: payload.slotKey,
              fallbackText: payload.valueText || payload.slotKey,
              children: [{ text: '' }],
            },
            { text: ' ' },
          ]);
        } else if (cmd === 'insertCitePill' && (payload?.refId || payload?.refCode || payload?.label)) {
          tf.insertNodes([
            {
              type: NODE_TYPES.cite_pill,
              refId: payload.refId || '',
              refCode: payload.refCode || '',
              clauseNo: payload.clauseNo || '',
              label: payload.label || payload.refCode || payload.refId,
              children: [{ text: '' }],
            },
            { text: ' ' },
          ]);
        } else if (cmd === 'find:replaceOne' || cmd === 'find:replaceAll') {
          const { nodes, count } = replaceTextInNodes(
            editor.children,
            String(payload?.find || ''),
            String(payload?.replace ?? ''),
            cmd === 'find:replaceAll'
          );
          if (count === 0) return false;
          tf.setValue(nodes);
        } else {
          return false;
        }

        markDirtyAndSync();
        // Immediately persist toolbar/insert operations cleanly
        if (
          cmd === 'insertSlotChip' ||
          cmd === 'insertCitePill' ||
          cmd.startsWith('table:') ||
          cmd.startsWith('insert:') ||
          cmd.startsWith('find:') ||
          ['bold', 'italic', 'underline', 'strikethrough', 'heading', 'align', 'ul', 'ol'].includes(cmd)
        ) {
          setTimeout(() => {
            flushSave();
          }, 30);
        }
        return true;
      } catch (err) {
        console.warn('[PlateBlockEditor] exec error:', cmd, err);
        return false;
      }
    },
    [callbacks, editor, flushSave, locked, markDirtyAndSync, openAiMenu]
  );

  // Register handle into shared workbench registry
  useEffect(() => {
    const handle: PlateBlockHandle = {
      blockId: block.id,
      editor,
      getHtml: () => serializePlateToHtml(editor.children, slotMap),
      getFormatState: () => readEditorFormatState(editor, locked, suggestionModeRef.current),
      exec: execCmd,
      focus: () => {
        try {
          editor.tf.focus();
        } catch (_) {}
      },
      openAiMenu,
      toggleFindBar: () => setFindOpen(true),
      addCommentOnSelection,
      toggleSuggestionMode: () => {
        const next = !suggestionModeRef.current;
        try {
          editor.setOption({ key: 'suggestion' } as any, 'isSuggesting', next);
        } catch (_) {}
        return next;
      },
      isDirty: () => dirtyRef.current,
      flushSave,
    };
    handlesRef.current.set(block.id, handle);
    return () => {
      handlesRef.current.delete(block.id);
    };
  }, [
    addCommentOnSelection,
    block.id,
    editor,
    execCmd,
    flushSave,
    handlesRef,
    locked,
    openAiMenu,
    setFindOpen,
    slotMap,
  ]);

  // Update floating selection toolbar position on mouseup inside this block
  const updateSelectionBubble = useCallback(() => {
    if (locked || aiMenuOpen) {
      setFloatRect(null);
      return;
    }
    const domSel = window.getSelection();
    const txt = domSel ? domSel.toString().trim() : '';
    if (!domSel || domSel.rangeCount === 0 || txt.length < 2) {
      setFloatRect(null);
      return;
    }
    const r = domSel.getRangeAt(0).getBoundingClientRect();
    if (r.width > 0) {
      setSelectedText(txt);
      setFloatRect({
        left: Math.max(16, Math.min(r.left + r.width / 2 - 185, window.innerWidth - 386)),
        top: Math.max(66, r.top - 44),
      });
    } else {
      setFloatRect(null);
    }
  }, [aiMenuOpen, locked]);

  const handleKeyDown = (e: React.KeyboardEvent) => {
    // ⌘J / Ctrl+J -> Official Plate AI Command Menu!
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'j') {
      e.preventDefault();
      e.stopPropagation();
      openAiMenu();
      return;
    }
    // ⌘F / Ctrl+F -> Plate Find & Replace Bar!
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'f') {
      e.preventDefault();
      e.stopPropagation();
      setFindOpen(true);
      return;
    }
    // ⌘S / Ctrl+S -> Instant save!
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      e.stopPropagation();
      flushSave().then(() => callbacks.onNotify?.('✓ 已保存当前段落'));
      return;
    }
    // `/` -> Trigger 13 engineering slash commands cleanly!
    if (e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey && !locked) {
      const domSel = window.getSelection();
      const rect =
        domSel && domSel.rangeCount
          ? domSel.getRangeAt(0).getBoundingClientRect()
          : (e.currentTarget as HTMLElement).getBoundingClientRect();
      e.preventDefault();
      callbacks.onSlashTrigger?.(block.id, rect);
      return;
    }
    // Track Changes mode: intercept typing/backspace to emit green/red suggestion marks cleanly
    if (suggestionModeRef.current && !locked && !e.metaKey && !e.ctrlKey && !e.altKey) {
      if (e.key === 'Backspace' && editor.selection) {
        try {
          const selTxt = editor.api.string(editor.selection);
          if (selTxt && selTxt.length > 0) {
            e.preventDefault();
            editor.tf.addMark('suggestion', true);
            editor.tf.addMark('suggestionDeletion', true);
            markDirtyAndSync();
            return;
          }
        } catch (_) {}
      } else if (e.key.length === 1) {
        try {
          editor.tf.addMark('suggestion', true);
          editor.tf.addMark('suggestionInsertion', true);
        } catch (_) {}
      }
    }
  };

  // Word (.docx) clean paste handler powered by @platejs/docx cleanDocx!
  const handlePaste = (e: React.ClipboardEvent) => {
    if (locked) return;
    const htmlData = e.clipboardData?.getData('text/html') || '';
    if (!htmlData) return;
    // Detect Word / WPS / rich HTML paste (mso-*, urn:schemas-microsoft-com, <table, <ul, <ol)
    const isWordOrRich = /mso-|schemas-microsoft-com|<table\b|<[uo]l\b|<h[1-6]\b/i.test(htmlData);
    if (!isWordOrRich) return;
    e.preventDefault();
    try {
      const rtfData = e.clipboardData?.getData('text/rtf') || '';
      const cleanedHtml = cleanDocx(htmlData, rtfData) || htmlData;
      const nodes = deserializeHtmlToPlate(cleanedHtml);
      if (nodes.length) {
        (editor.tf as any).insertNodes(nodes);
        markDirtyAndSync();
        callbacks.onNotify?.('✓ 已通过 @platejs/docx 洁净粘贴 Word 富文本（自动剔除 mso 脏样式）');
      }
    } catch (_) {
      const plain = e.clipboardData?.getData('text/plain') || '';
      if (plain) (editor.tf as any).insertText(plain);
    }
  };

  return (
    <div
      className={`plate-scope plate-block-shell ${locked ? 'is-locked-readonly' : ''}`}
      data-plate-mounted="1"
      data-plate-block-id={block.id}
    >
      {hasSuggestions && !locked && (
        <div className="plate-sug-banner" contentEditable={false} data-editor-chrome="1">
          <span>✎ 本段含 Track Changes 修订追踪标记</span>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              type="button"
              className="ptb-btn ptb-accent"
              onMouseDown={(e) => {
                e.preventDefault();
                resolveAllSuggestionsInEditor(editor, true);
                markDirtyAndSync();
                flushSave();
                callbacks.onNotify?.('✓ 已接受本段全部 Track Changes 修订并保存');
              }}
            >
              <Check size={11} /> 接受全部修订
            </button>
            <button
              type="button"
              className="ptb-btn ptb-danger"
              onMouseDown={(e) => {
                e.preventDefault();
                resolveAllSuggestionsInEditor(editor, false);
                markDirtyAndSync();
                flushSave();
                callbacks.onNotify?.('已拒绝本段全部 Track Changes 修订');
              }}
            >
              <X size={11} /> 拒绝全部
            </button>
          </div>
        </div>
      )}

      <Plate
        editor={editor}
        readOnly={locked}
        onChange={() => {
          markDirtyAndSync();
        }}
      >
        <PlateContent
          className="plate-editable-area"
          readOnly={locked}
          spellCheck={false}
          onFocus={() => {
            setActiveBlockId(block.id);
            const fmt = readEditorFormatState(editor, locked, suggestionModeRef.current);
            setActiveFormat(fmt);
            callbacks.onFocusBlock?.(block.id, fmt);
          }}
          onBlur={() => {
            setTimeout(() => {
              setFloatRect(null);
              flushSave();
            }, 120);
          }}
          onMouseUp={() => {
            setTimeout(updateSelectionBubble, 15);
          }}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
        />
      </Plate>

      {/* Floating Selection Toolbar (FloatingToolbarKit) */}
      {floatRect && !locked && (
        <div
          className="plate-floating-bar plate-scope"
          style={{ left: floatRect.left, top: floatRect.top }}
          contentEditable={false}
          data-editor-chrome="1"
          onMouseDown={(e) => e.preventDefault()}
        >
          <button
            type="button"
            className="pfb-btn pfb-ai"
            onClick={() => openAiMenu('edit')}
            title="唤起 DeepSeek AI 润色/合规改写选中内容 (⌘J)"
          >
            <Sparkles size={12} /> AI 改写
          </button>
          <span className="pfb-sep" />
          <button type="button" className="pfb-btn" onClick={() => execCmd('bold')} title="加粗">
            <Bold size={12} />
          </button>
          <button type="button" className="pfb-btn" onClick={() => execCmd('italic')} title="斜体">
            <Italic size={12} />
          </button>
          <button type="button" className="pfb-btn" onClick={() => execCmd('underline')} title="下划线">
            <Underline size={12} />
          </button>
          <span className="pfb-sep" />
          <button type="button" className="pfb-btn" onClick={addCommentOnSelection} title="添加行内批注">
            <MessageSquarePlus size={12} /> 批注
          </button>
          <button
            type="button"
            className="pfb-btn"
            onClick={() => {
              const t = selectedText;
              setFloatRect(null);
              if (t) callbacks.onAskCopilot?.(t, block.id);
            }}
            title="发送选中段落到右侧 AI 副驾"
          >
            💬 副驾
          </button>
          <button
            type="button"
            className="pfb-btn"
            onClick={() => {
              setFloatRect(null);
              callbacks.onToggleBlockLock?.(block.id);
            }}
            title="锁定本段"
          >
            <Lock size={12} />
          </button>
          <button
            type="button"
            className="pfb-btn"
            onClick={(e) => {
              const rect = e.currentTarget.getBoundingClientRect();
              setFloatRect(null);
              callbacks.onSlashTrigger?.(block.id, rect);
            }}
            title="呼出 13 条快捷命令"
          >
            <Slash size={12} />
          </button>
        </div>
      )}

      {/* Official Plate AI Command Menu (⌘J) */}
      <AIMenuOverlay
        open={aiMenuOpen}
        onClose={() => setAiMenuOpen(false)}
        blockId={block.id}
        blockTitle={block.title || block.id}
        locked={locked}
        editor={editor}
        selectedText={selectedText}
        initialTool={aiInitialTool}
        initialPrompt={aiInitialPrompt}
        onCommitEdit={(newNodes) => {
          if (locked) return;
          try {
            editor.tf.setValue(newNodes);
            dirtyRef.current = true;
            markDirtyAndSync();
            flushSave();
          } catch (_) {}
        }}
      />

      {/* Inline Comment Composer (replaces window.prompt for iframe-safe UX!) */}
      {commentComposerOpen && (
        <div
          className="plate-comment-composer"
          contentEditable={false}
          data-editor-chrome="1"
          onMouseDown={(e) => e.stopPropagation()}
        >
          <div className="plate-comment-composer-head">
            <span>💬 添加行内批注{commentAnchor ? ` · 「${commentAnchor.slice(0, 36)}」` : ''}</span>
            <button
              type="button"
              className="plate-ai-close"
              onClick={() => setCommentComposerOpen(false)}
              title="取消 (Esc)"
            >
              <X size={13} />
            </button>
          </div>
          <div className="plate-comment-composer-row">
            <input
              ref={commentInputRef}
              type="text"
              className="plate-comment-composer-input"
              value={commentDraft}
              onChange={(e) => setCommentDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  submitInlineComment();
                } else if (e.key === 'Escape') {
                  e.preventDefault();
                  setCommentComposerOpen(false);
                }
              }}
              placeholder="输入批注意见（如：核对 GB 50099 控高要求并补充日照分析）…"
            />
            <button
              type="button"
              className="ptb-btn ptb-accent"
              onClick={submitInlineComment}
              disabled={!commentDraft.trim()}
            >
              提交批注
            </button>
            <button
              type="button"
              className="ptb-btn"
              onClick={() => setCommentComposerOpen(false)}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {/* Inline Comments / Discussion Thread Strip */}
      <BlockDiscussionsStrip blockId={block.id} />
    </div>
  );
}
