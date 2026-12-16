export interface SlotRecord {
  slot_key: string;
  label?: string;
  value?: string | number | null;
  unit?: string;
  status?: string;
  locked?: boolean;
  formula?: string;
  source_file?: string;
  source_page?: string;
  category?: string;
}

export interface BlockRecord {
  id: string;
  chapter_id?: string;
  title?: string;
  html_content?: string;
  raw_summary_html?: string;
  stage?: string;
  locked?: boolean;
  is_collapsed?: boolean;
  slot_keys?: string[];
  ref_ids?: string[];
  suggestion?: Record<string, any> | null;
  blank_meta?: Record<string, any> | null;
}

export interface HostCallbacks {
  apiBase?: string;
  projectId?: string;
  onFocusBlock?: (blockId: string, formatState?: FormatState) => void;
  onDirtyChange?: (blockId: string, isDirty: boolean) => void;
  onSaveBlock?: (
    blockId: string,
    cleanHtml: string,
    meta: {
      slotKeys: string[];
      refIds: string[];
      projectId?: string;
      chapterId?: string;
      locked?: boolean;
    }
  ) => Promise<boolean | void> | boolean | void;
  onAuthExpired?: () => void;
  onSlotClick?: (slotKey: string, anchorEl?: HTMLElement | DOMRect) => void;
  onSlotDblClick?: (slotKey: string, rect?: DOMRect) => void;
  onCiteClick?: (info: {
    refId: string;
    refCode: string;
    clauseNo: string;
    rawText: string;
  }) => void;
  onSlashTrigger?: (blockId: string, rect?: DOMRect) => void;
  onOpenSlotPicker?: (blockId: string, anchorEl?: HTMLElement | null) => void;
  onOpenQuickRef?: (blockId: string) => void;
  onToggleBlockLock?: (blockId: string) => void;
  onAskCopilot?: (selectedText: string, blockId: string) => void;
  onNotify?: (msg: string, durationMs?: number) => void;
  onAttachLockedSuggestion?: (blockId: string, suggestion: Record<string, any>) => void;
  formatSlotValue?: (slot: SlotRecord) => string;
}

export interface FormatState {
  bold: boolean;
  italic: boolean;
  underline: boolean;
  strikethrough: boolean;
  superscript: boolean;
  subscript: boolean;
  code: boolean;
  blockType: string;
  align: string;
  lineHeight: string;
  fontSize: string;
  fontFamily: string;
  color: string;
  backgroundColor: string;
  inTable: boolean;
  suggestionMode: boolean;
  canUndo: boolean;
  canRedo: boolean;
  locked: boolean;
}

export interface SyncChapterPayload {
  projectId: string;
  chapterId: string;
  blocks: BlockRecord[];
  slotMap: Record<string, SlotRecord>;
  changedSlotKeys: string[];
  activeBlockId: string | null;
  callbacks: HostCallbacks;
}

export interface PlateBlockBridgeAPI {
  version: string;
  kitsCount: number;
  isReady: () => boolean;
  syncChapter: (payload: SyncChapterPayload) => void;
  updateSlots: (slotMap: Record<string, SlotRecord>, changedSlotKeys?: string[]) => void;
  exec: (blockId: string | null, cmd: string, payload?: any) => boolean;
  getHtml: (blockId: string) => string | null;
  getFormatState: (blockId?: string | null) => FormatState | null;
  focusBlock: (blockId: string) => boolean;
  flushAllDirty: () => Promise<boolean>;
  unmountChapter: () => void;
}

export interface PlateDiscussion {
  id: string;
  blockId: string;
  anchorText: string;
  resolved: boolean;
  comments: Array<{
    id: string;
    author: string;
    text: string;
    createdAt: string;
    isAi?: boolean;
  }>;
}
