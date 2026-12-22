/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 「下一步怎么走」的纯逻辑（不依赖 React，供画布保存校验与单元测试共用）。
 */
import type { WorkflowDispatch } from "@/services/agent-teams/workflow.service";

export type DispatchStep = { id: string; type?: string; data: { name?: string } };
export type DispatchLine = { source: string; data?: Record<string, unknown> | null };

export const HUMAN_STEP_TYPE = "human_confirm";

/**
 * 配了走向、却不属于人工确认节点、又没有指定「系统判断不了时由谁来选」的那一步。
 *
 * 数字员工、工具节点没有审批人可以沿用，必须单独指定；人工确认节点不选即同审批人
 * （未指定审批人时由团队真人成员处理），所以不会在这里被找出。
 */
export function findMissingFallbackPerson(nodes: DispatchStep[], edges: DispatchLine[]): DispatchStep | undefined {
  return nodes.find((node) => {
    if (node.type === HUMAN_STEP_TYPE) return false;
    const dispatch = edges.find((edge) => edge.source === node.id)?.data?.dispatch as WorkflowDispatch | undefined;
    return !!dispatch && !dispatch.approverUserIds?.length;
  });
}

/** 保存前的规范化：「由审批人选下一步」只对人工确认节点有意义，其他节点不带走。 */
export function dispatchForSave(
  dispatch: WorkflowDispatch | undefined,
  sourceType: string | undefined
): WorkflowDispatch | undefined {
  if (!dispatch?.byHuman || sourceType === HUMAN_STEP_TYPE) return dispatch;
  const next: WorkflowDispatch = { ...dispatch };
  delete next.byHuman;
  return next;
}
