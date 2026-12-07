/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 共享「智能体过程流」组件（12-07 执行看板消息流 · 阶段 2）：
 * 把一段节点执行留痕（OrchestrationTraceEntry[]）渲染成 Claude Code 式
 * 过程流——模型文字（gen/think）与工具调用（tool）交错，摘要行「动作+对象+
 * 规模」，全文收进就地展开的详情区；产出文件上传后挂登录态下载行。
 *
 * 两态由 `isCurrent` 区分：进行中（流式/准直播）——进行段常驻呼吸灯，未闭合
 * 段耗时按 nowTick 跳动；回放态（终态）——耗时定格，无呼吸灯。
 *
 * 这是「执行 = 团队协作的延续」的共同渲染底座：执行看板（work-item-runtime-
 * panel）与会话侧共用同一套过程流呈现，杜绝两套实现漂移。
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

/** 时间戳：绝对时刻（HH:MM:SS）——过程流行首是「事件何时发生」，
    相对时间放这语义错位（29m 会随秒跳动且说不清指什么）。 */
function traceTimeText(ms: number): string {
  return new Date(ms).toLocaleTimeString();
}

/** 字节数 → 人类可读（产出文件体积摘要，KB/MB 一位小数封顶）。 */
function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** 留痕段耗时：亚秒级显示毫秒（durationText 的 1s 下限会把 26ms 显示
    成 1s，用户对不上账——11-24 实证）；1s 以上沿用 durationText。 */
function traceDurationText(ms: number): string {
  if (ms < 1000) return `${Math.max(1, Math.round(ms))}ms`;
  return durationText(ms / 1000);
}

/** 秒数 → 人类可读耗时（通用，供看板步骤耗时/总结行复用）。 */
export function durationText(seconds: number): string {
  if (seconds < 60) return `${Math.max(1, Math.floor(seconds))}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${Math.floor(seconds % 60)}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

interface AgentTurnStreamProps {
  /** 一段节点执行的留痕全集（含进行中条目）。 */
  trace: OrchestrationTraceEntry[];
  /** 是否为当前进行中步骤：进行段呼吸灯 + 未闭合段耗时随 nowTick 跳动。 */
  isCurrent: boolean;
  /** 父组件秒级心跳（进行中时每秒刷新一次），供未闭合段耗时「活」感。 */
  nowTick: number;
}

/** 工作过程留痕（11-24，对标 Claude Code 过程流）：模型文字 + 工具调用
    交错展示——gen 段带文字原文（长文折叠就地展开），工具行带结果摘录；
    进行中的步骤常驻实时动作与正在生成的文字。 */
export const AgentTurnStream = ({ trace, isCurrent, nowTick }: AgentTurnStreamProps) => {
  const { t } = useTranslation();
  // 展开状态内敛：trace 列表展开（本实例一段留痕，布尔即可）+ 各段详情
  // 展开（sg.key = `${kind}:${name}:${startMs}`，跨实例天然唯一）。
  const [expanded, setExpanded] = useState(false);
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

  /** 摘要行（Claude Code 式「动作+对象+规模」）：图标 + 动词 + 对象
      摘要 + 规模数字；全文命令/参数/结果收进点击展开的详情区。 */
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
    // upload_file 成功后的下载链接（登录态路径，挂在摘要行下方）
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
        // 产出文件上传（attachment-url-pipeline §3.4）：从结果信封提取
        // 文件名 + 体积 + 登录态下载路径（下载按钮挂详情区）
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
    // gen 行是「模型说话」正文行（区别于工具卡片）：无展开详情，长文
    // 就地折叠/展开（title 即内容，不再详情区复读——曾出现同句两遍）
    // gen 行标题 = 叙述首行（Devin 式意图行：模型说的话就是步骤说明，
    // 命令行因此有了上下文）；无文字时回退「生成输出」
    const genFirstLine = ((sg.text || "").split("\n").find((l) => l.trim()) || "").trim();
    const summaryText =
      sg.kind === "gen" || sg.kind === "think"
        ? genFirstLine || t(sg.kind === "think" ? "agent_teams_trace_think" : "agent_teams_trace_gen")
        : `${t(verbKey)}${object ? ` ${object}` : ""}${scale ? ` · ${scale}` : ""}${sg.failed ? ` · ${t("agent_teams_trace_failed")}` : ""}`;
    return (
      <div key={sg.key} className="flex flex-col gap-1 py-1">
        {/* 摘要行：四列栅格（时间 44px / 图标 16px / 内容 / 耗时右置）
            ——所有行严格对齐，字号统一 caption-sm，数字用等宽表格字 */}
        <button
          type="button"
          disabled={!hasDetail}
          onClick={() => toggleText(sg.key)}
          className={`grid grid-cols-[3.75rem_1.25rem_minmax(0,1fr)_auto] items-baseline gap-x-2 gap-x-2.5 rounded px-1 text-left text-body-xs-regular leading-5 ${
            hasDetail ? "hover:bg-layer-transparent-hover" : "cursor-default"
          }`}
        >
          <span className="text-right text-placeholder tabular-nums">{traceTimeText(sg.startMs)}</span>
          <span className="flex items-center justify-center self-center">
            {isRunning ? (
              <span className="inline-block size-1.5 animate-pulse rounded-full bg-accent-primary" aria-hidden />
            ) : isTool ? (
              <Icon className={`size-3 ${sg.failed ? "text-danger-primary" : "text-placeholder"}`} aria-hidden />
            ) : (
              <span className="bg-placeholder inline-block size-1 rounded-full" aria-hidden />
            )}
          </span>
          <span
            className={`min-w-0 ${
              sg.kind === "gen" || sg.kind === "think"
                ? "whitespace-pre-wrap" // 叙述/思考正文全文自然换行
                : detailExpanded
                  ? "break-all whitespace-pre-wrap"
                  : "truncate"
            } ${sg.failed ? "text-danger-primary" : "text-secondary"}`}
          >
            {/* 命令/文件名等对象用等宽（与详情区一致，Claude Code 同款：
                动词正文字、命令 mono）；gen 段为整句保持正文 */}
            {sg.kind === "gen" ? (
              summaryText
            ) : (
              <>
                {t(verbKey)} <span className="[font-family:var(--font-code)]">{object}</span>
                {scale ? ` · ${scale}` : ""}
                {sg.failed ? ` · ${t("agent_teams_trace_failed")}` : ""}
              </>
            )}
            {hasDetail && (
              <ChevronDown
                className={`ml-1 inline size-3 align-[-2px] text-placeholder transition-transform ${detailExpanded ? "rotate-180" : ""}`}
                aria-hidden
              />
            )}
          </span>
          <span className="text-placeholder tabular-nums">{ms === null ? "—" : traceDurationText(ms)}</span>
        </button>
        {/* 产出文件下载行（upload_file 成功后）：登录态链接，永不过期
            （非 presigned URL，attachment-url-pipeline §3.2） */}
        {uploadDownload && (
          <div className="grid grid-cols-[3.75rem_1.25rem_minmax(0,1fr)_auto] items-baseline gap-x-2.5 px-1">
            <span />
            <span className="flex justify-center self-center">
              <FileUp className="size-3 text-accent-primary" aria-hidden />
            </span>
            <span className="min-w-0 truncate text-body-xs-regular leading-5">
              <span className="[font-family:var(--font-code)]">{uploadDownload.filename}</span>
              <a
                href={uploadDownload.path}
                className="hover:text-accent-hover ml-2 text-accent-primary"
                download={uploadDownload.filename}
              >
                {t("agent_teams_trace_download")}
              </a>
            </span>
            <span />
          </div>
        )}
        {/* 详情区（点击摘要行展开，挂在内容列）：完整命令 + 参数 + 结果 */}
        {detailExpanded && isTool && (
          <div className="grid grid-cols-[3.75rem_1.25rem_minmax(0,1fr)_auto] gap-x-2.5 px-1">
            <div className="col-start-3 mt-0.5 flex flex-col gap-1.5">
              {sg.input && (
                <pre className="[font-family:var(--font-code)] text-body-xs-regular leading-4 break-all whitespace-pre-wrap text-placeholder">
                  {sg.input}
                </pre>
              )}
              {sg.out && <ToolOutBlock out={sg.out} />}
            </div>
          </div>
        )}
      </div>
    );
  };

  // 间隙行：上一段结束与下一段开始之间的空隙即模型响应延迟（该段无
  // 事件产生、天然无留痕），超过 2s 显式标注——耗时对得上账
  interface GapRow {
    key: string;
    startMs: number;
    ms: number;
  }
  const rows: Array<{ type: "seg" | "gap"; seg?: TraceSeg; gap?: GapRow }> = [];
  segments.forEach((sg, idx) => {
    const prev = segments[idx - 1];
    if (prev) {
      // 上一段结束（未闭合段无结束时刻：以下一段开始为界，不产生间隙）
      const prevEnd = prev.ms !== null ? prev.startMs + prev.ms : sg.startMs;
      const gapMs = sg.startMs - prevEnd;
      if (gapMs >= 2000) {
        rows.push({ type: "gap", gap: { key: `gap:${sg.startMs}`, startMs: prevEnd, ms: gapMs } });
      }
    }
    rows.push({ type: "seg", seg: sg });
  });

  return (
    <div className="mt-1">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="hover:text-accent-hover inline-flex items-center gap-0.5 text-body-xs-medium text-accent-primary"
      >
        <ChevronDown className={`size-3 transition-transform ${expanded ? "rotate-180" : ""}`} aria-hidden />
        {t("agent_teams_trace_title", { count: segments.length })}
      </button>
      {expanded && (
        <div className="mt-2 flex flex-col gap-1.5">
          {rows.map((row) =>
            row.type === "seg" ? (
              renderSeg(row.seg!)
            ) : (
              <div
                key={row.gap!.key}
                className="grid grid-cols-[3.75rem_1.25rem_minmax(0,1fr)_auto] items-baseline gap-x-2 gap-x-2.5 px-1 text-body-xs-regular leading-5"
              >
                <span />
                <span />
                <span className="min-w-0 truncate text-placeholder italic">{t("agent_teams_trace_gap")}</span>
                <span className="text-placeholder tabular-nums">{traceDurationText(row.gap!.ms)}</span>
              </div>
            )
          )}
        </div>
      )}
    </div>
  );
};
