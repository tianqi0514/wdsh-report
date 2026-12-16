import React, { createContext, useContext } from 'react';
import type { BlockRecord, FormatState, HostCallbacks, PlateDiscussion, SlotRecord } from './types';

export interface PlateBlockHandle {
  blockId: string;
  editor: any;
  getHtml: () => { html: string; slotKeys: string[]; refIds: string[] };
  getFormatState: () => FormatState;
  exec: (cmd: string, payload?: any) => boolean;
  focus: () => void;
  openAiMenu: (initialTool?: string, initialPrompt?: string) => void;
  toggleFindBar: () => void;
  addCommentOnSelection: () => void;
  toggleSuggestionMode: () => boolean;
  isDirty: () => boolean;
  flushSave: () => Promise<boolean>;
}

export interface PlateWorkbenchContextValue {
  projectId: string;
  chapterId: string;
  blocks: BlockRecord[];
  slotMap: Record<string, SlotRecord>;
  changedSlotKeys: Set<string>;
  activeBlockId: string | null;
  setActiveBlockId: (bid: string | null) => void;
  activateBlock: (bid: string, opts?: { focus?: boolean; tableCell?: { row: number; col: number } | null }) => void;
  callbacks: HostCallbacks;
  handlesRef: React.MutableRefObject<Map<string, PlateBlockHandle>>;
  localHtmlOverridesRef: React.MutableRefObject<Map<string, string>>;
  pendingFocusRef: React.MutableRefObject<{ blockId: string; tableCell?: { row: number; col: number } | null } | null>;
  pendingExecRef: React.MutableRefObject<Array<{ blockId: string; cmd: string; payload?: any }>>;
  activeFormat: FormatState | null;
  setActiveFormat: (fmt: FormatState | null) => void;
  discussions: PlateDiscussion[];
  addDiscussion: (d: PlateDiscussion) => void;
  replyDiscussion: (discId: string, text: string, author?: string, isAi?: boolean) => void;
  resolveDiscussion: (discId: string) => void;
  deleteDiscussion: (discId: string) => void;
  activeDiscussionId: string | null;
  setActiveDiscussionId: (id: string | null) => void;
  findOpen: boolean;
  setFindOpen: (open: boolean) => void;
  findQuery: string;
  setFindQuery: (q: string) => void;
  replaceQuery: string;
  setReplaceQuery: (q: string) => void;
  suggestionMode: boolean;
  setSuggestionMode: (on: boolean) => void;
}

export const PlateWorkbenchContext = createContext<PlateWorkbenchContextValue | null>(null);

export function usePlateWorkbench(): PlateWorkbenchContextValue {
  const ctx = useContext(PlateWorkbenchContext);
  if (!ctx) throw new Error('usePlateWorkbench must be used within PlateWorkbenchContext');
  return ctx;
}
