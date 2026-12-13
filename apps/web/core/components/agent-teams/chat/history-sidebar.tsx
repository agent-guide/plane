/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 聊天历史侧栏（12-13 会话页重构）：主侧栏在会话路由下直接呈现第一竖栏
 * 内容——按数字员工聚合的通讯录（头像 + 名 + 未读徽标 + 最近预览）。
 * 选中态经 ?agent={expertId} URL 参数与聊天页共享；点击即导航，无跨树
 * 状态共享（侧栏与会话页各自拉数据，接口幂等轻量）。
 */
"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useLocation } from "react-router";
import { useTranslation } from "@plane/i18n";

import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { displayErrorDetail, type AgentErrorCode } from "@/services/agent-teams/orchestration.service";
import chatService from "@/services/agent-teams/chat.service";
import { groupSessionsByAgent, type AgentChatGroup } from "./types";

export function ChatHistorySidebar({ workspaceSlug }: { workspaceSlug: string }) {
  const { t } = useTranslation();
  const location = useLocation();
  const activeAgent = new URLSearchParams(location.search).get("agent") ?? "";
  const [groups, setGroups] = useState<AgentChatGroup[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    chatService
      .listSessions(workspaceSlug)
      .then((list) => {
        if (alive) setGroups(groupSessionsByAgent(list));
        return null;
      })
      .catch(() => {
        /* 侧栏静默降级：拉不到保持空态 */
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    // pane 内发消息/已读 → 页面派发同步事件 → 重拉（预览/未读不陈旧）
    const onSessionsUpdated = () => {
      chatService
        .listSessions(workspaceSlug)
        .then((list) => {
          if (alive) setGroups(groupSessionsByAgent(list));
          return null;
        })
        .catch(() => undefined);
    };
    window.addEventListener("agent-chat-sessions-updated", onSessionsUpdated);
    return () => {
      alive = false;
      window.removeEventListener("agent-chat-sessions-updated", onSessionsUpdated);
    };
  }, [workspaceSlug, location.search]);

  return (
    <div className="flex flex-col">
      {/* 栏标题由 SidebarWrapper 承载（工作区侧栏统一惯例），内部不再重复 */}
      {loading && groups.length === 0 ? (
        <div className="flex flex-col gap-3 px-3 py-3" aria-hidden>
          {["sk-0", "sk-1", "sk-2"].map((key) => (
            <div key={key} className="flex items-center gap-2.5">
              <div className="size-7 shrink-0 animate-pulse rounded-lg bg-layer-2" />
              <div className="h-3 w-2/3 animate-pulse rounded bg-layer-2" />
            </div>
          ))}
        </div>
      ) : groups.length === 0 ? (
        <div className="px-4 py-8 text-caption-sm-regular text-tertiary">{t("agent_teams_chat_empty_history")}</div>
      ) : (
        groups.map((g) => {
          const selected = g.expertId === activeAgent;
          const href = `/${workspaceSlug}/agent-teams/chat?agent=${encodeURIComponent(g.expertId)}`;
          return (
            <Link
              key={g.expertId}
              href={href}
              aria-current={selected ? "true" : undefined}
              className={`flex w-full items-center gap-2.5 px-3 py-2.5 text-left transition-colors ${
                selected ? "bg-layer-2" : "hover:bg-layer-1"
              }`}
            >
              <MemberAvatar member={{ kind: "agent", role: "", displayName: g.name }} />
              <span className="flex min-w-0 flex-grow flex-col gap-0.5">
                <span className="flex w-full items-center gap-1.5">
                  <span className="truncate text-body-xs-medium text-primary">{g.name}</span>
                  {g.unread > 0 && (
                    <span className="text-on-current ml-auto flex size-4 shrink-0 items-center justify-center rounded-full bg-danger-primary text-[10px] font-medium">
                      {g.unread}
                    </span>
                  )}
                </span>
                <span className="truncate text-caption-sm-regular text-tertiary">
                  {g.latestSession?.lastMessageError
                    ? displayErrorDetail(
                        g.latestSession.lastMessageError.code as AgentErrorCode,
                        g.latestSession.lastMessageError.detail
                      ) || t("agent_teams_chat_title")
                    : g.latestSession?.lastMessagePreview || g.latestSession?.teamName || ""}
                </span>
              </span>
            </Link>
          );
        })
      )}
    </div>
  );
}
