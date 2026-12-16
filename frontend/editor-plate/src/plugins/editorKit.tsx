import React from 'react';
import {
  ParagraphPlugin,
  BlockPlaceholderPlugin,
  createPlatePlugin,
  useElement,
  usePluginOption,
} from 'platejs/react';
import { ExitBreakPlugin, TrailingBlockPlugin, NodeIdPlugin } from 'platejs';
import { AIPlugin, AIChatPlugin, CopilotPlugin } from '@platejs/ai/react';
import {
  H2Plugin,
  H3Plugin,
  H4Plugin,
  BlockquotePlugin,
  HorizontalRulePlugin,
  BoldPlugin,
  ItalicPlugin,
  UnderlinePlugin,
  StrikethroughPlugin,
  CodePlugin,
  SubscriptPlugin,
  SuperscriptPlugin,
  HighlightPlugin,
  KbdPlugin,
} from '@platejs/basic-nodes/react';
import {
  FontBackgroundColorPlugin,
  FontColorPlugin,
  FontFamilyPlugin,
  FontSizePlugin,
  LineHeightPlugin,
  TextAlignPlugin,
} from '@platejs/basic-styles/react';
import {
  ListPlugin,
  BulletedListPlugin,
  NumberedListPlugin,
  ListItemPlugin,
  ListItemContentPlugin,
  TodoListPlugin,
} from '@platejs/list-classic/react';
import {
  TablePlugin,
  TableRowPlugin,
  TableCellPlugin,
  TableCellHeaderPlugin,
} from '@platejs/table/react';
import { CalloutPlugin } from '@platejs/callout/react';
import { TogglePlugin } from '@platejs/toggle/react';
import { ColumnPlugin, ColumnItemPlugin } from '@platejs/layout/react';
import { CodeBlockPlugin, CodeLinePlugin, CodeSyntaxPlugin } from '@platejs/code-block/react';
import { EquationPlugin, InlineEquationPlugin } from '@platejs/math/react';
import { ImagePlugin, MediaEmbedPlugin } from '@platejs/media/react';
import { CaptionPlugin } from '@platejs/caption/react';
import { TocPlugin } from '@platejs/toc/react';
import { LinkPlugin } from '@platejs/link/react';
import { DatePlugin } from '@platejs/date/react';
import { MentionPlugin, MentionInputPlugin } from '@platejs/mention/react';
import { EmojiPlugin, EmojiInputPlugin } from '@platejs/emoji/react';
import { SuggestionPlugin } from '@platejs/suggestion/react';
import { CommentPlugin } from '@platejs/comment/react';
import { DndPlugin } from '@platejs/dnd';
import { BlockSelectionPlugin, BlockMenuPlugin, CursorOverlayPlugin } from '@platejs/selection/react';
import { SlashPlugin, SlashInputPlugin } from '@platejs/slash-command/react';
import { FindReplacePlugin } from '@platejs/find-replace';
import { DocxPlugin } from '@platejs/docx';
import { MarkdownPlugin } from '@platejs/markdown';
import { AutoformatPlugin } from '@platejs/autoformat';
import { IndentPlugin } from '@platejs/indent/react';

import { NODE_TYPES } from '../htmlCodec';
import { DomainPlugins } from './domainPlugins';
import {
  ParagraphElement,
  H2Element,
  H3Element,
  H4Element,
  BlockquoteElement,
  HrElement,
  CalloutElement,
  ToggleElement,
  ToggleSummaryElement,
  CodeBlockElement,
  CodeLineElement,
  ColumnGroupElement,
  ColumnElement,
  UlElement,
  OlElement,
  LiElement,
  LicElement,
  TodoListElement,
  TodoItemElement,
  TableElement,
  TableRowElement,
  TableCellElement,
  EquationElement,
  InlineEquationElement,
  LinkElement,
  DateElement,
  MentionElement,
  ImageElement,
  TocElement,
  SuggestionLeaf,
  CommentLeaf,
  StyledLeaf,
} from './richElements';

const ToggleSummaryPlugin = createPlatePlugin({
  key: NODE_TYPES.toggle_summary,
  node: {
    isElement: true,
    component: ToggleSummaryElement,
  },
});

const TodoListContainerPlugin = createPlatePlugin({
  key: NODE_TYPES.todo_list,
  node: {
    isElement: true,
    component: TodoListElement,
  },
});

const TodoItemNodePlugin = createPlatePlugin({
  key: NODE_TYPES.todo_item,
  node: {
    isElement: true,
    component: TodoItemElement,
  },
});

/**
 * Official GhostText component for CopilotPlugin (@platejs/ai@53.5.8).
 * Displays live DeepSeek Flash continuation in subtle gray inline text; press Tab to accept!
 * Uses useElement().id to match CopilotPlugin's suggestionNodeId (per-block node ID).
 */
export function CopilotGhostText() {
  const element = useElement();
  const isSuggested = usePluginOption(CopilotPlugin as any, 'isSuggested', element?.id);
  const suggestionText = usePluginOption(CopilotPlugin as any, 'suggestionText');
  if (!isSuggested || !suggestionText || suggestionText === '0') return null;

  return (
    <span className="plate-ghost-text" contentEditable={false} data-editor-chrome="1">
      {suggestionText}
      <kbd className="plate-ghost-kbd">Tab 采纳</kbd>
    </span>
  );
}

export const REGISTERED_KIT_NAMES = [
  'AIKit',
  'CopilotKit',
  'SuggestionKit',
  'DiffKit',
  'CommentKit',
  'DiscussionKit',
  'DndKit',
  'BlockMenuKit',
  'BlockSelectionKit',
  'CursorOverlayKit',
  'ExitBreakKit',
  'TrailingBlockKit',
  'BlockPlaceholderKit',
  'NodeIdKit',
  'TableKit',
  'CalloutKit',
  'ToggleKit',
  'ColumnKit',
  'CodeBlockKit',
  'MathKit',
  'MediaKit',
  'CaptionKit',
  'TocKit',
  'LinkKit',
  'DateKit',
  'MentionKit',
  'EmojiKit',
  'BasicBlocksKit',
  'BasicMarksKit',
  'FontKit',
  'AlignKit',
  'LineHeightKit',
  'ListKit',
  'AutoformatKit',
  'IndentKit',
  'FixedToolbarKit',
  'FloatingToolbarKit',
  'SlashKit',
  'FindReplaceKit',
  'DocxKit',
  'MarkdownKit',
] as const;

export interface BuildEditorPluginsOptions {
  projectId: string;
  chapterId: string;
  blockId: string;
  lockedRef: React.MutableRefObject<boolean>;
  isComposingRef: React.MutableRefObject<boolean>;
  onTriggerAiMenu?: () => void;
}

export function buildFull34KitPlugins(opts: BuildEditorPluginsOptions): any[] {
  const { projectId, chapterId, blockId, lockedRef, isComposingRef } = opts;
  const copilotApi = `api/projects/${encodeURIComponent(projectId)}/ai/plate-copilot`;

  return [
    // 1. Core structure + IDs + placeholder + exit break + trailing block
    NodeIdPlugin,
    ParagraphPlugin.withComponent(ParagraphElement),
    BlockPlaceholderPlugin.configure({
      options: {
        placeholders: {
          p: '输入正文，键入 / 呼出工程命令，按 ⌘J 唤起 DeepSeek AI 助手…',
        },
      },
    }),
    ExitBreakPlugin.configure({
      shortcuts: {
        insert: { keys: 'mod+enter' },
        insertBefore: { keys: 'mod+shift+enter' },
      },
    }),
    TrailingBlockPlugin,

    // 2. Basic Blocks & Marks
    H2Plugin.withComponent(H2Element),
    H3Plugin.withComponent(H3Element),
    H4Plugin.withComponent(H4Element),
    BlockquotePlugin.withComponent(BlockquoteElement),
    HorizontalRulePlugin.withComponent(HrElement),
    BoldPlugin.withComponent(StyledLeaf),
    ItalicPlugin.withComponent(StyledLeaf),
    UnderlinePlugin.withComponent(StyledLeaf),
    StrikethroughPlugin.withComponent(StyledLeaf),
    CodePlugin.withComponent(StyledLeaf),
    SubscriptPlugin.withComponent(StyledLeaf),
    SuperscriptPlugin.withComponent(StyledLeaf),
    HighlightPlugin.withComponent(StyledLeaf),
    KbdPlugin,

    // 3. Font, Align, LineHeight & Indent
    FontColorPlugin,
    FontBackgroundColorPlugin,
    FontFamilyPlugin,
    FontSizePlugin,
    LineHeightPlugin.configure({
      inject: {
        targetPlugins: ['p', 'h2', 'h3', 'h4'],
      },
    }),
    TextAlignPlugin.configure({
      inject: {
        targetPlugins: ['p', 'h2', 'h3', 'h4'],
      },
    }),
    IndentPlugin.configure({
      inject: {
        targetPlugins: ['p', 'h2', 'h3', 'h4', 'blockquote'],
      },
    }),

    // 4. Classic Semantic Lists (<ul>/<ol>/<li>) + TodoList & Markdown Autoformat
    ListPlugin,
    BulletedListPlugin.withComponent(UlElement),
    NumberedListPlugin.withComponent(OlElement),
    ListItemPlugin.withComponent(LiElement),
    ListItemContentPlugin.withComponent(LicElement),
    TodoListPlugin.withComponent(TodoItemElement),
    TodoListContainerPlugin,
    TodoItemNodePlugin,
    AutoformatPlugin.configure({
      options: {
        rules: [
          { mode: 'block', type: 'h2', match: '## ' },
          { mode: 'block', type: 'h3', match: '### ' },
          { mode: 'block', type: 'h4', match: '#### ' },
          { mode: 'block', type: 'blockquote', match: '> ' },
          { mode: 'block', type: 'hr', match: ['---', '—-'] },
          { mode: 'mark', type: 'bold', match: '**' },
          { mode: 'mark', type: 'italic', match: '*' },
          { mode: 'mark', type: 'strikethrough', match: '~~' },
          { mode: 'mark', type: 'code', match: '`' },
        ],
      },
    }),

    // 5. Full Tables with Merging (colSpan / rowSpan!)
    TablePlugin.configure({
      options: {
        disableMerge: false,
        minColumnWidth: 48,
      },
    }).withComponent(TableElement),
    TableRowPlugin.withComponent(TableRowElement),
    TableCellPlugin.withComponent(TableCellElement),
    TableCellHeaderPlugin.withComponent(TableCellElement),

    // 6. Rich Elements: Callout, Toggle, Columns, CodeBlock, Math (KaTeX), Media, Caption, TOC, Link, Date, Mention, Emoji
    CalloutPlugin.withComponent(CalloutElement),
    TogglePlugin.withComponent(ToggleElement),
    ToggleSummaryPlugin,
    ColumnPlugin.withComponent(ColumnGroupElement),
    ColumnItemPlugin.withComponent(ColumnElement),
    CodeBlockPlugin.withComponent(CodeBlockElement),
    CodeLinePlugin.withComponent(CodeLineElement),
    CodeSyntaxPlugin,
    EquationPlugin.withComponent(EquationElement),
    InlineEquationPlugin.withComponent(InlineEquationElement),
    ImagePlugin.withComponent(ImageElement),
    MediaEmbedPlugin,
    CaptionPlugin,
    TocPlugin.withComponent(TocElement),
    LinkPlugin.withComponent(LinkElement),
    DatePlugin.withComponent(DateElement),
    MentionPlugin.withComponent(MentionElement),
    MentionInputPlugin,
    EmojiPlugin,
    EmojiInputPlugin,

    // 7. Collaboration: Track Changes (Suggestion), Inline Comments, Block DnD, Block Selection & Menu, Cursor Overlay, Slash, Find & Replace
    SuggestionPlugin.configure({
      options: {
        currentUserId: 'expert',
        isSuggesting: false,
      },
    }).withComponent(SuggestionLeaf),
    CommentPlugin.withComponent(CommentLeaf),
    DndPlugin.configure({
      options: {
        enableScroller: false,
      },
    }),
    BlockSelectionPlugin,
    BlockMenuPlugin,
    CursorOverlayPlugin,
    SlashPlugin,
    SlashInputPlugin,
    FindReplacePlugin.configure({
      options: {
        search: '',
      },
    }),

    // 8. Official Import Parsers: Word .docx clean paste + Markdown
    DocxPlugin,
    MarkdownPlugin,

    // 9. Official AI Dual-Engine: AIPlugin + AIChatPlugin + CopilotPlugin (100% Real DeepSeek, ZERO faker!)
    AIPlugin,
    AIChatPlugin,
    CopilotPlugin.configure(({ api, editor }: any) => ({
      options: {
        debounceDelay: 450,
        completeOptions: {
          api: copilotApi,
          credentials: 'same-origin',
          body: {
            blockId,
            chapterId,
            system:
              '你是中国政府投资工程咨询可研专家。仅输出紧接当前句子的简短中文专业续写（15-40字，绝不编造新数字，直接衔接上下文，不要重复原文）。如无需续写或缺少数据则输出 0。',
          },
          onError: () => {
            // Silently ignore transient copilot errors while typing
          },
          onFinish: (_prompt: string, completion: string) => {
            const cleaned = String(completion || '').trim();
            if (!cleaned || cleaned === '0') {
              api?.copilot?.reject?.();
              return;
            }
            const curBlock = editor?.api?.block?.();
            const targetId = curBlock && curBlock[0] ? curBlock[0].id : undefined;
            api?.copilot?.setBlockSuggestion?.({ id: targetId, text: cleaned });
          },
        },
        autoTriggerQuery: ({ editor: ed }: any) => {
          if (lockedRef.current || isComposingRef.current) return false;
          if (ed.getOptions?.({ key: 'copilot' })?.suggestionText) return false;
          if (!ed?.selection) return false;
          if (ed.api?.isExpanded?.()) return false;
          if (!ed.api?.isAt?.({ end: true })) return false;
          const blockAbove = ed.api?.block?.();
          if (!blockAbove || !blockAbove[0]) return false;
          const text = String(ed.api?.string?.(blockAbove[1]) || '').trim();
          return text.length >= 6;
        },
        triggerQuery: ({ editor: ed }: any) => {
          if (lockedRef.current || isComposingRef.current) return false;
          if (ed.getOptions?.({ key: 'copilot' })?.suggestionText) return false;
          if (!ed?.selection) return false;
          if (ed.api?.isExpanded?.()) return false;
          if (!ed.api?.isAt?.({ end: true })) return false;
          const blockAbove = ed.api?.block?.();
          if (!blockAbove || !blockAbove[0]) return false;
          const text = String(ed.api?.string?.(blockAbove[1]) || '').trim();
          return text.length >= 6;
        },
        getPrompt: ({ editor: ed }: any) => {
          try {
            const blockAbove = ed.api?.block?.();
            const text = blockAbove ? String(ed.api?.string?.(blockAbove[1]) || '') : '';
            return text.slice(-260);
          } catch {
            return '';
          }
        },
        renderGhostText: CopilotGhostText,
      },
      shortcuts: {
        accept: { keys: 'tab' },
        acceptNextWord: { keys: 'mod+right' },
        reject: { keys: 'escape' },
      },
    })),

    // 10. 3 Custom Feasibility Engineering Inline-Void Domain Plugins
    ...DomainPlugins,
  ];
}
