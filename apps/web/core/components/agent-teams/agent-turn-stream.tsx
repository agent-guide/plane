/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 共享「智能体过程流」组件（12-07 执行看板消息流 · 对齐设计稿
 * execution-timeline-optimized.html）：在 agent 气泡内**内联**呈现过程——
 * 模型叙述（gen）为紧邻其动作的叙述段（结论段留给气泡底部正文）、思考
 * （think）为 💭 折叠、工具调用为常显工具行（图标 + 业务动词 + 对象 +
 * 规模，点击展开全文与未成功原因）；产出文件上传后挂登录态下载行。
 * 未成功的工具行按确定事实分轻重：本轮后续同类成功过或尚未定为弱（不惊扰），
 * 其余保持醒目。进行中的段呼吸点 + 耗时跳动（流式态），终态定格（回放态）。
 * 设计：docs/v2/tool-call-failure-presentation-design.md。
 */
import { useState } from "react";
// i18n
import { useTranslation } from "@plane/i18n";
// icons
import { ChevronDown, FileText, FileUp, ListTodo, MessageSquare, Pencil, Search, Terminal } from "lucide-react";
import type { OrchestrationTraceEntry } from "@/services/agent-teams/orchestration.service";
import { MarkdownPreview } from "@/components/agent-teams/markdown-preview";
// rules
import {
  failureIsWeak,
  groupTraceItems,
  narrationPlan,
  pairTraceSegments,
  readAttachmentFileName,
  type TraceSeg,
} from "@/components/agent-teams/agent-turn-trace";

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
  /** 本轮轮次状态（轮次终态用于判定未成功工具行的轻重）。 */
  roundStatus?: string;
  /** 本轮结论正文原文（round.output，不 trim）。正文 = 各叙述段按序拼接时，
      前面的叙述段显示在动作旁、最后一段留给底部正文；为空则全部叙述段显示在
      动作旁。对不上（历史数据或异常）则叙述全部留在底部正文。 */
  output?: string | null;
}

/** 气泡内内联过程流：gen=叙述段、think=💭 折叠、tool=常显工具行。 */
export const AgentTurnStream = ({ trace, isCurrent, nowTick, roundStatus, output }: AgentTurnStreamProps) => {
  const { t } = useTranslation();
  // 各工具行详情展开（sg.key = `${kind}:${name}:${startMs}`，跨实例唯一）
  const [expandedTexts, setExpandedTexts] = useState<Set<string>>(new Set());
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set());

  if (!trace.length) return null;

  const segments = pairTraceSegments(trace);
  const running = isCurrent ? segments.find((sg) => sg.ms === null) : undefined;
  const { narratedKeys } = narrationPlan(segments, isCurrent, output);

  const toggleText = (key: string) => {
    setExpandedTexts((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  /** 工具行画像：图标 + 业务动词 + 对象 + 规模；必要时清理详情区内容（大 base64、信封）。
      单个工具行与归并组的首行共用同一套画像，不各写一份。 */
  const describeToolSeg = (sg: TraceSeg) => {
    // 工具画像：图标 + 动词 + 对象（文件名/命令首段）+ 规模摘要
    const name = sg.startName;
    const lower = name.toLowerCase();
    let Icon = Terminal;
    // 未识别工具（业务 MCP 工具等）的默认说法「调用 {工具名}」——它们不是命令，
    // 不套「运行了命令」
    let verbKey = "agent_teams_trace_tool";
    let object = name;
    let scale = "";
    // upload_file 成功后的下载链接（登录态路径，挂在工具行下方）
    let uploadDownload: { filename: string; path: string } | null = null;
    if (sg.kind === "tool") {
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
      } else if (lower.startsWith("read_supplements") || lower.startsWith("request_supplements")) {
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
      } else if (lower === "read_attachment") {
        // 平台附件读取：文件名从工具结果 / 错误原文里取（见 readAttachmentFileName）。
        // 进行中、或文件编号不存在时取不到文件名，只显示动作；与沙箱读文件同一说法
        Icon = FileText;
        verbKey = "agent_teams_trace_verb_read";
        object = readAttachmentFileName(sg) ?? "";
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
    const hasDetail = Boolean(sg.input || sg.out || sg.error);
    return {
      seg: sg,
      Icon,
      verbKey,
      object,
      scale,
      uploadDownload,
      verbIncludesName: verbKey === "agent_teams_trace_tool",
      hasDetail,
    };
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
    // 未成功工具行的轻重：弱（本轮后续同类成功过 / 尚未定）不惊扰，醒目保持红色
    const weakFailure = isTool && sg.failed && failureIsWeak(segments, segments.indexOf(sg), roundStatus, isCurrent);
    if (!isTool) {
      // gen = 叙述段（紧邻其后的动作）；think = 💭 折叠（设计稿形态）
      const text = (sg.text || "").trim();
      if (sg.kind === "gen") {
        if (!text || !narratedKeys.has(sg.key)) return null;
        // 叙述按格式渲染：此前按纯文本显示，模型写的 **加粗** 会以星号原样露出。
        return (
          <MarkdownPreview
            key={sg.key}
            content={text}
            className="prose-p:my-1 prose-p:leading-5 text-body-xs-regular leading-5 text-secondary"
          />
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
    const {
      seg: toolSeg,
      Icon,
      verbKey,
      object,
      scale,
      uploadDownload,
      verbIncludesName,
      hasDetail,
    } = describeToolSeg(sg);
    sg = toolSeg;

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
              <Icon
                className={`size-3 ${sg.failed && !weakFailure ? "text-danger-primary" : "text-placeholder"}`}
                aria-hidden
              />
            )}
          </span>
          <span className={`min-w-0 truncate ${sg.failed && !weakFailure ? "text-danger-primary" : "text-tertiary"}`}>
            {verbIncludesName ? (
              t(verbKey, { name: object })
            ) : (
              <>
                {t(verbKey)} <span className="[font-family:var(--font-code)]">{object}</span>
              </>
            )}
            {scale ? ` · ${scale}` : ""}
            {sg.failed ? ` · ${t(weakFailure ? "agent_teams_trace_not_succeeded" : "agent_teams_trace_failed")}` : ""}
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
            {/* 未成功原因：执行器给的错误原文（取不到时不显示空块） */}
            {sg.error && (
              <div>
                <div className="text-caption-sm-medium text-placeholder">{t("agent_teams_trace_failure_reason")}</div>
                <pre className="[font-family:var(--font-code)] text-body-xs-regular leading-4 break-all whitespace-pre-wrap text-secondary">
                  {sg.error}
                </pre>
              </div>
            )}
            {sg.out && <ToolOutBlock out={sg.out} />}
          </div>
        )}
      </div>
    );
  };

  /** 相邻同类调用归并成一行：「动作 × N」，点开列出每一次（每次仍可展开原始明细）。 */
  const renderGroup = (key: string, segs: TraceSeg[]) => {
    const first = describeToolSeg(segs[0]);
    const open = expandedGroups.has(key);
    const anyFailed = segs.some((sg) => sg.failed);
    // 组内每一次都按同一套轻重规则判；只要有该醒目的，整组醒目。
    const weak = segs.every((sg) => failureIsWeak(segments, segments.indexOf(sg), roundStatus, isCurrent));
    const runningHere = isCurrent && segs.some((sg) => !sg.ended);
    const attention = anyFailed && !weak;
    return (
      <div key={key}>
        <button
          type="button"
          onClick={() =>
            setExpandedGroups((prev) => {
              const next = new Set(prev);
              if (next.has(key)) next.delete(key);
              else next.add(key);
              return next;
            })
          }
          aria-expanded={open}
          className="flex w-full items-baseline gap-1.5 rounded px-0.5 py-0.5 text-left text-body-xs-regular leading-5 hover:bg-layer-transparent-hover"
        >
          <span className="flex flex-shrink-0 items-center self-center">
            {runningHere ? (
              <span className="inline-block size-1.5 animate-pulse rounded-full bg-accent-primary" aria-hidden />
            ) : (
              <first.Icon className={`size-3 ${attention ? "text-danger-primary" : "text-placeholder"}`} aria-hidden />
            )}
          </span>
          <span className={`min-w-0 truncate ${attention ? "text-danger-primary" : "text-tertiary"}`}>
            {first.verbIncludesName ? t(first.verbKey, { name: first.object }) : t(first.verbKey)}
            {t("agent_teams_trace_group_count", { count: segs.length })}
            {anyFailed ? ` · ${t(weak ? "agent_teams_trace_not_succeeded" : "agent_teams_trace_failed")}` : ""}
            <ChevronDown
              className={`ml-0.5 inline size-3 align-[-2px] text-placeholder transition-transform ${open ? "rotate-180" : ""}`}
              aria-hidden
            />
          </span>
        </button>
        {open && (
          <div className="mt-0.5 mb-1 ml-3 flex flex-col gap-1 border-l border-subtle pl-2">
            {segs.map((sg) => renderSeg(sg))}
          </div>
        )}
      </div>
    );
  };

  const items = groupTraceItems(segments);
  return (
    <div className="mt-1 flex flex-col gap-1">
      {items.map((item) => (item.type === "group" ? renderGroup(item.key, item.segs) : renderSeg(item.seg)))}
    </div>
  );
};
