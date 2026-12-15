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

  const addDiscussion = useCallback((d: PlateDiscussion) => {
    setDiscussions((prev) => [d, ...prev]);
  }, []);

  const replyDiscussion = useCallback((discId: string, text: string, author = '项目总工', isAi = false) => {
    setDiscussions((prev) =>
      prev.map((d) =>
        d.id === discId
          ? {
              ...d,
              comments: [
                ...d.comments,
                {
                  id: `cm_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
                  author,
                  text,
                  createdAt: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
                  isAi,
                },
              ],
            }
          : d
      )
    );
  }, []);

  const resolveDiscussion = useCallback((discId: string) => {
    setDiscussions((prev) => prev.map((d) => (d.id === discId ? { ...d, resolved: true } : d)));
    setActiveDiscussionId((cur) => (cur === discId ? null : cur));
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
