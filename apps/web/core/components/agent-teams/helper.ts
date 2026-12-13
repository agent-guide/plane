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

// 莫奈色板与取色函数已迁 avatar-identity.ts（纯模块，规则层单测约定）——
// 此处再导出保持既有消费方兼容（2026-12-12）。
export { TEAM_ACCENTS, teamHash, teamAccent, teamAccentDark, teamInk } from "./avatar-identity";

/** Member-scoped chat deep link: opens (or creates) that member's session. */
export const memberChatPath = (workspaceSlug: string, identityId: string, displayName: string) =>
  `${chatPath(workspaceSlug)}?member=${identityId}&name=${encodeURIComponent(displayName)}`;

/** Resolves the workspace slug from route params; for use inside components. */
export const useAgentTeamsLinks = () => {
  const { workspaceSlug } = useParams();
  return {
    agentTeamsPath: agentTeamsPath(workspaceSlug),
    agentTeamDetailPath: (teamId: string) => agentTeamDetailPath(workspaceSlug, teamId),
    approvalInboxPath: approvalInboxPath(workspaceSlug),
    chatPath: chatPath(workspaceSlug),
    memberChatPath: (identityId: string, displayName: string) => memberChatPath(workspaceSlug, identityId, displayName),
  };
};
