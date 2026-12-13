/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — internal route builders.
 * The fork has no central links module, and the next/link compat shim does
 * not resolve relative hrefs against the current route — always build
 * absolute paths from the workspace slug.
 */

import { useParams } from "next/navigation";

export const agentTeamsPath = (workspaceSlug: string) => `/${workspaceSlug}/agent-teams`;

export const agentTeamDetailPath = (workspaceSlug: string, teamId: string) =>
  `${agentTeamsPath(workspaceSlug)}/${teamId}`;

// 审批主入口=原生通知页「等待审批」标签（孤儿收件箱页已退役，2026-10-29）
export const approvalInboxPath = (workspaceSlug: string) => `/${workspaceSlug}/notifications`;

export const chatPath = (workspaceSlug: string) => `${agentTeamsPath(workspaceSlug)}/chat`;

/**
 * 会话页选中态的唯一通道：URL `?session=<会话 id>`。
 * 两处列表栏都是指向它的链接列表——刷新、前进后退、分享链接都能还原到
 * 同一个会话，栏与栏之间不需要互相通知。
 */
export const conversationPath = (workspaceSlug: string, conversationId: string) =>
  `${chatPath(workspaceSlug)}?session=${encodeURIComponent(conversationId)}`;

/**
 * 「发起对话」深链（成员简介页）：打开该团队名册成员的既有会话，没有则
 * 新建。这是意图型链接而非选中态——会话页解析成具体会话后即把地址改写为
 * `?session=`（见会话页），不留在这份契约里。
 */
export const memberChatPath = (workspaceSlug: string, teamId: string, memberId: string) =>
  `${chatPath(workspaceSlug)}?team=${encodeURIComponent(teamId)}&member=${encodeURIComponent(memberId)}`;

/** 是否会话页路由。兼容层会给路径补尾斜杠，比较前先归一化。 */
export const isChatPath = (pathname: string | null | undefined, workspaceSlug: string) =>
  (pathname ?? "").replace(/\/+$/, "") === chatPath(workspaceSlug);

// 莫奈色板与取色函数已迁 avatar-identity.ts（纯模块，规则层单测约定）——
// 此处再导出保持既有消费方兼容（2026-12-12）。
export { TEAM_ACCENTS, teamHash, teamAccent, teamAccentDark, teamInk } from "./avatar-identity";

/** Resolves the workspace slug from route params; for use inside components. */
export const useAgentTeamsLinks = () => {
  const { workspaceSlug } = useParams();
  return {
    agentTeamsPath: agentTeamsPath(workspaceSlug),
    agentTeamDetailPath: (teamId: string) => agentTeamDetailPath(workspaceSlug, teamId),
    approvalInboxPath: approvalInboxPath(workspaceSlug),
    chatPath: chatPath(workspaceSlug),
    conversationPath: (conversationId: string) => conversationPath(workspaceSlug, conversationId),
    memberChatPath: (teamId: string, memberId: string) => memberChatPath(workspaceSlug, teamId, memberId),
  };
};
