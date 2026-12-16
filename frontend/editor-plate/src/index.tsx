import React from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { PlateChapterApp, type PlateChapterController } from './PlateChapterApp';
import { REGISTERED_KIT_NAMES } from './plugins/editorKit';
import { deserializeHtmlToPlate, serializePlateToHtml } from './htmlCodec';
import type { PlateBlockBridgeAPI, SlotRecord, SyncChapterPayload } from './types';
import './plate-bridge.css';

let reactRoot: Root | null = null;
let controller: PlateChapterController | null = null;
let pendingSync: SyncChapterPayload | null = null;

function ensureRoot(): void {
  if (reactRoot) return;
  let rootEl = document.getElementById('plate-portal-root');
  if (!rootEl) {
    rootEl = document.createElement('div');
    rootEl.id = 'plate-portal-root';
    rootEl.className = 'plate-portal-root';
    document.body.appendChild(rootEl);
  }
  reactRoot = createRoot(rootEl);
  reactRoot.render(
    React.createElement(PlateChapterApp, {
      onControllerReady: (ctrl) => {
        controller = ctrl;
        if (pendingSync) {
          const p = pendingSync;
          pendingSync = null;
          ctrl.syncChapter(p);
        }
      },
    })
  );
}

const bridge: PlateBlockBridgeAPI & {
  kits: readonly string[];
  deserializeHtmlToPlate: typeof deserializeHtmlToPlate;
  serializePlateToHtml: typeof serializePlateToHtml;
} = {
  version: '0.9.0',
  kitsCount: REGISTERED_KIT_NAMES.length,
  kits: REGISTERED_KIT_NAMES,
  isReady: () => typeof document !== 'undefined',
  syncChapter: (payload: SyncChapterPayload) => {
    ensureRoot();
    if (controller) {
      controller.syncChapter(payload);
    } else {
      pendingSync = payload;
    }
  },
  updateSlots: (slotMap: Record<string, SlotRecord>, changedSlotKeys: string[] = []) => {
    if (controller) {
      controller.updateSlots(slotMap, changedSlotKeys);
    } else if (pendingSync) {
      pendingSync = {
        ...pendingSync,
        slotMap: { ...slotMap },
        changedSlotKeys,
      };
    }
  },
  exec: (blockId: string | null, cmd: string, payload?: any) => {
    if (!controller) return false;
    return controller.exec(blockId, cmd, payload);
  },
  getHtml: (blockId: string) => {
    if (!controller) return null;
    return controller.getHtml(blockId);
  },
  getFormatState: (blockId?: string | null) => {
    if (!controller) return null;
    return controller.getFormatState(blockId);
  },
  focusBlock: (blockId: string) => {
    if (!controller) return false;
    return controller.focusBlock(blockId);
  },
  flushAllDirty: async () => {
    if (!controller) return true;
    return controller.flushAllDirty();
  },
  unmountChapter: () => {
    pendingSync = null;
    if (controller) controller.unmountChapter();
  },
  deserializeHtmlToPlate,
  serializePlateToHtml,
};

if (typeof window !== 'undefined') {
  (window as any).PlateBlockBridge = bridge;
}

export default bridge;
