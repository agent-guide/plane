/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 工作项状态变更的统一入口（状态专项设计 §10）：看板拖动与详情页选择都先在这里
 * 判断「这次改状态意味着什么」，再决定走原生编辑、交接确认，还是拦下并说明原因。
 *
 * 状态本身不决定启动哪个节点：只有明确的流程入口动作才会启动流程。确认后卡片
 * 不做乐观移动，等执行把真实状态写回后才刷新；等待有上限，超时或失败都必须
 * 让用户看见，不能静默留在原列。
 */
import { useCallback, useState } from "react";
import { useSWRConfig } from "swr";
// i18n
import { useTranslation } from "@plane/i18n";
import { TOAST_TYPE, setToast } from "@/plane-compat/toast";
import type { TIssue } from "@plane/types";
import { orchestrationService } from "@/services/agent-teams/orchestration.service";
import {
  isExecutionStateLockedError,
  isHandoffConfirmationRequiredError,
  isTransitionTargetRequiredError,
  isWorkItemStatusConflictError,
  notifyExecutionStateLocked,
  notifyHandoffConfirmationRequired,
  notifyTransitionTargetRequired,
} from "@/services/agent-teams/not-bound-guard";
import type { WorkItemHandoffRequest } from "@/core/components/agent-teams/work-item-handoff-modal";

const TERMINAL = new Set(["completed", "cancelled", "failed"]);
/** 流程入口从受理到首个节点开始写回状态，通常需要几秒到十几秒。 */
const FOLLOW_UP_ATTEMPTS = 12;
const FOLLOW_UP_INTERVAL_MS = 1500;

export type StateMoveResult = { kind: "confirm" } | { kind: "native" } | { kind: "blocked" | "failed" };

type Args = {
  workspaceSlug: string | undefined;
  getIssueById: (issueId: string) => TIssue | undefined;
  refreshIssue: (workspaceSlug: string, projectId: string, issueId: string) => Promise<unknown>;
  /** 流程把真实状态写回后，让卡片在当前布局里换到对应的位置（只同步本地列表，不再发请求）。 */
  reflectStateChange?: (issueId: string, stateId: string, previousStateId?: string) => void;
};

export function useWorkItemHandoff({ workspaceSlug, getIssueById, refreshIssue, reflectStateChange }: Args) {
  const { t } = useTranslation();
  const { mutate } = useSWRConfig();
  const [handoff, setHandoff] = useState<(WorkItemHandoffRequest & { previousStateId?: string }) | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const notify = useCallback(
    (type: (typeof TOAST_TYPE)[keyof typeof TOAST_TYPE], messageKey: string) => {
      setToast({
        type,
        title:
          type === TOAST_TYPE.SUCCESS
            ? t("agent_teams_handoff_confirmed_title")
            : type === TOAST_TYPE.ERROR
              ? t("common.error.label")
              : t("agent_teams_handoff_title"),
        message: t(messageKey),
      });
    },
    [t]
  );

  /**
   * 把「工作项要移动到 stateId」解析成明确结果。调用方拿到 native 才执行原有更新。
   */
  const resolveStateMove = useCallback(
    async (issue: TIssue, targetStateId: string, targetStateName?: string | null): Promise<StateMoveResult> => {
      if (!workspaceSlug || !issue.project_id) return { kind: "native" };

      // 流程托管的子卡：状态随所属步骤变化，说明原因并指向主工作项。
      if (issue.execution_managed_active === true) {
        setToast({ type: TOAST_TYPE.INFO, title: t("agent_teams_card_managed"), message: t("agent_teams_managed_locked") });
        return { kind: "blocked" };
      }

      // 执行中的卡片不在这里提前拦下：服务端会判断它能不能进入下游已开放的手工入口，
      // 不能时同样返回「被流程锁定」的结论（状态专项设计 §10）。

      let result;
      try {
        result = await orchestrationService.getWorkItemStatusActions(workspaceSlug, issue.project_id, issue.id);
      } catch (error) {
        // 没有编排域访问权限的成员（如访客）沿用原生编辑，服务端仍是最终校验者；
        // 其余失败必须可见，不能把一次失败的查询当成「没有流程动作」。
        const status = (error as { status?: number })?.status;
        if (status === 403 || status === 404) return { kind: "native" };
        notify(TOAST_TYPE.ERROR, "agent_teams_handoff_check_failed");
        return { kind: "failed" };
      }

      if (result.executionId) {
        // 执行中（状态专项设计 §10）：只能进入下游已开放的手工入口——确认后停止当前流程并从那里继续。
        const forward = result.actions.filter(
          (item) => item.kind === "handoff" && item.targetStateId === targetStateId
        );
        if (forward.length > 0) {
          const [action] = forward;
          setHandoff({
            issueId: issue.id,
            projectId: issue.project_id,
            actionId: action.id,
            stepName: action.stepName ?? "",
            agentName: action.agentName,
            targetStateName: targetStateName ?? null,
            previousStateId: issue.state_id ?? undefined,
            active: true,
          });
          return { kind: "confirm" };
        }
        if (result.actions.some((item) => item.kind === "approval"))
          notify(TOAST_TYPE.INFO, "agent_teams_handoff_approval_required");
        else notifyExecutionStateLocked();
        return { kind: "blocked" };
      }

      const actions = result.actions.filter(
        (item) => item.kind === "start_execution" && item.targetStateId === targetStateId
      );
      const [action] = actions;
      if (!action) return { kind: "native" };

      setHandoff({
        issueId: issue.id,
        projectId: issue.project_id,
        actionId: action.id,
        stepName: action.stepName ?? "",
        agentName: action.agentName,
        targetStateName: targetStateName ?? null,
        resumesIncompleteRun: action.resumesIncompleteRun === true,
        previousStateId: issue.state_id ?? undefined,
        // 同一个状态对应多个步骤：弹层里让用户选，不按状态去猜。
        choices:
          actions.length > 1
            ? actions.map((item) => ({
                actionId: item.id,
                stepName: item.stepName ?? "",
                agentName: item.agentName,
              }))
            : undefined,
      });
      return { kind: "confirm" };
    },
    [notify, workspaceSlug]
  );

  const confirmHandoff = useCallback(
    async (actionId?: string, reason?: string) => {
      if (!handoff || !workspaceSlug) return;
    setSubmitting(true);
    try {
      const requestKey = `handoff-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
      await orchestrationService.executeWorkItemStatusAction(
        workspaceSlug,
        handoff.projectId,
        handoff.issueId,
        actionId ?? handoff.actionId,
        requestKey,
        // 预期版本：用户是在卡片还处于原状态时确认的；期间被别人移动则什么都不发生。
        handoff.previousStateId,
        reason
      );
      setHandoff(null);
      // 详情页的执行面板按运行时数据轮询：交接启动了新的一轮，先让它立刻读到，再交给它自己的轮询。
      void mutate(["orchestration", "work-item-runtime", handoff.projectId, handoff.issueId]);

      let outcome: string | undefined;
      // 上一轮读到的状态：用来发现变化，并要求新状态连续两轮不变后才算落定。
      let lastStateId = handoff.previousStateId;
      let settled = false;
      // Sequential polling by design: spaced reads of one card's real state.
      // oxlint-disable-next-line eslint(no-await-in-loop)
      for (let attempt = 0; attempt < FOLLOW_UP_ATTEMPTS && !settled; attempt += 1) {
        // 单次刷新失败不改变结论，继续等到上限。轮询必须串行：每一轮都要读上一轮之后的真实状态。
        // oxlint-disable-next-line eslint(no-await-in-loop)
        await new Promise((resolve) => setTimeout(resolve, FOLLOW_UP_INTERVAL_MS));
        // oxlint-disable-next-line eslint(no-await-in-loop)
        await refreshIssue(workspaceSlug, handoff.projectId, handoff.issueId).catch(() => undefined);
        const currentStateId = getIssueById(handoff.issueId)?.state_id;
        // 流程可能先经过中间状态：每变化一次就同步一次位置，卡片一路跟着走。
        if (currentStateId && currentStateId !== lastStateId) {
          reflectStateChange?.(handoff.issueId, currentStateId, lastStateId);
          settled = lastStateId !== handoff.previousStateId;
          lastStateId = currentStateId;
        } else if (currentStateId && currentStateId !== handoff.previousStateId) {
          settled = true;
        }
        if (settled) {
          notify(TOAST_TYPE.SUCCESS, "agent_teams_handoff_confirmed_message");
          return;
        }
        try {
          // oxlint-disable-next-line eslint(no-await-in-loop)
          const runtime = await orchestrationService.getWorkItemRuntime(
            workspaceSlug,
            handoff.projectId,
            handoff.issueId
          );
          if (runtime && TERMINAL.has(runtime.businessStatus)) outcome = runtime.businessStatus;
        } catch {
          /* 轮询瞬时失败，下一轮再读 */
        }
      }
      if (outcome) notify(TOAST_TYPE.ERROR, "agent_teams_handoff_execution_failed");
      else notify(TOAST_TYPE.INFO, "agent_teams_handoff_accepted");
    } catch (error) {
      if (isExecutionStateLockedError(error)) notifyExecutionStateLocked();
      else if (isHandoffConfirmationRequiredError(error)) notifyHandoffConfirmationRequired();
      else if (isTransitionTargetRequiredError(error)) notifyTransitionTargetRequired();
      else if (isWorkItemStatusConflictError(error)) {
        setToast({ type: TOAST_TYPE.WARNING, title: t("agent_teams_handoff_title"), message: t("agent_teams_error_work_item_status_conflict") });
        refreshIssue(workspaceSlug, handoff.projectId, handoff.issueId).catch(() => undefined);
      } else notify(TOAST_TYPE.ERROR, "agent_teams_handoff_failed_message");
    } finally {
      setSubmitting(false);
    }
  }, [getIssueById, handoff, mutate, notify, reflectStateChange, refreshIssue, t, workspaceSlug]);

  const closeHandoff = useCallback(() => {
    if (!submitting) setHandoff(null);
  }, [submitting]);

  return { handoff, submitting, resolveStateMove, confirmHandoff, closeHandoff };
}
