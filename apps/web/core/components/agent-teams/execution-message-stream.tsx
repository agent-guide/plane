/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 执行协作消息流（12-07 执行看板消息流 · 对齐设计稿
 * execution-timeline-optimized.html + 方案 §三/§四）：
 * 顶部状态条 banner（组名 · 已进行 · 状态徽标 · 步骤箭头导航）+ 一条时间序
 * 对话流——agent 逐轮气泡（sage 头像 + 气泡卡，AgentRoundBubble）、人的
 * 消息**右对齐**人气泡（决策/答复/驳回；评论复用 CommentCard 全能力）、
 * 节点分隔线、流内审批卡（提升）、底部留言输入框。
 * 未绑定团队的卡回退渲染既有 IssueActivity（行为不变，不建第二套评论区）。
 */
import { Fragment, useEffect, useMemo, useState } from "react";
import { observer } from "mobx-react";
import { createPortal } from "react-dom";
// plane imports
import { Button } from "@makeplane/propel/components/button";
import { E_SORT_ORDER } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { EModalWidth, ModalCore } from "@/core/ui-compat";
import { getEditorAssetDownloadSrc } from "@plane/utils";
// icons
import { ChevronRight, Clock } from "lucide-react";
import Link from "next/link";
// components
import { CommentCard } from "@/components/comments/card/root";
import { CommentCreate } from "@/components/comments/comment-create";
import { AgentRunSummaryCard, isRunSummaryComment } from "@/components/agent-teams/agent-run-summary-card";
import { AgentRoundBubble } from "@/components/agent-teams/agent-round-bubble";
import { ApprovalInlineCard } from "@/components/agent-teams/approval-inline-card";
import { suggestRedoAction, type RedoAction } from "@/components/agent-teams/redo-action";
import { ApprovalCandidateEditor } from "@/components/agent-teams/approval-candidate-editor";
import { ChatBubble } from "@/components/agent-teams/chat/chat-bubble";
import { durationText } from "@/components/agent-teams/agent-turn-stream";
import { useWorkItemRuntime } from "@/components/agent-teams/use-work-item-runtime";
import { useAgentTeamsLinks } from "@/components/agent-teams/helper";
import { IssueActivity } from "@/components/issues/issue-detail/issue-activity/root";
import { ActivityMessage } from "@/components/core/activity";
import type { IIssueActivity } from "@plane/types";
import { useWorkItemCommentOperations } from "@/components/issues/issue-detail/issue-activity/helper";
// hooks
import { useIssueDetail } from "@/hooks/store/use-issue-detail";
import { useProject } from "@/hooks/store/use-project";
import { useUser } from "@/hooks/store/user";
// services
import type { AnswerAttachment } from "@/components/agent-teams/approval-attachments";
import {
  orchestrationService,
  type ApprovalAnswer,
  type BranchSupplement,
  type OrchestrationApproval,
  type OrchestrationTimelineEvent,
  type RedoPreview,
} from "@/services/agent-teams/orchestration.service";

type Props = {
  workspaceSlug: string;
  projectId: string;
  issueId: string;
  disabled?: boolean;
};

/** 流内一条消息：时间戳排序 + 同刻优先级（印记 < 决策/评论 < 气泡）。 */
interface StreamEntry {
  key: string;
  ts: number;
  prio: number;
  node: React.ReactNode;
}

/** 失败自动重试折叠（§4.5）：机器内部失败不铺独立气泡——status=failed 且
    下一轮 reason=failure_retry 的轮折叠，计数记到存活轮（「系统自动重试 N 次」）。
    有人的重跑（ask_answer/redo_reject）照常逐轮铺气泡（对话的延续）。
    humanIndex = 人可见轮序号（1 起，机器重试不占号）——设计稿「第3轮（自动重试1次）」。 */
function foldRounds(rounds: NonNullable<OrchestrationTimelineEvent["rounds"]>): Array<{
  round: NonNullable<OrchestrationTimelineEvent["rounds"]>[number];
  autoRetries: number;
  humanIndex: number;
}> {
  const out: Array<{ round: (typeof rounds)[number]; autoRetries: number; humanIndex: number }> = [];
  let pending = 0;
  let humanIndex = 0;
  for (let i = 0; i < rounds.length; i++) {
    const next = rounds[i + 1];
    // retrying = 失败但重试额度未尽（11-24 状态机中间态）——同为机器内部失败
    const failedLike = rounds[i].status === "failed" || rounds[i].status === "retrying";
    if (failedLike && next && next.reason === "failure_retry") {
      pending += 1; // 本轮失败被自动重试，折叠进下一轮
      continue;
    }
    humanIndex += 1;
    out.push({ round: rounds[i], autoRetries: pending, humanIndex });
    pending = 0;
  }
  return out;
}

/** 同一节点事件的 rounds 兜底：旧数据无 rounds 时由事件本身合成单轮。 */
function roundsOf(event: OrchestrationTimelineEvent): NonNullable<OrchestrationTimelineEvent["rounds"]> {
  if (event.rounds?.length) return event.rounds;
  return [
    {
      attempt: event.attempt ?? 1,
      reason: "initial",
      trigger: null,
      status: event.status,
      output: event.output ?? "",
      trace: event.trace ?? [],
      finishedAt: null,
    },
  ];
}

/** 变更活动折叠成时间戳印记（§12.1 定案 C）：一条左对齐细线「HH:MM · 谁 做了什么」，
    复用 ActivityMessage 文案，去掉旧活动轨道（头像/连接线），不与消息混排。 */
const ActivityMarker = observer(function ActivityMarker({ activityId, at }: { activityId: string; at: string }) {
  const {
    activity: { getActivityById: getActById },
  } = useIssueDetail();
  const activity = getActById(activityId);
  if (!activity) return null;
  const timeText = (() => {
    const ts = new Date(at).getTime();
    return Number.isNaN(ts) ? "" : new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  })();
  const actor = activity.actor_detail?.display_name || "";
  return (
    <div className="flex items-baseline gap-1.5 py-0.5 text-caption-sm-regular text-placeholder">
      {timeText && <span className="flex-shrink-0 tabular-nums">{timeText}</span>}
      <span className="min-w-0">
        {actor && <span className="text-tertiary">{actor}</span>}
        {/* 核心 ActivityMessage 只读 verb/field/old/new 等公共字段，与 store 的
            TIssueActivity 兼容（仅 created_at Date/string 差异，不参与渲染） */}
        <ActivityMessage activity={activity as unknown as IIssueActivity} showIssue={false} />
      </span>
    </div>
  );
});

/** 时间印记分隔线：节点切换/终态（低价值信息折叠成细线，不与消息混排）。 */
function MarkerRow({ tone, children }: { tone?: "danger"; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 py-1.5">
      <span className={`h-px flex-1 ${tone === "danger" ? "bg-danger-subtle" : "bg-subtle"}`} aria-hidden />
      <span
        className={`flex-shrink-0 text-caption-sm-regular ${tone === "danger" ? "text-danger-primary" : "text-placeholder"}`}
      >
        {children}
      </span>
      <span className={`h-px flex-1 ${tone === "danger" ? "bg-danger-subtle" : "bg-subtle"}`} aria-hidden />
    </div>
  );
}

/** 人气泡（复用共享 ChatBubble——人的消息形态）：自己的消息右对齐（sage 底）、
    他人的左对齐（侧由调用方按 answered_by/actor 判定）。meta 两行＝
    成员名·时间（右）+ 动作标注；body=答复/理由正文；答复附件挂下载。 */
function HumanBubble({
  label,
  body,
  at,
  tone,
  member,
  attachments,
  supplements = [],
  workspaceSlug,
  projectId,
  mine = true,
}: {
  label: React.ReactNode;
  body: string;
  at: string;
  tone?: "danger";
  member?: string | null;
  attachments?: Array<{ id: string; name: string }>;
  supplements?: BranchSupplement[];
  workspaceSlug: string;
  projectId: string;
  mine?: boolean;
}) {
  const timeText = (() => {
    const ts = new Date(at).getTime();
    return Number.isNaN(ts) ? "" : new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  })();
  const danger = tone === "danger";
  const branchAssetIds = new Set(supplements.flatMap((item) => item.attachmentIds));
  const commonAttachments = (attachments ?? []).filter((attachment) => !branchAssetIds.has(attachment.id));
  return (
    <div className={mine ? "mt-3 max-w-[72%] self-end" : "mt-3 max-w-[min(85%,72ch)] self-start"}>
      <ChatBubble side={mine ? "user" : "agent"}>
        <div
          className={`mb-0.5 flex items-baseline gap-2 text-caption-sm-regular ${danger ? "text-danger-primary" : "text-tertiary"}`}
        >
          {member && <span className="font-semibold text-secondary">{member}</span>}
          {timeText && <span className="ml-auto flex-shrink-0 tabular-nums">{timeText}</span>}
        </div>
        <div className={danger ? "text-danger-primary" : "text-tertiary"}>{label}</div>
        {body && (
          <div className={`mt-0.5 break-words whitespace-pre-wrap ${danger ? "text-danger-primary" : "text-primary"}`}>
            {body}
          </div>
        )}
        {supplements.length ? (
          <div className="mt-2 grid gap-2">
            {supplements.map((supplement) => (
              <section key={supplement.branch} className="rounded-md border border-subtle bg-layer-1/60 p-2.5">
                <p className="text-12 font-medium text-primary">{supplement.branch}</p>
                {supplement.reason ? (
                  <p className="mt-1 text-12 break-words whitespace-pre-wrap text-secondary">{supplement.reason}</p>
                ) : null}
                {supplement.attachmentIds.length ? (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {supplement.attachmentIds.map((assetId) => {
                      const attachment =
                        supplement.attachments?.find((item) => item.id === assetId) ??
                        attachments?.find((item) => item.id === assetId);
                      return (
                        <a
                          key={assetId}
                          href={getEditorAssetDownloadSrc({ assetId, workspaceSlug, projectId }) ?? "#"}
                          download={attachment?.name}
                          className="rounded bg-layer-3/60 px-1.5 py-0.5 text-caption-sm-regular text-secondary transition-colors hover:bg-layer-3 hover:text-accent-primary"
                        >
                          📎 {attachment?.name ?? assetId}
                        </a>
                      );
                    })}
                  </div>
                ) : null}
              </section>
            ))}
          </div>
        ) : null}
        {commonAttachments.length ? (
          <div className="mt-1 flex flex-wrap gap-1.5">
            {commonAttachments.map((a) => (
              <a
                key={a.id}
                href={getEditorAssetDownloadSrc({ assetId: a.id, workspaceSlug, projectId }) ?? "#"}
                download={a.name}
                className="rounded bg-layer-3/60 px-1.5 py-0.5 text-caption-sm-regular text-secondary transition-colors hover:bg-layer-3 hover:text-accent-primary"
              >
                📎 {a.name}
              </a>
            ))}
          </div>
        ) : null}
      </ChatBubble>
    </div>
  );
}

/** 执行状态徽标（banner 右侧）：状态 → 文案 + 语义色。 */
function StatusBadge({ status }: { status: string }) {
  const { t } = useTranslation();
  const map: Record<string, { key: string; cls: string }> = {
    running: { key: "agent_teams_status_running", cls: "bg-accent-subtle text-accent-primary" },
    waiting_human: { key: "agent_teams_status_waiting_human", cls: "bg-warning-subtle text-warning-primary" },
    completed: { key: "agent_teams_status_completed", cls: "bg-success-subtle text-success-primary" },
    failed: { key: "agent_teams_status_failed", cls: "bg-danger-subtle text-danger-primary" },
    cancelled: { key: "agent_teams_status_cancelled", cls: "bg-layer-2 text-tertiary" },
    queued: { key: "agent_teams_status_queued", cls: "bg-layer-2 text-tertiary" },
  };
  const hit = map[status] ?? map.queued;
  return <span className={`flex-shrink-0 rounded px-2 py-0.5 text-caption-sm-medium ${hit.cls}`}>{t(hit.key)}</span>;
}

/** 执行段分隔标记（12-08 执行历史）：全历史分段的「第 N 次执行」分隔线。
    取消→重跑产生多条执行，段间用此线隔开——像聊天一样连续显示完整工作过程，
    每段起点标注序号 + 结果状态（历史段）或当前状态（末段）。 */
function ExecutionSegmentMarker({ index, status }: { index: number; status: string }) {
  const { t } = useTranslation();
  return (
    <div className="mt-5 mb-1 flex items-center gap-2" data-testid="execution-segment-marker">
      <span className="bg-subtle h-px flex-1" aria-hidden />
      <span className="flex flex-shrink-0 items-center gap-1.5 text-caption-sm-medium text-secondary">
        {t("agent_teams_stream_execution_segment", { count: index })}
        <StatusBadge status={status} />
      </span>
      <span className="bg-subtle h-px flex-1" aria-hidden />
    </div>
  );
}

function StreamApprovalCard(props: {
  approval: OrchestrationApproval;
  workspaceSlug: string;
  answering: string;
  canManage: boolean;
  onSaved: () => Promise<void>;
  onAnswer: (approvalId: string, answer: ApprovalAnswer) => Promise<void>;
}) {
  const { approval, workspaceSlug, answering, canManage, onSaved, onAnswer } = props;
  const { t } = useTranslation();
  const [textAnswer, setTextAnswer] = useState("");
  const [redoCandidates, setRedoCandidates] = useState<Array<{ key: string; name: string }>>([]);
  const [redoPreview, setRedoPreview] = useState<RedoPreview | null>(null);
  const [redoPreviewError, setRedoPreviewError] = useState("");
  const [lastReject, setLastReject] = useState<ApprovalAnswer | null>(null);
  const [redoAction, setRedoAction] = useState<RedoAction>("redispatch");
  const [redoActionTouched, setRedoActionTouched] = useState(false);
  const [attachments, setAttachments] = useState<AnswerAttachment[]>(() =>
    (approval.attachments ?? []).map((a) => ({ id: a.id, name: a.name, status: "done" }))
  );
  useEffect(() => {
    setTextAnswer("");
    setRedoCandidates([]);
    setRedoPreview(null);
    setRedoPreviewError("");
    setLastReject(null);
    setRedoAction("redispatch");
    setRedoActionTouched(false);
    setAttachments((approval.attachments ?? []).map((a) => ({ id: a.id, name: a.name, status: "done" })));
    // 只在新单据时重置；轮询与其他卡片作答不覆盖本卡草稿。
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [approval.id]);
  // confirmedRedo：用户在影响预览里确认了驳回（此前 reason 必填，现在以 answer 携带）。
  const submit = async (answer: ApprovalAnswer, confirmedRedo = false) => {
    const { decision, reason = "" } = answer;
    let action = redoAction;
    if (decision === "rejected") {
      setLastReject(answer);
      if (!redoActionTouched) {
        action = suggestRedoAction(reason) ?? redoAction;
        setRedoAction(action);
      }
    }
    if (decision === "rejected" && !confirmedRedo && !answer.retryRouting) {
      setRedoPreviewError("");
      try {
        const preview = await orchestrationService.previewApprovalRedo(
          workspaceSlug,
          approval.id,
          reason,
          answer.targetNodeRef,
          action
        );
        setRedoPreview(preview);
      } catch (error) {
        const typed = error as { code?: string; candidates?: Array<{ key: string; name: string }> };
        if (typed.code === "redo_target_required") setRedoCandidates(typed.candidates ?? []);
        else setRedoPreviewError(t("agent_teams_redo_preview_failed"));
      }
      return;
    }
    try {
      await onAnswer(approval.id, { ...answer, redoAction: action });
      setRedoCandidates([]);
      setRedoPreview(null);
      setLastReject(null);
    } catch (error) {
      const typed = error as { code?: string; candidates?: Array<{ key: string; name: string }> };
      if (typed.code === "redo_target_required") setRedoCandidates(typed.candidates ?? []);
    }
  };
  return (
    <div>
      {approval.humanNode ? (
        <div
          className="mb-2 flex flex-wrap items-center gap-2 text-12 text-tertiary"
          role="radiogroup"
          aria-label={t("agent_teams_redo_action_hint")}
        >
          <span>{t("agent_teams_redo_action_hint")}</span>
          {(["redo_content", "redispatch"] as const).map((action) => (
            <button
              key={action}
              type="button"
              role="radio"
              aria-checked={redoAction === action}
              className={`rounded px-2 py-1 ${redoAction === action ? "bg-layer-2 text-primary" : "hover:bg-layer-1"}`}
              onClick={() => {
                setRedoPreview(null);
                setRedoCandidates([]);
                setRedoAction(action);
                setRedoActionTouched(true);
              }}
            >
              {t(action === "redo_content" ? "agent_teams_redo_content" : "agent_teams_redispatch")}
            </button>
          ))}
        </div>
      ) : null}
      <ApprovalInlineCard
        approval={approval}
        workspaceSlug={workspaceSlug}
        answering={answering}
        textAnswer={textAnswer}
        onTextChange={setTextAnswer}
        attachments={attachments}
        onAttachmentsChange={setAttachments}
        onAnswer={(answer) => void submit(answer)}
      />
      {redoPreviewError ? (
        <p className="mt-2 text-12 text-danger-primary" role="alert">
          {redoPreviewError}
        </p>
      ) : null}
      {redoPreview && lastReject ? (
        <div className="mt-2 grid gap-2 rounded-md border border-warning-subtle bg-warning-subtle p-3" role="alert">
          <p className="text-12 font-medium text-primary">{t("agent_teams_redo_preview_title")}</p>
          <p className="text-12 text-secondary">
            {t("agent_teams_redo_preview_affected", {
              steps: redoPreview.affectedSteps.map((step) => step.name).join("、"),
            })}
          </p>
          <p className="text-12 text-secondary">
            {redoPreview.preservedSteps.length
              ? t("agent_teams_redo_preview_preserved", {
                  steps: redoPreview.preservedSteps.map((step) => step.name).join("、"),
                })
              : t("agent_teams_redo_preview_preserved_empty")}
          </p>
          <div className="flex gap-2">
            <Button
              stretch="auto"
              variant="primary"
              size="sm"
              disabled={!!answering}
              label={t("agent_teams_redo_preview_confirm")}
              onClick={() => void submit({ ...lastReject, targetNodeRef: redoPreview.target.key }, true)}
            />
            <Button
              stretch="auto"
              variant="secondary"
              size="sm"
              label={t("agent_teams_cancel")}
              onClick={() => setRedoPreview(null)}
            />
          </div>
        </div>
      ) : null}
      {redoCandidates.length > 0 && lastReject ? (
        <div className="mt-2 rounded-md border border-subtle bg-layer-1 p-3">
          <p className="mb-2 text-12 text-secondary">{t("agent_teams_error_redo_target_required")}</p>
          <div className="flex flex-wrap gap-2">
            {redoCandidates.map((candidate) => (
              <Button
                key={candidate.key}
                stretch="auto"
                variant="secondary"
                size="sm"
                label={candidate.name}
                disabled={!!answering}
                onClick={() => void submit({ ...lastReject, targetNodeRef: candidate.key })}
              />
            ))}
          </div>
        </div>
      ) : null}
      {canManage && approval.humanNode ? (
        <ApprovalCandidateEditor approval={approval} workspaceSlug={workspaceSlug} onSaved={onSaved} />
      ) : null}
    </div>
  );
}

export const ExecutionMessageStream = observer(function ExecutionMessageStream(props: Props) {
  const { workspaceSlug, projectId, issueId, disabled = false } = props;
  const { t } = useTranslation();
  const { agentTeamDetailPath } = useAgentTeamsLinks();
  const runtime = useWorkItemRuntime(workspaceSlug, projectId, issueId);
  const {
    summary,
    timeline,
    executions,
    steps: navSteps,
    currentStepKey,
    currentStepKeys,
    pendingStart,
    loading,
    refreshError,
    isTerminal,
    nowTick,
    answeringById,
    handleAnswer,
    refresh,
    starting,
    handleStart,
    cancelling,
    handleCancel,
    retryConfirmOpen,
    setRetryConfirmOpen,
    retrying,
    retryError,
    retryFromRestart,
    setRetryFromRestart,
    handleRetry,
    retryNodeName,
    retryCanResume,
  } = runtime;
  const currentStepKeySet = useMemo(() => new Set(currentStepKeys), [currentStepKeys]);

  // 评论/活动：与 IssueActivity 同源同 store（复用渲染组件，不建第二套评论区）
  const {
    activity: { getActivityAndCommentsByIssueId },
    comment: { getCommentById },
    fetchIssue,
    fetchActivities,
  } = useIssueDetail();
  const activityOperations = useWorkItemCommentOperations(workspaceSlug, projectId, issueId);
  const { getProjectById } = useProject();
  const { data: currentUser } = useUser();
  const project = getProjectById(projectId);
  const activityAndComments = getActivityAndCommentsByIssueId(issueId, E_SORT_ORDER.ASC);

  // Runtime 进度也落到原生 Plane 状态与活动流，两者不自行刷新——运行时视图推进时
  // 拉一次（唯一收口在消息流；进度导航只读 runtime 摘要，不触发此同步）
  const runtimeSignature = [
    summary?.businessStatus ?? "",
    summary?.activeMembers?.map((member) => member.name).join(",") ?? "",
    timeline.length,
  ].join("|");
  useEffect(() => {
    if (!summary) return;
    void fetchIssue(workspaceSlug, projectId, issueId);
    void fetchActivities(workspaceSlug, projectId, issueId);
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- signature 是唯一触发键
  }, [runtimeSignature]);

  // 自动滚动到当前节点（消息流滚动，nearest 不惊动页面）
  useEffect(() => {
    if (!currentStepKey) return;
    document.getElementById(`exec-node-${currentStepKey}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [currentStepKey]);

  /** 合流：runtime 事件（逐轮气泡/决策人气泡/审批卡/终态印记/节点分隔线）与
      评论区（评论 + 变更活动）按时间序归并。 */
  const entries = useMemo<StreamEntry[]>(() => {
    if (!summary || !executions.length) return [];
    const items: StreamEntry[] = [];

    for (const exec of executions) {
      const isCurrentExec = exec.id === summary.executionId;
      // 每段执行自己的耗时（历史段终端印记不套用最新执行耗时）
      const execDuration = exec.completedAt
        ? (new Date(exec.completedAt).getTime() - new Date(exec.startedAt).getTime()) / 1000
        : null;
      // 执行段分隔标记（12-08 执行历史）：多执行（取消→重跑）时段间清晰隔开，
      // 像聊天一样连续显示完整工作过程；单执行不铺分隔线（无分段歧义）
      if (executions.length > 1) {
        items.push({
          key: `exec-segment:${exec.id}`,
          ts: new Date(exec.startedAt).getTime(),
          prio: -1,
          node: <ExecutionSegmentMarker index={exec.index} status={exec.businessStatus} />,
        });
      }
      for (const event of exec.timeline) {
        const ts = new Date(event.createdAt).getTime();
        if (event.kind === "execution") {
          if (event.status !== "queued") {
            // 终态印记（开始时刻由 banner 承载，不重复占一条流）
            items.push({
              key: event.id,
              ts,
              prio: 0,
              node: (
                <MarkerRow tone={event.status === "failed" ? "danger" : undefined}>
                  {t(`agent_teams_stream_end_${event.status}`)}
                  {event.status === "completed" && execDuration != null ? ` · ${durationText(execDuration)}` : ""}
                </MarkerRow>
              ),
            });
          }
          continue;
        }
        if (event.kind === "approval") {
          if (event.status === "pending") {
            continue; // 待审批卡按 pendingApprovals 单独提升渲染（见下）
          }
          // 已作答审批 = 协作流里人的消息（§4.2 三类区分）：
          // 求助答复「答复了 XX」/ 人工确认通过 / 驳回（红标）。
          // 12-08：按节点类型判 agentAsk——on_agent_ask 建的审批未标 in_turn，
          // 原 inTurn 判据失真（求助答复被显示成「已确认」）
          // 「答复了 XX」的 XX = 发起求助的员工名（memberName），非节点名（§10.2）
          const askNodeName = event.memberName || event.nodeName || event.nodeKey || "";
          const agentAsk = event.agentAsk ?? event.inTurn ?? false;
          // 右=我作答的决策，左=他人作答（ answered_by 判「我 vs 他人」，§10.2）
          const mine = !!event.answeredById && event.answeredById === currentUser?.id;
          if (agentAsk) {
            // agent 求助的 rejected = 终止执行（取消），不是「答复」也不是「驳回重做」
            // ——由终态印记「执行已取消」承载，这里不渲染成「答复了/驳回」气泡
            //（否则取消被显示成答复、且无作答人）
            if (event.status !== "approved") continue;
            items.push({
              key: event.id,
              ts,
              prio: 1,
              node: (
                <HumanBubble
                  at={event.createdAt}
                  mine={mine}
                  member={event.answeredByName}
                  label={t("agent_teams_decision_answered", { name: askNodeName })}
                  body={event.output ?? ""}
                  attachments={event.attachments}
                  workspaceSlug={workspaceSlug}
                  projectId={projectId}
                />
              ),
            });
          } else {
            const rejected = event.status === "rejected";
            // 这个人在确认单上选了什么（下一步 / 表态）：写在决定气泡正文第一行，
            // 备注跟在后面。
            const chosen = [
              event.chosenBranches?.length
                ? t("agent_teams_stream_chosen_steps", { names: event.chosenBranches.join("、") })
                : "",
              event.chosenOption ? t("agent_teams_stream_chosen_option", { name: event.chosenOption.label }) : "",
            ].filter(Boolean);
            items.push({
              key: event.id,
              ts,
              prio: 1,
              node: (
                <HumanBubble
                  at={event.createdAt}
                  mine={mine}
                  member={event.answeredByName}
                  tone={rejected ? "danger" : undefined}
                  label={t(rejected ? "agent_teams_stream_decision_rejected" : "agent_teams_stream_decision_approved")}
                  body={[chosen.join("\n"), event.output ?? ""].filter(Boolean).join("\n\n")}
                  attachments={event.attachments}
                  supplements={event.branchSupplements ?? []}
                  workspaceSlug={workspaceSlug}
                  projectId={projectId}
                />
              ),
            });
          }
          continue;
        }
        // 人工/条件节点不铺 agent 气泡：人工步骤由审批卡 + 决策气泡承载，
        // 条件分支对用户不可见——否则会出现「审批人 admin 的空 agent 气泡」这类假消息
        if (event.nodeType === "human_approval" || event.nodeType === "condition") continue;

        // node 事件 → 逐轮气泡。节点上下文由气泡头部统一承载（成员名·节点名），
        // 不再另插「节点开始」分隔线（同信息两遍、且细线印记不可见——12-08 定案去掉）
        const rounds = roundsOf(event);
        const isCurrentNode = isCurrentExec && currentStepKeySet.has(event.nodeKey ?? "");
        const folded = foldRounds(rounds);
        folded.forEach(({ round, autoRetries, humanIndex }, index) => {
          const isLatest = index === folded.length - 1;
          // 轮次定位：显式 startedAt（写侧落库，因果锚定——重跑轮的开始=触发它的答复
          // 时刻，排在答复之后）→ trace 首条（旧数据回退）→ finishedAt → 节点事件。
          // 不再把 trace 首条当主判据：trace 缺失的失败重试轮没有可靠开始时刻，
          // 靠它定位会与答复交叉错位（12-08 因果排序定案）
          const startedMs = round.startedAt ? new Date(round.startedAt).getTime() : null;
          const traceMs = round.trace?.[0]?.t;
          const finishedMs = round.finishedAt ? new Date(round.finishedAt).getTime() : null;
          const positionedMs = startedMs ?? traceMs ?? finishedMs ?? new Date(event.createdAt).getTime();
          const at = startedMs
            ? round.startedAt!
            : traceMs
              ? new Date(traceMs).toISOString()
              : (round.finishedAt ?? event.createdAt);
          items.push({
            key: `${event.id}:${round.attempt}`,
            ts: positionedMs,
            prio: 2,
            node: (
              <AgentRoundBubble
                nodeKey={event.nodeKey ?? ""}
                nodeName={event.nodeName || event.nodeKey || ""}
                memberName={event.memberName ?? null}
                round={round}
                isCurrentRound={isCurrentNode && isLatest && round.finishedAt == null}
                isLatestRound={isLatest}
                at={at}
                errorCode={isLatest ? event.errorCode : null}
                errorDetail={isLatest ? event.errorDetail : null}
                teamId={summary.teamId}
                nowTick={nowTick}
                autoRetries={autoRetries}
                totalRounds={folded.length}
                displayAttempt={humanIndex}
              />
            ),
          });
        });
      }
    }

    // 每张待审批卡独立草稿；按各自创建时刻提升，互不清空输入。
    for (const approval of summary.pendingApprovals ?? []) {
      const pendingEvent = timeline.find(
        (e) => e.kind === "approval" && e.status === "pending" && e.nodeKey === approval.nodeRef
      );
      items.push({
        key: `pending-approval:${approval.id}`,
        ts: new Date(pendingEvent?.createdAt ?? approval.createdAt ?? Date.now()).getTime(),
        prio: 1,
        node: (
          <StreamApprovalCard
            approval={approval}
            workspaceSlug={workspaceSlug}
            answering={answeringById[approval.id] ?? ""}
            canManage={!!summary.canManageApprovals}
            onSaved={refresh}
            onAnswer={handleAnswer}
          />
        ),
      });
    }

    // 作答投影评论去重：_write_answer_comment 把审批 reason 投影成一条同文评论
    // （投影非事实源），与审批「答复了/已确认」决策气泡重复——按 reason 文本去重。
    // 12-08 执行历史：跨全历史所有执行段的答复文案去重（历史执行的投影评论也去）
    const answerOutputs = new Set(
      executions
        .flatMap((e) => e.timeline)
        .filter((e) => e.kind === "approval" && e.status !== "pending")
        .map((e) => (e.output || "").trim())
        .filter(Boolean)
    );

    // 评论区合流：评论（CommentCard 全能力复用）+ 变更活动（细线印记）
    for (const item of activityAndComments ?? []) {
      const ts = new Date(item.created_at || 0).getTime();
      if (item.activity_type === "COMMENT") {
        const comment = getCommentById(item.id);
        if (!comment) continue;
        // 空评论（无正文、无附件）是作答回写留下的空壳，与决策气泡重复——跳过
        if (
          !comment.comment_stripped?.trim() &&
          !(comment.attachments?.length ?? 0) &&
          !(comment.attachment_details?.length ?? 0)
        )
          continue;
        // 作答投影评论（正文 == 审批 reason）与「答复了/已确认」决策气泡重复——跳过
        if (answerOutputs.has((comment.comment_stripped || "").trim())) continue;
        items.push({
          key: `comment:${item.id}`,
          ts,
          prio: 1,
          node:
            comment.actor_detail?.is_bot && isRunSummaryComment(comment) ? (
              <AgentRunSummaryCard
                ends={undefined}
                comment={comment}
                issueId={issueId}
                workspaceSlug={workspaceSlug}
                projectId={projectId}
              />
            ) : (
              <CommentCard
                ends={undefined}
                variant="bubble"
                currentUserId={currentUser?.id}
                workspaceSlug={workspaceSlug}
                entityId={issueId}
                comment={comment}
                activityOperations={activityOperations}
                showAccessSpecifier={!!project?.anchor}
                showCopyLinkOption
                disabled={disabled}
                projectId={projectId}
                enableReplies
              />
            ),
        });
      } else {
        // 变更活动（状态/字段/附件）：折叠成时间戳印记（§12.1 定案 C）——
        // 复用 ActivityMessage 文案，去掉旧活动轨道，与消息流气泡和谐
        items.push({
          key: `activity:${item.id}`,
          ts,
          prio: 0,
          node: <ActivityMarker activityId={item.id} at={item.created_at || ""} />,
        });
      }
    }

    return items.toSorted((a, b) => a.ts - b.ts || a.prio - b.prio);
    // 各审批卡草稿在组件内部；这里只依赖提交态与动作。
  }, [
    summary,
    executions,
    activityAndComments,
    currentStepKeySet,
    nowTick,
    answeringById,
    refresh,
    projectId,
    project?.anchor,
    workspaceSlug,
    issueId,
    disabled,
    currentUser?.id,
    t,
    getCommentById,
    activityOperations,
    handleAnswer,
    timeline,
  ]);

  // 未绑定（无执行记录、无绑定信号）：回退既有活动区，行为不变
  if (!loading && !summary && !pendingStart) {
    return <IssueActivity workspaceSlug={workspaceSlug} projectId={projectId} issueId={issueId} disabled={disabled} />;
  }

  return (
    <div className="py-8" data-issue-id={issueId}>
      <div className="flex flex-col gap-4">
        {/* 顶部状态条 banner（设计稿 §顶部状态条）：组名 + 状态徽标 + 已进行 +
            员工 + 步骤箭头导航——纯导航，不承载过程细节 */}
        <div className="rounded-lg border border-subtle bg-layer-1 px-4 py-3">
          <div className="flex items-center justify-between gap-2">
            {summary?.teamName ? (
              <span className="flex min-w-0 items-center gap-1.5 text-body-sm-medium text-primary">
                {t("agent_teams_panel_executed_by_prefix")}
                <Link
                  href={agentTeamDetailPath(summary.teamId)}
                  className="hover:text-accent-hover truncate text-accent-primary"
                >
                  {summary.teamName}
                </Link>
                {t("agent_teams_panel_executed_by_suffix")}
              </span>
            ) : (
              <span className="text-body-sm-medium text-primary">{t("agent_teams_panel_title")}</span>
            )}
            {!pendingStart && summary?.businessStatus && <StatusBadge status={summary.businessStatus} />}
          </div>
          <div className="mt-1 flex items-center gap-1.5 text-caption-sm-regular text-placeholder">
            {summary?.durationSeconds != null && (
              <>
                <Clock className="size-3" aria-hidden />
                {t("agent_teams_banner_duration", { duration: durationText(summary.durationSeconds) })}
              </>
            )}
          </div>
          {/* 步骤箭头导航：✓a → ●b → ○c（点击滚动到流内对应气泡；未来步 ○ 待开始） */}
          {(navSteps.length > 0 || (summary?.upcomingSteps ?? []).length > 0) && (
            <div className="mt-2 flex flex-wrap items-center gap-1 text-caption-sm-regular">
              {navSteps.map((step, index) => {
                const isCurrent = currentStepKeySet.has(step.key);
                const done = step.status === "success";
                return (
                  <span key={step.key} className="flex items-center gap-1">
                    {index > 0 && <ChevronRight className="size-3 text-placeholder" aria-hidden />}
                    <button
                      type="button"
                      disabled={disabled}
                      onClick={() =>
                        document
                          .getElementById(`exec-node-${step.key}`)
                          ?.scrollIntoView({ block: "nearest", behavior: "smooth" })
                      }
                      className={`rounded px-1 py-px transition-colors hover:bg-layer-transparent-hover disabled:cursor-default ${
                        isCurrent
                          ? "font-semibold text-accent-primary"
                          : done
                            ? "font-medium text-success-primary"
                            : "text-placeholder"
                      }`}
                    >
                      {done ? "✓ " : isCurrent ? "● " : ""}
                      {step.name}
                    </button>
                  </span>
                );
              })}
              {(summary?.upcomingSteps ?? []).map((name) => (
                <span key={`upcoming-${name}`} className="flex items-center gap-1">
                  <ChevronRight className="size-3 text-placeholder" aria-hidden />
                  <span className="text-placeholder">○ {name}</span>
                </span>
              ))}
            </div>
          )}
          {pendingStart && (
            <div className="mt-2 flex items-center justify-between">
              <span className="text-body-sm-regular text-placeholder">{t("agent_teams_nav_queued")}</span>
              <button
                type="button"
                disabled={starting || disabled}
                onClick={() => void handleStart()}
                className="hover:text-accent-hover text-body-xs-medium text-accent-primary disabled:opacity-60"
              >
                {starting ? t("agent_teams_panel_retrying") : t("agent_teams_panel_retry")}
              </button>
            </div>
          )}
          {(summary?.activeSteps ?? []).some((step) => step.queueSeconds != null) && (
            <p className="mt-2 text-body-sm-regular text-placeholder">
              {t("agent_teams_queue_waiting", {
                count: (summary?.activeSteps ?? []).filter((step) => step.queueSeconds != null).length,
              })}
            </p>
          )}
          {(summary?.activeSteps ?? []).some((step) => step.queueWarning) && (
            <p role="status" className="mt-2 text-body-sm-regular text-warning-primary">
              {t("agent_teams_queue_busy")}
            </p>
          )}
          {refreshError && (
            <p role="status" className="mt-2 text-body-sm-regular text-warning-primary">
              {t("agent_teams_runtime_stale")}
            </p>
          )}
        </div>

        <div className="flex flex-col">
          {loading ? (
            <div className="py-1.5 text-body-sm-regular text-placeholder">{t("agent_teams_inbox_loading")}</div>
          ) : (
            !pendingStart && (
              <>
                {/* 合流消息流（flex 列 + 气泡 self-start/self-end 对齐） */}
                {entries.map((entry) => (
                  <Fragment key={entry.key}>{entry.node}</Fragment>
                ))}

                {/* 唯一输入框 = 原评论输入框前移（§4.4）：写入仍是同一条评论，
                    走补料通道被员工读到；已读回执展示归阶段 6 */}
                {!disabled && (
                  <div className="mt-4">
                    <CommentCreate
                      workspaceSlug={workspaceSlug}
                      entityId={issueId}
                      activityOperations={activityOperations}
                      projectId={projectId}
                    />
                    <p className="mt-1 text-caption-sm-regular text-placeholder">{t("agent_teams_composer_hint")}</p>
                  </div>
                )}

                {/* 次要操作行：取消（进行中）/ 重新运行（终态可重试） */}
                {summary && (!isTerminal || summary.retryable) && (
                  <div className="mt-3 flex items-center justify-end border-t border-subtle pt-2">
                    {!isTerminal ? (
                      <button
                        type="button"
                        disabled={cancelling || disabled}
                        onClick={() => void handleCancel()}
                        className="text-body-xs-regular text-tertiary hover:text-danger-primary disabled:opacity-60"
                      >
                        {t("agent_teams_panel_cancel")}
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled={disabled}
                        onClick={() => {
                          setRetryFromRestart(false);
                          setRetryConfirmOpen(true);
                        }}
                        className="hover:text-accent-hover text-body-xs-medium text-accent-primary disabled:opacity-60"
                      >
                        {t("agent_teams_panel_retry")}
                      </button>
                    )}
                  </div>
                )}
              </>
            )
          )}
        </div>
      </div>

      {/* 重新运行确认——平台模态（ModalCore）+ 外点保护（流在工作项 peek 内） */}
      {createPortal(
        // oxlint-disable-next-line jsx-a11y/click-events-have-key-events jsx-a11y/no-static-element-interactions
        <div data-prevent-outside-click onMouseDown={(e) => e.stopPropagation()} onClick={(e) => e.stopPropagation()}>
          <ModalCore isOpen={retryConfirmOpen} handleClose={() => setRetryConfirmOpen(false)} width={EModalWidth.SM}>
            <div className="flex flex-col gap-4 p-6">
              <h3 className="text-base-medium text-primary">{t("agent_teams_panel_retry")}</h3>
              <p className="text-body-sm-regular text-secondary">
                {t("agent_teams_panel_retry_node", { node: retryNodeName ?? "" })}
              </p>
              {retryCanResume ? null : (
                <p className="text-body-xs-regular text-placeholder">{t("agent_teams_panel_retry_no_checkpoint")}</p>
              )}
              <button
                type="button"
                onClick={() => setRetryFromRestart((v) => !v)}
                className="self-start text-left text-body-xs-medium text-tertiary transition-colors hover:text-accent-primary"
              >
                {retryFromRestart ? "◉" : "○"} {t("agent_teams_panel_retry_full")}
              </button>
              {retryError && (
                <p className="rounded bg-danger-subtle px-2.5 py-1.5 text-body-xs-medium text-danger-primary">
                  {retryError}
                </p>
              )}
              <div className="flex justify-end gap-2">
                <Button
                  stretch="auto"
                  variant="secondary"
                  size="sm"
                  onClick={() => setRetryConfirmOpen(false)}
                  disabled={retrying}
                  label={t("agent_teams_panel_cancel")}
                />
                <Button
                  stretch="auto"
                  variant="primary"
                  size="sm"
                  onClick={() => void handleRetry(retryFromRestart ? "restart" : "resume")}
                  disabled={retrying}
                  label={retrying ? t("agent_teams_panel_retrying_text") : t("agent_teams_panel_retry")}
                />
              </div>
            </div>
          </ModalCore>
        </div>,
        document.body
      )}
    </div>
  );
});
