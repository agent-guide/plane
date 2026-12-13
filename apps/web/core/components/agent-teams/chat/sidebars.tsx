/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 会话页侧栏（redesign 12-13 终态）：第一竖栏（聊天历史/通讯录）已上提
 * 至主侧栏（ChatHistorySidebar）；本文件保留第二竖栏——选中员工的会话
 * 列表：顶部员工身份（头像+名+在岗状态点）+「新会话」；行 = 墨色反转
 * 强选中态 + 未读点 + tabular-nums 时间戳。flat + 发丝线，无阴影，
 * 加载用骨架屏（非转圈）。
 */
import { useTranslation } from "@plane/i18n";
import { Plus } from "lucide-react";
import { calculateTimeAgo } from "@plane/utils";

import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { displayErrorDetail, type AgentErrorCode } from "@/services/agent-teams/orchestration.service";
import type { AgentChatGroup } from "./types";
import type { ChatSession } from "./types";

/** 骨架行（§7.2 关键状态：加载用骨架屏，非转圈）。 */
function SkeletonRows({ rows, width = "w-3/4" }: { rows: number; width?: string }) {
  return (
    <div className="flex flex-col gap-3 px-3 py-3" aria-hidden>
      {Array.from({ length: rows }, (_, i) => `skeleton-${i}`).map((key, i) => (
        <div key={key} className="flex items-center gap-2.5">
          <div className="size-7 shrink-0 animate-pulse rounded-lg bg-layer-2" />
          <div className="flex min-w-0 flex-1 flex-col gap-1.5">
            <div className={`h-3 animate-pulse rounded bg-layer-2 ${i % 2 ? width : "w-1/2"}`} />
            <div className="h-2.5 w-2/3 animate-pulse rounded bg-layer-1" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function ConversationSidebar({
  group,
  activeId,
  loading,
  onSelect,
  onNewSession,
}: {
  /** 选中 agent 的聚合组（含其全部会话）；null = 未选中员工 */
  group: AgentChatGroup | null;
  activeId: string;
  loading: boolean;
  onSelect: (sessionId: string) => void;
  onNewSession: () => void;
}) {
  const { t } = useTranslation();
  const enabled = group?.member?.enabled !== false;
  return (
    <aside className="w-64 shrink-0 overflow-y-auto border-r border-subtle">
      {/* 员工身份头：头像 + 名 + 在岗状态点（§7.2 第二竖栏头部） */}
      {group ? (
        <div className="flex items-center gap-2.5 border-b border-subtle px-3 py-3">
          <span className="relative shrink-0">
            <MemberAvatar member={{ kind: "agent", role: group.member?.role ?? "", displayName: group.name }} />
            <span
              className={`border-canvas absolute -right-0.5 -bottom-0.5 size-2.5 rounded-full border-2 ${
                enabled ? "bg-sage-500" : "bg-layer-3"
              }`}
              aria-hidden
            />
          </span>
          <div className="min-w-0 flex-1">
            <div className="truncate text-body-sm-medium text-primary">{group.name}</div>
            <div className="text-caption-sm-regular text-tertiary">
              {enabled ? t("agent_teams_member_status_active") : t("agent_teams_member_status_inactive")}
            </div>
          </div>
          <button
            type="button"
            onClick={onNewSession}
            className="grid size-7 shrink-0 place-items-center rounded-md text-secondary transition-colors hover:bg-layer-1 hover:text-primary"
            title={t("agent_teams_chat_new_session")}
          >
            <Plus className="size-4" aria-hidden />
          </button>
        </div>
      ) : null}

      {loading && !group ? (
        <SkeletonRows rows={4} />
      ) : !group ? (
        <div className="px-3 py-8 text-center text-caption-sm-regular text-tertiary">
          {t("agent_teams_chat_pick_agent")}
        </div>
      ) : group.sessions.length === 0 ? (
        <div className="px-3 py-8 text-center text-caption-sm-regular text-tertiary">{t("agent_teams_chat_empty")}</div>
      ) : (
        <div className="flex flex-col">
          {group.sessions.map((session: ChatSession) => {
            const selected = session.id === activeId;
            return (
              <button
                key={session.id}
                type="button"
                onClick={() => onSelect(session.id)}
                className={`flex w-full flex-col gap-1 px-3 py-2.5 text-left transition-colors ${
                  // 强选中态墨色反转（§7.2 严格按陈磊原话）
                  selected ? "bg-[var(--text-primary)] text-[var(--bg-canvas)]" : "hover:bg-layer-1"
                }`}
              >
                <span className="flex w-full items-center gap-1.5">
                  <span className={`truncate text-body-xs-medium ${selected ? "" : "text-primary"}`}>
                    {session.title}
                  </span>
                  {session.unread && (
                    <span
                      className={`ml-auto size-2 shrink-0 rounded-full ${selected ? "bg-[var(--bg-canvas)]" : "bg-danger-primary"}`}
                      aria-label="unread"
                    />
                  )}
                  <span
                    className={`text-[11px] tabular-nums ${selected ? "opacity-70" : "text-tertiary"} ${
                      session.unread ? "" : "ml-auto"
                    }`}
                  >
                    {session.lastMessageAt ? calculateTimeAgo(session.lastMessageAt) : ""}
                  </span>
                </span>
                <span className={`truncate text-caption-sm-regular ${selected ? "opacity-80" : "text-tertiary"}`}>
                  {session.lastMessageError
                    ? displayErrorDetail(
                        session.lastMessageError.code as AgentErrorCode,
                        session.lastMessageError.detail
                      ) || session.teamName
                    : session.lastMessagePreview || session.teamName}
                </span>
              </button>
            );
          })}
        </div>
      )}
    </aside>
  );
}
