/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 共享「智能体过程流」组件（12-07 执行看板消息流 · 对齐设计稿
 * execution-timeline-optimized.html）：在 agent 气泡内**内联**呈现过程——
 * 模型叙述（gen）即正文段落、思考（think）为 💭 折叠、工具调用为常显
 * 工具行（图标 + 业务动词 + 对象 + 规模，点击展开全文）；产出文件上传后
 * 挂登录态下载行。进行中的段呼吸点 + 耗时跳动（流式态），终态定格（回放态）。
 */
import { useState } from "react";
// i18n
import { useTranslation } from "@plane/i18n";
// icons
import { ChevronDown, FileText, FileUp, ListTodo, MessageSquare, Pencil, Search, Terminal } from "lucide-react";
import type { OrchestrationTraceEntry } from "@/services/agent-teams/orchestration.service";

/** 工具结果块：展开即全文（两级折叠——行级展开后不再套娃夹层），
    超长限高滚动；todo 清单渲染成勾选列表（结构化展示）。 */
const ToolOutBlock = ({ out }: { out: string }) => {
  let todos: Array<{ content?: string; status?: string }> | null = null;
  try {
    const parsed = JSON.parse(out);
    if (Array.isArray(parsed) && parsed.length && parsed.every((x) => typeof x?.content === "string")) {
      todos = parsed;
    }
  } catch {
    todos = null;
  }
  if (todos) {
    return (
      <ul className="flex flex-col gap-0.5">
        {todos.map((td) => (
          <li
            key={td.content ?? td.status ?? Math.random().toString(36)}
            className="flex items-start gap-1.5 text-body-xs-regular leading-4 text-tertiary"
          >
            <span
              className={`mt-0.5 flex-shrink-0 ${td.status === "completed" ? "text-accent-primary" : "text-placeholder"}`}
            >
              {td.status === "completed" ? "●" : td.status === "in_progress" ? "◐" : "○"}
            </span>
            <span className={td.status === "completed" ? "line-through opacity-70" : ""}>{td.content}</span>
          </li>
        ))}
      </ul>
    );
  }
  return (
    <pre className="[font-family:var(--font-code)] text-body-xs-regular leading-4 break-all whitespace-pre-wrap text-placeholder">
      {out}
    </pre>
  );
};

/** 字节数 → 人类可读（产出文件体积摘要，KB/MB 一位小数封顶）。 */
function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 留痕段耗时：亚秒级显示毫秒（1s 下限会把 26ms 显示成 1s——11-24 实证）；
    1s 以上沿用 durationText。 */
function traceDurationText(ms: number): string {
  if (ms < 1000) return `${Math.max(1, Math.round(ms))}ms`;
  return durationText(ms / 1000);
}

/** 秒数 → 人类可读耗时（通用，供横幅/进度导航复用）。 */
export function durationText(seconds: number): string {
  if (seconds < 60) return `${Math.max(1, Math.floor(seconds))}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${Math.floor(seconds % 60)}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

interface AgentTurnStreamProps {
  /** 一段节点执行的留痕全集（含进行中条目）。 */
  trace: OrchestrationTraceEntry[];
  /** 是否为当前进行中步骤：进行段呼吸点 + 未闭合段耗时随 nowTick 跳动。 */
  isCurrent: boolean;
  /** 父组件秒级心跳（进行中时每秒刷新一次）。 */
  nowTick: number;
  /** 是否渲染 gen 叙述正文段（正文有 round.output 时交由其 Markdown 渲染，
      此处传 false 避免同源重复；流式态/求助空产出轮传 true）。 */
  showGen?: boolean;
}

/** 气泡内内联过程流：gen=正文段、think=💭 折叠、tool=常显工具行。 */
export const AgentTurnStream = ({ trace, isCurrent, nowTick, showGen = true }: AgentTurnStreamProps) => {
  const { t } = useTranslation();
  // 各工具行详情展开（sg.key = `${kind}:${name}:${startMs}`，跨实例唯一）
  const [expandedTexts, setExpandedTexts] = useState<Set<string>>(new Set());

  if (!trace.length) return null;

  // 配对 start/end 成段：精确名匹配 → FIFO 兜底（ACP end 帧 title 常是
  // 结果摘要）；连发 start 去重。
  interface TraceSeg {
    key: string;
    kind: "tool" | "gen" | "think";
    startName: string;
    endName: string | null;
    text: string | null;
    out: string | null;
    input: string | null;
    failed: boolean;
    startMs: number;
    ms: number | null;
  }
  const open = new Map<string, { seg: TraceSeg }>();
  const segments: TraceSeg[] = [];
  for (const e of trace) {
    const id = `${e.k}:${e.name ?? ""}`;
    if (e.s === "start") {
      if (open.has(id)) continue;
      const seg: TraceSeg = {
        key: `${id}:${e.t}`,
        kind: e.k,
        startName: e.name ?? "",
        endName: null,
        text: e.k === "gen" || e.k === "think" ? (e.text ?? null) : null,
        out: null,
        input: e.input || null,
        failed: false,
        startMs: e.t,
        ms: null,
      };
      open.set(id, { seg });
      segments.push(seg);
    } else if (e.s === "touch") {
      continue; // 已由后端原地并入 start 条目
    } else {
      const hit =
        open.get(id) ??
        (() => {
          for (const [k, v] of open) {
            if (k.startsWith(`${e.k}:`)) return (open.delete(k), v);
          }
          return undefined;
        })();
      if (!hit) continue;
      open.delete(id);
      hit.seg.ms = e.ms ?? null;
      if (e.k === "tool") {
        hit.seg.endName = e.name ?? null;
        hit.seg.out = e.out || null;
        hit.seg.failed = e.status === "failed";
      } else {
        hit.seg.text = e.text ?? hit.seg.text;
      }
    }
  }
  const running = isCurrent ? segments.find((sg) => sg.ms === null) : undefined;

  const toggleText = (key: string) => {
    setExpandedTexts((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  /** 工具行（Claude Code 式「动作+对象+规模」）：图标 + 业务动词 + 对象 +
      规模；全文命令/参数/结果收进点击展开的详情区。 */
  const renderSeg = (sg: TraceSeg) => {
    const later = segments.map((x) => x.startMs).filter((ts) => ts > sg.startMs);
    const fallbackEnd = later.length ? Math.min(...later) : isCurrent ? nowTick : null;
    const ms = sg.ms ?? (fallbackEnd !== null ? fallbackEnd - sg.startMs : null);
    const isRunning = isCurrent && sg === running;
    const detailExpanded = expandedTexts.has(sg.key);
    const isTool = sg.kind === "tool";
    // 工具画像：图标 + 动词 + 对象（文件名/命令首段）+ 规模摘要
    const name = sg.startName;
    const lower = name.toLowerCase();
    let Icon = Terminal;
    let verbKey = "agent_teams_trace_verb_run";
    let object = name;
    let scale = "";
    // upload_file 成功后的下载链接（登录态路径，挂在工具行下方）
    let uploadDownload: { filename: string; path: string } | null = null;
    if (isTool) {
      if (lower.startsWith("request_human_input")) {
        Icon = MessageSquare;
        verbKey = "agent_teams_trace_verb_ask";
        object = "";
        // 答复从 MCP 信封提取，去掉 [approved] 决策前缀（用户不需要看自己的操作标记）
        try {
          const parsed = JSON.parse(sg.out || "{}");
          const inner = String(parsed?.content?.[0]?.text || "");
          if (inner) {
            sg = { ...sg, out: inner.replace(/^\[(approved|rejected)\]\s*/, "") };
          }
        } catch {
          /* 保留原文 */
        }
      } else if (lower.startsWith("upload_file")) {
        Icon = FileUp;
        verbKey = "agent_teams_trace_verb_upload";
        object = "";
        // 产出文件上传：从结果信封提取文件名 + 体积 + 登录态下载路径
        try {
          const parsed = JSON.parse(sg.out || "{}");
          const inner = JSON.parse(String(parsed?.content?.[0]?.text || "null"));
          if (inner?.filename) {
            object = String(inner.filename);
            if (typeof inner.size === "number") scale = formatBytes(inner.size);
            if (!sg.failed && inner.download_path) {
              // base64 入参不进留痕详情（体积大且无阅读价值），只留下载行
              sg = { ...sg, out: "", input: null };
              uploadDownload = { filename: String(inner.filename), path: String(inner.download_path) };
            }
          }
        } catch {
          /* 保留原文 */
        }
      } else if (lower.startsWith("request_supplements")) {
        Icon = Search;
        verbKey = "agent_teams_trace_verb_supp";
        object = "";
        // 补料结果双层解析：MCP 信封 → 内层 text 也是 JSON（服务端序列化）
        try {
          const parsed = JSON.parse(sg.out || "{}");
          const inner = JSON.parse(String(parsed?.content?.[0]?.text || "{}"));
          if (inner?.hasNew === false) {
            sg = { ...sg, out: t("agent_teams_trace_no_supplement") };
          } else if (inner?.supplements?.length) {
            sg = {
              ...sg,
              out: inner.supplements.map((x: { text?: string }) => (x.text || "").slice(0, 80)).join("; "),
            };
          }
        } catch {
          /* 保留原文 */
        }
      } else if (lower === "read" || lower.startsWith("read ")) {
        Icon = FileText;
        verbKey = "agent_teams_trace_verb_read";
        object = (sg.endName || name).split("/").pop() || name;
        const lines = (sg.out || "").split("\n").length;
        scale = t("agent_teams_trace_lines", { count: lines });
      } else if (lower.startsWith("todowrite")) {
        Icon = ListTodo;
        verbKey = "agent_teams_trace_verb_todo";
        object = "";
        try {
          const parsed = JSON.parse(sg.out || "[]");
          if (Array.isArray(parsed)) scale = t("agent_teams_trace_items", { count: parsed.length });
        } catch {
          scale = "";
        }
      } else if (lower.startsWith("grep") || lower.startsWith("search")) {
        Icon = Search;
        verbKey = "agent_teams_trace_verb_search";
        object = name.slice(0, 40);
      } else if (lower.startsWith("edit") || lower.startsWith("write") || lower.startsWith("patch")) {
        Icon = Pencil;
        verbKey = "agent_teams_trace_verb_edit";
        object = (sg.endName || name).split("/").pop() || name;
      } else if (lower.startsWith("bash") || lower.includes(" ")) {
        Icon = Terminal;
        verbKey = "agent_teams_trace_verb_run";
        object = name.slice(0, 60);
      }
    }
    const hasDetail = isTool ? Boolean(sg.input || sg.out) : false;

    if (!isTool) {
      // gen = 模型叙述正文段；think = 💭 折叠（设计稿形态）
      const text = (sg.text || "").trim();
      if (sg.kind === "gen") {
        if (!text) return null;
        // gen 叙述与 round.output 同源（worker 把最终 reply 同时写进 trace gen
        // 段与 result.output）——有 output 时正文交给 round.output 的 Markdown
        // 渲染（表格不再裸 |），gen 只在「流式态（当前轮）或本轮无 output（求助
        // 轮空产出）」时作为正文显示。
        if (!showGen) return null;
        return (
          <div key={sg.key} className="text-body-xs-regular leading-5 whitespace-pre-wrap text-secondary">
            {text}
          </div>
        );
      }
      return (
        <details key={sg.key} className="rounded-md border border-dashed border-subtle px-2 py-1">
          <summary className="cursor-pointer text-body-xs-medium text-placeholder select-none">
            💭 {t("agent_teams_think_label")}
            {!isCurrent && ms !== null && (
              <span className="font-normal ml-1.5 tabular-nums">{traceDurationText(ms)}</span>
            )}
          </summary>
          <div className="mt-1 text-body-xs-regular leading-5 whitespace-pre-wrap text-placeholder">{text}</div>
        </details>
      );
    }

    return (
      <div key={sg.key}>
        <button
          type="button"
          disabled={!hasDetail}
          onClick={() => toggleText(sg.key)}
          className={`flex w-full items-baseline gap-1.5 rounded px-0.5 py-0.5 text-left text-body-xs-regular leading-5 ${
            hasDetail ? "hover:bg-layer-transparent-hover" : "cursor-default"
          }`}
        >
          <span className="flex flex-shrink-0 items-center self-center">
            {isRunning ? (
              <span className="inline-block size-1.5 animate-pulse rounded-full bg-accent-primary" aria-hidden />
            ) : (
              <Icon className={`size-3 ${sg.failed ? "text-danger-primary" : "text-placeholder"}`} aria-hidden />
            )}
          </span>
          <span className={`min-w-0 truncate ${sg.failed ? "text-danger-primary" : "text-tertiary"}`}>
            {t(verbKey)} <span className="[font-family:var(--font-code)]">{object}</span>
            {scale ? ` · ${scale}` : ""}
            {sg.failed ? ` · ${t("agent_teams_trace_failed")}` : ""}
            {hasDetail && (
              <ChevronDown
                className={`ml-0.5 inline size-3 align-[-2px] text-placeholder transition-transform ${detailExpanded ? "rotate-180" : ""}`}
                aria-hidden
              />
            )}
          </span>
          {isRunning && ms !== null && (
            <span className="ml-auto flex-shrink-0 text-placeholder tabular-nums">{traceDurationText(ms)}</span>
          )}
        </button>
        {/* 产出文件下载行（upload_file 成功后）：登录态链接，永不过期 */}
        {uploadDownload && (
          <div className="flex items-center gap-1.5 px-0.5 py-0.5 text-body-xs-regular leading-5">
            <FileUp className="size-3 flex-shrink-0 text-accent-primary" aria-hidden />
            <span className="min-w-0 truncate">
              <span className="[font-family:var(--font-code)]">{uploadDownload.filename}</span>
              <a
                href={uploadDownload.path}
                className="hover:text-accent-hover ml-2 text-accent-primary"
                download={uploadDownload.filename}
              >
                {t("agent_teams_trace_download")}
              </a>
            </span>
          </div>
        )}
        {/* 详情区（点击工具行展开）：完整命令 + 参数 + 结果 */}
        {detailExpanded && isTool && (
          <div className="mt-0.5 mb-1 ml-5 flex flex-col gap-1.5">
            {sg.input && (
              <pre className="[font-family:var(--font-code)] text-body-xs-regular leading-4 break-all whitespace-pre-wrap text-placeholder">
                {sg.input}
              </pre>
            )}
            {sg.out && <ToolOutBlock out={sg.out} />}
          </div>
        )}
      </div>
    );
  };

  return <div className="mt-1 flex flex-col gap-1">{segments.map((sg) => renderSeg(sg))}</div>;
};
