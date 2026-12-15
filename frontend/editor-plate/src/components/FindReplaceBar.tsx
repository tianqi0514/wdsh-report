import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Search, Replace, ChevronUp, ChevronDown, X } from 'lucide-react';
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
    findOpen,
    setFindOpen,
    findQuery,
    setFindQuery,
    replaceQuery,
    setReplaceQuery,
    handlesRef,
    activeBlockId,
    setActiveBlockId,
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
  }, [findOpen, findQuery, handlesRef, scanTick]);

  const matches = useMemo<MatchEntry[]>(() => {
    if (!findOpen || !findQuery) return [];
    const qLower = findQuery.toLowerCase();
    const qLen = findQuery.length;
    const found: MatchEntry[] = [];

    // Order handles by DOM order so prev/next flows top-to-bottom naturally
    const domOrderedIds: string[] = [];
    try {
      document.querySelectorAll('[data-plate-block-id]').forEach((el) => {
        const bid = el.getAttribute('data-plate-block-id');
        if (bid && handlesRef.current.has(bid) && !domOrderedIds.includes(bid)) {
          domOrderedIds.push(bid);
        }
      });
    } catch (_) {}
    handlesRef.current.forEach((_h, bid) => {
      if (!domOrderedIds.includes(bid)) domOrderedIds.push(bid);
    });

    for (const bid of domOrderedIds) {
      const h = handlesRef.current.get(bid);
      if (!h) continue;
      collectMatchesInNodes(h.editor?.children || [], qLower, qLen, bid, [], found);
    }
    return found;
  }, [findOpen, findQuery, handlesRef, scanTick]);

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
      if (!h) return;
      setActiveBlockId(entry.blockId);
      try {
        h.editor.tf.select({
          anchor: { path: entry.path, offset: entry.startOffset },
          focus: { path: entry.path, offset: entry.endOffset },
        });
        h.focus();
        const blockEl = document.querySelector(`[data-plate-block-id="${CSS.escape(entry.blockId)}"]`);
        if (blockEl) {
          const hitEl = blockEl.querySelector('.plate-find-hit') || blockEl;
          hitEl.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
      } catch (_) {}
    },
    [handlesRef, setActiveBlockId]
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
    if (!h) return;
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
