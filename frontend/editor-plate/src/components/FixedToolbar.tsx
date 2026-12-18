import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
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
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Columns2,
  Link as LinkIcon,
  Calendar,
  Minus,
  Lock,
  Unlock,
  Hash,
  BookOpen,
  Slash,
  Plus,
  Type,
} from 'lucide-react';
import { usePlateWorkbench } from '../context';

type OpenMenuKind = 'format' | 'align' | 'insert' | null;

const TEXT_COLORS: Array<{ value: string; label: string; swatch: string }> = [
  { value: '', label: '默认', swatch: '#1c1e20' },
  { value: '#141515', label: '黑曜石', swatch: '#141515' },
  { value: '#3D5A68', label: '板岩蓝', swatch: '#3D5A68' },
  { value: '#B84B27', label: '陶土橙', swatch: '#B84B27' },
  { value: '#2E7D5B', label: '合规绿', swatch: '#2E7D5B' },
  { value: '#C62828', label: '警示红', swatch: '#C62828' },
];

const BG_COLORS: Array<{ value: string; label: string; swatch: string }> = [
  { value: '', label: '无', swatch: 'transparent' },
  { value: '#FEF08A', label: '暖黄', swatch: '#FEF08A' },
  { value: '#DBEAFE', label: '浅蓝', swatch: '#DBEAFE' },
  { value: '#DCFCE7', label: '浅绿', swatch: '#DCFCE7' },
  { value: '#FFEDD5', label: '浅橙', swatch: '#FFEDD5' },
];

const LINE_HEIGHTS: Array<{ value: string; label: string }> = [
  { value: '', label: '默认' },
  { value: '1.5', label: '1.5×' },
  { value: '1.75', label: '1.75×' },
  { value: '2.0', label: '2.0×' },
  { value: '2.2', label: '2.2×' },
];

const ALIGN_OPTIONS: Array<{ value: string; label: string; Icon: any }> = [
  { value: 'left', label: '左对齐', Icon: AlignLeft },
  { value: 'center', label: '居中对齐', Icon: AlignCenter },
  { value: 'right', label: '右对齐', Icon: AlignRight },
  { value: 'justify', label: '两端对齐', Icon: AlignJustify },
];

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

  const [openMenu, setOpenMenu] = useState<OpenMenuKind>(null);
  const [menuPos, setMenuPos] = useState<{ top: number; left: number }>({ top: 0, left: 0 });
  const [canScrollLeft, setCanScrollLeft] = useState(false);
  const [canScrollRight, setCanScrollRight] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const trackRef = useRef<HTMLDivElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const menuOpenedAtRef = useRef<number>(0);
  const menuOpenedScrollRef = useRef<number>(0);

  const updateScrollEdges = useCallback(() => {
    const wrap = wrapRef.current;
    const el = trackRef.current;
    if (!wrap || !el) return;
    // Compare against outer wrapper width so mounting/unmounting flex nudge arrows never loops ResizeObserver.
    const needsScroll = el.scrollWidth > wrap.clientWidth + 1;
    if (!needsScroll) {
      if (el.scrollLeft !== 0) el.scrollLeft = 0;
      setCanScrollLeft((prev) => (prev ? false : prev));
      setCanScrollRight((prev) => (prev ? false : prev));
      return;
    }
    const maxScroll = el.scrollWidth - el.clientWidth;
    const nextLeft = el.scrollLeft > 1;
    const nextRight = maxScroll > 1 && el.scrollLeft < maxScroll - 1;
    setCanScrollLeft((prev) => (prev === nextLeft ? prev : nextLeft));
    setCanScrollRight((prev) => (prev === nextRight ? prev : nextRight));
  }, []);

  const nudgeScroll = useCallback(
    (delta: number) => {
      const el = trackRef.current;
      if (!el) return;
      setOpenMenu(null);
      if (typeof el.scrollBy === 'function') {
        el.scrollBy({ left: delta, behavior: 'smooth' });
      } else {
        el.scrollLeft += delta;
      }
      window.requestAnimationFrame(updateScrollEdges);
    },
    [updateScrollEdges]
  );

  useEffect(() => {
    const wrap = wrapRef.current;
    const el = trackRef.current;
    if (!wrap || !el) return;
    updateScrollEdges();
    const rafId = window.requestAnimationFrame(updateScrollEdges);
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => {
        updateScrollEdges();
      });
      ro.observe(wrap);
    }
    const onScroll = () => {
      updateScrollEdges();
      if (
        performance.now() - menuOpenedAtRef.current > 120 &&
        Math.abs(el.scrollLeft - menuOpenedScrollRef.current) > 2
      ) {
        setOpenMenu((cur) => (cur ? null : cur));
      }
    };
    el.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', updateScrollEdges);
    let cancelled = false;
    const fontsReady = (document as any).fonts?.ready;
    if (fontsReady && typeof fontsReady.then === 'function') {
      fontsReady.then(() => {
        if (!cancelled) updateScrollEdges();
      });
    }
    return () => {
      cancelled = true;
      window.cancelAnimationFrame(rafId);
      ro?.disconnect();
      el.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', updateScrollEdges);
    };
  }, [updateScrollEdges]);

  const getActiveHandle = () => {
    if (activeBlockId && handlesRef.current.has(activeBlockId)) {
      return handlesRef.current.get(activeBlockId)!;
    }
    const first = handlesRef.current.values().next();
    return first.done ? null : first.value;
  };

  const execCommand = (cmd: string, payload?: any) => {
    const h = getActiveHandle();
    if (!h) {
      callbacks.onNotify?.('请先点击一个已展开的正文段落');
      return;
    }
    h.exec(cmd, payload);
  };

  const run = (cmd: string, payload?: any, closeAfter = false) => (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    execCommand(cmd, payload);
    if (closeAfter) setOpenMenu(null);
  };

  const togglePopover = (kind: Exclude<OpenMenuKind, null>, estWidth: number) => (e: React.MouseEvent<HTMLButtonElement>) => {
    e.preventDefault();
    e.stopPropagation();
    if (openMenu === kind) {
      setOpenMenu(null);
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    const maxLeft = Math.max(8, window.innerWidth - estWidth - 10);
    const left = Math.max(8, Math.min(rect.left, maxLeft));
    const top = Math.min(rect.bottom + 6, Math.max(40, window.innerHeight - 240));
    menuOpenedAtRef.current = performance.now();
    menuOpenedScrollRef.current = trackRef.current?.scrollLeft ?? 0;
    setMenuPos({ top, left });
    setOpenMenu(kind);
  };

  useEffect(() => {
    if (!openMenu) return;
    const onDocDown = (ev: MouseEvent) => {
      const target = ev.target as HTMLElement | null;
      if (target && (popoverRef.current?.contains(target) || target.closest('.pft-menu-trigger'))) {
        return;
      }
      setOpenMenu(null);
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') setOpenMenu(null);
    };
    const onResize = () => setOpenMenu(null);
    document.addEventListener('mousedown', onDocDown, true);
    window.addEventListener('keydown', onKey);
    window.addEventListener('resize', onResize);
    return () => {
      document.removeEventListener('mousedown', onDocDown, true);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onResize);
    };
  }, [openMenu]);

  const fmt = activeFormat;
  const isLocked = Boolean(fmt?.locked);

  useEffect(() => {
    updateScrollEdges();
  }, [isLocked, updateScrollEdges]);

  const trackFadeCls =
    canScrollLeft && canScrollRight
      ? ' pft-fade-both'
      : canScrollLeft
        ? ' pft-fade-left'
        : canScrollRight
          ? ' pft-fade-right'
          : '';
  const hasExtraFormat = Boolean(
    fmt?.superscript || fmt?.subscript || fmt?.code || fmt?.color || fmt?.backgroundColor || fmt?.lineHeight
  );
  const activeAlign = ALIGN_OPTIONS.find((o) => o.value === (fmt?.align || 'left')) || ALIGN_OPTIONS[0];
  const ActiveAlignIcon = activeAlign.Icon;

  const renderPopover = () => {
    if (!openMenu) return null;

    let body: React.ReactNode = null;
    let widthCls = '';

    if (openMenu === 'format') {
      widthCls = 'pft-popover-format';
      body = (
        <>
          <div className="pft-pop-section">
            <div className="pft-pop-label">字符样式</div>
            <div className="pft-pop-row">
              <button
                type="button"
                className={`pft-pop-chip ${fmt?.superscript ? 'active' : ''}`}
                onMouseDown={run('superscript', undefined, true)}
                title="上标（如 m²）"
              >
                <Superscript size={13} /> 上标
              </button>
              <button
                type="button"
                className={`pft-pop-chip ${fmt?.subscript ? 'active' : ''}`}
                onMouseDown={run('subscript', undefined, true)}
                title="下标（如 CO₂）"
              >
                <Subscript size={13} /> 下标
              </button>
              <button
                type="button"
                className={`pft-pop-chip ${fmt?.code ? 'active' : ''}`}
                onMouseDown={run('code', undefined, true)}
                title="行内代码"
              >
                <Code size={13} /> 代码
              </button>
            </div>
          </div>

          <div className="pft-pop-section">
            <div className="pft-pop-label">文字颜色</div>
            <div className="pft-pop-swatches">
              {TEXT_COLORS.map((c) => (
                <button
                  key={c.label}
                  type="button"
                  className={`pft-swatch-btn ${(fmt?.color || '') === c.value ? 'active' : ''}`}
                  onMouseDown={run('color', c.value, true)}
                  title={`文字颜色：${c.label}`}
                >
                  <span className="pft-swatch-dot" style={{ background: c.swatch }} />
                  <span>{c.label}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="pft-pop-section">
            <div className="pft-pop-label">背景高亮</div>
            <div className="pft-pop-swatches">
              {BG_COLORS.map((c) => (
                <button
                  key={c.label}
                  type="button"
                  className={`pft-swatch-btn ${(fmt?.backgroundColor || '') === c.value ? 'active' : ''}`}
                  onMouseDown={run('backgroundColor', c.value, true)}
                  title={`背景高亮：${c.label}`}
                >
                  <span
                    className={`pft-swatch-dot ${!c.value ? 'is-none' : ''}`}
                    style={{ background: c.swatch }}
                  />
                  <span>{c.label}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="pft-pop-section">
            <div className="pft-pop-label">段落行距</div>
            <div className="pft-pop-row">
              {LINE_HEIGHTS.map((lh) => (
                <button
                  key={lh.label}
                  type="button"
                  className={`pft-pop-chip ${(fmt?.lineHeight || '') === lh.value ? 'active' : ''}`}
                  onMouseDown={run('lineHeight', lh.value, true)}
                  title={`行距：${lh.label}`}
                >
                  {lh.label}
                </button>
              ))}
            </div>
          </div>
        </>
      );
    } else if (openMenu === 'align') {
      widthCls = 'pft-popover-align';
      body = (
        <div className="pft-pop-list">
          {ALIGN_OPTIONS.map(({ value, label, Icon }) => (
            <button
              key={value}
              type="button"
              className={`pft-pop-item ${(fmt?.align || 'left') === value ? 'active' : ''}`}
              onMouseDown={run('align', value, true)}
              title={label}
            >
              <Icon size={13} />
              <span>{label}</span>
            </button>
          ))}
        </div>
      );
    } else if (openMenu === 'insert') {
      widthCls = 'pft-popover-insert';
      body = (
        <div className="pft-pop-list">
          <button type="button" className="pft-pop-item" onMouseDown={run('insert:callout', undefined, true)} title="插入高亮提示框">
            <AlertCircle size={13} /> <span>高亮提示框</span>
          </button>
          <button type="button" className="pft-pop-item" onMouseDown={run('insert:toggle', undefined, true)} title="插入折叠详情块">
            <ChevronDownSquare size={13} /> <span>折叠详情块</span>
          </button>
          <button type="button" className="pft-pop-item" onMouseDown={run('insert:columns', undefined, true)} title="插入双栏对照布局">
            <Columns2 size={13} /> <span>双栏布局</span>
          </button>
          <button type="button" className="pft-pop-item" onMouseDown={run('insert:equation', undefined, true)} title="插入工程数学公式">
            <Sigma size={13} /> <span>工程公式</span>
          </button>
          <button type="button" className="pft-pop-item" onMouseDown={run('insert:link', undefined, true)} title="插入超链接">
            <LinkIcon size={13} /> <span>超链接</span>
          </button>
          <button type="button" className="pft-pop-item" onMouseDown={run('insert:date', undefined, true)} title="插入当前日期">
            <Calendar size={13} /> <span>当前日期</span>
          </button>
          <button type="button" className="pft-pop-item" onMouseDown={run('insert:hr', undefined, true)} title="插入分割线">
            <Minus size={13} /> <span>分割线</span>
          </button>
        </div>
      );
    }

    return createPortal(
      <div
        ref={popoverRef}
        className={`pft-popover ${widthCls} plate-scope`}
        style={{ top: menuPos.top, left: menuPos.left }}
        data-editor-chrome="1"
        onMouseDown={(e) => e.preventDefault()}
      >
        {body}
      </div>,
      document.body
    ) as unknown as React.ReactNode;
  };

  return (
    <div
      className="plate-fixed-toolbar plate-scope"
      id="plate-fixed-toolbar"
      role="toolbar"
      aria-label="富文本与 AI 写作工具栏"
      onMouseDown={(e) => {
        if ((e.target as HTMLElement).tagName !== 'SELECT') {
          e.preventDefault();
        }
      }}
    >
      <div ref={wrapRef} className="pft-track-wrap">
        {canScrollLeft && (
          <button
            type="button"
            id="btn-plate-tb-scroll-left"
            className="pft-scroll-nudge pft-scroll-nudge-left"
            onMouseDown={(e) => {
              e.preventDefault();
              e.stopPropagation();
            }}
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              nudgeScroll(-180);
            }}
            title="向左滚动工具栏"
            aria-label="向左滚动工具栏"
          >
            <ChevronLeft size={13} />
          </button>
        )}
        <div
          ref={trackRef}
          className={`pft-scroll-track${trackFadeCls}`}
          onWheel={(e) => {
            const el = trackRef.current;
            if (!el || el.scrollWidth <= el.clientWidth) return;
            if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
              el.scrollLeft += e.deltaY;
              setOpenMenu((cur) => (cur ? null : cur));
              updateScrollEdges();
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

        {/* Heading / Font / Size */}
        <div className="pft-group">
          <select
            className="pft-select"
            aria-label="段落层级"
            title="段落层级"
            value={fmt?.blockType || 'p'}
            onChange={(e) => execCommand('heading', e.target.value)}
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
            title="字体"
            value={fmt?.fontFamily || ''}
            onChange={(e) => execCommand('fontFamily', e.target.value)}
          >
            <option value="">默认字体</option>
            <option value="FangSong, 仿宋, serif">仿宋公文</option>
            <option value="SimHei, 黑体, sans-serif">黑体</option>
            <option value="'Microsoft YaHei', 微软雅黑, sans-serif">微软雅黑</option>
          </select>

          <select
            className="pft-select pft-select-xs"
            aria-label="字号"
            title="字号"
            value={fmt?.fontSize || ''}
            onChange={(e) => execCommand('fontSize', e.target.value)}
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

        {/* High-frequency Marks + Format Popover */}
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
          <button
            type="button"
            id="btn-plate-format-menu"
            className={`pft-btn pft-label-btn pft-menu-trigger ${openMenu === 'format' || hasExtraFormat ? 'active' : ''}`}
            onMouseDown={togglePopover('format', 276)}
            title="更多字符格式（上下标、代码、字色、底色、行距）"
            aria-expanded={openMenu === 'format'}
          >
            <Type size={12} /> 格式 <ChevronDown size={11} />
          </button>
        </div>
        <span className="pft-sep" />

        {/* Align Popover + Lists */}
        <div className="pft-group">
          <button
            type="button"
            id="btn-plate-align-menu"
            className={`pft-btn pft-menu-trigger ${openMenu === 'align' || (fmt?.align && fmt.align !== 'left') ? 'active' : ''}`}
            onMouseDown={togglePopover('align', 132)}
            title={`对齐方式（当前：${activeAlign.label}）`}
            aria-expanded={openMenu === 'align'}
          >
            <ActiveAlignIcon size={13} />
            <ChevronDown size={10} />
          </button>
          <button type="button" className="pft-btn" onMouseDown={run('ul')} title="无序列表">
            <List size={13} />
          </button>
          <button type="button" className="pft-btn" onMouseDown={run('ol')} title="有序列表">
            <ListOrdered size={13} />
          </button>
          <button type="button" className="pft-btn" id="btn-plate-todo" onMouseDown={run('todo')} title="待办清单">
            <CheckSquare size={13} />
          </button>
        </div>
        <span className="pft-sep" />

        {/* Table + Insert Popover */}
        <div className="pft-group">
          <button type="button" className="pft-btn" onMouseDown={run('table:insert')} title="插入可合并表格（3×3）">
            <TableIcon size={13} />
          </button>
          <button
            type="button"
            id="btn-plate-insert-menu"
            className={`pft-btn pft-label-btn pft-menu-trigger ${openMenu === 'insert' ? 'active' : ''}`}
            onMouseDown={togglePopover('insert', 164)}
            title="插入富媒体块（提示框、折叠块、双栏、公式、链接、日期、分割线）"
            aria-expanded={openMenu === 'insert'}
          >
            <Plus size={12} /> 插入 <ChevronDown size={11} />
          </button>
        </div>
        <span className="pft-sep" />

        {/* Review & Search */}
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
                next ? '已开启修订追踪模式（新增与删除均显示红绿标记）' : '已退出修订追踪模式'
              );
            }}
            title="切换修订追踪模式"
          >
            <GitCompareArrows size={12} /> 修订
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
            title="对当前选区添加行内批注"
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

        {/* Domain Controls */}
        <div className="pft-group">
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
            title="插入联动参数"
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
            title="检索并插入规范与政策引用"
          >
            <BookOpen size={12} /> 插规范
          </button>
          <button
            type="button"
            id="btn-plate-lock-blk"
            className={`pft-btn ${isLocked ? 'active-warn' : ''}`}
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
            title={isLocked ? '解锁当前段' : '锁定当前段（防止 AI 自动覆盖）'}
            aria-label={isLocked ? '解锁当前段' : '锁定当前段'}
          >
            {isLocked ? <Unlock size={12} /> : <Lock size={12} />}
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
            title="呼出 14 条工程快捷命令"
          >
            <Slash size={12} />
          </button>
        </div>
        </div>
        {canScrollRight && (
          <button
            type="button"
            id="btn-plate-tb-scroll-right"
            className="pft-scroll-nudge pft-scroll-nudge-right"
            onMouseDown={(e) => {
              e.preventDefault();
              e.stopPropagation();
            }}
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              nudgeScroll(180);
            }}
            title="向右滚动工具栏"
            aria-label="向右滚动工具栏"
          >
            <ChevronRight size={13} />
          </button>
        )}
      </div>

      {/* Right-pinned AI CTA (always visible without scrolling on narrow viewports) */}
      <div className="pft-pinned-right">
        <button
          type="button"
          id="btn-plate-ai-menu"
          className="pft-btn pft-ai-cta"
          onMouseDown={(e) => {
            e.preventDefault();
            const h = getActiveHandle();
            if (!h) {
              callbacks.onNotify?.('请先点击一个正文段落以唤起 AI 写作助手');
              return;
            }
            h.openAiMenu('edit');
          }}
          title="唤起 AI 写作助手 (⌘J)：续写、润色、强条补强与审校批注"
        >
          <Sparkles size={12} /> AI (⌘J)
        </button>
      </div>

      {renderPopover()}
    </div>
  );
}
