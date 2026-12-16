import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Search, Replace, ChevronUp, ChevronDown, X } from 'lucide-react';
import { deserializeHtmlToPlate } from '../htmlCodec';
import { usePlateWorkbench } from '../context';

interface MatchEntry {
  blockId: string;
  path: number[];
  startOffset: number;
  endOffset: number;
}

function collectMatchesInNodes(
  nodes: any[],
  queryLower: string,
  qLen: number,
  blockId: string,
  basePath: number[],
  out: MatchEntry[]
): void {
  (nodes || []).forEach((n, idx) => {
    if (!n) return;
    const p = [...basePath, idx];
    if (typeof n.text === 'string') {
      const hay = n.text.toLowerCase();
      let from = 0;
      while (from <= hay.length - qLen) {
        const found = hay.indexOf(queryLower, from);
        if (found === -1) break;
        out.push({
          blockId,
          path: p,
          startOffset: found,
          endOffset: found + qLen,
        });
        from = found + Math.max(1, qLen);
      }
    } else if (Array.isArray(n.children)) {
      collectMatchesInNodes(n.children, queryLower, qLen, blockId, p, out);
    }
  });
}

export function FindReplaceBar() {
  const {
    blocks,
    findOpen,
    setFindOpen,
    findQuery,
    setFindQuery,
    replaceQuery,
    setReplaceQuery,
    handlesRef,
    localHtmlOverridesRef,
    activeBlockId,
    activateBlock,
    callbacks,
  } = usePlateWorkbench();
  const inputRef = useRef<HTMLInputElement>(null);
  const [matchIdx, setMatchIdx] = useState(0);
  const [scanTick, setScanTick] = useState(0);

  useEffect(() => {
    if (findOpen) {
      setScanTick((t) => t + 1);
      setTimeout(() => inputRef.current?.focus(), 20);
    }
  }, [findOpen]);

  // Sync findQuery into every mounted Plate editor's FindReplacePlugin option
  useEffect(() => {
    handlesRef.current.forEach((h) => {
      try {
        h.editor.setOption({ key: 'findReplace' } as any, 'search', findOpen ? findQuery : '');
      } catch (_) {}
    });
  }, [findOpen, findQuery, handlesRef, scanTick, activeBlockId]);

  const matches = useMemo<MatchEntry[]>(() => {
    if (!findOpen || !findQuery) return [];
    const qLower = findQuery.toLowerCase();
    const qLen = findQuery.length;
    const found: MatchEntry[] = [];

    // Scan ALL expanded chapter blocks in exact order (mounted live Plate + lazy static previews!)
    const expanded = (blocks || []).filter((b) => !b.is_collapsed);
    for (const blk of expanded) {
      const h = handlesRef.current.get(blk.id);
      if (h) {
        collectMatchesInNodes(h.editor?.children || [], qLower, qLen, blk.id, [], found);
      } else {
        const rawHtml = localHtmlOverridesRef.current.get(blk.id) ?? blk.html_content ?? '';
        const ast = deserializeHtmlToPlate(rawHtml);
        collectMatchesInNodes(ast, qLower, qLen, blk.id, [], found);
      }
    }
    return found;
  }, [blocks, findOpen, findQuery, handlesRef, localHtmlOverridesRef, scanTick]);

  useEffect(() => {
    if (!matches.length) {
      setMatchIdx(0);
    } else if (matchIdx >= matches.length) {
      setMatchIdx(0);
    }
  }, [matches.length, matchIdx]);

  const jumpToMatch = useCallback(
    (entry: MatchEntry | undefined) => {
      if (!entry) return;
      const h = handlesRef.current.get(entry.blockId);
      if (!h) {
        // Activate lazy block cleanly and scroll it into view
        activateBlock(entry.blockId, { focus: true });
        setTimeout(() => {
          const mounted = handlesRef.current.get(entry.blockId);
          if (mounted) {
            try {
              mounted.editor.setOption({ key: 'findReplace' } as any, 'search', findQuery);
              if (mounted.editor.api?.hasPath?.(entry.path)) {
                mounted.editor.tf.select({
                  anchor: { path: entry.path, offset: entry.startOffset },
                  focus: { path: entry.path, offset: entry.endOffset },
                });
              }
              mounted.focus();
            } catch (_) {}
          }
          const blockEl = document.querySelector(`[data-plate-block-id="${CSS.escape(entry.blockId)}"]`);
          if (blockEl) {
            const hitEl = blockEl.querySelector('.plate-find-hit') || blockEl;
            hitEl.scrollIntoView({ block: 'center', behavior: 'smooth' });
          }
        }, 40);
        return;
      }

      activateBlock(entry.blockId, { focus: false });
      try {
        if (h.editor.api?.hasPath?.(entry.path)) {
          h.editor.tf.select({
            anchor: { path: entry.path, offset: entry.startOffset },
            focus: { path: entry.path, offset: entry.endOffset },
          });
        }
        h.focus();
        const blockEl = document.querySelector(`[data-plate-block-id="${CSS.escape(entry.blockId)}"]`);
        if (blockEl) {
          const hitEl = blockEl.querySelector('.plate-find-hit') || blockEl;
          hitEl.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
      } catch (_) {}
    },
    [activateBlock, findQuery, handlesRef]
  );

  const navigateMatch = useCallback(
    (delta: number) => {
      if (!matches.length) return;
      const next = (matchIdx + delta + matches.length) % matches.length;
      setMatchIdx(next);
      jumpToMatch(matches[next]);
    },
    [jumpToMatch, matchIdx, matches]
  );

  if (!findOpen) return null;

  const replaceInActive = (replaceAll: boolean) => {
    if (!findQuery) return;
    const currentMatch = matches[matchIdx];
    const targetBlockId = currentMatch?.blockId || activeBlockId;
    const h =
      (targetBlockId && handlesRef.current.get(targetBlockId)) ||
      handlesRef.current.values().next().value;
    if (!h) {
      if (targetBlockId) activateBlock(targetBlockId, { focus: true });
      callbacks.onNotify?.('正在激活目标段落，请再次点击替换');
      return;
    }
    if (h.getFormatState().locked) {
      callbacks.onNotify?.('🔒 当前段落已人工锁定，无法执行替换，请先解锁');
      return;
    }
    const ok = h.exec(replaceAll ? 'find:replaceAll' : 'find:replaceOne', {
      find: findQuery,
      replace: replaceQuery,
    });
    setScanTick((t) => t + 1);
    if (ok) {
      callbacks.onNotify?.(
        replaceAll
          ? `✓ 已将本段中「${findQuery}」替换为「${replaceQuery}」`
          : `✓ 已替换 1 处「${findQuery}」`
      );
    } else {
      callbacks.onNotify?.(`当前段未找到「${findQuery}」`);
    }
  };

  return (
    <div className="plate-find-bar plate-scope" id="plate-find-bar" data-editor-chrome="1">
      <div className="pfb-field">
        <Search size={12} />
        <input
          ref={inputRef}
          type="text"
          value={findQuery}
          onChange={(e) => {
            setFindQuery(e.target.value);
            setMatchIdx(0);
            setScanTick((t) => t + 1);
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
            if (e.key === 'Escape') {
              setFindOpen(false);
            } else if (e.key === 'Enter') {
              e.preventDefault();
              navigateMatch(e.shiftKey ? -1 : 1);
            }
          }}
          placeholder="查找正文关键字…"
        />
        {findQuery && (
          <span
            className={`pfb-count ${matches.length === 0 ? 'is-zero' : ''}`}
            data-find-count={matches.length}
            title={matches.length ? `第 ${matchIdx + 1} 处 / 共 ${matches.length} 处匹配` : '无匹配项'}
          >
            {matches.length ? `${matchIdx + 1} / ${matches.length}` : '0 / 0'}
          </span>
        )}
      </div>
      <div className="pfb-nav">
        <button
          type="button"
          className="ptb-btn pfb-nav-btn"
          id="btn-plate-find-prev"
          onClick={() => navigateMatch(-1)}
          disabled={!matches.length}
          title="上一个匹配 (Shift+Enter)"
        >
          <ChevronUp size={12} />
        </button>
        <button
          type="button"
          className="ptb-btn pfb-nav-btn"
          id="btn-plate-find-next"
          onClick={() => navigateMatch(1)}
          disabled={!matches.length}
          title="下一个匹配 (Enter)"
        >
          <ChevronDown size={12} />
        </button>
      </div>
      <div className="pfb-field">
        <Replace size={12} />
        <input
          type="text"
          value={replaceQuery}
          onChange={(e) => setReplaceQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
            if (e.key === 'Enter') replaceInActive(false);
            if (e.key === 'Escape') setFindOpen(false);
          }}
          placeholder="替换为…"
        />
      </div>
      <button type="button" className="ptb-btn" onClick={() => replaceInActive(false)}>替换</button>
      <button type="button" className="ptb-btn ptb-accent" onClick={() => replaceInActive(true)}>全部替换</button>
      <button type="button" className="ptb-btn" onClick={() => setFindOpen(false)} title="关闭 (Esc)">
        <X size={12} />
      </button>
    </div>
  );
}
