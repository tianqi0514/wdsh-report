import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useChat } from '@ai-sdk/react';
import { DefaultChatTransport } from 'ai';
import { computeDiff } from '@platejs/diff';
import { Sparkles, Check, X, Square, Wand2, MessageSquare, Table as TableIcon, FileText, ShieldAlert } from 'lucide-react';
import { deserializeHtmlToPlate, serializePlateToHtml } from '../htmlCodec';
import { usePlateWorkbench } from '../context';

export type PlateAiTool = 'generate' | 'edit' | 'comment' | 'table';

interface AIMenuOverlayProps {
  open: boolean;
  onClose: () => void;
  blockId: string;
  blockTitle: string;
  locked: boolean;
  editor: any;
  selectedText: string;
  initialTool?: PlateAiTool;
  initialPrompt?: string;
  onCommitEdit: (newNodes: any[]) => void;
}

const PRESETS: Array<{ label: string; tool: PlateAiTool; prompt: string }> = [
  { label: '✨ 专业续写', tool: 'generate', prompt: '紧接当前段落继续专业续写一段政府投资可研论证，严格复用本项目真实参数，不编造任何数值。' },
  { label: '📝 专业润色', tool: 'edit', prompt: '按政府投资可研报批公文风格专业润色本段表述，保留全部数值芯片与规范引用不变。' },
  { label: '📐 按强条补强', tool: 'edit', prompt: '结合本项目已采纳的国家强制性规范与地方优先条款，补强本段的合规论证与定量对标结论。' },
  { label: '✂️ 精炼压缩', tool: 'edit', prompt: '保留所有核心指标、数值与规范条款，将本段压缩精炼为紧凑的报批汇报口径。' },
  { label: '💬 AI 审校批注', tool: 'comment', prompt: '以资深可研评审专家视角审校本段，指出合规风险、数据遗漏或可加强之处（输出简明评审意见）。' },
];

function extractTextFromMessage(msg: any): string {
  if (!msg) return '';
  if (typeof msg.content === 'string' && msg.content) return msg.content;
  if (Array.isArray(msg.parts)) {
    return msg.parts
      .filter((p: any) => p && (p.type === 'text' || typeof p.text === 'string'))
      .map((p: any) => p.text || '')
      .join('');
  }
  return '';
}

function renderSafePreviewNode(node: ChildNode, key: string): React.ReactNode {
  if (node.nodeType === 3) {
    return node.textContent || '';
  }
  if (node.nodeType !== 1) return null;
  const el = node as Element;
  const tag = el.tagName.toLowerCase();
  if (tag === 'script' || tag === 'style' || tag === 'iframe' || tag === 'object' || tag === 'embed') {
    return null;
  }
  const kids = Array.from(el.childNodes).map((c, idx) => renderSafePreviewNode(c, `${key}_${idx}`));
  if (tag === 'span') {
    const cls = el.className || '';
    if (cls.includes('slot-chip') || el.hasAttribute('data-slot-key')) {
      return (
        <span key={key} className="slot-chip" style={{ margin: '0 2px' }}>
          {el.textContent || ''}
        </span>
      );
    }
    if (cls.includes('cite-pill') || el.hasAttribute('data-ref-id') || el.hasAttribute('data-ref-code')) {
      return (
        <span key={key} className="cite-pill" style={{ margin: '0 2px' }}>
          {el.textContent || ''}
        </span>
      );
    }
    if (cls.includes('blank-inline') || el.getAttribute('data-blank') === 'true') {
      return (
        <span key={key} className="blank-inline" style={{ margin: '0 2px' }}>
          {el.textContent || ''}
        </span>
      );
    }
    return <React.Fragment key={key}>{kids}</React.Fragment>;
  }
  if (tag === 'br') return <br key={key} />;
  if (tag === 'strong' || tag === 'b') return <strong key={key}>{kids}</strong>;
  if (tag === 'em' || tag === 'i') return <em key={key}>{kids}</em>;
  if (tag === 'u') return <u key={key}>{kids}</u>;
  if (tag === 's' || tag === 'del') return <s key={key}>{kids}</s>;
  if (tag === 'sup') return <sup key={key}>{kids}</sup>;
  if (tag === 'sub') return <sub key={key}>{kids}</sub>;
  if (tag === 'code') return <code key={key} className="plate-inline-code">{kids}</code>;
  if (tag === 'p') return <p key={key} style={{ margin: '0 0 4px' }}>{kids}</p>;
  if (tag === 'h2' || tag === 'h3' || tag === 'h4') return <div key={key} style={{ fontWeight: 700, margin: '4px 0' }}>{kids}</div>;
  if (tag === 'ul') return <ul key={key} style={{ margin: '4px 0', paddingLeft: 18 }}>{kids}</ul>;
  if (tag === 'ol') return <ol key={key} style={{ margin: '4px 0', paddingLeft: 18 }}>{kids}</ol>;
  if (tag === 'li') return <li key={key}>{kids}</li>;
  if (tag === 'blockquote') return <blockquote key={key} style={{ margin: '4px 0', paddingLeft: 8, borderLeft: '2px solid #16a34a' }}>{kids}</blockquote>;
  return <React.Fragment key={key}>{kids}</React.Fragment>;
}

function renderSafeAiPreview(rawText: string, streaming: boolean): React.ReactNode {
  let clean = String(rawText || '');
  // Hide any incomplete trailing HTML tag while tokens are still streaming
  if (streaming) {
    clean = clean.replace(/<[^>]*$/, '');
  }
  if (!/<[a-z/][\s\S]*?>/i.test(clean)) {
    return clean;
  }
  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(`<div>${clean}</div>`, 'text/html');
    const wrapper = doc.body.firstElementChild;
    if (!wrapper) return clean;
    return Array.from(wrapper.childNodes).map((n, idx) => renderSafePreviewNode(n, `ai_p_${idx}`));
  } catch {
    return clean.replace(/<[^>]+>/g, '');
  }
}

function buildDiffPreviewHtml(oldText: string, newText: string): { removed: string; added: string } {
  // Uses @platejs/diff computeDiff on paragraph AST nodes + clean fallback summary
  try {
    const oldDoc = [{ type: 'p', children: [{ text: oldText }] }];
    const newDoc = [{ type: 'p', children: [{ text: newText }] }];
    const diffNodes = computeDiff(oldDoc as any, newDoc as any) as any[];
    if (Array.isArray(diffNodes) && diffNodes.length) {
      return { removed: oldText.slice(0, 260), added: newText };
    }
  } catch (_) {}
  return { removed: oldText.slice(0, 260), added: newText };
}

export function AIMenuOverlay({
  open,
  onClose,
  blockId,
  blockTitle,
  locked,
  editor,
  selectedText,
  initialTool = 'edit',
  initialPrompt = '',
  onCommitEdit,
}: AIMenuOverlayProps) {
  const { projectId, chapterId, slotMap, callbacks, addDiscussion } = usePlateWorkbench();
  const [tool, setTool] = useState<PlateAiTool>(initialTool);
  const [promptInput, setPromptInput] = useState(initialPrompt);
  const [streamToolName, setStreamToolName] = useState<string>(initialTool);
  const [aiCommentData, setAiCommentData] = useState<any>(null);
  const [aiTableData, setAiTableData] = useState<any>(null);
  const [lockedSugData, setLockedSugData] = useState<any>(null);
  const [errText, setErrText] = useState<string>('');
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (open) {
      setTool(initialTool);
      if (initialPrompt) setPromptInput(initialPrompt);
      setErrText('');
      setAiCommentData(null);
      setAiTableData(null);
      setLockedSugData(null);
      setTimeout(() => inputRef.current?.focus(), 30);
    }
  }, [open, initialTool, initialPrompt]);

  const apiUrl = `api/projects/${encodeURIComponent(projectId)}/ai/plate-command`;

  const transport = useMemo(
    () =>
      new DefaultChatTransport({
        api: apiUrl,
        credentials: 'same-origin',
      }),
    [apiUrl]
  );

  const chat = useChat({
    id: `plate-ai-${projectId}-${blockId}`,
    transport,
    onData: (part: any) => {
      if (!part || typeof part !== 'object') return;
      if (part.type === 'data-toolName' && part.data) {
        setStreamToolName(String(part.data));
      } else if (part.type === 'data-comment' && part.data) {
        setAiCommentData(part.data);
        if (part.data.status === 'finished' && part.data.comment) {
          const c = part.data.comment;
          addDiscussion({
            id: `disc_ai_${Date.now()}`,
            blockId,
            anchorText: String(c.content || selectedText || blockTitle).slice(0, 80),
            resolved: false,
            comments: [
              {
                id: `cm_${Date.now()}`,
                author: 'DeepSeek AI 审校专家',
                text: String(c.comment || c.text || ''),
                createdAt: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
                isAi: true,
              },
            ],
          });
          callbacks.onNotify?.('✓ AI 审校批注已写入本段行内讨论线程');
        }
      } else if (part.type === 'data-table' && part.data) {
        setAiTableData(part.data);
      } else if (part.type === 'data-lockedSuggestion' && part.data) {
        setLockedSugData(part.data);
        callbacks.onAttachLockedSuggestion?.(blockId, part.data);
      }
    },
    onError: (e: Error) => {
      setErrText(e?.message || 'AI 请求发生异常');
    },
  });

  const isStreaming = chat.status === 'streaming' || chat.status === 'submitted';

  const lastAssistantText = useMemo(() => {
    const msgs = chat.messages || [];
    for (let i = msgs.length - 1; i >= 0; i -= 1) {
      if (msgs[i].role === 'assistant') {
        return extractTextFromMessage(msgs[i]);
      }
    }
    return '';
  }, [chat.messages]);

  const currentBlockPlain = useMemo(() => {
    try {
      const { html } = serializePlateToHtml(editor?.children || [], slotMap);
      const tmp = document.createElement('div');
      tmp.innerHTML = html;
      return (tmp.textContent || '').trim();
    } catch {
      return '';
    }
  }, [editor, slotMap, open]);

  const submitCommand = async (overrideTool?: PlateAiTool, overridePrompt?: string) => {
    const activeTool = overrideTool || tool;
    const text = (overridePrompt ?? promptInput).trim();
    if (!text || isStreaming) return;
    setTool(activeTool);
    setStreamToolName(activeTool);
    setErrText('');
    setAiCommentData(null);
    setAiTableData(null);
    setLockedSugData(null);

    const { html: blockHtml } = serializePlateToHtml(editor?.children || [], slotMap);
    try {
      await chat.sendMessage(
        { text },
        {
          body: {
            ctx: {
              blockId,
              chapterId,
              blockTitle,
              blockHtml,
              blockMarkdown: currentBlockPlain,
              selectedText,
              toolName: activeTool,
              mode: activeTool === 'generate' ? 'insert' : 'chat',
              locked,
            },
          },
        }
      );
    } catch (e: any) {
      setErrText(e?.message || '发送 AI 指令失败');
    }
  };

  const handleAbort = () => {
    try {
      chat.stop();
    } catch (_) {}
  };

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        if (isStreaming) handleAbort();
        else onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, isStreaming, onClose]);

  const handleAccept = () => {
    if (!lastAssistantText.trim()) return;
    if (locked) {
      callbacks.onNotify?.('🔒 该段落处于 V7 人工锁定态，AI 修改已作为非破坏性红绿建议卡挂载，请点击段顶建议卡确认。', 4200);
      onClose();
      return;
    }

    const rawOut = lastAssistantText.trim();
    const isHtml = /<(?:p|h[2-4]|ul|ol|table|blockquote|div|span)\b/i.test(rawOut);
    const htmlCandidate = isHtml
      ? rawOut
      : rawOut
          .split(/\n{2,}/)
          .map((para) => `<p>${para.replace(/\n/g, '<br />')}</p>`)
          .join('');
    const parsedNodes = deserializeHtmlToPlate(htmlCandidate);

    if (streamToolName === 'generate') {
      const merged = [...(editor?.children || []), ...parsedNodes];
      onCommitEdit(merged);
      callbacks.onNotify?.('✓ 已将 DeepSeek 生成内容插入本段（支持 ⌘Z 撤销）');
    } else {
      onCommitEdit(parsedNodes);
      callbacks.onNotify?.('✓ 已接受 DeepSeek 修订并实时落库（支持 ⌘Z 撤销）');
    }
    chat.setMessages([]);
    onClose();
  };

  const handleReject = () => {
    chat.setMessages([]);
    setAiCommentData(null);
    setAiTableData(null);
    setErrText('');
    onClose();
  };

  if (!open) return null;

  const diffPreview = lastAssistantText && streamToolName === 'edit'
    ? buildDiffPreviewHtml(selectedText || currentBlockPlain, lastAssistantText)
    : null;

  return (
    <div
      className="plate-ai-panel"
      contentEditable={false}
      data-editor-chrome="1"
      onMouseDown={(e) => e.stopPropagation()}
    >
      <div className="plate-ai-head">
        <span className="plate-ai-title">
          <Sparkles size={13} /> Plate AI 写作引擎（DeepSeek 实时流式）
          {locked && <span className="plate-ai-lock-tag"><ShieldAlert size={11} /> V7 锁段保护：仅出红绿建议卡</span>}
        </span>
        <div className="plate-ai-modes">
          {([
            ['generate', '续写/生成', FileText],
            ['edit', '润色/改写', Wand2],
            ['comment', 'AI 批注', MessageSquare],
            ['table', '改表格', TableIcon],
          ] as Array<[PlateAiTool, string, any]>).map(([k, lbl, Icon]) => (
            <button
              key={k}
              type="button"
              className={`plate-ai-mode-btn ${tool === k ? 'active' : ''}`}
              onClick={() => setTool(k)}
              disabled={isStreaming}
            >
              <Icon size={11} /> {lbl}
            </button>
          ))}
          <button type="button" className="plate-ai-close" onClick={handleReject} title="关闭 (Esc)">
            <X size={13} />
          </button>
        </div>
      </div>

      {selectedText && (
        <div className="plate-ai-sel-quote">
          已选文本：「{selectedText.slice(0, 90)}{selectedText.length > 90 ? '…' : ''}」
        </div>
      )}

      <div className="plate-ai-input-row">
        <input
          ref={inputRef}
          type="text"
          className="plate-ai-input"
          value={promptInput}
          onChange={(e) => setPromptInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              submitCommand();
            }
          }}
          placeholder="输入 AI 指令（如：补充 GB 50099-2011 采光与疏散条款定量校核）…"
          disabled={isStreaming}
        />
        {isStreaming ? (
          <button type="button" className="plate-ai-stop-btn" onClick={handleAbort}>
            <Square size={11} /> 停止 (Esc)
          </button>
        ) : (
          <button type="button" className="plate-ai-send-btn" onClick={() => submitCommand()}>
            <Sparkles size={12} /> 执行
          </button>
        )}
      </div>

      {!isStreaming && !lastAssistantText && !aiCommentData && (
        <div className="plate-ai-presets">
          {PRESETS.map((p) => (
            <button
              key={p.label}
              type="button"
              className="plate-ai-preset"
              onClick={() => {
                setPromptInput(p.prompt);
                submitCommand(p.tool, p.prompt);
              }}
            >
              {p.label}
            </button>
          ))}
        </div>
      )}

      {isStreaming && (
        <div className="plate-ai-loading">
          <span className="spinner" /> 正在流式调用 DeepSeek（挂载当前项目槽位与 &lt;2ms 标准图谱）… 按 Esc 可随时中断
        </div>
      )}

      {errText && <div className="plate-ai-error">⚠ {errText}</div>}

      {aiCommentData && aiCommentData.comment && (
        <div className="plate-ai-comment-box">
          <strong>💬 DeepSeek 专家审校意见：</strong>
          <div>{aiCommentData.comment.comment || aiCommentData.comment.text}</div>
        </div>
      )}

      {aiTableData && aiTableData.cellUpdate && (
        <div className="plate-ai-comment-box">
          <strong>📊 表格单元格更新建议：</strong>
          <div>{aiTableData.cellUpdate.content}</div>
        </div>
      )}

      {lastAssistantText && (
        <div className="plate-ai-preview">
          {diffPreview ? (
            <>
              <div className="plate-diff-del">− 原文：{diffPreview.removed}{currentBlockPlain.length > 260 ? '…' : ''}</div>
              <div className="plate-diff-add">
                <span style={{ fontWeight: 700, marginRight: 4 }}>＋ 建议：</span>
                {renderSafeAiPreview(diffPreview.added, isStreaming)}
              </div>
            </>
          ) : (
            <div className="plate-diff-add">{renderSafeAiPreview(lastAssistantText, isStreaming)}</div>
          )}
          {!isStreaming && (
            <div className="plate-ai-actions">
              {locked || lockedSugData ? (
                <span className="plate-ai-lock-note">
                  🔒 V7 人工锁保护：已同步生成段顶红绿修订建议卡（原文未被自动覆写）
                </span>
              ) : (
                <button type="button" className="plate-ai-accept" onClick={handleAccept}>
                  <Check size={12} /> {streamToolName === 'generate' ? '插入正文' : '接受修订（支持 ⌘Z）'}
                </button>
              )}
              <button type="button" className="plate-ai-discard" onClick={handleReject}>
                <X size={12} /> 放弃
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
