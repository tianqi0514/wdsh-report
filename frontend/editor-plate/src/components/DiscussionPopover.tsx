import React, { useState } from 'react';
import { MessageSquare, CheckCircle2, Send, Sparkles, Trash2 } from 'lucide-react';
import { usePlateWorkbench } from '../context';

export function BlockDiscussionsStrip({ blockId }: { blockId: string }) {
  const {
    discussions,
    replyDiscussion,
    resolveDiscussion,
    deleteDiscussion,
    activeDiscussionId,
    setActiveDiscussionId,
  } = usePlateWorkbench();
  const [replyMap, setReplyMap] = useState<Record<string, string>>({});

  const blockDiscs = discussions.filter((d) => d.blockId === blockId && !d.resolved);
  if (!blockDiscs.length) return null;

  return (
    <div className="plate-disc-strip" contentEditable={false} data-editor-chrome="1">
      {blockDiscs.map((d) => {
        const isActive = activeDiscussionId === d.id;
        const draft = replyMap[d.id] || '';
        return (
          <div
            key={d.id}
            className={`plate-disc-card ${isActive ? 'active' : ''}`}
            onClick={() => setActiveDiscussionId(d.id)}
          >
            <div className="plate-disc-head">
              <span className="plate-disc-anchor">
                <MessageSquare size={11} /> 行内批注{d.anchorText ? ` · 「${d.anchorText.slice(0, 32)}」` : ''}
              </span>
              <div className="plate-disc-actions">
                <button
                  type="button"
                  className="ptb-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    resolveDiscussion(d.id);
                  }}
                  title="标记该批注已解决"
                >
                  <CheckCircle2 size={11} /> 解决
                </button>
                <button
                  type="button"
                  className="ptb-btn ptb-danger"
                  onClick={(e) => {
                    e.stopPropagation();
                    deleteDiscussion(d.id);
                  }}
                  title="永久删除该批注"
                >
                  <Trash2 size={11} /> 删除
                </button>
              </div>
            </div>
            <div className="plate-disc-msgs">
              {d.comments.map((cm) => (
                <div key={cm.id} className="plate-disc-msg">
                  <div className="plate-disc-author">
                    {cm.isAi ? <Sparkles size={10} /> : null}
                    <strong>{cm.author}</strong>
                    <span>{cm.createdAt}</span>
                  </div>
                  <div className="plate-disc-text">{cm.text}</div>
                </div>
              ))}
            </div>
            <div className="plate-disc-reply">
              <input
                type="text"
                value={draft}
                onChange={(e) => setReplyMap((prev) => ({ ...prev, [d.id]: e.target.value }))}
                onKeyDown={(e) => {
                  if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
                  if (e.key === 'Enter' && draft.trim()) {
                    e.preventDefault();
                    replyDiscussion(d.id, draft.trim(), '项目总工');
                    setReplyMap((prev) => ({ ...prev, [d.id]: '' }));
                  }
                }}
                placeholder="回复批注…"
              />
              <button
                type="button"
                className="ptb-btn ptb-accent"
                onClick={() => {
                  if (!draft.trim()) return;
                  replyDiscussion(d.id, draft.trim(), '项目总工');
                  setReplyMap((prev) => ({ ...prev, [d.id]: '' }));
                }}
              >
                <Send size={10} />
              </button>
            </div>
          </div>
        );
      })}
    </div>
  );
}
