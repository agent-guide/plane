/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 三竖栏列表的规则层（纯函数，无 React/SWR 依赖，vitest 单测覆盖——仓库
 * 约定见 vitest.config.ts）：
 * - 通讯录聚合：会话按数字员工（agent 定义）归并，最近活跃在前；
 * - 列表副行文案：与气泡同一套错误文案规则；
 * - 「发起对话」落点：简介页深链解析到该（团队, 名册成员）的既有会话。
 * 设计：docs/v2/design/agent-teams-ui-redesign-2026-12-12.md §7.2。
 */
import type { AgentConversation } from "@/services/agent-teams/agent-chat.service";

/** 最近活跃时刻。尚无消息的新会话回退创建时间——否则刚点「新会话」的
 * 员工会因为 lastMessageAt 为空而沉到通讯录底部。 */
const recencyOf = (conversation: AgentConversation): string => conversation.lastMessageAt ?? conversation.createdAt;

/** 会话按最近活跃降序（ISO 字符串同格式，字典序即时序）。 */
export const sortByRecency = (conversations: AgentConversation[]): AgentConversation[] =>
  conversations.toSorted((a, b) => recencyOf(b).localeCompare(recencyOf(a)));

/** 通讯录的一行：一位数字员工及其全部会话。 */
export type AgentChatGroup = {
  /** 分组键：agent 定义 id。同一员工加进多个团队会有多个名册成员 id，
   * 通讯录按「人」归并，不按名册实例——否则同一员工在列表里出现 N 行。 */
  agentDefinitionId: string;
  /** 展示名：名册 displayName → 定义名 → 角色 */
  name: string;
  member: AgentConversation["member"];
  /** 该员工的会话，最近活跃在前 */
  conversations: AgentConversation[];
  /** 有未读消息的会话数 */
  unread: number;
};

export function groupConversationsByAgent(conversations: AgentConversation[]): AgentChatGroup[] {
  const groups = new Map<string, AgentChatGroup>();
  for (const conversation of sortByRecency(conversations)) {
    const key = conversation.agentDefinitionId;
    const group = groups.get(key) ?? {
      agentDefinitionId: key,
      name: conversation.member?.displayName || conversation.agentName || conversation.agentRole,
      member: conversation.member,
      conversations: [],
      unread: 0,
    };
    group.conversations.push(conversation);
    if (conversation.unread) group.unread += 1;
    groups.set(key, group);
  }
  // Map 保持首次插入序：各组以其最近会话插入，遍历序即「最近活跃降序」
  return [...groups.values()];
}

export type ConversationTextOptions = {
  /** 与气泡同源的错误文案（chatErrorText）；列表不另造第二套摘要规则 */
  errorText: (code: string, detail: string | null | undefined) => string;
  /** 尚无用户消息的会话：标题（「新会话」）与副行（引导发第一条消息） */
  emptyTitleText: string;
  emptyPreviewText: string;
};

/** 会话行标题：首条用户消息的截断；标题为空（尚无用户消息）显示「新会话」。
 * 员工名不进会话行——它已由第二竖栏头部承载。 */
export function conversationTitle(
  conversation: AgentConversation,
  { emptyTitleText }: Pick<ConversationTextOptions, "emptyTitleText">
): string {
  return conversation.title || emptyTitleText;
}

/** 列表副行：失败轮次 → 人话错误；否则最后一条消息预览；空会话 → 引导。 */
export function conversationPreview(
  conversation: AgentConversation,
  { errorText, emptyPreviewText }: ConversationTextOptions
): string {
  if (conversation.lastMessageError) {
    return errorText(conversation.lastMessageError.code, conversation.lastMessageError.detail);
  }
  return conversation.lastMessagePreview || emptyPreviewText;
}

/** 「发起对话」深链的意图：在哪个团队、找哪位名册成员。 */
export type ChatStartIntent = {
  teamId: string;
  memberId: string;
};

/**
 * 「发起对话」的落点：该（团队, 名册成员）已有会话 → 最近一个（不在既有
 * 会话之外再堆空会话）；没有 → undefined，由调用方新建。
 * 按团队内的名册成员匹配，不按定义——同员工在其他团队的会话不是这一次
 * 「向本团队的 TA 发起」的落点。
 */
export function findConversationForMember(
  conversations: AgentConversation[],
  intent: ChatStartIntent
): AgentConversation | undefined {
  return sortByRecency(
    conversations.filter(
      (conversation) => conversation.teamId === intent.teamId && conversation.agentMemberId === intent.memberId
    )
  )[0];
}
