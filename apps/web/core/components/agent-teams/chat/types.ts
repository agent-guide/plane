/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 数字员工会话（P2 一期）——共享类型。仅类型与纯函数，无副作用。
 */
import type { AgentMessage } from "@/services/agent-teams/agent-chat.service";
import type { ChatMessage, ChatSession } from "@/services/agent-teams/chat.service";

export type { AgentMessage, ChatMessage, ChatSession };

/** 流式中的员工回复（首字前的等待态 / 增量 / 阶段进度 / 错误）。 */
export type StreamingAssistant = {
  id: string;
  text: string;
  sourceCount: number;
  /** 协议 v2 进度透传：当前阶段（单行「正在…」），done 后清空 */
  stage?: { phase: "tool" | "plan"; label: string; out?: string } | null;
  error?: StreamError;
};

/** D1 归一化错误（checkpoint=T1 预算检查点三选）。 */
export type StreamError = {
  code: string;
  detail?: string;
  checkpoint?: boolean;
  options?: string[];
};

/** 深链参数（成员行「发起对话」携带）。 */
export type ChatDeepLink = {
  /** 名册成员 id（建会话/匹配已有会话） */
  member?: string;
  /** agent 定义 id（旧式深链按此匹配） */
  expert?: string;
  /** 团队 id（二级上下文） */
  team?: string;
  /** 成员显示名（新建会话标题） */
  name?: string;
};

/** 第一竖栏聚合形态：按数字员工（agentMemberId）聚合的会话组。 */
export type AgentChatGroup = {
  agentMemberId: string;
  expertId: string;
  /** 展示名：名册 displayName 优先，回退会话标题/定义名 */
  name: string;
  member?: ChatSession["member"];
  sessions: ChatSession[];
  unread: number;
  /** 组内最近消息时间（降序排序键） */
  lastMessageAt: string | null;
  /** 最近会话的预览/错误（列表副行，与最近活跃实例同源） */
  latestSession: ChatSession | null;
};

/** 会话按数字员工聚合（第一竖栏数据源，§7.2）。
 * 分组键 = expertId（agent 定义）：同一员工加进多个团队会有多个名册
 * 成员 id，通讯录按「人」归并，不按名册实例——否则同一员工在列表里
 * 出现 N 行（12-13 实测）。agentMemberId 取最近活跃会话的实例（建新
 * 会话时以其团队为落点）。 */
export function groupSessionsByAgent(sessions: ChatSession[]): AgentChatGroup[] {
  const groups = new Map<string, AgentChatGroup>();
  for (const session of sessions) {
    const key = session.expertId;
    const g = groups.get(key) ?? {
      agentMemberId: session.agentMemberId,
      expertId: session.expertId,
      name: session.member?.displayName ?? session.expertName ?? session.title,
      member: session.member,
      sessions: [],
      unread: 0,
      lastMessageAt: null,
      latestSession: null,
    };
    if (!g.member && session.member) g.member = session.member;
    g.sessions.push(session);
    if (session.unread) g.unread += 1;
    if ((session.lastMessageAt ?? "") > (g.lastMessageAt ?? "")) {
      g.lastMessageAt = session.lastMessageAt;
      // 最近活跃实例：跨团队同员工时，「新会话」落在最近用的团队里
      g.agentMemberId = session.agentMemberId;
    }
    if ((session.lastMessageAt ?? "") > (g.latestSession?.lastMessageAt ?? "")) g.latestSession = session;
    groups.set(key, g);
  }
  // 最近活跃优先（lastMessageAt 降序；无消息的组排最后，保持稳定序）
  return [...groups.values()].toSorted((a, b) => (b.lastMessageAt ?? "").localeCompare(a.lastMessageAt ?? ""));
}

/**
 * 三竖栏选中态机（纯函数，可单测；替代两级导航的 deriveActiveSession）：
 * 由聚合组 + 深链 + 当前选中推导「选中 agent 与会话」。
 *
 * 不变量：
 * - 深链（member/expert）→ 命中该 agent 组：组内有会话选首个，无会话
 *   且带 team → 产出建会话意图；无 team → 维持原选中
 * - 深链 team → 选中「在该团队有会话」的 agent 组（取其首个会话）
 * - 无深链 → 维持当前选中（若仍存在），否则不选中
 */
export function deriveAgentSelection(
  groups: AgentChatGroup[],
  link: ChatDeepLink,
  currentActiveId: string
): {
  agentMemberId: string | null;
  sessionId: string;
  sessionToCreate?: { teamId: string; agentMemberId: string; title?: string };
} {
  if (link.member || link.expert) {
    const group = groups.find((g) => (link.member ? g.agentMemberId === link.member : g.expertId === link.expert));
    if (group) {
      const target = link.team
        ? (group.sessions.find((s) => s.teamId === link.team) ?? group.sessions[0])
        : group.sessions[0];
      return { agentMemberId: group.agentMemberId, sessionId: target.id };
    }
    if (link.member && link.team) {
      return {
        agentMemberId: null,
        sessionId: "",
        sessionToCreate: { teamId: link.team, agentMemberId: link.member, title: link.name },
      };
    }
    return { agentMemberId: null, sessionId: currentActiveId };
  }
  if (link.team) {
    const group = groups.find((g) => g.sessions.some((s) => s.teamId === link.team));
    if (group) {
      const target = group.sessions.find((s) => s.teamId === link.team) ?? group.sessions[0];
      return { agentMemberId: group.agentMemberId, sessionId: target.id };
    }
    return { agentMemberId: null, sessionId: currentActiveId };
  }
  // 无深链：当前选中仍存在则维持
  for (const g of groups) {
    const hit = g.sessions.find((s) => s.id === currentActiveId);
    if (hit) return { agentMemberId: g.agentMemberId, sessionId: hit.id };
  }
  return { agentMemberId: null, sessionId: "" };
}
