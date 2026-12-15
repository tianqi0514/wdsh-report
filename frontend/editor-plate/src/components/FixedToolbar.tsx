import React from 'react';
import {
  Undo2,
  Redo2,
  Bold,
  Italic,
  Underline,
  Strikethrough,
  Superscript,
  Subscript,
  Code,
  AlignLeft,
  AlignCenter,
  AlignRight,
  AlignJustify,
  List,
  ListOrdered,
  CheckSquare,
  Table as TableIcon,
  MessageSquarePlus,
  GitCompareArrows,
  Search,
  Sparkles,
  Sigma,
  AlertCircle,
  ChevronDownSquare,
  Columns2,
  Link as LinkIcon,
  Calendar,
  Minus,
  Lock,
  Unlock,
  Hash,
  BookOpen,
  Slash,
} from 'lucide-react';
import { usePlateWorkbench } from '../context';

export function FixedToolbar() {
  const {
    activeBlockId,
    handlesRef,
    activeFormat,
    callbacks,
    findOpen,
    setFindOpen,
    suggestionMode,
    setSuggestionMode,
  } = usePlateWorkbench();

  const getActiveHandle = () => {
    if (activeBlockId && handlesRef.current.has(activeBlockId)) {
      return handlesRef.current.get(activeBlockId)!;
    }
    const first = handlesRef.current.values().next();
    return first.done ? null : first.value;
  };

  const run = (cmd: string, payload?: any) => (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const h = getActiveHandle();
    if (!h) {
      callbacks.onNotify?.('请先点击一个已展开的正文段落');
      return;
    }
    h.exec(cmd, payload);
  };

  const fmt = activeFormat;
  const isLocked = Boolean(fmt?.locked);

  return (
    <div
      className="plate-fixed-toolbar plate-scope"
      id="plate-fixed-toolbar"
      role="toolbar"
      aria-label="Plate AI 富文本工具栏"
      onMouseDown={(e) => {
        if ((e.target as HTMLElement).tagName !== 'SELECT') {
          e.preventDefault();
        }
      }}
    >
      {/* Undo / Redo */}
      <div className="pft-group">
        <button type="button" className="pft-btn" onMouseDown={run('undo')} title="撤销 (⌘Z)">
          <Undo2 size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('redo')} title="重做 (⌘⇧Z)">
          <Redo2 size={13} />
        </button>
      </div>
      <span className="pft-sep" />

      {/* Block Type / Font / Size */}
      <div className="pft-group">
        <select
          className="pft-select"
          aria-label="段落层级"
          value={fmt?.blockType || 'p'}
          onChange={(e) => {
            const h = getActiveHandle();
            if (h) h.exec('heading', e.target.value);
          }}
        >
          <option value="p">正文</option>
          <option value="h2">二级标题</option>
          <option value="h3">三级标题</option>
          <option value="h4">四级标题</option>
          <option value="blockquote">引用块</option>
        </select>

        <select
          className="pft-select pft-select-sm"
          aria-label="字体"
          value={fmt?.fontFamily || ''}
          onChange={(e) => {
            const h = getActiveHandle();
            if (h) h.exec('fontFamily', e.target.value);
          }}
          title="字体 (FontKit)"
        >
          <option value="">默认字体</option>
          <option value="FangSong, 仿宋, serif">仿宋公文</option>
          <option value="SimHei, 黑体, sans-serif">黑体</option>
          <option value="'Microsoft YaHei', 微软雅黑, sans-serif">微软雅黑</option>
        </select>

        <select
          className="pft-select pft-select-xs"
          aria-label="字号"
          value={fmt?.fontSize || ''}
          onChange={(e) => {
            const h = getActiveHandle();
            if (h) h.exec('fontSize', e.target.value);
          }}
          title="字号 (FontKit)"
        >
          <option value="">默认</option>
          <option value="12px">12</option>
          <option value="13px">13</option>
          <option value="14.5px">14.5</option>
          <option value="16px">16</option>
          <option value="18px">18</option>
          <option value="20px">20</option>
        </select>
      </div>
      <span className="pft-sep" />

      {/* Basic Marks + Color */}
      <div className="pft-group">
        <button type="button" className={`pft-btn ${fmt?.bold ? 'active' : ''}`} onMouseDown={run('bold')} title="加粗 (⌘B)">
          <Bold size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.italic ? 'active' : ''}`} onMouseDown={run('italic')} title="斜体 (⌘I)">
          <Italic size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.underline ? 'active' : ''}`} onMouseDown={run('underline')} title="下划线 (⌘U)">
          <Underline size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.strikethrough ? 'active' : ''}`} onMouseDown={run('strikethrough')} title="删除线">
          <Strikethrough size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.superscript ? 'active' : ''}`} onMouseDown={run('superscript')} title="上标 (如 m²)">
          <Superscript size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.subscript ? 'active' : ''}`} onMouseDown={run('subscript')} title="下标 (如 CO₂)">
          <Subscript size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.code ? 'active' : ''}`} onMouseDown={run('code')} title="行内代码">
          <Code size={13} />
        </button>

        {/* Quick Color & Highlight */}
        <select
          className="pft-select pft-select-xs"
          aria-label="文字颜色"
          value={fmt?.color || ''}
          onChange={(e) => {
            const h = getActiveHandle();
            if (h) h.exec('color', e.target.value);
          }}
          title="文字颜色"
        >
          <option value="">A</option>
          <option value="#141515">黑曜石</option>
          <option value="#3D5A68">板岩蓝</option>
          <option value="#B84B27">陶土橙</option>
          <option value="#2E7D5B">合规绿</option>
          <option value="#C62828">警示红</option>
        </select>

        <select
          className="pft-select pft-select-xs"
          aria-label="背景高亮"
          value={fmt?.backgroundColor || ''}
          onChange={(e) => {
            const h = getActiveHandle();
            if (h) h.exec('backgroundColor', e.target.value);
          }}
          title="背景高亮"
        >
          <option value="">底色</option>
          <option value="#FEF08A">暖黄</option>
          <option value="#DBEAFE">浅蓝</option>
          <option value="#DCFCE7">浅绿</option>
          <option value="#FFEDD5">浅橙</option>
        </select>
      </div>
      <span className="pft-sep" />

      {/* Align + Line Height + Lists */}
      <div className="pft-group">
        <button type="button" className={`pft-btn ${fmt?.align === 'left' ? 'active' : ''}`} onMouseDown={run('align', 'left')} title="左对齐">
          <AlignLeft size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.align === 'center' ? 'active' : ''}`} onMouseDown={run('align', 'center')} title="居中对齐">
          <AlignCenter size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.align === 'right' ? 'active' : ''}`} onMouseDown={run('align', 'right')} title="右对齐">
          <AlignRight size={13} />
        </button>
        <button type="button" className={`pft-btn ${fmt?.align === 'justify' ? 'active' : ''}`} onMouseDown={run('align', 'justify')} title="两端对齐">
          <AlignJustify size={13} />
        </button>
        <select
          className="pft-select pft-select-xs"
          aria-label="行距"
          value={fmt?.lineHeight || ''}
          onChange={(e) => {
            const h = getActiveHandle();
            if (h) h.exec('lineHeight', e.target.value);
          }}
          title="行距 (LineHeightKit)"
        >
          <option value="">行距</option>
          <option value="1.5">1.5×</option>
          <option value="1.75">1.75×</option>
          <option value="2.0">2.0×</option>
          <option value="2.2">2.2×</option>
        </select>
        <button type="button" className="pft-btn" onMouseDown={run('ul')} title="无序列表 (ul)">
          <List size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('ol')} title="有序列表 (ol)">
          <ListOrdered size={13} />
        </button>
        <button type="button" className="pft-btn" id="btn-plate-todo" onMouseDown={run('todo')} title="待办清单 (TodoList)">
          <CheckSquare size={13} />
        </button>
      </div>
      <span className="pft-sep" />

      {/* Rich Insertions: Table / Callout / Toggle / Columns / Math / Link / Date / HR */}
      <div className="pft-group">
        <button type="button" className="pft-btn" onMouseDown={run('table:insert')} title="插入可合并表格 (3×3)">
          <TableIcon size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('insert:callout')} title="插入高亮提示框 (Callout)">
          <AlertCircle size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('insert:toggle')} title="插入折叠详情块 (Toggle)">
          <ChevronDownSquare size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('insert:columns')} title="插入双栏布局 (Columns)">
          <Columns2 size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('insert:equation')} title="插入 KaTeX 工程公式">
          <Sigma size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('insert:link')} title="插入超链接">
          <LinkIcon size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('insert:date')} title="插入当前日期">
          <Calendar size={13} />
        </button>
        <button type="button" className="pft-btn" onMouseDown={run('insert:hr')} title="插入分割线">
          <Minus size={13} />
        </button>
      </div>
      <span className="pft-sep" />

      {/* Track Changes (SuggestionKit) + CommentKit + Find/Replace */}
      <div className="pft-group">
        <button
          type="button"
          id="btn-plate-suggestion-mode"
          className={`pft-btn pft-label-btn ${suggestionMode ? 'active-warn' : ''}`}
          onMouseDown={(e) => {
            e.preventDefault();
            const next = !suggestionMode;
            setSuggestionMode(next);
            handlesRef.current.forEach((h) => {
              try {
                const isBlkLocked = Boolean(h.getFormatState().locked);
                h.editor.setOption({ key: 'suggestion' } as any, 'isSuggesting', next && !isBlkLocked);
              } catch (_) {}
            });
            callbacks.onNotify?.(
              next ? '✎ 已开启 Track Changes 修订追踪模式（新增/删除均显示红绿标记）' : '已退出 Track Changes 修订追踪模式'
            );
          }}
          title="切换 Track Changes 修订追踪模式"
        >
          <GitCompareArrows size={12} /> 修订追踪
        </button>
        <button
          type="button"
          id="btn-plate-add-comment"
          className="pft-btn pft-label-btn"
          onMouseDown={(e) => {
            e.preventDefault();
            const h = getActiveHandle();
            if (!h) {
              callbacks.onNotify?.('请先选中正文文字再添加行内批注');
              return;
            }
            h.addCommentOnSelection();
          }}
          title="对当前选区添加行内批注 (CommentKit)"
        >
          <MessageSquarePlus size={12} /> 批注
        </button>
        <button
          type="button"
          id="btn-plate-find"
          className={`pft-btn ${findOpen ? 'active' : ''}`}
          onMouseDown={(e) => {
            e.preventDefault();
            setFindOpen(!findOpen);
          }}
          title="查找与替换 (⌘F)"
        >
          <Search size={13} />
        </button>
      </div>
      <span className="pft-sep" />

      {/* Domain & Official AI CTA */}
      <div className="pft-group">
        <button
          type="button"
          id="btn-plate-ai-menu"
          className="pft-btn pft-ai-cta"
          onMouseDown={(e) => {
            e.preventDefault();
            const h = getActiveHandle();
            if (!h) {
              callbacks.onNotify?.('请先点击一个正文段落以唤起 Plate AI');
              return;
            }
            h.openAiMenu('edit');
          }}
          title="唤起官方 Plate AI 助手 (⌘J)：续写/润色/强条补强/审校批注"
        >
          <Sparkles size={12} /> AI (⌘J)
        </button>
        <button
          type="button"
          id="btn-plate-insert-slot"
          className="pft-btn pft-label-btn"
          onMouseDown={(e) => {
            e.preventDefault();
            e.stopPropagation();
          }}
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            callbacks.onOpenSlotPicker?.(activeBlockId || '', e.currentTarget);
          }}
          title="插入联动参数芯片 (SlotChip)"
        >
          <Hash size={12} /> 插参数
        </button>
        <button
          type="button"
          id="btn-plate-insert-ref"
          className="pft-btn pft-label-btn"
          onMouseDown={(e) => {
            e.preventDefault();
            e.stopPropagation();
          }}
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            callbacks.onOpenQuickRef?.(activeBlockId || '');
          }}
          title="检索并插入规范/政策引用芯片 (CitationPill)"
        >
          <BookOpen size={12} /> 插规范
        </button>
        <button
          type="button"
          id="btn-plate-lock-blk"
          className={`pft-btn pft-label-btn ${isLocked ? 'active-warn' : ''}`}
          onMouseDown={(e) => {
            e.preventDefault();
            e.stopPropagation();
          }}
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            const bid = activeBlockId || getActiveHandle()?.blockId;
            if (bid) callbacks.onToggleBlockLock?.(bid);
          }}
          title={isLocked ? '解锁当前段' : '锁定当前段（V7 防 AI 覆盖）'}
        >
          {isLocked ? <Unlock size={12} /> : <Lock size={12} />} {isLocked ? '解锁段' : '锁当前段'}
        </button>
        <button
          type="button"
          id="btn-plate-slash-menu"
          className="pft-btn"
          onMouseDown={(e) => {
            e.preventDefault();
            e.stopPropagation();
          }}
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            const rect = e.currentTarget.getBoundingClientRect();
            callbacks.onSlashTrigger?.(activeBlockId || '', rect);
          }}
          title="呼出 13 条工程 / 快捷命令"
        >
          <Slash size={12} />
        </button>
      </div>
    </div>
  );
}
