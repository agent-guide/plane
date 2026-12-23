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
 * 数字员工、工具节点配了系统判断，却没有指定「系统判断不了时由谁来选」的那一步。
 * 人工确认节点固定由处理人选下一步，没有系统判断和失败兜底。
 */
export function findMissingFallbackPerson(nodes: DispatchStep[], edges: DispatchLine[]): DispatchStep | undefined {
  return nodes.find((node) => {
    if (node.type === HUMAN_STEP_TYPE) return false;
    const dispatch = edges.find((edge) => edge.source === node.id)?.data?.dispatch as WorkflowDispatch | undefined;
    return !!dispatch && !dispatch.approverUserIds?.length;
  });
}

/** 保存前规范化：人工节点只保存走向；系统判断字段只属于数字员工、工具节点。 */
export function dispatchForSave(
  dispatch: WorkflowDispatch | undefined,
  sourceType: string | undefined
): WorkflowDispatch | undefined {
  if (!dispatch || sourceType !== HUMAN_STEP_TYPE) return dispatch;
  return { mode: dispatch.mode };
}
