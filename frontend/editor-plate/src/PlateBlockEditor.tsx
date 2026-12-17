import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Plate, PlateContent, usePlateEditor } from 'platejs/react';
import { CopilotPlugin } from '@platejs/ai/react';
import { cleanDocx } from '@platejs/docx';
import { Sparkles, Bold, Italic, Underline, MessageSquarePlus, Lock, Slash, Check, X, Link as LinkIcon } from 'lucide-react';
import { buildFull34KitPlugins } from './plugins/editorKit';
import { deserializeHtmlToPlate, NODE_TYPES, sanitizeLinkUrl, serializePlateToHtml } from './htmlCodec';
import { splitTableCellRobust } from './plugins/richElements';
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

const VOID_BLOCK_TYPES = new Set<string>([
  NODE_TYPES.equation,
  NODE_TYPES.hr,
  NODE_TYPES.img,
  NODE_TYPES.toc,
]);

function replaceAllEditorNodesWithUndo(editor: any, newNodes: any[]): void {
  const safeNodes =
    Array.isArray(newNodes) && newNodes.length
      ? newNodes
      : [{ type: NODE_TYPES.p, children: [{ text: '' }] }];
  try {
    const tf = editor.tf as any;
    const existingCount = Array.isArray(editor.children) ? editor.children.length : 0;
    tf.withoutNormalizing(() => {
      tf.insertNodes(safeNodes, { at: [existingCount] });
      for (let i = existingCount - 1; i >= 0; i -= 1) {
        tf.removeNodes({ at: [i] });
      }
    });
    const startPt = editor.api?.start?.([0]);
    if (startPt) tf.select(startPt);
  } catch {
    editor.tf.setValue(safeNodes);
  }
}

function ensureEditableParagraphAfterVoid(editor: any): void {
  const tf = editor.tf as any;
  const kids = Array.isArray(editor.children) ? editor.children : [];
  if (!kids.length) {
    tf.insertNodes({ type: NODE_TYPES.p, id: `pn_${Date.now().toString(36)}`, children: [{ text: '' }] }, { at: [0] });
    tf.select({ path: [0, 0], offset: 0 });
    return;
  }
  if (!editor.selection) {
    const lastIdx = kids.length - 1;
    const lastNode = kids[lastIdx];
    if (lastNode && VOID_BLOCK_TYPES.has(lastNode.type)) {
      const nextIdx = lastIdx + 1;
      tf.insertNodes({ type: NODE_TYPES.p, id: `pn_${Date.now().toString(36)}`, children: [{ text: '' }] }, { at: [nextIdx] });
      tf.select({ path: [nextIdx, 0], offset: 0 });
    } else {
      const endPt = editor.api?.end?.([lastIdx]);
      if (endPt) tf.select(endPt);
    }
    return;
  }
  const topIdx = editor.selection.anchor?.path?.[0];
  if (typeof topIdx !== 'number' || !kids[topIdx]) return;
  if (VOID_BLOCK_TYPES.has(kids[topIdx].type)) {
    const nextIdx = topIdx + 1;
    const nextNode = kids[nextIdx];
    if (nextNode && !VOID_BLOCK_TYPES.has(nextNode.type) && ['p', 'h2', 'h3', 'h4', 'blockquote'].includes(nextNode.type)) {
      const startPt = editor.api?.start?.([nextIdx]);
      if (startPt) {
        tf.select(startPt);
        return;
      }
    }
    tf.insertNodes({ type: NODE_TYPES.p, id: `pn_${Date.now().toString(36)}`, children: [{ text: '' }] }, { at: [nextIdx] });
    tf.select({ path: [nextIdx, 0], offset: 0 });
  }
}

function stripCommentMarkFromNodes(nodes: any[], discId: string): any[] {
  const key = `comment_${discId}`;
  return (nodes || []).map((n) => {
    if (!n) return n;
    if (typeof n.text === 'string') {
      if (!n[key] && n.commentId !== discId) return n;
      const next: any = { ...n };
      delete next[key];
      if (next.commentId === discId) delete next.commentId;
      const hasOtherComment = Object.keys(next).some((k) => k.startsWith('comment_')) || Boolean(next.commentId);
      if (!hasOtherComment) delete next.comment;
      return next;
    }
    if (Array.isArray(n.children)) {
      return { ...n, children: stripCommentMarkFromNodes(n.children, discId) };
    }
    return n;
  });
}

function resolveAllSuggestionsInEditor(editor: any, accept: boolean): void {
  const walkAndTransform = (nodes: any[]): any[] => {
    const out: any[] = [];
    for (const n of nodes || []) {
      if (!n) continue;
      if (typeof n.text === 'string') {
        const sugKeys = Object.keys(n).filter((k) => k.startsWith('suggestion_'));
        const isDel = Boolean(n.suggestionDeletion || sugKeys.some((k) => n[k]?.type === 'remove'));
        const isIns = Boolean(n.suggestionInsertion || sugKeys.some((k) => n[k]?.type === 'insert') || (!isDel && n.suggestion));
        if (isDel || isIns) {
          const dropNode = (accept && isDel) || (!accept && isIns);
          if (dropNode) continue;
          const clean: any = { ...n };
          delete clean.suggestion;
          delete clean.suggestionData;
          delete clean.suggestionInsertion;
          delete clean.suggestionDeletion;
          for (const k of sugKeys) delete clean[k];
          out.push(clean);
        } else {
          out.push(n);
        }
      } else if (Array.isArray(n.children)) {
        const nextChildren = walkAndTransform(n.children);
        const cleanBlock: any = {
          ...n,
          children: nextChildren.length ? nextChildren : [{ text: '' }],
        };
        delete cleanBlock.suggestion;
        out.push(cleanBlock);
      } else {
        out.push(n);
      }
    }
    return out;
  };

  const next = walkAndTransform(editor.children);
  const prevSuggesting = Boolean(editor.getOption?.({ key: 'suggestion' } as any, 'isSuggesting'));
  try {
    editor.setOption?.({ key: 'suggestion' } as any, 'isSuggesting', false);
    replaceAllEditorNodesWithUndo(editor, next.length ? next : [{ type: NODE_TYPES.p, children: [{ text: '' }] }]);
  } finally {
    try {
      editor.setOption?.({ key: 'suggestion' } as any, 'isSuggesting', prevSuggesting);
    } catch (_) {}
  }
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

export function PlateBlockEditor({
  block,
  htmlOverride,
}: {
  block: BlockRecord;
  htmlOverride?: string;
}) {
  const {
    projectId,
    chapterId,
    slotMap,
    callbacks,
    handlesRef,
    localHtmlOverridesRef,
    pendingFocusRef,
    pendingExecRef,
    setActiveBlockId,
    setActiveFormat,
    addDiscussion,
    setActiveDiscussionId,
    setFindOpen,
    suggestionMode,
  } = usePlateWorkbench();

  const locked = Boolean(block.locked);
  const effectiveInitialHtml = htmlOverride !== undefined ? htmlOverride : (block.html_content || '');
  const initialNodes = useMemo(
    () => deserializeHtmlToPlate(effectiveInitialHtml),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [block.id]
  );

  const lockedRef = useRef<boolean>(locked);
  lockedRef.current = locked;
  const isComposingRef = useRef<boolean>(false);
  const slotMapRef = useRef(slotMap);
  slotMapRef.current = slotMap;
  const callbacksRef = useRef(callbacks);
  callbacksRef.current = callbacks;
  const projectIdRef = useRef(projectId);
  projectIdRef.current = projectId;
  const chapterIdRef = useRef(chapterId);
  chapterIdRef.current = chapterId;

  const baselineHtmlRef = useRef<string>('');
  const lastServerHtmlRef = useRef<string>(block.html_content || '');
  const dirtyRef = useRef<boolean>(false);
  const blurTimerRef = useRef<number | null>(null);
  const copilotTimerRef = useRef<number | null>(null);
  const inflightSaveRef = useRef<Promise<boolean> | null>(null);
  const lastSelectionRef = useRef<any>(null);
  const lastTextSigRef = useRef<string>('');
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

  const [linkComposerOpen, setLinkComposerOpen] = useState(false);
  const [linkUrlDraft, setLinkUrlDraft] = useState('https://');
  const [linkTextDraft, setLinkTextDraft] = useState('');
  const [linkErr, setLinkErr] = useState('');
  const linkSelectionRef = useRef<any>(null);
  const linkUrlInputRef = useRef<HTMLInputElement>(null);

  const plugins = useMemo(
    () =>
      buildFull34KitPlugins({
        projectId,
        chapterId,
        blockId: block.id,
        lockedRef,
        isComposingRef,
      }),
    [projectId, chapterId, block.id]
  );

  const editor = usePlateEditor({
    id: `plate-${projectId}-${block.id}`,
    plugins,
    value: initialNodes,
  }) as any;

  // Record clean serialized baseline right after mount so pure focus/blur NEVER fires false PATCH/lock!
  useEffect(() => {
    const { html } = serializePlateToHtml(editor.children, slotMapRef.current);
    baselineHtmlRef.current = html;
    lastServerHtmlRef.current = block.html_content || '';
    lastTextSigRef.current = html;
    dirtyRef.current = false;
    return () => {
      if (blurTimerRef.current !== null) {
        window.clearTimeout(blurTimerRef.current);
        blurTimerRef.current = null;
      }
      if (copilotTimerRef.current !== null) {
        window.clearTimeout(copilotTimerRef.current);
        copilotTimerRef.current = null;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [block.id]);

  // [SYNC-05] Re-sync clean baseline when slotMap changes via updateSlots() so untouched blocks NEVER mark dirty!
  useEffect(() => {
    if (!dirtyRef.current) {
      try {
        const { html } = serializePlateToHtml(editor.children, slotMap);
        baselineHtmlRef.current = html;
        lastTextSigRef.current = html;
      } catch (_) {}
    }
  }, [slotMap, editor]);

  // [SYNC-09] Sync external server updates (e.g., AI write chapter, acceptSuggestion, recalc, restore) when not dirty
  useEffect(() => {
    const serverHtml = block.html_content || '';
    if (serverHtml !== lastServerHtmlRef.current && !dirtyRef.current) {
      lastServerHtmlRef.current = serverHtml;
      localHtmlOverridesRef.current.delete(block.id);
      const nextNodes = deserializeHtmlToPlate(serverHtml);
      try {
        editor.tf.setValue(nextNodes);
        const { html } = serializePlateToHtml(nextNodes, slotMapRef.current);
        baselineHtmlRef.current = html;
        lastTextSigRef.current = html;
      } catch (_) {}
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [block.html_content]);

  // Sync official @platejs/suggestion isSuggesting with global Track Changes toggle
  useEffect(() => {
    try {
      editor.setOption({ key: 'suggestion' } as any, 'isSuggesting', suggestionMode && !locked);
    } catch (_) {}
  }, [editor, suggestionMode, locked]);

  const clearCopilotTimer = useCallback(() => {
    if (copilotTimerRef.current !== null) {
      window.clearTimeout(copilotTimerRef.current);
      copilotTimerRef.current = null;
    }
  }, []);

  // [LIFE-P1-1] Reliable automatic Copilot GhostText trigger after Chinese IME / insert_text pause
  const scheduleCopilotAfterPause = useCallback(() => {
    clearCopilotTimer();
    if (lockedRef.current || isComposingRef.current) return;
    copilotTimerRef.current = window.setTimeout(() => {
      copilotTimerRef.current = null;
      if (lockedRef.current || isComposingRef.current) return;
      try {
        if (!editor.selection) return;
        if (editor.api?.isExpanded?.()) return;
        if (!editor.api?.isAt?.({ end: true })) return;
        const inTable = Boolean(
          editor.api?.above?.({
            match: (n: any) => n?.type === 'table' || n?.type === 'tr' || n?.type === 'td' || n?.type === 'th',
          })
        );
        if (inTable) return;
        const blockAbove = editor.api?.block?.();
        if (!blockAbove || !blockAbove[0] || typeof blockAbove[0].id !== 'string' || !blockAbove[0].id) return;
        if (!['p', 'h2', 'h3', 'h4', 'blockquote', 'lic'].includes(String(blockAbove[0].type || ''))) return;
        const text = String(editor.api?.string?.(blockAbove[1]) || '').trim();
        if (text.length < 6) return;
        const copOpts = editor.getOptions?.({ key: 'copilot' }) || {};
        if (copOpts.suggestionText || copOpts.isLoading) return;
        const triggerFn =
          editor.getApi?.(CopilotPlugin)?.copilot?.triggerSuggestion ||
          editor.api?.copilot?.triggerSuggestion;
        if (typeof triggerFn === 'function') {
          triggerFn();
        }
      } catch (_) {}
    }, 320);
  }, [clearCopilotTimer, editor]);

  // [RACE-01 / RACE-02 / RACE-03] Atomic flushSave: cancels blur timer, captures projectId/locked, NEVER clears dirty until save succeeds!
  const flushSave = useCallback(async (): Promise<boolean> => {
    if (blurTimerRef.current !== null) {
      window.clearTimeout(blurTimerRef.current);
      blurTimerRef.current = null;
    }
    if (inflightSaveRef.current) {
      try {
        await inflightSaveRef.current;
      } catch (_) {}
    }
    if (!dirtyRef.current || lockedRef.current) return true;
    const { html, slotKeys, refIds } = serializePlateToHtml(editor.children, slotMapRef.current);
    if (html === baselineHtmlRef.current) {
      dirtyRef.current = false;
      callbacksRef.current.onDirtyChange?.(block.id, false);
      return true;
    }
    // Preserve latest edited HTML for seamless static preview handoff
    localHtmlOverridesRef.current.set(block.id, html);
    const snapProjectId = projectIdRef.current;
    const snapChapterId = chapterIdRef.current;
    const snapLocked = lockedRef.current;

    const run = (async (): Promise<boolean> => {
      try {
        const res = await callbacksRef.current.onSaveBlock?.(block.id, html, {
          slotKeys,
          refIds,
          projectId: snapProjectId,
          chapterId: snapChapterId,
          locked: snapLocked,
        });
        if (res === false) {
          // Keep dirtyRef=true so recovery blur/flush retries without silent data loss!
          dirtyRef.current = true;
          callbacksRef.current.onDirtyChange?.(block.id, true);
          return false;
        }
        baselineHtmlRef.current = html;
        lastServerHtmlRef.current = html;
        const latestHtml = serializePlateToHtml(editor.children, slotMapRef.current).html;
        const stillDirty = latestHtml !== html;
        dirtyRef.current = stillDirty;
        callbacksRef.current.onDirtyChange?.(block.id, stillDirty);
        return true;
      } catch (_) {
        dirtyRef.current = true;
        callbacksRef.current.onDirtyChange?.(block.id, true);
        return false;
      } finally {
        inflightSaveRef.current = null;
      }
    })();

    inflightSaveRef.current = run;
    return run;
  }, [block.id, editor, localHtmlOverridesRef]);

  const markDirtyAndSync = useCallback(() => {
    if (editor.selection) {
      lastSelectionRef.current = editor.selection;
    }
    const { html } = serializePlateToHtml(editor.children, slotMapRef.current);
    const isNowDirty = html !== baselineHtmlRef.current;
    const textChanged = html !== lastTextSigRef.current;
    lastTextSigRef.current = html;
    dirtyRef.current = isNowDirty;
    if (isNowDirty) {
      localHtmlOverridesRef.current.set(block.id, html);
    }
    callbacksRef.current.onDirtyChange?.(block.id, isNowDirty);
    setHasSuggestions(hasAnySuggestionMarks(editor.children));
    setActiveFormat(readEditorFormatState(editor, lockedRef.current, suggestionModeRef.current));
    if (textChanged && isNowDirty && !isComposingRef.current && !lockedRef.current) {
      scheduleCopilotAfterPause();
    }
  }, [block.id, editor, localHtmlOverridesRef, scheduleCopilotAfterPause, setActiveFormat]);

  // [TBL-07] Restore remembered table-cell / inline selection if an external popover stole focus
  const restoreSelectionOrFallback = useCallback(() => {
    const tf = editor.tf as any;
    if (!editor.selection && lastSelectionRef.current) {
      const saved = lastSelectionRef.current;
      try {
        const aOk = saved?.anchor?.path && editor.api?.hasPath?.(saved.anchor.path);
        const fOk = saved?.focus?.path && editor.api?.hasPath?.(saved.focus.path);
        if (aOk && fOk) {
          tf.select(saved);
          return;
        }
      } catch (_) {}
    }
    if (!editor.selection && editor.children.length > 0) {
      const endPt = editor.api?.end?.([editor.children.length - 1]);
      if (endPt) tf.select(endPt);
    }
  }, [editor]);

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
    let marked = false;
    if (!locked && commentSelectionRef.current) {
      try {
        editor.tf.select(commentSelectionRef.current);
        editor.tf.addMark(`comment_${discId}`, true);
        editor.tf.addMark('comment', true);
        editor.tf.addMark('commentId', discId);
        marked = true;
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
    if (marked) {
      dirtyRef.current = true;
      markDirtyAndSync();
      setTimeout(() => {
        flushSave();
      }, 30);
    }
    setActiveDiscussionId(discId);
    setCommentDraft('');
    setCommentComposerOpen(false);
    callbacks.onNotify?.('✓ 已添加行内批注并持久保存');
  }, [addDiscussion, block.id, block.title, callbacks, commentAnchor, commentDraft, editor, flushSave, locked, markDirtyAndSync, setActiveDiscussionId]);

  const submitInlineLink = useCallback(() => {
    const safeUrl = sanitizeLinkUrl(linkUrlDraft);
    if (!safeUrl) {
      setLinkErr('仅允许 https://、http://、mailto:、tel: 或站内路径链接，已拦截不安全协议');
      return;
    }
    try {
      try {
        if (linkSelectionRef.current) {
          editor.tf.select(linkSelectionRef.current);
        } else {
          restoreSelectionOrFallback();
        }
      } catch (_) {
        restoreSelectionOrFallback();
      }
      ensureEditableParagraphAfterVoid(editor);
      const labelText = linkTextDraft.trim() || safeUrl;
      (editor.tf as any).insertNodes([
        {
          type: NODE_TYPES.a,
          url: safeUrl,
          children: [{ text: labelText }],
        },
        { text: ' ' },
      ]);
      setLinkComposerOpen(false);
      setLinkErr('');
      dirtyRef.current = true;
      markDirtyAndSync();
      setTimeout(() => {
        flushSave();
      }, 30);
      callbacks.onNotify?.('✓ 已插入超链接');
    } catch (err) {
      console.warn('[PlateBlockEditor] insert link failed:', err);
      setLinkErr('插入链接失败，请点击正文段落后重试');
    }
  }, [callbacks, editor, flushSave, linkTextDraft, linkUrlDraft, markDirtyAndSync]);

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
        callbacks.onNotify?.('🔒 当前段落已人工锁定，请先解锁后再编辑或插入');
        return false;
      }

      try {
        // [TBL-07] Restore remembered table-cell / cursor selection when external popover blurred editor
        restoreSelectionOrFallback();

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
        } else if (cmd === 'todo') {
          tf.insertNodes({
            type: NODE_TYPES.todo_list,
            children: [
              {
                type: NODE_TYPES.todo_item,
                checked: false,
                children: [{ text: '待核查事项' }],
              },
            ],
          });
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
          const ok = splitTableCellRobust(editor);
          if (!ok) {
            callbacks.onNotify?.('当前表格暂无已合并的单元格可拆分');
            return false;
          }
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
            children: [
              { type: NODE_TYPES.toggle_summary, children: [{ text: '展开查看测算明细与补充说明' }] },
              { type: NODE_TYPES.p, children: [{ text: '在此填写折叠区正文详情…' }] },
            ],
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
          tf.insertNodes([
            {
              type: NODE_TYPES.equation,
              texExpression: 'FAR = \\frac{S_{\\text{地上}}}{A_{\\text{净用地}}} \\le 1.25',
              children: [{ text: '' }],
            },
            {
              type: NODE_TYPES.p,
              id: `pn_eq_${Date.now().toString(36)}`,
              children: [{ text: '' }],
            },
          ]);
        } else if (cmd === 'insert:link') {
          if (payload && typeof payload.url === 'string') {
            const safeUrl = sanitizeLinkUrl(payload.url);
            if (!safeUrl) {
              callbacks.onNotify?.('⚠ 已拦截不安全的链接协议（仅支持 https:// 等安全协议）');
              return false;
            }
            ensureEditableParagraphAfterVoid(editor);
            tf.insertNodes([
              {
                type: NODE_TYPES.a,
                url: safeUrl,
                children: [{ text: String(payload.text || '').trim() || safeUrl }],
              },
              { text: ' ' },
            ]);
          } else {
            let selTxt = '';
            try {
              if (editor.selection) {
                linkSelectionRef.current = editor.selection;
                selTxt = (editor.api.string(editor.selection) || '').trim();
              } else {
                linkSelectionRef.current = null;
              }
            } catch (_) {
              linkSelectionRef.current = null;
            }
            setLinkUrlDraft('https://');
            setLinkTextDraft(selTxt);
            setLinkErr('');
            setFloatRect(null);
            setLinkComposerOpen(true);
            setTimeout(() => linkUrlInputRef.current?.focus(), 25);
            return true;
          }
        } else if (cmd === 'insert:date') {
          ensureEditableParagraphAfterVoid(editor);
          tf.insertNodes([
            {
              type: NODE_TYPES.date,
              date: new Date().toISOString().slice(0, 10),
              children: [{ text: '' }],
            },
            { text: ' ' },
          ]);
        } else if (cmd === 'insert:hr') {
          tf.insertNodes([
            { type: NODE_TYPES.hr, children: [{ text: '' }] },
            { type: NODE_TYPES.p, id: `pn_hr_${Date.now().toString(36)}`, children: [{ text: '' }] },
          ]);
        } else if (cmd === 'insertSlotChip' && payload?.slotKey) {
          ensureEditableParagraphAfterVoid(editor);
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
          ensureEditableParagraphAfterVoid(editor);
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
        } else if (cmd === 'comment:stripMark' && payload?.discId) {
          const next = stripCommentMarkFromNodes(editor.children, String(payload.discId));
          replaceAllEditorNodesWithUndo(editor, next);
        } else if (cmd === 'find:replaceOne' || cmd === 'find:replaceAll') {
          const { nodes, count } = replaceTextInNodes(
            editor.children,
            String(payload?.find || ''),
            String(payload?.replace ?? ''),
            cmd === 'find:replaceAll'
          );
          if (count === 0) return false;
          replaceAllEditorNodesWithUndo(editor, nodes);
        } else {
          return false;
        }

        markDirtyAndSync();
        // Immediately persist toolbar/insert operations cleanly
        if (
          cmd === 'insertSlotChip' ||
          cmd === 'insertCitePill' ||
          cmd === 'todo' ||
          cmd === 'comment:stripMark' ||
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
    [callbacks, editor, flushSave, locked, markDirtyAndSync, openAiMenu, restoreSelectionOrFallback]
  );

  // Register handle into shared workbench registry + fulfill lazy activation focus & queued execs
  useEffect(() => {
    const handle: PlateBlockHandle = {
      blockId: block.id,
      editor,
      getHtml: () => serializePlateToHtml(editor.children, slotMapRef.current),
      getFormatState: () => readEditorFormatState(editor, lockedRef.current, suggestionModeRef.current),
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
          editor.setOption({ key: 'suggestion' } as any, 'isSuggesting', next && !lockedRef.current);
        } catch (_) {}
        return next;
      },
      isDirty: () => dirtyRef.current,
      flushSave,
    };
    handlesRef.current.set(block.id, handle);

    // Fulfill pending focus / table-cell jump from lazy preview click
    if (pendingFocusRef.current && pendingFocusRef.current.blockId === block.id) {
      const req = pendingFocusRef.current;
      pendingFocusRef.current = null;
      window.setTimeout(() => {
        try {
          if (req.tableCell) {
            const tblIdx = (editor.children || []).findIndex((n: any) => n?.type === NODE_TYPES.table);
            if (tblIdx >= 0) {
              const targetPath = [tblIdx, req.tableCell.row, req.tableCell.col];
              if (editor.api?.hasPath?.(targetPath)) {
                const pt = editor.api?.end?.(targetPath) || editor.api?.start?.(targetPath);
                if (pt) {
                  editor.tf.select(pt);
                  lastSelectionRef.current = editor.selection;
                }
              }
            }
          }
          editor.tf.focus();
        } catch (_) {}
      }, 10);
    }

    // Drain any exec() queued while this block was lazily mounting
    if (pendingExecRef.current.length) {
      const mine = pendingExecRef.current.filter((item) => item.blockId === block.id);
      if (mine.length) {
        pendingExecRef.current = pendingExecRef.current.filter((item) => item.blockId !== block.id);
        window.setTimeout(() => {
          mine.forEach((item) => {
            execCmd(item.cmd, item.payload);
          });
        }, 15);
      }
    }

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
    pendingExecRef,
    pendingFocusRef,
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
    // [IME-06] Never hijack keys while Chinese/CJK IME composition is active!
    if (e.nativeEvent?.isComposing || (e as any).keyCode === 229 || isComposingRef.current) {
      return;
    }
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
    // Official @platejs/suggestion handles collapsed/expanded Backspace, Delete, and insertText
    // natively when isSuggesting=true (no manual mark collision!).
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
        callbacks.onNotify?.('✓ 已洁净粘贴 Word 富文本（已自动清理冗余样式）');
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
          <span>✎ 本段含修订追踪标记</span>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              type="button"
              className="ptb-btn ptb-accent"
              onMouseDown={(e) => {
                e.preventDefault();
                resolveAllSuggestionsInEditor(editor, true);
                markDirtyAndSync();
                flushSave();
                callbacks.onNotify?.('✓ 已接受本段全部修订并保存');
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
                callbacks.onNotify?.('已拒绝本段全部修订');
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
            if (blurTimerRef.current !== null) {
              window.clearTimeout(blurTimerRef.current);
              blurTimerRef.current = null;
            }
            if (editor.selection) lastSelectionRef.current = editor.selection;
            setActiveBlockId(block.id);
            const fmt = readEditorFormatState(editor, locked, suggestionModeRef.current);
            setActiveFormat(fmt);
            callbacks.onFocusBlock?.(block.id, fmt);
          }}
          onBlur={() => {
            if (editor.selection) lastSelectionRef.current = editor.selection;
            clearCopilotTimer();
            try {
              editor.api?.copilot?.reject?.();
            } catch (_) {}
            if (blurTimerRef.current !== null) window.clearTimeout(blurTimerRef.current);
            blurTimerRef.current = window.setTimeout(() => {
              blurTimerRef.current = null;
              setFloatRect(null);
              if (!hasAnySuggestionMarks(editor.children)) {
                flushSave();
              }
            }, 120);
          }}
          onMouseUp={() => {
            if (editor.selection) lastSelectionRef.current = editor.selection;
            setTimeout(updateSelectionBubble, 15);
          }}
          onKeyUp={() => {
            if (editor.selection) lastSelectionRef.current = editor.selection;
          }}
          onCompositionStart={() => {
            isComposingRef.current = true;
            clearCopilotTimer();
            try {
              editor.api?.copilot?.triggerSuggestion?.cancel?.();
            } catch (_) {}
          }}
          onCompositionEnd={() => {
            isComposingRef.current = false;
            markDirtyAndSync();
            scheduleCopilotAfterPause();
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
            title="呼出 14 条快捷命令"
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
            replaceAllEditorNodesWithUndo(editor, newNodes);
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
                if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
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

      {/* Inline Link Composer (replaces window.prompt for iframe-safe & XSS-validated UX!) */}
      {linkComposerOpen && (
        <div
          className="plate-link-composer"
          contentEditable={false}
          data-editor-chrome="1"
          onMouseDown={(e) => e.stopPropagation()}
        >
          <div className="plate-link-composer-head">
            <span><LinkIcon size={12} /> 插入超链接（仅允许安全协议）</span>
            <button
              type="button"
              className="plate-ai-close"
              onClick={() => setLinkComposerOpen(false)}
              title="取消 (Esc)"
            >
              <X size={13} />
            </button>
          </div>
          <div className="plate-link-composer-row">
            <input
              ref={linkUrlInputRef}
              type="url"
              className="plate-link-composer-input"
              value={linkUrlDraft}
              onChange={(e) => {
                setLinkUrlDraft(e.target.value);
                if (linkErr) setLinkErr('');
              }}
              onKeyDown={(e) => {
                if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
                if (e.key === 'Enter') {
                  e.preventDefault();
                  submitInlineLink();
                } else if (e.key === 'Escape') {
                  e.preventDefault();
                  setLinkComposerOpen(false);
                }
              }}
              placeholder="输入链接地址（https://...）"
            />
            <input
              type="text"
              className="plate-link-composer-input plate-link-composer-text"
              value={linkTextDraft}
              onChange={(e) => setLinkTextDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
                if (e.key === 'Enter') {
                  e.preventDefault();
                  submitInlineLink();
                } else if (e.key === 'Escape') {
                  e.preventDefault();
                  setLinkComposerOpen(false);
                }
              }}
              placeholder="显示文字（可选）"
            />
            <button type="button" className="ptb-btn ptb-accent" onClick={submitInlineLink}>
              插入链接
            </button>
            <button type="button" className="ptb-btn" onClick={() => setLinkComposerOpen(false)}>
              取消
            </button>
          </div>
          {linkErr && <div className="plate-link-composer-err">⚠ {linkErr}</div>}
        </div>
      )}

      {/* Inline Comments / Discussion Thread Strip */}
      <BlockDiscussionsStrip blockId={block.id} />
    </div>
  );
}
