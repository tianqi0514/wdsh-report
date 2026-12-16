import React from 'react';
import { PlateElement, createPlatePlugin } from 'platejs/react';
import { NODE_TYPES } from '../htmlCodec';
import { usePlateWorkbench } from '../context';
import type { SlotRecord } from '../types';

function formatSlotLiveValue(slot: SlotRecord | undefined, fallbackText: string, slotKey: string): {
  text: string;
  isMissing: boolean;
  tooltip: string;
} {
  if (!slot) {
    return {
      text: fallbackText || slotKey,
      isMissing: false,
      tooltip: `${slotKey}（点击编辑参数或查看全链路溯源）`,
    };
  }
  const isMissing =
    slot.value === null ||
    slot.value === undefined ||
    String(slot.value).trim() === '' ||
    slot.status === 'missing' ||
    slot.status === 'waived';
  const unitRaw = String(slot.unit || '').trim();
  const unit = !unitRaw || unitRaw === '无' || unitRaw === '-' || unitRaw === '—' ? '' : unitRaw;
  let text = '';
  if (isMissing) {
    text = `待补充(${slot.label || slotKey})`;
  } else {
    const valStr =
      typeof slot.value === 'number'
        ? Number.isInteger(slot.value)
          ? slot.value.toLocaleString('en-US')
          : Number(slot.value.toFixed(2)).toLocaleString('en-US')
        : String(slot.value);
    text = unit ? `${valStr} ${unit}` : valStr;
  }
  const tooltip = `${slot.label || slotKey} · 来源：${slot.source_file || '自动核算'}（点击编辑参数或查看全链路溯源）`;
  return { text, isMissing, tooltip };
}

export function SlotChipElement(props: any) {
  const { element, children } = props;
  const { slotMap, changedSlotKeys, callbacks } = usePlateWorkbench();
  const slotKey = String(element.slotKey || '');
  const slotLocked = Boolean(element.slotLocked);
  const slot = slotMap[slotKey];
  const isUpdated = changedSlotKeys.has(slotKey);
  const { text, isMissing, tooltip } = formatSlotLiveValue(slot, String(element.fallbackText || ''), slotKey);

  const cls = [
    'slot-chip',
    'plate-slot-chip',
    isMissing ? 'missing' : '',
    isUpdated ? 'updated' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <PlateElement
      {...props}
      as="span"
      className={cls}
      attributes={{
        ...props.attributes,
        contentEditable: false,
        'data-slot-key': slotKey,
        'data-locked': slotLocked ? 'true' : undefined,
        title: tooltip,
        onMouseDown: (e: React.MouseEvent) => {
          e.preventDefault();
          e.stopPropagation();
        },
        onClick: (e: React.MouseEvent<HTMLSpanElement>) => {
          e.preventDefault();
          e.stopPropagation();
          callbacks.onSlotClick?.(slotKey, e.currentTarget);
        },
        onDoubleClick: (e: React.MouseEvent<HTMLSpanElement>) => {
          e.preventDefault();
          e.stopPropagation();
        },
      }}
    >
      {text}
      {children}
    </PlateElement>
  );
}

export function CitationPillElement(props: any) {
  const { element, children } = props;
  const { callbacks } = usePlateWorkbench();
  const refId = String(element.refId || '');
  const refCode = String(element.refCode || '');
  const clauseNo = String(element.clauseNo || '');
  const label = String(element.label || refCode || refId || '规范依据');

  return (
    <PlateElement
      {...props}
      as="span"
      className="cite-pill"
      attributes={{
        ...props.attributes,
        contentEditable: false,
        'data-ref-id': refId || undefined,
        'data-ref-code': refCode || undefined,
        'data-clause-no': clauseNo || undefined,
        title: '点击在右侧展开标准条款图谱与受影响段落透镜',
        onMouseDown: (e: React.MouseEvent) => {
          e.preventDefault();
          e.stopPropagation();
        },
        onClick: (e: React.MouseEvent) => {
          e.preventDefault();
          e.stopPropagation();
          callbacks.onCiteClick?.({
            refId,
            refCode,
            clauseNo,
            rawText: label,
          });
        },
      }}
    >
      {label}
      {children}
    </PlateElement>
  );
}

export function BlankInlineElement(props: any) {
  const { element, children } = props;
  const { callbacks } = usePlateWorkbench();
  const slotKey = String(element.slotKey || '');
  const label = String(element.label || '待补充');

  return (
    <PlateElement
      {...props}
      as="span"
      className="blank-inline"
      attributes={{
        ...props.attributes,
        contentEditable: false,
        'data-blank': 'true',
        'data-missing-slot': slotKey || undefined,
        title: slotKey ? `待补参数：${slotKey}（点击编辑参数或查看溯源）` : '缺料留白占位',
        onMouseDown: (e: React.MouseEvent) => {
          e.preventDefault();
          e.stopPropagation();
        },
        onClick: (e: React.MouseEvent<HTMLSpanElement>) => {
          e.preventDefault();
          e.stopPropagation();
          if (slotKey) {
            if (callbacks.onSlotClick) {
              callbacks.onSlotClick(slotKey, e.currentTarget);
            } else {
              callbacks.onSlotDblClick?.(slotKey, e.currentTarget.getBoundingClientRect());
            }
          }
        },
      }}
    >
      {label}
      {children}
    </PlateElement>
  );
}

export function BlankBlockElement(props: any) {
  const { element, children } = props;
  const blankType = String(element.blankType || '');
  const slotKey = String(element.slotKey || '');

  return (
    <PlateElement
      {...props}
      as="div"
      attributes={{
        ...props.attributes,
        'data-blank-type': blankType || undefined,
        'data-slot-key': slotKey || undefined,
      }}
      className="blank-block plate-blank-block"
    >
      <div className="plate-blank-block-tag" contentEditable={false} data-editor-chrome="1">
        🟠 缺料留白区{slotKey ? ` · ${slotKey}` : ''}{blankType ? ` (${blankType})` : ''}
      </div>
      <div className="plate-blank-block-body">{children}</div>
    </PlateElement>
  );
}

export const SlotChipPlugin = createPlatePlugin({
  key: NODE_TYPES.slot_chip,
  node: {
    isElement: true,
    isInline: true,
    isVoid: true,
    component: SlotChipElement,
  },
});

export const CitationPillPlugin = createPlatePlugin({
  key: NODE_TYPES.cite_pill,
  node: {
    isElement: true,
    isInline: true,
    isVoid: true,
    component: CitationPillElement,
  },
});

export const BlankInlinePlugin = createPlatePlugin({
  key: NODE_TYPES.blank_inline,
  node: {
    isElement: true,
    isInline: true,
    isVoid: true,
    component: BlankInlineElement,
  },
});

export const BlankBlockPlugin = createPlatePlugin({
  key: NODE_TYPES.blank_block,
  node: {
    isElement: true,
    component: BlankBlockElement,
  },
});

export const DomainPlugins = [SlotChipPlugin, CitationPillPlugin, BlankInlinePlugin, BlankBlockPlugin];
