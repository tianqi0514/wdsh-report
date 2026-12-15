import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { DndProvider } from 'react-dnd';
import { HTML5Backend } from 'react-dnd-html5-backend';
import { PlateWorkbenchContext, type PlateBlockHandle } from './context';
import { PlateBlockEditor } from './PlateBlockEditor';
import { FixedToolbar } from './components/FixedToolbar';
import { FindReplaceBar } from './components/FindReplaceBar';
import type { BlockRecord, FormatState, HostCallbacks, PlateDiscussion, SlotRecord, SyncChapterPayload } from './types';

export interface ChapterBridgeState {
  projectId: string;
  chapterId: string;
  blocks: BlockRecord[];
  slotMap: Record<string, SlotRecord>;
  changedSlotKeys: Set<string>;
  activeBlockId: string | null;
  callbacks: HostCallbacks;
  portalTick: number;
}

export interface PlateChapterController {
  syncChapter: (payload: SyncChapterPayload) => void;
  updateSlots: (slotMap: Record<string, SlotRecord>, changedSlotKeys?: string[]) => void;
  exec: (blockId: string | null, cmd: string, payload?: any) => boolean;
  getHtml: (blockId: string) => string | null;
  getFormatState: (blockId?: string | null) => FormatState | null;
  focusBlock: (blockId: string) => boolean;
  unmountChapter: () => void;
}

export function PlateChapterApp({
  onControllerReady,
}: {
  onControllerReady: (ctrl: PlateChapterController) => void;
}) {
  const [state, setState] = useState<ChapterBridgeState | null>(null);
  const [activeBlockId, setActiveBlockId] = useState<string | null>(null);
  const [activeFormat, setActiveFormat] = useState<FormatState | null>(null);
  const [discussions, setDiscussions] = useState<PlateDiscussion[]>([]);
  const [activeDiscussionId, setActiveDiscussionId] = useState<string | null>(null);
  const [findOpen, setFindOpen] = useState(false);
  const [findQuery, setFindQuery] = useState('');
  const [replaceQuery, setReplaceQuery] = useState('');
  const [suggestionMode, setSuggestionMode] = useState(false);

  const handlesRef = useRef<Map<string, PlateBlockHandle>>(new Map());
  const activeBlockIdRef = useRef<string | null>(null);
  activeBlockIdRef.current = activeBlockId;
  const projectIdRef = useRef<string>('');
  const chapterIdRef = useRef<string>('');
  const callbacksRef = useRef<HostCallbacks>({});
  projectIdRef.current = state?.projectId || '';
  chapterIdRef.current = state?.chapterId || '';
  callbacksRef.current = state?.callbacks || {};

  const normalizeServerDiscussion = useCallback((raw: any): PlateDiscussion => {
    return {
      id: String(raw?.id || `disc_${Date.now()}`),
      blockId: String(raw?.block_id ?? raw?.blockId ?? ''),
      anchorText: String(raw?.anchor_text ?? raw?.anchorText ?? ''),
      resolved: Boolean(raw?.resolved),
      comments: Array.isArray(raw?.comments)
        ? raw.comments.map((c: any) => ({
            id: String(c?.id || `cm_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
            author: String(c?.author || '项目总工'),
            text: String(c?.text || ''),
            createdAt: String(c?.createdAt ?? c?.created_at ?? ''),
            isAi: Boolean(c?.isAi ?? c?.is_ai),
          }))
        : [],
    };
  }, []);

  // Load persisted SQLite discussions whenever projectId / chapterId changes (DEEP-V03)
  useEffect(() => {
    const pid = state?.projectId || '';
    const cid = state?.chapterId || '';
    if (!pid || !cid) {
      setDiscussions([]);
      return;
    }
    let cancelled = false;
    const url = `api/projects/${encodeURIComponent(pid)}/discussions?chapter_id=${encodeURIComponent(cid)}`;
    fetch(url, { credentials: 'same-origin' })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (cancelled || !data) return;
        const list = Array.isArray(data.discussions) ? data.discussions.map(normalizeServerDiscussion) : [];
        setDiscussions(list);
      })
      .catch(() => {
        // Non-fatal if endpoint unavailable in offline unit preview
      });
    return () => {
      cancelled = true;
    };
  }, [state?.projectId, state?.chapterId, normalizeServerDiscussion]);

  const addDiscussion = useCallback((d: PlateDiscussion) => {
    setDiscussions((prev) => [d, ...prev.filter((x) => x.id !== d.id)]);
    const pid = projectIdRef.current;
    const cid = chapterIdRef.current;
    if (!pid) return;
    fetch(`api/projects/${encodeURIComponent(pid)}/discussions`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        id: d.id,
        chapter_id: cid,
        block_id: d.blockId,
        anchor_text: d.anchorText,
        resolved: Boolean(d.resolved),
        comments: d.comments,
      }),
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data && data.discussion) {
          const saved = normalizeServerDiscussion(data.discussion);
          setDiscussions((prev) => [saved, ...prev.filter((x) => x.id !== d.id && x.id !== saved.id)]);
        }
      })
      .catch(() => {});
  }, [normalizeServerDiscussion]);

  const replyDiscussion = useCallback((discId: string, text: string, author = '项目总工', isAi = false) => {
    const newComment = {
      id: `cm_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      author,
      text,
      createdAt: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
      isAi,
    };
    setDiscussions((prev) =>
      prev.map((d) =>
        d.id === discId
          ? {
              ...d,
              comments: [...d.comments, newComment],
            }
          : d
      )
    );
    const pid = projectIdRef.current;
    if (!pid) return;
    fetch(`api/projects/${encodeURIComponent(pid)}/discussions/${encodeURIComponent(discId)}`, {
      method: 'PATCH',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ append_comment: newComment }),
    }).catch(() => {});
  }, []);

  const resolveDiscussion = useCallback((discId: string) => {
    setDiscussions((prev) => prev.map((d) => (d.id === discId ? { ...d, resolved: true } : d)));
    setActiveDiscussionId((cur) => (cur === discId ? null : cur));
    const pid = projectIdRef.current;
    if (!pid) return;
    fetch(`api/projects/${encodeURIComponent(pid)}/discussions/${encodeURIComponent(discId)}`, {
      method: 'PATCH',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ resolved: true }),
    }).catch(() => {});
  }, []);

  const deleteDiscussion = useCallback((discId: string) => {
    setDiscussions((prev) => {
      const target = prev.find((d) => d.id === discId);
      if (target) {
        const h = handlesRef.current.get(target.blockId);
        if (h) h.exec('comment:stripMark', { discId });
      }
      return prev.filter((d) => d.id !== discId);
    });
    setActiveDiscussionId((cur) => (cur === discId ? null : cur));
    callbacksRef.current.onNotify?.('已删除该行内批注');
    const pid = projectIdRef.current;
    if (!pid) return;
    fetch(`api/projects/${encodeURIComponent(pid)}/discussions/${encodeURIComponent(discId)}`, {
      method: 'DELETE',
      credentials: 'same-origin',
    }).catch(() => {});
  }, []);

  // Expose imperative controller to window.PlateBlockBridge
  useEffect(() => {
    const ctrl: PlateChapterController = {
      syncChapter: (payload) => {
        setState((prev) => ({
          projectId: payload.projectId,
          chapterId: payload.chapterId,
          blocks: Array.isArray(payload.blocks) ? payload.blocks : [],
          slotMap: payload.slotMap || {},
          changedSlotKeys: new Set(payload.changedSlotKeys || []),
          activeBlockId: payload.activeBlockId,
          callbacks: payload.callbacks || {},
          portalTick: (prev?.portalTick || 0) + 1,
        }));
        if (payload.activeBlockId) {
          setActiveBlockId(payload.activeBlockId);
        } else if (payload.blocks && payload.blocks[0]) {
          setActiveBlockId(payload.blocks[0].id);
        }
      },
      updateSlots: (slotMap, changedSlotKeys = []) => {
        setState((prev) =>
          prev
            ? {
                ...prev,
                slotMap: { ...slotMap },
                changedSlotKeys: new Set(changedSlotKeys),
              }
            : prev
        );
      },
      exec: (blockId, cmd, payload) => {
        const targetId = blockId || activeBlockIdRef.current;
        const h =
          (targetId && handlesRef.current.get(targetId)) ||
          handlesRef.current.values().next().value ||
          null;
        if (!h) return false;
        return h.exec(cmd, payload);
      },
      getHtml: (blockId) => {
        const h = handlesRef.current.get(blockId);
        return h ? h.getHtml().html : null;
      },
      getFormatState: (blockId) => {
        const targetId = blockId || activeBlockIdRef.current;
        const h = targetId ? handlesRef.current.get(targetId) : null;
        return h ? h.getFormatState() : null;
      },
      focusBlock: (blockId) => {
        const h = handlesRef.current.get(blockId);
        if (!h) return false;
        setActiveBlockId(blockId);
        h.focus();
        return true;
      },
      unmountChapter: () => {
        handlesRef.current.clear();
        setState(null);
      },
    };
    onControllerReady(ctrl);
  }, [onControllerReady]);

  const ctxValue = useMemo(
    () => ({
      projectId: state?.projectId || '',
      chapterId: state?.chapterId || '',
      slotMap: state?.slotMap || {},
      changedSlotKeys: state?.changedSlotKeys || new Set<string>(),
      activeBlockId,
      setActiveBlockId,
      callbacks: state?.callbacks || {},
      handlesRef,
      activeFormat,
      setActiveFormat,
      discussions,
      addDiscussion,
      replyDiscussion,
      resolveDiscussion,
      deleteDiscussion,
      activeDiscussionId,
      setActiveDiscussionId,
      findOpen,
      setFindOpen,
      findQuery,
      setFindQuery,
      replaceQuery,
      setReplaceQuery,
      suggestionMode,
      setSuggestionMode,
    }),
    [
      activeBlockId,
      activeDiscussionId,
      activeFormat,
      addDiscussion,
      discussions,
      findOpen,
      findQuery,
      replaceQuery,
      replyDiscussion,
      resolveDiscussion,
      deleteDiscussion,
      state,
      suggestionMode,
    ]
  );

  if (!state) return null;

  const toolbarHost = document.getElementById('plate-fixed-toolbar-slot');
  const findHost = document.getElementById('plate-find-bar-slot');
  const expandedBlocks = state.blocks.filter((b) => !b.is_collapsed);

  return (
    <DndProvider backend={HTML5Backend}>
      <PlateWorkbenchContext.Provider value={ctxValue}>
        {toolbarHost ? (createPortal(<FixedToolbar />, toolbarHost) as unknown as React.ReactNode) : null}
        {findHost ? (createPortal(<FindReplaceBar />, findHost) as unknown as React.ReactNode) : null}
        {expandedBlocks.map((blk) => {
          const mountEl = document.querySelector(`[data-plate-host="${CSS.escape(blk.id)}"]`);
          if (!mountEl) return null;
          return (
            <React.Fragment key={`${state.projectId}:${state.chapterId}:${blk.id}`}>
              {createPortal(<PlateBlockEditor block={blk} />, mountEl) as unknown as React.ReactNode}
            </React.Fragment>
          );
        })}
      </PlateWorkbenchContext.Provider>
    </DndProvider>
  );
}
