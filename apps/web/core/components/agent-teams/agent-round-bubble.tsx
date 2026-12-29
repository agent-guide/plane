/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * Agent 单轮消息气泡（12-07 执行看板消息流 · 对齐设计稿
 * execution-timeline-optimized.html §消息流）：sage 头像（智能体在场标记，
 * 与 member-avatar 人/agent 分色约定同源）+ 圆角气泡卡；meta 行 = 员工
 * 显示名 · 时间 · 「第 N 次 + 重跑原因」琥珀圆标（有人的轮次才是对话）。
 * 气泡内 = 内联过程流（AgentTurnStream）+ 结论正文（Markdown 长文收敛）。
 */
import { useState } from "react";
// i18n
import { useTranslation } from "@plane/i18n";
import { Button } from "@makeplane/propel/components/button";
import { durationText } from "@/components/agent-teams/agent-turn-stream";
// icons
import { ChevronDown } from "lucide-react";
import Link from "next/link";
// components
import {
  narrationPlan,
  pairTraceSegments,
  roundConclusionBody,
  roundDurationMs,
  actionSummaryItems,
} from "@/components/agent-teams/agent-turn-trace";
import { AgentTurnStream } from "@/components/agent-teams/agent-turn-stream";
import { ContextFileList } from "@/components/agent-teams/context-file-list";

import { ChatBubble } from "@/components/agent-teams/chat/chat-bubble";
import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { MarkdownPreview } from "@/components/agent-teams/markdown-preview";
import { useAgentTeamsLinks } from "@/components/agent-teams/helper";
// services
import {
  AGENT_ERROR_MESSAGE_KEYS,
  displayErrorDetail,
  type AgentErrorCode,
  type OrchestrationRound,
} from "@/services/agent-teams/orchestration.service";

/** not_deployed/configuration_error 失败给「查看团队」引导（配置问题去团队页修）。 */
const AGENT_TEAM_ERROR_CODES = new Set<AgentErrorCode>(["not_deployed", "configuration_error"]);

export interface AgentRoundBubbleProps {
  /** 节点机器 key（滚动锚点 id 用，不面向用户）。 */
  nodeKey: string;
  /** 节点名（流程步骤名，definition 快照）。 */
  nodeName: string;
  /** 执行者显示名（agent 目录名）；空则回退节点名。 */
  memberName: string | null;
  /** 本轮数据（独立 trace/output + reason/trigger）。 */
  round: OrchestrationRound;
  /** 该节点正在进行的轮（呼吸点 + 心跳耗时）。 */
  isCurrentRound: boolean;
  /** 该节点最后一轮（挂滚动锚点，侧栏进度导航点击定位用）。 */
  isLatestRound: boolean;
  /** 时间戳（历史轮=结束时刻，当前轮=节点事件时间）。 */
  at: string;
  /** 本轮失败错误码/排障详情；历史轮也可携带。 */
  errorCode?: string | null;
  errorDetail?: string | null;
  /** 仅当前执行的最后一个失败轮提供：原地重试该节点。 */
  onRetry?: () => void;
  retrying?: boolean;
  teamId: string;
  /** 父组件秒级心跳（进行中时驱动过程流耗时跳动）。 */
  nowTick: number;
  /** 折进的机器自动重试次数（§4.5：失败自动重试不铺泡，折叠计数）。 */
  autoRetries?: number;
  /** 该节点总轮次数（>1 时全部轮次都标「第N次」，含第 1 次——设计稿 §4.5）。 */
  totalRounds?: number;
  /** 人可见轮序号（1 起，机器重试不占号）——徽标数字用它，不用原始 attempt。 */
  displayAttempt?: number;
  /** 负责决定下一步的步骤：本轮第一次判断选中的分支。 */
  nextSteps?: string[] | null;
  /** 同一轮里每次被要求重新判断后选中的分支。 */
  redecided?: string[][];
}

const ACK_MARKER = "【采纳说明】";

/** 重跑原因 → 展示文案（方案 §10.1：有人的轮次说人话；机器重试由 autoRetries
    单独折叠计数，不进徽标文案）。 */
function roundReasonKey(reason: string): string | null {
  if (reason === "redo_reject") return "agent_teams_round_reject_redo";
  if (reason === "ask_answer") return "agent_teams_round_ask_answer";
  if (reason === "manual_retry") return "agent_teams_project_retry";
  return null;
}

/** 结论正文的内联折叠（超两行截断 + 底部渐隐 + 就地展开）。长文统一收敛，
    不走弹层。供本气泡与消息流其他长文复用。 */
export function InlineClampText({ content, className }: { content: string; className?: string }) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const isLong = content.length > 80 || content.split("\n").length > 2;
  return (
    <div className={className}>
      <div className={`relative ${!expanded && isLong ? "max-h-10 overflow-hidden" : ""}`}>
        <MarkdownPreview content={content} className="prose-p:my-1 prose-pre:my-1.5 text-body-xs-regular leading-5" />
        {!expanded && isLong && (
          <div
            className="pointer-events-none absolute inset-x-0 bottom-0 h-5 bg-gradient-to-t from-[var(--background-color-layer-1)] to-transparent"
            aria-hidden
          />
        )}
      </div>
      {isLong && (
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="hover:text-accent-hover mt-0.5 inline-flex items-center gap-0.5 text-body-xs-medium text-accent-primary"
        >
          <ChevronDown className={`size-3 transition-transform ${expanded ? "rotate-180" : ""}`} aria-hidden />
          {expanded ? t("agent_teams_stream_collapse") : t("agent_teams_stream_expand")}
        </button>
      )}
    </div>
  );
}

export function AgentRoundBubble(props: AgentRoundBubbleProps) {
  const { t, currentLocale } = useTranslation();
  const { agentTeamDetailPath } = useAgentTeamsLinks();
  const {
    nodeKey,
    nodeName,
    memberName,
    round,
    isCurrentRound,
    isLatestRound,
    at,
    errorCode,
    errorDetail,
    onRetry,
    retrying = false,
    teamId,
    nowTick,
    autoRetries = 0,
    totalRounds = 1,
    displayAttempt,
    nextSteps = null,
    redecided = [],
  } = props;
  // §11.2 I 名字冻结：历史轮用快照内的当时名（round.memberName），当前轮回退事件名。
  // 成员名与节点名统一两段式展示（成员解析不到时节点名顶位、不重复显示同名）
  const memberDisplay: string | null = round.memberName || memberName || null;
  const showNodeName = !!nodeName && memberDisplay !== nodeName;
  const attemptNo = displayAttempt ?? round.attempt ?? 1;
  const reasonKey = roundReasonKey(round.reason);
  // 多轮节点全部轮次都标「第N次」（设计稿 §4.5：第1轮/第2轮/第3轮），
  // 单轮节点不标（无轮次歧义）
  const showRoundTag = totalRounds > 1;
  const timeText = (() => {
    const ts = new Date(at).getTime();
    return Number.isNaN(ts) ? "" : new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  })();

  // 正文：失败轮出人话错误文案（D1 口径），正常轮出结论正文——过程叙述已显示
  // 在动作旁（过程流内），底部只留去掉叙述之后的结论
  const failed = round.status === "failed";
  const errorCopy = failed
    ? (errorCode &&
        (displayErrorDetail(errorCode as AgentErrorCode, errorDetail) ||
          t(AGENT_ERROR_MESSAGE_KEYS[errorCode as AgentErrorCode]))) ||
      t("agent_teams_round_no_output")
    : null;
  // 对人补充的采纳说明就在这一轮的结论里；标记本身是给指令用的，不进界面。
  // 同一轮里每次重新判断一行；键取到该行为止的全部选择，重复选择同一分支也不会撞键。
  let decidedSoFar: string[] = [];
  const redecisionLines = redecided
    .filter((names) => names.length)
    .map((names) => {
      decidedSoFar = [...decidedSoFar, ...names];
      return { key: decidedSoFar.join("|"), names };
    });
  const body = failed
    ? null
    : roundConclusionBody(round.trace, round.output, isCurrentRound).replaceAll(ACK_MARKER, "").trim() || null;

  // 过程默认收起成一行「用时」，结论始终在外面（参照 Codex）：
  // - 进行中：过程实时展开，行首显示当前动作，本轮完成后自动收起；
  // - 已结束的轮一律收起，不要求有结论（对齐 Codex/Claude Code：过程默认折叠，
  //   状态由确认单/横幅承担）；无结论的轮在收起行带动作归纳，不是光秃秃的耗时；
  // - 没有留痕的旧数据：没有过程行。
  const [processOpen, setProcessOpen] = useState(false);
  const hasTrace = (round.trace ?? []).length > 0;
  // 只有结论、没有工具调用也没有过程叙述的轮：过程区是空的，不显示过程行。
  const roundSegments = pairTraceSegments(round.trace ?? []);
  const { narratedKeys } = narrationPlan(roundSegments, isCurrentRound, round.output);
  const hasProcess = narratedKeys.size > 0 || roundSegments.some((sg) => sg.kind === "tool" || sg.kind === "think");
  const collapsible = hasProcess && !isCurrentRound;
  const showProcess = hasTrace && (isCurrentRound || !collapsible || processOpen);
  const durationMs = hasTrace ? roundDurationMs(round.trace, isCurrentRound ? nowTick : undefined) : null;
  // 动作归纳：确定性生成（读取 N 个文件 / 调用 xxx / 向你提问），无动作则只显示耗时。
  const actionText = (() => {
    const items = actionSummaryItems(roundSegments);
    if (!items.length) return "";
    const parts = items.map((item) => {
      switch (item.kind) {
        case "read_files":
          return item.count === 1 && item.name
            ? t("agent_teams_action_read_file", { name: item.name })
            : t("agent_teams_action_read_files", { count: item.count });
        case "read_supplements":
          return t("agent_teams_action_read_supplements");
        case "ask":
          return t("agent_teams_action_ask");
        case "upload_files":
          return item.count === 1 && item.name
            ? t("agent_teams_action_upload_file", { name: item.name })
            : t("agent_teams_action_upload_files", { count: item.count });
        case "bash":
          return t("agent_teams_action_bash", { count: item.count });
        case "more":
          return t("agent_teams_action_more", { count: item.count });
        default:
          return item.count > 1
            ? t("agent_teams_action_tool_count", { name: item.name, count: item.count })
            : t("agent_teams_action_tool", { name: item.name });
      }
    });
    try {
      return new Intl.ListFormat(currentLocale, { style: "narrow", type: "unit" }).format(parts);
    } catch {
      return parts.join("、");
    }
  })();
  const baseLabel =
    durationMs != null && durationMs >= 1000
      ? t("agent_teams_round_duration", { duration: durationText(durationMs / 1000) })
      : t("agent_teams_round_process");
  const processLabel = !collapsible ? null : actionText ? `${baseLabel} · ${actionText}` : baseLabel;
  const runningSeg = isCurrentRound
    ? pairTraceSegments(round.trace ?? []).find((sg) => !sg.ended && sg.ms === null)
    : undefined;

  return (
    <div
      id={isLatestRound ? `exec-node-${nodeKey}` : undefined}
      data-node-key={nodeKey}
      className="mt-3 max-w-[min(85%,72ch)] scroll-mt-4 self-start"
      data-testid="agent-round-bubble"
    >
      <ChatBubble side="agent">
        {/* meta（结构化两行，不挤单行）：第一行＝成员名·节点名·时间（身份）；
            第二行＝轮次圆标+自动重试（仅多轮/失败折叠时出现，单轮不占行）。
            成员名解析不到时节点名顶位（不重复显示两份同名）。 */}
        <div className="mb-1.5 flex flex-col gap-1">
          <div className="flex items-baseline gap-2 text-caption-sm-regular text-tertiary">
            <span className="self-center" aria-hidden>
              <MemberAvatar member={{ kind: "agent", role: "", displayName: memberDisplay ?? nodeName }} size="sm" />
            </span>
            {memberDisplay ? (
              <>
                <span className="font-semibold text-secondary">{memberDisplay}</span>
                {showNodeName && <span className="min-w-0 truncate">· {nodeName}</span>}
              </>
            ) : (
              <span className="font-semibold text-secondary">{nodeName}</span>
            )}
            {timeText && <span className="ml-auto flex-shrink-0 tabular-nums">{timeText}</span>}
          </div>
          {(showRoundTag || autoRetries > 0) && (
            <div className="flex flex-wrap items-center gap-2 text-caption-sm-regular">
              {showRoundTag && (
                <span className="rounded bg-warning-subtle px-1.5 py-px font-semibold text-warning-primary">
                  {t("agent_teams_round_badge", { count: attemptNo })}
                  {reasonKey ? ` · ${t(reasonKey)}` : ""}
                </span>
              )}
              {autoRetries > 0 && (
                <span className="text-placeholder">{t("agent_teams_round_auto_retry", { count: autoRetries })}</span>
              )}
            </div>
          )}
        </div>
        {/* 过程行：收起时只有这一行用时；点开在结论上方展开过程原文 */}
        {processLabel && (
          <button
            type="button"
            onClick={() => setProcessOpen((open) => !open)}
            aria-expanded={processOpen}
            className="hover:text-accent-hover mt-1 flex items-center gap-1 text-caption-sm-regular text-tertiary"
          >
            {processLabel}
            <ChevronDown
              className={`size-3 text-placeholder transition-transform ${processOpen ? "rotate-180" : ""}`}
              aria-hidden
            />
          </button>
        )}
        {/* 进行中：当前正在做什么 + 已用时 */}
        {runningSeg && (
          <p className="mt-1 flex items-center gap-1.5 text-caption-sm-regular text-tertiary" role="status">
            <span className="inline-block size-1.5 animate-pulse rounded-full bg-accent-primary" aria-hidden />
            {runningSeg.kind === "tool"
              ? t("agent_teams_round_running_tool", { name: runningSeg.startName })
              : runningSeg.kind === "think"
                ? t("agent_teams_round_running_think")
                : t("agent_teams_round_running_gen")}
            {durationMs != null && durationMs >= 1000 && (
              <span className="text-placeholder tabular-nums">{durationText(durationMs / 1000)}</span>
            )}
          </p>
        )}
        {/* 内联过程流：叙述段/工具行/思考折叠 */}
        {showProcess && (
          <AgentTurnStream
            trace={round.trace}
            isCurrent={isCurrentRound}
            nowTick={nowTick}
            roundStatus={round.status}
            output={failed ? null : round.output}
          />
        )}
        {/* 结论正文（失败=人话错误文案 + 配置类失败给团队页引导） */}
        {failed ? (
          <div className="mt-1 min-w-0">
            <p className="text-body-xs-regular leading-5 text-danger-primary">{errorCopy}</p>
            {errorCode && AGENT_TEAM_ERROR_CODES.has(errorCode as AgentErrorCode) && (
              <Link
                href={agentTeamDetailPath(teamId)}
                className="hover:text-accent-hover mt-1 inline-flex text-body-xs-medium text-accent-primary"
              >
                {t("agent_teams_error_view_team")}
              </Link>
            )}
            {onRetry && isLatestRound && (
              <div className="mt-2" data-testid="node-retry">
                <Button
                  stretch="auto"
                  variant="secondary"
                  size="lg"
                  onClick={onRetry}
                  disabled={retrying}
                  label={retrying ? t("agent_teams_project_retrying") : t("agent_teams_project_retry")}
                />
              </div>
            )}
          </div>
        ) : (
          body && <InlineClampText content={body} className="mt-1 min-w-0" />
        )}
        {/* 判断过几次就说几次：第一次判断，之后每次被要求重新判断的选择。 */}
        {nextSteps?.length ? (
          <p className="mt-1 text-body-xs-medium text-secondary">
            {t("agent_teams_stream_chosen_steps", { names: nextSteps.join("、") })}
          </p>
        ) : null}
        {redecisionLines.map((line) => (
          <p key={line.key} className="mt-0.5 text-body-xs-regular text-tertiary">
            {t("agent_teams_redispatch")}：{line.names.join("、")}
          </p>
        ))}
        <ContextFileList
          title={(round.artifacts?.length ?? 0) > 0 ? t("agent_teams_complete_output") : undefined}
          files={(round.artifacts ?? []).map((artifact) => ({
            id: artifact.file_id,
            name: artifact.name,
            size: artifact.size,
            url: artifact.url,
            complete: artifact.complete,
          }))}
        />
      </ChatBubble>
    </div>
  );
}
