/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 工作项执行运行时控制器（12-07 执行看板消息流 · 阶段 3）：
 * 执行消息流（主内容区）与流程进度导航（侧栏）共用的唯一数据/动作来源——
 * SWR 轮询（执行中 2s 准直播）、秒级心跳、叙事流步骤派生、审批作答、
 * 启动/取消/重试。组件只做渲染，业务动作全部收口在这里。
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import useSWR, { useSWRConfig } from "swr";
// i18n
import { useTranslation } from "@plane/i18n";
// plane imports
import { TOAST_TYPE, setToast } from "@/plane-compat/toast";
// components
import type { AnswerAttachment } from "@/components/agent-teams/approval-attachments";
// services
import {
  orchestrationService,
  type OrchestrationTimelineEvent,
  type OrchestrationWorkItemRuntime,
} from "@/services/agent-teams/orchestration.service";

const TERMINAL = new Set(["completed", "cancelled", "failed"]);
const STEP_ACTIVE = new Set(["running", "pending", "queued"]);

/** 步骤（叙事流的行单位）：同一节点的事件归并成一步。 */
export interface StreamStep {
  key: string;
  name: string;
  memberName: string | null;
  status: string;
  firstAt: string;
  lastAt: string;
  /** 节点输出正文（结论行：内联截断 + 就地展开，统一不走弹层）。 */
  output: string | null;
  /** 失败节点的稳定错误码（前端产品文案使用）。 */
  errorCode: string | null;
  /** 受控的排障详情，不作为主错误文案直接展示。 */
  errorDetail: string | null;
  /** 审批/求助的答复文本（选项文案或人工补充资料）——状态位后缀呈现。 */
  answer: string | null;
  /** 当前轮序号（多轮节点 >1）。 */
  attempt: number;
  trace: OrchestrationTimelineEvent["trace"];
}

export function useWorkItemRuntime(workspaceSlug: string, projectId: string, issueId: string) {
  const { t } = useTranslation();
  const { mutate } = useSWRConfig();
  // 轮询间隔回调必须 useCallback 稳定引用：SWR 的轮询 effect 以
  // [refreshInterval, ...] 为依赖，内联箭头函数每次渲染都是新引用——
  // 面板每秒秒跳重渲染会把 2s 的 setTimeout 反复清掉，轮询静默失效
  // （2026-11-05 服务端日志实证：请求间隔 20-60s）
  const pollInterval = useCallback(
    (latest: OrchestrationWorkItemRuntime | null | undefined) =>
      latest && !TERMINAL.has(latest.businessStatus) ? 2000 : 0,
    []
  );
  // 执行中 2s 轮询（准直播），终态/未绑定停。dedupingInterval 降到
  // 1s：轮询 revalidate 带 WITH_DEDUPE，默认 2s 去重窗与 2s 轮询同窗会吞拍
  const {
    data: summary,
    mutate: mutateSummary,
    isLoading,
  } = useSWR(
    workspaceSlug && projectId && issueId
      ? (["orchestration", "work-item-runtime", projectId, issueId] as const)
      : null,
    () => orchestrationService.getWorkItemRuntime(workspaceSlug, projectId, issueId),
    {
      refreshInterval: pollInterval,
      dedupingInterval: 1000,
      shouldRetryOnError: false,
    }
  );
  const pendingStart = !!summary && (summary as { pendingStart?: boolean }).pendingStart;
  // 全历史执行段（12-08 执行历史）：末段=当前执行；timeline 收敛到最新执行，
  // 供叙事流步骤导航使用（导航只关心当前进度，不铺历史）。timeline 用 useMemo
  // 锚定 summary（SWR 稳定引用），避免每次渲染新建数组导致 steps 导航反复重算。
  const executions = summary?.executions ?? [];
  const timeline = useMemo<OrchestrationTimelineEvent[]>(
    () => executions[executions.length - 1]?.timeline ?? [],
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- executions 派生自 summary
    [summary]
  );
  const loading = isLoading && !summary;
  const [answering, setAnswering] = useState("");
  const [textAnswer, setTextAnswer] = useState("");
  const [answerAttachments, setAnswerAttachments] = useState<AnswerAttachment[]>([]);
  // C7：待答审批变化时从服务端挂载恢复附件列表（刷新不丢）；
  // 同时清空上一轮作答残留的文字（新一轮问题不该带出旧输入）
  // 仅按审批 id 变化重置；依赖 attachments 会让本地增删被轮询刷新覆盖
  useEffect(() => {
    setAnswerAttachments(
      (summary?.pendingApproval?.attachments ?? []).map((a) => ({ id: a.id, name: a.name, status: "done" }))
    );
    setTextAnswer("");
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- 报告锚点在依赖数组行
  }, [summary?.pendingApproval?.id]);
  const [cancelling, setCancelling] = useState(false);
  const [expandedSteps, setExpandedSteps] = useState<Set<string>>(new Set());

  const isActive = !!summary && !TERMINAL.has(summary.businessStatus);
  const isTerminal = summary ? TERMINAL.has(summary.businessStatus) : false;
  // 秒级跳动：执行中每秒刷新一次（呼吸灯耗时的「活」感，准直播）
  const [nowTick, setNowTick] = useState(() => Date.now());
  useEffect(() => {
    if (!isActive) return;
    const timer = setInterval(() => setNowTick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [isActive]);

  // 叙事流步骤：事件按 nodeKey 归并（approval 事件并入同节点）
  const steps: StreamStep[] = useMemo(() => {
    const byNode = new Map<string, StreamStep>();
    for (const event of timeline) {
      if (event.kind === "execution" || !event.nodeKey) continue;
      const name = event.nodeName || event.nodeKey;
      const existing = byNode.get(event.nodeKey);
      if (!existing) {
        byNode.set(event.nodeKey, {
          key: event.nodeKey,
          name,
          memberName: event.memberName ?? null,
          status: event.kind === "node" ? event.status : "pending",
          firstAt: event.createdAt,
          lastAt: event.createdAt,
          output: event.output ?? null,
          errorCode: event.errorCode ?? null,
          errorDetail: event.errorDetail ?? null,
          answer: null,
          attempt: event.attempt ?? 1,
          trace: event.trace ?? [],
        });
      } else {
        existing.lastAt = event.createdAt;
        // 状态只由节点事件驱动：求助答复后同节点重跑（running）不得被
        // 审批事件（approved）盖掉——曾致当前步识别丢失（无呼吸灯）
        if (event.kind === "node") existing.status = event.status;
        if (event.memberName) existing.memberName = event.memberName;
        if (event.kind === "node" && event.errorCode) {
          existing.errorCode = event.errorCode;
          existing.errorDetail = event.errorDetail ?? null;
        }
        if (event.trace) existing.trace = event.trace;
        if (event.attempt) existing.attempt = event.attempt;
        if (event.kind === "approval" && event.output) existing.answer = event.output;
        else if (event.output) existing.output = event.output;
      }
    }
    return Array.from(byNode.values());
  }, [timeline]);

  const currentStepKey = useMemo(() => {
    if (summary?.pendingApproval) return summary.pendingApproval.nodeRef;
    const active = steps.find((step) => STEP_ACTIVE.has(step.status));
    return active?.key ?? null;
  }, [steps, summary?.pendingApproval]);

  const refresh = useCallback(async () => {
    await mutateSummary();
  }, [mutateSummary]);

  const handleAnswer = useCallback(
    async (decision: "approved" | "rejected", reason: string, attachmentIds: string[] = []) => {
      const approval = summary?.pendingApproval;
      if (!approval) return;
      setAnswering(decision);
      try {
        const resp = await orchestrationService.answerApproval(
          workspaceSlug,
          approval.id,
          decision,
          reason || undefined,
          attachmentIds.length ? attachmentIds : undefined
        );
        // C4：附件解析结果汇总回告（提交了附件才提示，避免无附件时噪音）
        const results = resp?.attachmentResults;
        if (results?.length) {
          const lines: string[] = [];
          const okCount = results.filter((r) => r.status === "ok").length;
          if (okCount > 0) lines.push(t("agent_teams_inbox_answer_result_ok", { count: okCount }));
          for (const r of results.filter((x) => x.status !== "ok")) {
            if (r.status === "scan_or_empty") lines.push(t("agent_teams_inbox_answer_result_scan", { name: r.name }));
            else if (r.status === "not_uploaded")
              lines.push(t("agent_teams_inbox_answer_result_not_uploaded", { name: r.name }));
            else lines.push(t("agent_teams_inbox_answer_result_unreadable", { name: r.name }));
          }
          const allOk = okCount === results.length;
          setToast({
            type: allOk ? TOAST_TYPE.SUCCESS : TOAST_TYPE.ALERT,
            title: allOk ? t("agent_teams_inbox_answer_result_done") : t("agent_teams_inbox_answer_result_partial"),
            message: lines.join("\n"),
          });
        }
        await refresh();
        // C9：作答后失效收件箱缓存（两入口作答态互通——徽标/列表即时收敛）
        mutate((key) => Array.isArray(key) && key[0] === "agent-teams");
      } catch {
        // Errors surface via the notifications inbox; the stream keeps its state.
      } finally {
        setAnswering("");
      }
    },
    [summary, refresh, workspaceSlug, t, mutate]
  );

  // 手动启动兜底（pendingStart 态）：同受控启动链
  const [starting, setStarting] = useState(false);
  const handleStart = useCallback(async () => {
    setStarting(true);
    try {
      await orchestrationService.startExecution(workspaceSlug, projectId, issueId);
      await refresh();
    } catch (error) {
      // 错误面纪律：按结构化 code 映射具体人话（契约测试已保证所有 user_visible
      // 码都有 agent_teams_error_{code} 键），不把后端英文机制文案透给用户，
      // 也不落到「稍后重试」式糊弄文案——真失败必须说清原因。
      const code = (error as { code?: string } | null)?.code;
      const messageKey = code ? `agent_teams_error_${code}` : undefined;
      setToast({
        type: TOAST_TYPE.ERROR,
        title: t("error"),
        message: messageKey ? t(messageKey) : String((error as Error)?.message ?? error),
      });
    } finally {
      setStarting(false);
    }
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- t 每渲染新引用，既往教训
  }, [refresh, workspaceSlug, projectId, issueId]);

  const handleCancel = useCallback(async () => {
    setCancelling(true);
    try {
      await orchestrationService.cancelWorkItemExecution(workspaceSlug, projectId, issueId);
      await refresh();
    } catch {
      // Cancel failures keep the stream state; status re-poll reconciles.
    } finally {
      setCancelling(false);
    }
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- t 每渲染新引用，既往教训
  }, [refresh, workspaceSlug, projectId, issueId]);

  // 重试=终态后重新受控启动（同工作项新执行，绑定校验链照走）
  const [retryConfirmOpen, setRetryConfirmOpen] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const [retryFromRestart, setRetryFromRestart] = useState(false);
  // 确认弹窗上下文：失败的节点名（直陈文案）+ 可续跑（有成功前置步骤才给
  // 「从头执行全部步骤」的差异选项——无成功节点时两个模式等价，不摆无效选择）
  const failedStep = steps.find((step) => step.status === "failed");
  const retryNodeName = failedStep?.name ?? null;
  const retryCanResume = steps.some((step) => step.status === "success");
  // 断点续跑（12-02 定案）：默认 resume（从失败处继续，沿用已完成步骤——地下
  // 管道界面零标注）；confirm 弹窗次要选项切 restart（从头执行全部步骤）
  const handleRetry = useCallback(
    async (mode: "resume" | "restart" = "resume") => {
      setRetryError(null);
      setRetrying(true);
      try {
        await orchestrationService.startExecution(workspaceSlug, projectId, issueId, mode);
        setRetryConfirmOpen(false);
        // 串行有界重拉：终态无轮询可恢复，必须逐次确认（并行无意义）
        for (let attempt = 0; attempt < 10; attempt += 1) {
          // oxlint-disable-next-line eslint(no-await-in-loop)
          await refresh();
          // oxlint-disable-next-line eslint(no-await-in-loop)
          const status = (await mutateSummary())?.businessStatus ?? "";
          if (status && !TERMINAL.has(status)) break;
          // oxlint-disable-next-line eslint(no-await-in-loop)
          await new Promise((resolve) => setTimeout(resolve, 1000));
        }
      } catch (error) {
        setRetryError((error as Error).message ?? String(error));
      } finally {
        setRetrying(false);
      }
    },
    [refresh, mutateSummary, workspaceSlug, projectId, issueId]
  );

  const toggleStepExpanded = useCallback((key: string) => {
    setExpandedSteps((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  return {
    // data
    summary,
    timeline,
    executions,
    steps,
    currentStepKey,
    pendingStart,
    loading,
    isActive,
    isTerminal,
    nowTick,
    // conclusion expand（结论行内联折叠状态）
    expandedSteps,
    toggleStepExpanded,
    // approval answering
    answering,
    textAnswer,
    setTextAnswer,
    answerAttachments,
    setAnswerAttachments,
    handleAnswer,
    // actions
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
  };
}
