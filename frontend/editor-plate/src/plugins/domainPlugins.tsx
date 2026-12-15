import React, { useRef } from 'react';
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
      tooltip: `${slotKey}（单击查全链路溯源 / 双击就地微编辑）`,
    };
  }
  const isMissing =
    slot.value === null ||
    slot.value === undefined ||
    String(slot.value).trim() === '' ||
    slot.status === 'missing';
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
  const tooltip = `${slot.label || slotKey} · 来源：${slot.source_file || '计算派生'}（单击查全链路溯源 / 双击就地微编辑）`;
  return { text, isMissing, tooltip };
}

export function SlotChipElement(props: any) {
  const { element, children } = props;
  const { slotMap, changedSlotKeys, callbacks } = usePlateWorkbench();
  const clickTimerRef = useRef<number | null>(null);
  const slotKey = String(element.slotKey || '');
  const slotLocked = Boolean(element.slotLocked);
  const slot = slotMap[slotKey];
  const isUpdated = changedSlotKeys.has(slotKey);
  const { text, isMissing, tooltip } = formatSlotLiveValue(slot, String(element.fallbackText || ''), slotKey);

  const cls = [
    'slot-chip',
    isMissing ? 'missing' : '',
    isUpdated ? 'updated' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <PlateElement
      {...props}
      as="span"
      attributes={{
        ...props.attributes,
        contentEditable: false,
        'data-slot-key': slotKey,
        'data-locked': slotLocked ? 'true' : undefined,
      }}
      className={cls}
      title={tooltip}
      onMouseDown={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
      }}
      onClick={(e: React.MouseEvent<HTMLSpanElement>) => {
        e.preventDefault();
        e.stopPropagation();
        const rect = e.currentTarget.getBoundingClientRect();
        if (clickTimerRef.current) window.clearTimeout(clickTimerRef.current);
        clickTimerRef.current = window.setTimeout(() => {
          clickTimerRef.current = null;
          callbacks.onSlotClick?.(slotKey, rect);
        }, 210);
      }}
      onDoubleClick={(e: React.MouseEvent<HTMLSpanElement>) => {
        e.preventDefault();
        e.stopPropagation();
        if (clickTimerRef.current) {
          window.clearTimeout(clickTimerRef.current);
          clickTimerRef.current = null;
        }
        const rect = e.currentTarget.getBoundingClientRect();
        callbacks.onSlotDblClick?.(slotKey, rect);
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
      attributes={{
        ...props.attributes,
        contentEditable: false,
        'data-ref-id': refId || undefined,
        'data-ref-code': refCode || undefined,
        'data-clause-no': clauseNo || undefined,
      }}
      className="cite-pill"
      title="点击在右侧展开标准条款图谱与受影响段落透镜"
      onMouseDown={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
      }}
      onClick={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
        callbacks.onCiteClick?.({
          refId,
          refCode,
          clauseNo,
          rawText: label,
        });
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
      attributes={{
        ...props.attributes,
        contentEditable: false,
        'data-blank': 'true',
        'data-missing-slot': slotKey || undefined,
      }}
      className="blank-inline"
      title={slotKey ? `缺料留白槽位：${slotKey}（点击查看溯源或补录）` : '诚实缺料留白占位'}
      onMouseDown={(e: React.MouseEvent) => {
        e.preventDefault();
        e.stopPropagation();
      }}
      onClick={(e: React.MouseEvent<HTMLSpanElement>) => {
        e.preventDefault();
        e.stopPropagation();
        if (slotKey) {
          callbacks.onSlotDblClick?.(slotKey, e.currentTarget.getBoundingClientRect());
        }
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
