/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 历史/本地消息对账（纯函数，可单测）——2026-12-01 竞态修复的规则层。
 *
 * 背景：ConversationPane 挂载时拉历史的响应可能晚于用户的第一条发送
 * （慢网络），旧快照若整表覆盖会抹掉乐观消息与刚定稿的回复。
 *
 * 对账规则（优先级从高到低）：
 * 1. **身份替换**：服务端条目带 clientMessageId 且本地存在同键乐观条目 →
 *    用服务端条目原位替换（拿到真实 id 与服务端权威字段）；
 * 2. **已知跳过**：服务端条目 id 已在本地 → 跳过（历史与 done 定稿重叠）；
 * 3. **前插**：早于本地最早一条（服务端时间戳彼此一致，比较安全）→ 按序前插；
 * 4. **追加**：其余未知条目（快照比本地新，如 done 帧丢失后历史补全）→ 尾部追加。
 *
 * 不变量：本地条目永不被移除（乐观/定稿消息只会被身份替换增强，不会消失）。
 */
import type { ChatMessage } from "./types";

export const mergeHistory = (local: ChatMessage[], server: ChatMessage[]): ChatMessage[] => {
  if (local.length === 0) return server;

  // 客户端/服务端时钟可能偏移：比较仅在「服务端条目之间」使用（见规则 3 注释），
  // 本地最早一条的边界取本地值，晚于它的服务端未知条目走追加而非丢弃。
  const localIds = new Set(local.map((m) => m.id));
  const localByClientId = new Map<string, number>();
  local.forEach((m, i) => {
    if (m.clientMessageId) localByClientId.set(m.clientMessageId, i);
  });

  // 第一遍：身份替换（原位，保持顺序）
  let merged = local.map((m) => m);
  let touched = false;
  for (const sm of server) {
    const idx = sm.clientMessageId ? localByClientId.get(sm.clientMessageId) : undefined;
    if (idx !== undefined) {
      merged[idx] = sm;
      touched = true;
    }
  }
  if (!touched && server.every((sm) => localIds.has(sm.id))) return local; // 全已知：零改动

  const earliestLocalAt = Math.min(
    ...merged.map((m) => (m.clientMessageId ? -Infinity : Date.parse(m.createdAt) || Infinity))
  );

  // 第二遍：未知条目分流（前插 / 追加）
  const prepend: ChatMessage[] = [];
  const append: ChatMessage[] = [];
  const finalIds = new Set(merged.map((m) => m.id));
  const finalClientIds = new Set(merged.map((m) => m.clientMessageId).filter(Boolean));
  for (const sm of server) {
    if (finalIds.has(sm.id)) continue;
    if (sm.clientMessageId && finalClientIds.has(sm.clientMessageId)) continue;
    const at = Date.parse(sm.createdAt) || 0;
    // 乐观条目（clientMessageId）不参与时间比较——它们的 createdAt 是客户端
    // 时钟，与服务端不可比；只认身份替换，防止时钟偏移误判。
    if (earliestLocalAt !== -Infinity && at < earliestLocalAt) prepend.push(sm);
    else append.push(sm);
  }

  if (!prepend.length && !append.length && !touched) return local;
  prepend.sort((a, b) => (Date.parse(a.createdAt) || 0) - (Date.parse(b.createdAt) || 0));
  return [...prepend, ...merged, ...append];
};
