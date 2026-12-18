import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useChat } from '@ai-sdk/react';
import { DefaultChatTransport } from 'ai';
import { computeDiff } from '@platejs/diff';
import { Sparkles, Check, X, Square, Wand2, MessageSquare, Table as TableIcon, FileText, ShieldAlert } from 'lucide-react';
import { deserializeHtmlToPlate, NODE_TYPES, parseHtmlInert, serializePlateToHtml } from '../htmlCodec';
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
  { label: '专业续写', tool: 'generate', prompt: '紧接当前段落继续专业续写一段政府投资可研论证，严格复用本项目真实参数，不编造任何数值。' },
  { label: '专业润色', tool: 'edit', prompt: '按政府投资可研报批公文风格专业润色本段表述，保留全部数值芯片与规范引用不变。' },
  { label: '按强条补强', tool: 'edit', prompt: '结合本项目已采纳的国家强制性规范与地方优先条款，补强本段的合规论证与定量对标结论。' },
  { label: '精炼压缩', tool: 'edit', prompt: '保留所有核心指标、数值与规范条款，将本段压缩精炼为紧凑的报批汇报口径。' },
  { label: 'AI 审校批注', tool: 'comment', prompt: '以资深可研评审专家视角审校本段，指出合规风险、数据遗漏或可加强之处（输出简明评审意见）。' },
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
  if (tag === 'table') return <table key={key} className="plate-ai-preview-table">{kids}</table>;
  if (tag === 'thead') return <thead key={key}>{kids}</thead>;
  if (tag === 'tbody') return <tbody key={key}>{kids}</tbody>;
  if (tag === 'tr') return <tr key={key}>{kids}</tr>;
  if (tag === 'th') return <th key={key}>{kids}</th>;
  if (tag === 'td') return <td key={key}>{kids}</td>;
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

interface WordDiffSeg {
  op: 'equal' | 'delete' | 'insert';
  text: string;
}

function htmlToPlainForDiff(raw: string): string {
  const s = String(raw || '').trim();
  if (!s) return '';
  if (!/<[a-z/][\s\S]*?>/i.test(s)) return s;
  try {
    const holder = parseHtmlInert(s);
    return (holder?.textContent || '').replace(/\s+/g, ' ').trim();
  } catch {
    return s.replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();
  }
}

function tokenizeZhWords(str: string): string[] {
  const tokens: string[] = [];
  const re = /[A-Za-z0-9._%-]+|[\u4e00-\u9fa5]|[^\sA-Za-z0-9._%\-\u4e00-\u9fa5]|\s+/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(str)) !== null) tokens.push(m[0]);
  return tokens;
}

function extractPlateDiffLeaves(nodes: any[], out: WordDiffSeg[]): void {
  for (const n of nodes || []) {
    if (!n) continue;
    if (typeof n.text === 'string') {
      if (!n.text) continue;
      const opType = n.diffOperation?.type;
      const op: WordDiffSeg['op'] =
        n.diff && opType === 'delete'
          ? 'delete'
          : n.diff && opType === 'insert'
            ? 'insert'
            : 'equal';
      if (out.length && out[out.length - 1].op === op) {
        out[out.length - 1].text += n.text;
      } else {
        out.push({ op, text: n.text });
      }
    } else if (Array.isArray(n.children)) {
      extractPlateDiffLeaves(n.children, out);
    }
  }
}

function buildInlineWordDiff(oldPlain: string, newHtmlOrText: string): WordDiffSeg[] {
  const aStr = String(oldPlain || '').replace(/\s+/g, ' ').trim();
  const bStr = htmlToPlainForDiff(newHtmlOrText);
  if (!aStr && !bStr) return [];
  if (!aStr) return [{ op: 'insert', text: bStr }];
  if (!bStr) return [{ op: 'delete', text: aStr }];
  if (aStr === bStr) return [{ op: 'equal', text: bStr }];

  // Primary: token-level LCS for crisp Chinese character & number granularity
  const a = tokenizeZhWords(aStr);
  const b = tokenizeZhWords(bStr);
  if (a.length * b.length <= 70000) {
    const n = a.length;
    const m = b.length;
    const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i -= 1) {
      for (let j = m - 1; j >= 0; j -= 1) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const rawSegs: WordDiffSeg[] = [];
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (a[i] === b[j]) {
        rawSegs.push({ op: 'equal', text: a[i] });
        i += 1;
        j += 1;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        rawSegs.push({ op: 'delete', text: a[i] });
        i += 1;
      } else {
        rawSegs.push({ op: 'insert', text: b[j] });
        j += 1;
      }
    }
    while (i < n) {
      rawSegs.push({ op: 'delete', text: a[i] });
      i += 1;
    }
    while (j < m) {
      rawSegs.push({ op: 'insert', text: b[j] });
      j += 1;
    }
    const merged: WordDiffSeg[] = [];
    for (const seg of rawSegs) {
      if (merged.length && merged[merged.length - 1].op === seg.op) {
        merged[merged.length - 1].text += seg.text;
      } else {
        merged.push({ ...seg });
      }
    }
    return merged;
  }

  // Fallback for very long blocks: @platejs/diff computeDiff -> extract real diff leaves!
  try {
    const oldDoc = [{ type: 'p', children: [{ text: aStr }] }];
    const newDoc = [{ type: 'p', children: [{ text: bStr }] }];
    const diffNodes = computeDiff(oldDoc as any, newDoc as any) as any[];
    if (Array.isArray(diffNodes) && diffNodes.length) {
      const segs: WordDiffSeg[] = [];
      extractPlateDiffLeaves(diffNodes, segs);
      if (segs.length) return segs;
    }
  } catch (_) {}

  // Prefix/suffix fallback
  let pref = 0;
  const minLen = Math.min(a.length, b.length);
  while (pref < minLen && a[pref] === b[pref]) pref += 1;
  let suf = 0;
  while (suf < minLen - pref && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf += 1;
  const out: WordDiffSeg[] = [];
  if (pref > 0) out.push({ op: 'equal', text: a.slice(0, pref).join('') });
  if (a.length - suf > pref) out.push({ op: 'delete', text: a.slice(pref, a.length - suf).join('') });
  if (b.length - suf > pref) out.push({ op: 'insert', text: b.slice(pref, b.length - suf).join('') });
  if (suf > 0) out.push({ op: 'equal', text: a.slice(a.length - suf).join('') });
  return out;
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
  const [normalizedData, setNormalizedData] = useState<{
    html: string;
    slot_chips?: number;
    cite_pills?: number;
    tables?: number;
  } | null>(null);
  const [errText, setErrText] = useState<string>('');
  const inputRef = useRef<HTMLInputElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);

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
      } else if (part.type === 'data-normalizedHtml' && part.data && typeof part.data.html === 'string') {
        setNormalizedData({
          html: String(part.data.html),
          slot_chips: typeof part.data.slot_chips === 'number' ? part.data.slot_chips : undefined,
          cite_pills: typeof part.data.cite_pills === 'number' ? part.data.cite_pills : undefined,
          tables: typeof part.data.tables === 'number' ? part.data.tables : undefined,
        });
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
          callbacks.onNotify?.('AI 审校批注已写入本段行内讨论线程');
        }
      } else if (part.type === 'data-table' && part.data) {
        setAiTableData((prev: any) => {
          const d = part.data || {};
          const firstFromList = Array.isArray(d.cellUpdates) && d.cellUpdates.length ? d.cellUpdates[0] : null;
          return {
            ...(prev || {}),
            ...d,
            cellUpdate: d.cellUpdate || firstFromList || prev?.cellUpdate || null,
            tableHtml: d.tableHtml || d.cellUpdate?.tableHtml || firstFromList?.tableHtml || prev?.tableHtml || '',
          };
        });
      } else if (part.type === 'data-lockedSuggestion' && part.data) {
        setLockedSugData(part.data);
        callbacks.onAttachLockedSuggestion?.(blockId, part.data);
      }
    },
    onError: (e: Error) => {
      setErrText(e?.message || 'AI 请求发生异常');
    },
  });

  useEffect(() => {
    if (open) {
      setTool(initialTool);
      setPromptInput(initialPrompt || '');
      setErrText('');
      setAiCommentData(null);
      setAiTableData(null);
      setLockedSugData(null);
      setNormalizedData(null);
      chat.setMessages([]);
      requestAnimationFrame(() => {
        try {
          panelRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        } catch (_) {}
      });
      setTimeout(() => {
        try {
          inputRef.current?.focus({ preventScroll: true });
        } catch {
          inputRef.current?.focus();
        }
      }, 30);
    } else {
      chat.setMessages([]);
      setAiCommentData(null);
      setAiTableData(null);
      setLockedSugData(null);
      setNormalizedData(null);
      setErrText('');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialTool, initialPrompt]);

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

  const effectiveOutput = (normalizedData?.html || lastAssistantText || '').trim();

  const currentBlockPlain = useMemo(() => {
    try {
      const { html } = serializePlateToHtml(editor?.children || [], slotMap);
      const holder = parseHtmlInert(html);
      return (holder?.textContent || '').trim();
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
    setNormalizedData(null);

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

  const handleReject = () => {
    try {
      chat.stop();
    } catch (_) {}
    chat.setMessages([]);
    setAiCommentData(null);
    setAiTableData(null);
    setLockedSugData(null);
    setNormalizedData(null);
    setErrText('');
    onClose();
  };

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        if (isStreaming) handleAbort();
        else handleReject();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, isStreaming, onClose]);

  const handleAccept = () => {
    if (!effectiveOutput) return;
    if (locked) {
      callbacks.onNotify?.('该段落处于人工锁定态，AI 修改已作为非破坏性修订建议卡挂载，请点击段顶建议卡确认。', 4200);
      handleReject();
      return;
    }

    const rawOut = effectiveOutput;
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
      callbacks.onNotify?.('已将 DeepSeek 生成内容插入本段（支持 ⌘Z 撤销）');
    } else {
      onCommitEdit(parsedNodes);
      callbacks.onNotify?.('已接受 DeepSeek 修订并实时落库（支持 ⌘Z 撤销）');
    }
    chat.setMessages([]);
    setNormalizedData(null);
    onClose();
  };

  const handleApplyTableUpdate = () => {
    const cu = aiTableData?.cellUpdate || {};
    const tableHtml = String(cu.tableHtml || aiTableData?.tableHtml || '').trim();
    const cellContent = String(cu.content || '').trim();
    if (!tableHtml && !cellContent) return;

    if (locked || lockedSugData) {
      callbacks.onNotify?.('该段落处于人工锁定态，表格修订已作为修订建议卡挂载，请点击段顶建议卡确认。', 4200);
      onClose();
      return;
    }

    const clonedChildren: any[] = JSON.parse(JSON.stringify(editor?.children || []));

    // Strategy 1: Full replacement table HTML (from cellUpdate.tableHtml or content containing <table)
    const htmlWithTable = /<table\b/i.test(tableHtml)
      ? tableHtml
      : (/<table\b/i.test(cellContent) ? cellContent : '');
    if (htmlWithTable) {
      const parsed = deserializeHtmlToPlate(htmlWithTable);
      const tblIdx = clonedChildren.findIndex((n) => n?.type === NODE_TYPES.table);
      const nextNodes =
        tblIdx >= 0
          ? [...clonedChildren.slice(0, tblIdx), ...parsed, ...clonedChildren.slice(tblIdx + 1)]
          : [...clonedChildren, ...parsed];
      onCommitEdit(nextNodes);
      callbacks.onNotify?.('已将 DeepSeek 表格修订应用到正文表格（支持 ⌘Z 撤销）');
      chat.setMessages([]);
      setAiTableData(null);
      onClose();
      return;
    }

    // Strategy 2: Targeted cell update ({ row, col, id, content })
    let tblIdx = -1;
    let selRow = -1;
    let selCol = -1;
    if (editor?.selection?.anchor?.path?.length) {
      const top = editor.selection.anchor.path[0];
      if (clonedChildren[top]?.type === NODE_TYPES.table) {
        tblIdx = top;
        if (editor.selection.anchor.path.length >= 3) {
          selRow = editor.selection.anchor.path[1];
          selCol = editor.selection.anchor.path[2];
        }
      }
    }
    if (tblIdx === -1) {
      tblIdx = clonedChildren.findIndex((n) => n?.type === NODE_TYPES.table);
    }

    if (tblIdx >= 0) {
      const tbl = clonedChildren[tblIdx];
      const rows: any[] = Array.isArray(tbl.children) ? tbl.children : [];
      if (rows.length > 0) {
        let targetRow = selRow >= 0 ? selRow : (rows.length > 1 ? 1 : 0);
        let targetCol = selCol >= 0 ? selCol : 0;

        const parseCoord = (v: any): number | null => {
          if (typeof v === 'number' && Number.isFinite(v)) return Math.trunc(v);
          if (typeof v === 'string' && /^\d+$/.test(v.trim())) return parseInt(v.trim(), 10);
          return null;
        };
        const rNum = parseCoord(cu.row);
        const cNum = parseCoord(cu.col);
        if (rNum !== null) targetRow = rNum;
        if (cNum !== null) targetCol = cNum;
        if (rNum === null && cNum === null && typeof cu.id === 'string') {
          const m = cu.id.match(/(\d+)\D+(\d+)/);
          if (m) {
            targetRow = parseInt(m[1], 10);
            targetCol = parseInt(m[2], 10);
          }
        }

        targetRow = Math.max(0, Math.min(rows.length - 1, targetRow));
        const rowCells: any[] = Array.isArray(rows[targetRow]?.children) ? rows[targetRow].children : [];
        if (rowCells.length > 0) {
          targetCol = Math.max(0, Math.min(rowCells.length - 1, cNum !== null || selCol >= 0 ? targetCol : rowCells.length - 1));
          const isHtmlSnippet = /<[a-z][\s\S]*?>/i.test(cellContent);
          const cellBlocks = isHtmlSnippet
            ? deserializeHtmlToPlate(cellContent)
            : [{ type: NODE_TYPES.p, children: [{ text: cellContent }] }];
          rowCells[targetCol] = {
            ...rowCells[targetCol],
            children: cellBlocks.length ? cellBlocks : [{ type: NODE_TYPES.p, children: [{ text: cellContent }] }],
          };
          onCommitEdit(clonedChildren);
          callbacks.onNotify?.(`已将 AI 建议写入第 ${targetRow + 1} 行第 ${targetCol + 1} 列单元格（支持 ⌘Z 撤销）`);
          chat.setMessages([]);
          setAiTableData(null);
          onClose();
          return;
        }
      }
    }

    // Fallback if block currently has no table node
    const parsedFallback = deserializeHtmlToPlate(`<p>${cellContent}</p>`);
    onCommitEdit([...clonedChildren, ...parsedFallback]);
    callbacks.onNotify?.('当前段暂无表格，已将建议作为新段落插入（支持 ⌘Z 撤销）');
    chat.setMessages([]);
    setAiTableData(null);
    onClose();
  };

  if (!open) return null;

  const wordDiffSegs = effectiveOutput && streamToolName === 'edit'
    ? buildInlineWordDiff(currentBlockPlain, effectiveOutput)
    : null;
  const hasRichStructure = Boolean(
    effectiveOutput && /<(?:span\b[^>]*(?:slot-chip|cite-pill)|table\b)/i.test(effectiveOutput)
  );

  return (
    <div
      ref={panelRef}
      className="plate-ai-panel"
      contentEditable={false}
      data-editor-chrome="1"
      onMouseDown={(e) => e.stopPropagation()}
    >
      <div className="plate-ai-head">
        <span className="plate-ai-title">
          <Sparkles size={13} /> AI 写作助手
          {locked && <span className="plate-ai-lock-tag"><ShieldAlert size={11} /> 锁段保护：仅出修订建议卡</span>}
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
          {tool === 'edit' && (
            <span className="plate-ai-sel-note"> · 已基于选区生成完整段落修订（其余段落与表格保持不变）</span>
          )}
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
            if (e.nativeEvent?.isComposing || (e as any).keyCode === 229) return;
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
          <span className="spinner" /> 正在智能生成（已关联项目统一参数与规范图谱）… 按 Esc 可随时中断
        </div>
      )}

      {errText && <div className="plate-ai-error"><ShieldAlert size={13} style={{ flexShrink: 0 }} /> {errText}</div>}

      {aiCommentData && aiCommentData.comment && (
        <div className="plate-ai-comment-box">
          <strong><MessageSquare size={12} style={{ verticalAlign: -2, marginRight: 4 }} />DeepSeek 专家审校意见：</strong>
          <div>{aiCommentData.comment.comment || aiCommentData.comment.text}</div>
        </div>
      )}

      {aiTableData && (aiTableData.cellUpdate || aiTableData.tableHtml) && (
        <div className="plate-ai-comment-box plate-ai-table-box">
          <strong>
            <TableIcon size={12} style={{ verticalAlign: -2, marginRight: 4 }} />表格更新建议
            {typeof aiTableData.cellUpdate?.row === 'number' && typeof aiTableData.cellUpdate?.col === 'number'
              ? `（第 ${aiTableData.cellUpdate.row + 1} 行 · 第 ${aiTableData.cellUpdate.col + 1} 列）`
              : ''}
            ：
          </strong>
          <div style={{ marginTop: 4 }}>
            {renderSafeAiPreview(
              String(aiTableData.cellUpdate?.content || aiTableData.cellUpdate?.tableHtml || aiTableData.tableHtml || ''),
              isStreaming
            )}
          </div>
          {!isStreaming && (
            <div className="plate-ai-actions" style={{ marginTop: 8 }}>
              {locked || lockedSugData ? (
                <span className="plate-ai-lock-note">
                  人工锁保护：已同步生成表格修订建议卡（原文未被自动覆写）
                </span>
              ) : (
                <button type="button" className="plate-ai-accept" onClick={handleApplyTableUpdate}>
                  <Check size={12} /> 应用到表格（支持 ⌘Z）
                </button>
              )}
              <button type="button" className="plate-ai-discard" onClick={handleReject}>
                <X size={12} /> 放弃
              </button>
            </div>
          )}
        </div>
      )}

      {effectiveOutput && (
        <div className="plate-ai-preview">
          {normalizedData && (
            <div className="plate-ai-fidelity-bar">
              <span>✓ 芯片与排版保真校验通过</span>
              <span>
                参数芯片 {normalizedData.slot_chips ?? 0} · 规范引文 {normalizedData.cite_pills ?? 0}
                {typeof normalizedData.tables === 'number' && normalizedData.tables > 0 ? ` · 保留表格 ${normalizedData.tables}` : ''}
              </span>
            </div>
          )}
          {wordDiffSegs ? (
            <>
              <div className="plate-word-diff-box">
                <div className="plate-word-diff-head">
                  词级修订对比（仅标出增删变更{selectedText ? ' · 基于选区生成完整段落修订' : ''}）
                </div>
                <div className="plate-word-diff-body">
                  {wordDiffSegs.map((seg, idx) => {
                    if (seg.op === 'delete') return <del key={idx} className="plate-word-del">{seg.text}</del>;
                    if (seg.op === 'insert') return <ins key={idx} className="plate-word-ins">{seg.text}</ins>;
                    return <React.Fragment key={idx}>{seg.text}</React.Fragment>;
                  })}
                </div>
              </div>
              {hasRichStructure && (
                <div className="plate-diff-add">
                  <div className="plate-word-diff-head" style={{ color: '#14532d', marginBottom: 4 }}>
                    芯片与表格保真预览
                  </div>
                  {renderSafeAiPreview(effectiveOutput, isStreaming)}
                </div>
              )}
            </>
          ) : (
            <div className="plate-diff-add">{renderSafeAiPreview(effectiveOutput, isStreaming)}</div>
          )}
          {!isStreaming && (
            <div className="plate-ai-actions">
              {locked || lockedSugData ? (
                <span className="plate-ai-lock-note">
                  人工锁保护：已同步生成段顶修订建议卡（原文未被自动覆写）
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
