import React, { useEffect, useRef } from 'react';
import { Search, Replace, X } from 'lucide-react';
import { usePlateWorkbench } from '../context';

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
    callbacks,
  } = usePlateWorkbench();
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (findOpen) {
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
  }, [findOpen, findQuery, handlesRef]);

  if (!findOpen) return null;

  const replaceInActive = (replaceAll: boolean) => {
    if (!findQuery) return;
    const h = (activeBlockId && handlesRef.current.get(activeBlockId)) || handlesRef.current.values().next().value;
    if (!h) return;
    if (h.getFormatState().locked) {
      callbacks.onNotify?.('🔒 当前段落已人工锁定，无法执行替换，请先解锁');
      return;
    }
    const ok = h.exec(replaceAll ? 'find:replaceAll' : 'find:replaceOne', {
      find: findQuery,
      replace: replaceQuery,
    });
    if (ok) {
      callbacks.onNotify?.(replaceAll ? `✓ 已将本段中「${findQuery}」替换为「${replaceQuery}」` : `✓ 已替换 1 处「${findQuery}」`);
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
          onChange={(e) => setFindQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') setFindOpen(false);
          }}
          placeholder="查找正文关键字…"
        />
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
