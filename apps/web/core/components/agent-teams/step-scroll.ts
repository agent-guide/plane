/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 步骤导航的滚动定位。锚点挂在消息容器的 data-node-key 上，不按消息类型分：
 * 数字员工气泡、人员气泡、待确认卡都有。此前只有数字员工气泡带 id 锚点，
 * 人工步骤（确认卡 / 已答气泡）点了不滚动（2026-12-28 用户实证）。
 * 同一节点多条消息时取最后一条（最新的一轮 / 最近的一次确认）。
 */
export function scrollToStep(nodeKey: string) {
  const key = CSS.escape(nodeKey);
  // 这一步有待确认卡时定位到卡：点「等待确认」要看的是待办，不是历史消息。
  const pending = document.querySelector(`[data-node-key="${key}"][data-pending-card]`);
  if (pending) {
    pending.scrollIntoView({ block: "nearest", behavior: "smooth" });
    return;
  }
  const matches = document.querySelectorAll(`[data-node-key="${key}"]`);
  const target = matches.length ? matches[matches.length - 1] : document.getElementById(`exec-node-${nodeKey}`);
  target?.scrollIntoView({ block: "nearest", behavior: "smooth" });
}
