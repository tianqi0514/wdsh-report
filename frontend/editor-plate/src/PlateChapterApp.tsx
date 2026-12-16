import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { DndProvider } from 'react-dnd';
import { HTML5Backend } from 'react-dnd-html5-backend';
import { PlateWorkbenchContext, type PlateBlockHandle } from './context';
import { PlateBlockEditor } from './PlateBlockEditor';
import { StaticBlockPreview } from './components/StaticBlockPreview';
import { FixedToolbar } from './components/FixedToolbar';
import { FindReplaceBar } from './components/FindReplaceBar';
import { deserializeHtmlToPlate, serializePlateToHtml } from './htmlCodec';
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
  flushAllDirty: () => Promise<boolean>;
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
  const localHtmlOverridesRef = useRef<Map<string, string>>(new Map());
  const pendingFocusRef = useRef<{ blockId: string; tableCell?: { row: number; col: number } | null } | null>(null);
  const pendingExecRef = useRef<Array<{ blockId: string; cmd: string; payload?: any }>>([]);

  const stateRef = useRef<ChapterBridgeState | null>(null);
  stateRef.current = state;
  const activeBlockIdRef = useRef<string | null>(null);
  activeBlockIdRef.current = activeBlockId;
  const projectIdRef = useRef<string>('');
  const chapterIdRef = useRef<string>('');
  const callbacksRef = useRef<HostCallbacks>({});
  projectIdRef.current = state?.projectId || '';
  chapterIdRef.current = state?.chapterId || '';
  callbacksRef.current = state?.callbacks || {};

  const flushAllDirty = useCallback(async (): Promise<boolean> => {
    const handles = Array.from(handlesRef.current.values());
    if (!handles.length) return true;
    const results = await Promise.all(
      handles.map(async (h) => {
        try {
          if (!h.isDirty()) return true;
          return await h.flushSave();
        } catch {
          return false;
        }
      })
    );
    return results.every(Boolean);
  }, []);

  const activateBlock = useCallback(
    (bid: string, opts?: { focus?: boolean; tableCell?: { row: number; col: number } | null }) => {
      if (!bid) return;
      const prevActive = activeBlockIdRef.current;
      if (prevActive && prevActive !== bid) {
        const prevHandle = handlesRef.current.get(prevActive);
        if (prevHandle) {
          try {
            const latest = prevHandle.getHtml().html;
            localHtmlOverridesRef.current.set(prevActive, latest);
            if (prevHandle.isDirty()) {
              prevHandle.flushSave();
            }
          } catch (_) {}
        }
      }
      if (opts?.focus) {
        pendingFocusRef.current = { blockId: bid, tableCell: opts.tableCell || null };
      }
      setActiveBlockId(bid);
      callbacksRef.current.onFocusBlock?.(bid);
    },
    []
  );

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

  const checkAuthStatus = useCallback((res: Response): boolean => {
    if (res.status === 401) {
      callbacksRef.current.onAuthExpired?.();
      return true;
    }
    return false;
  }, []);

  // Load persisted SQLite discussions whenever projectId / chapterId changes (DEEP-V03 + AUTH-04)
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
      .then((res) => {
        if (checkAuthStatus(res)) return null;
        return res.ok ? res.json() : null;
      })
      .then((data) => {
        if (cancelled || !data) return;
        const list = Array.isArray(data.discussions) ? data.discussions.map(normalizeServerDiscussion) : [];
        setDiscussions(list);
      })
      .catch(() => {
        if (!cancelled) {
          callbacksRef.current.onNotify?.('⚠ 加载行内批注失败，请检查网络连接', 3000);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [state?.projectId, state?.chapterId, normalizeServerDiscussion, checkAuthStatus]);

  const addDiscussion = useCallback(
    (d: PlateDiscussion) => {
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
        .then((res) => {
          if (checkAuthStatus(res)) throw new Error('AUTH_EXPIRED');
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          return res.json();
        })
        .then((data) => {
          if (data && data.discussion) {
            const saved = normalizeServerDiscussion(data.discussion);
            setDiscussions((prev) => [saved, ...prev.filter((x) => x.id !== d.id && x.id !== saved.id)]);
          }
        })
        .catch((err) => {
          setDiscussions((prev) => prev.filter((x) => x.id !== d.id));
          if (err?.message !== 'AUTH_EXPIRED') {
            callbacksRef.current.onNotify?.('⚠ 保存行内批注失败，已回滚，请重试', 3500);
          }
        });
    },
    [checkAuthStatus, normalizeServerDiscussion]
  );

  const replyDiscussion = useCallback(
    (discId: string, text: string, author = '项目总工', isAi = false) => {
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
      })
        .then((res) => {
          if (checkAuthStatus(res)) throw new Error('AUTH_EXPIRED');
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
        })
        .catch((err) => {
          setDiscussions((prev) =>
            prev.map((d) =>
              d.id === discId
                ? { ...d, comments: d.comments.filter((c) => c.id !== newComment.id) }
                : d
            )
          );
          if (err?.message !== 'AUTH_EXPIRED') {
            callbacksRef.current.onNotify?.('⚠ 发送批注回复失败，已回滚，请重试', 3500);
          }
        });
    },
    [checkAuthStatus]
  );

  const resolveDiscussion = useCallback(
    (discId: string) => {
      setDiscussions((prev) => prev.map((d) => (d.id === discId ? { ...d, resolved: true } : d)));
      setActiveDiscussionId((cur) => (cur === discId ? null : cur));
      const pid = projectIdRef.current;
      if (!pid) return;
      fetch(`api/projects/${encodeURIComponent(pid)}/discussions/${encodeURIComponent(discId)}`, {
        method: 'PATCH',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ resolved: true }),
      })
        .then((res) => {
          if (checkAuthStatus(res)) throw new Error('AUTH_EXPIRED');
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
        })
        .catch((err) => {
          setDiscussions((prev) => prev.map((d) => (d.id === discId ? { ...d, resolved: false } : d)));
          if (err?.message !== 'AUTH_EXPIRED') {
            callbacksRef.current.onNotify?.('⚠ 标记批注解决失败，已回滚，请重试', 3500);
          }
        });
    },
    [checkAuthStatus]
  );

  const deleteDiscussion = useCallback(
    (discId: string) => {
      let snapshot: PlateDiscussion | null = null;
      setDiscussions((prev) => {
        const target = prev.find((d) => d.id === discId) || null;
        snapshot = target;
        if (target) {
          const h = handlesRef.current.get(target.blockId);
          if (h) h.exec('comment:stripMark', { discId });
        }
        return prev.filter((d) => d.id !== discId);
      });
      setActiveDiscussionId((cur) => (cur === discId ? null : cur));
      const pid = projectIdRef.current;
      if (!pid) return;
      fetch(`api/projects/${encodeURIComponent(pid)}/discussions/${encodeURIComponent(discId)}`, {
        method: 'DELETE',
        credentials: 'same-origin',
      })
        .then((res) => {
          if (checkAuthStatus(res)) throw new Error('AUTH_EXPIRED');
          if (!res.ok && res.status !== 404) throw new Error(`HTTP ${res.status}`);
          callbacksRef.current.onNotify?.('已删除该行内批注');
        })
        .catch((err) => {
          if (snapshot) {
            const restore = snapshot;
            setDiscussions((prev) => (prev.some((x) => x.id === restore.id) ? prev : [restore, ...prev]));
          }
          if (err?.message !== 'AUTH_EXPIRED') {
            callbacksRef.current.onNotify?.('⚠ 删除行内批注失败，已回滚，请重试', 3500);
          }
        });
    },
    [checkAuthStatus]
  );

  // Expose imperative controller to window.PlateBlockBridge
  useEffect(() => {
    const ctrl: PlateChapterController = {
      syncChapter: (payload) => {
        const prev = stateRef.current;
        const chapterChanged =
          !prev || prev.projectId !== payload.projectId || prev.chapterId !== payload.chapterId;
        if (chapterChanged) {
          localHtmlOverridesRef.current.clear();
          pendingExecRef.current = [];
        } else {
          // Clear overrides for blocks whose server HTML updated
          (payload.blocks || []).forEach((b) => {
            const oldB = prev?.blocks?.find((x) => x.id === b.id);
            if (oldB && oldB.html_content !== b.html_content) {
              localHtmlOverridesRef.current.delete(b.id);
            }
          });
        }
        const blocks = Array.isArray(payload.blocks) ? payload.blocks : [];
        const expanded = blocks.filter((b) => !b.is_collapsed);
        const requestedActive =
          payload.activeBlockId && expanded.some((b) => b.id === payload.activeBlockId)
            ? payload.activeBlockId
            : (expanded[0]?.id || blocks[0]?.id || null);

        setState((prevSt) => ({
          projectId: payload.projectId,
          chapterId: payload.chapterId,
          blocks,
          slotMap: payload.slotMap || {},
          changedSlotKeys: new Set(payload.changedSlotKeys || []),
          activeBlockId: requestedActive,
          callbacks: payload.callbacks || {},
          portalTick: (prevSt?.portalTick || 0) + 1,
        }));
        if (requestedActive) {
          setActiveBlockId(requestedActive);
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
        const mounted = targetId ? handlesRef.current.get(targetId) : null;
        if (mounted) {
          return mounted.exec(cmd, payload);
        }
        // If target block is currently a lazy static preview, activate it and queue exec!
        const st = stateRef.current;
        if (targetId && st && st.blocks.some((b) => b.id === targetId && !b.is_collapsed)) {
          pendingExecRef.current.push({ blockId: targetId, cmd, payload });
          activateBlock(targetId, { focus: true });
          return true;
        }
        const fallback = handlesRef.current.values().next().value || null;
        return fallback ? fallback.exec(cmd, payload) : false;
      },
      getHtml: (blockId) => {
        const h = handlesRef.current.get(blockId);
        if (h) return h.getHtml().html;
        const st = stateRef.current;
        const blk = st?.blocks?.find((b) => b.id === blockId);
        if (!blk) return null;
        const raw = localHtmlOverridesRef.current.get(blockId) ?? blk.html_content ?? '';
        return serializePlateToHtml(deserializeHtmlToPlate(raw), st?.slotMap).html;
      },
      getFormatState: (blockId) => {
        const targetId = blockId || activeBlockIdRef.current;
        const h = targetId ? handlesRef.current.get(targetId) : null;
        return h ? h.getFormatState() : null;
      },
      focusBlock: (blockId) => {
        const h = handlesRef.current.get(blockId);
        if (h) {
          setActiveBlockId(blockId);
          h.focus();
          return true;
        }
        const st = stateRef.current;
        if (st && st.blocks.some((b) => b.id === blockId && !b.is_collapsed)) {
          activateBlock(blockId, { focus: true });
          return true;
        }
        return false;
      },
      flushAllDirty,
      unmountChapter: () => {
        handlesRef.current.clear();
        localHtmlOverridesRef.current.clear();
        setState(null);
      },
    };
    onControllerReady(ctrl);
  }, [activateBlock, flushAllDirty, onControllerReady]);

  const ctxValue = useMemo(
    () => ({
      projectId: state?.projectId || '',
      chapterId: state?.chapterId || '',
      blocks: state?.blocks || [],
      slotMap: state?.slotMap || {},
      changedSlotKeys: state?.changedSlotKeys || new Set<string>(),
      activeBlockId,
      setActiveBlockId,
      activateBlock,
      callbacks: state?.callbacks || {},
      handlesRef,
      localHtmlOverridesRef,
      pendingFocusRef,
      pendingExecRef,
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
      activateBlock,
      activeBlockId,
      activeDiscussionId,
      activeFormat,
      addDiscussion,
      deleteDiscussion,
      discussions,
      findOpen,
      findQuery,
      replaceQuery,
      replyDiscussion,
      resolveDiscussion,
      state,
      suggestionMode,
    ]
  );

  if (!state) return null;

  const toolbarHost = document.getElementById('plate-fixed-toolbar-slot');
  const findHost = document.getElementById('plate-find-bar-slot');
  const expandedBlocks = state.blocks.filter((b) => !b.is_collapsed);
  const liveActiveId =
    activeBlockId && expandedBlocks.some((b) => b.id === activeBlockId)
      ? activeBlockId
      : (expandedBlocks[0]?.id || null);

  return (
    <DndProvider backend={HTML5Backend}>
      <PlateWorkbenchContext.Provider value={ctxValue}>
        {toolbarHost ? (createPortal(<FixedToolbar />, toolbarHost) as unknown as React.ReactNode) : null}
        {findHost ? (createPortal(<FindReplaceBar />, findHost) as unknown as React.ReactNode) : null}
        {expandedBlocks.map((blk) => {
          const mountEl = document.querySelector(`[data-plate-host="${CSS.escape(blk.id)}"]`);
          if (!mountEl) return null;
          const isLive = blk.id === liveActiveId;
          const htmlOverride = localHtmlOverridesRef.current.get(blk.id);
          return (
            <React.Fragment key={`${state.projectId}:${state.chapterId}:${blk.id}`}>
              {createPortal(
                isLive ? (
                  <PlateBlockEditor block={blk} htmlOverride={htmlOverride} />
                ) : (
                  <StaticBlockPreview block={blk} htmlOverride={htmlOverride} />
                ),
                mountEl
              ) as unknown as React.ReactNode}
            </React.Fragment>
          );
        })}
      </PlateWorkbenchContext.Provider>
    </DndProvider>
  );
}
