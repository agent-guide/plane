/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * Agent Teams extension — 未绑定项目创建工作项守卫（编排域闸门前端配套）。
 * 后端 409 PROJECT_NOT_BOUND 在各创建路径（弹窗/看板内联/列表 quick-add/
 * 日历/甘特）的统一识别与本地化提示；文案复用既有 unbound 键。
 */
import { translate } from "@plane/i18n";
import { TOAST_TYPE, setToast } from "@/plane-compat/toast";

export function isProjectNotBoundError(error: unknown): boolean {
  const err = error as { response?: { data?: { code?: string } }; message?: string };
  return err?.response?.data?.code === "PROJECT_NOT_BOUND" || String(err?.message ?? "").includes("PROJECT_NOT_BOUND");
}

/** 注册表码是唯一判据（不解析消息文本）。issueService.patchIssue 抛的已是
 * response.data 形态，这里同时兼容 axios 原始形态。 */
function hasErrorCode(error: unknown, code: string): boolean {
  const err = error as { response?: { data?: { code?: string } }; code?: string };
  return err?.response?.data?.code === code || err?.code === code;
}

/** 状态锁（#11）：执行期间的卡改状态被 409 拒。 */
export function isExecutionStateLockedError(error: unknown): boolean {
  return hasErrorCode(error, "execution_state_locked");
}

/** 流程入口（状态专项设计 §10）：普通改状态落到「会启动流程步骤」的状态被 409 拒。
 * 没有接入交接确认的入口（列表内联、命令面板等）靠它把拒绝解释清楚。 */
export function isHandoffConfirmationRequiredError(error: unknown): boolean {
  return hasErrorCode(error, "handoff_confirmation_required");
}

/** 目标不唯一提示：同一个状态对应多个可启动的步骤，请到工作项里选择。 */
export function notifyTransitionTargetRequired(): void {
  setToast({
    type: TOAST_TYPE.INFO,
    title: translate("agent_teams_handoff_title"),
    message: translate("agent_teams_error_transition_target_required"),
  });
}

/** 状态锁提示（看板拖拽回弹/列表改状态被拒时的统一解释）。 */
export function notifyExecutionStateLocked(): void {
  setToast({
    type: TOAST_TYPE.INFO,
    title: translate("agent_teams_state_locked_title"),
    message: translate("agent_teams_state_locked_message"),
  });
}

export function isTransitionTargetRequiredError(error: unknown): boolean {
  return hasErrorCode(error, "transition_target_required");
}

export function isWorkItemStatusConflictError(error: unknown): boolean {
  return hasErrorCode(error, "work_item_status_conflict");
}

export function notifyHandoffConfirmationRequired(): void {
  setToast({
    type: TOAST_TYPE.INFO,
    title: translate("agent_teams_handoff_title"),
    message: translate("agent_teams_error_handoff_confirmation_required"),
  });
}

/** 未绑定提示（i18next 全局实例——store/非组件上下文可用）。 */
export function notifyProjectNotBound(): void {
  setToast({
    type: TOAST_TYPE.ERROR,
    title: translate("agent_teams_project_unbound_title"),
    message: translate("agent_teams_wf_bind_semantics"),
  });
}
