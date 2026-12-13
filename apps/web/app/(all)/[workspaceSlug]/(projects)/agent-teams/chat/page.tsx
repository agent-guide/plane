/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 数字员工会话页（redesign 12-12 §7.2 三竖栏）——薄壳：路由参数、会话
 * 列表装载与选中态机（deriveAgentSelection）、三竖栏布局与面包屑。
 * 会话内的一切（消息流/流式/发送/确认卡/贴回卡片）在 ConversationPane
 * ——以 key={会话id} 挂载，切换会话即销毁重建实例，状态隔离是结构保证
 * （2026-11-19 重构：曾为页面级单例 state 泄漏所困）。
 *
 * 三竖栏：通讯录（按数字员工聚合）→ 会话列表 → 会话内容。
 * 深链：?member=&expert=&team=&name=（侧栏/简介页「发起对话」）。
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { observer } from "mobx-react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { useTranslation } from "@plane/i18n";
import { Breadcrumbs, ContentWrapper, Header } from "@/core/ui-compat";
import { MessageSquare, Users } from "lucide-react";

import { AppHeader } from "@/components/core/app-header";
import { PageHead } from "@/components/core/page-title";
import { BreadcrumbLink } from "@/components/common/breadcrumb-link";
import { useAgentTeamsLinks } from "@/components/agent-teams/helper";
import { ConversationPane } from "@/components/agent-teams/chat/conversation-pane";
import { ConversationSidebar } from "@/components/agent-teams/chat/sidebars";
import {
  deriveAgentSelection,
  groupSessionsByAgent,
  type ChatDeepLink,
  type ChatSession,
} from "@/components/agent-teams/chat/types";
import chatService from "@/services/agent-teams/chat.service";
import { useWorkspace } from "@/hooks/store/use-workspace";

function AgentTeamsChatPage() {
  const { t } = useTranslation();
  const { currentWorkspace } = useWorkspace();
  const { agentTeamsPath } = useAgentTeamsLinks();
  const navigate = useNavigate();
  const { workspaceSlug: slugParam } = useParams<{ workspaceSlug: string }>();
  const workspaceSlug = slugParam ?? "";
  const [searchParams] = useSearchParams();
  // ?agent=：主侧栏（聊天历史）点击员工的选中通道（expertId 口径，
  // 与通讯录分组键一致）；member/expert/name 为简介页「发起对话」深链。
  const link: ChatDeepLink = {
    member: searchParams.get("member") ?? undefined,
    expert: searchParams.get("agent") ?? searchParams.get("expert") ?? undefined,
    team: searchParams.get("team") ?? undefined,
    name: searchParams.get("name") ?? undefined,
  };

  const pageTitle = currentWorkspace?.name ? `${currentWorkspace?.name} - ${t("agent_teams_chat_title")}` : undefined;

  // ── 会话列表 + 选中态（页面级；会话内状态在 ConversationPane 实例） ──
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeId, setActiveId] = useState("");
  const [activeAgentId, setActiveAgentId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const groups = useMemo(() => groupSessionsByAgent(sessions), [sessions]);
  const activeGroup = groups.find((g) => g.agentMemberId === activeAgentId) ?? null;
  const active = groups.flatMap((g) => g.sessions).find((s) => s.id === activeId) ?? null;
  const activeTeamName = active?.teamName ?? activeGroup?.sessions[0]?.teamName;

  // ── 会话装载 + 深链选中态机 ──────────────────────────────────
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    (async () => {
      try {
        const list = await chatService.listSessions(workspaceSlug);
        if (cancelled) return;
        setSessions(list);
        const derived = deriveAgentSelection(groupSessionsByAgent(list), link, activeId);
        if (derived.sessionToCreate) {
          const created = await chatService.createSession(workspaceSlug, derived.sessionToCreate);
          if (cancelled) return;
          setSessions((prev) => [created, ...prev]);
          setActiveAgentId(created.agentMemberId);
          setActiveId(created.id);
        } else {
          setActiveAgentId(derived.agentMemberId);
          setActiveId(derived.sessionId);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // link 各字段来自 searchParams；activeId 经 deriveAgentSelection 语义化读取
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaceSlug, link.member, link.expert, link.team, link.name]);

  // 会话内变化（已读/新消息预览）→ 重拉列表（活跃会话未读恒清）
  const refreshSessions = useCallback(() => {
    void chatService.listSessions(workspaceSlug).then((fresh) => {
      setSessions((prev) =>
        prev.map((s) => {
          const hit = fresh.find((n) => n.id === s.id);
          return hit ? (s.id === activeId ? { ...hit, unread: false } : hit) : s;
        })
      );
      // 主侧栏（ChatHistorySidebar，独立拉数据）同步预览/未读——
      // 跨树通信用 window 事件（与 sidebar-view 的外存共享同思路）
      window.dispatchEvent(new CustomEvent("agent-chat-sessions-updated"));
      return null;
    });
  }, [workspaceSlug, activeId]);

  // 「新会话」：为选中员工再开一席（建会话即选中；失败静默——成员未部署等）
  const handleNewSession = useCallback(() => {
    if (!activeGroup) return;
    void chatService
      .createSession(workspaceSlug, {
        teamId: activeGroup.sessions[0]?.teamId ?? "",
        agentMemberId: activeGroup.agentMemberId,
        title: activeGroup.name,
      })
      .then((created) => {
        setSessions((prev) => [created, ...prev]);
        setActiveAgentId(created.agentMemberId);
        setActiveId(created.id);
        return null;
      })
      .catch(() => undefined);
  }, [activeGroup, workspaceSlug]);

  return (
    <>
      <PageHead title={pageTitle} />
      <div className="flex h-full w-full flex-col overflow-hidden">
        <AppHeader
          header={
            <Header>
              <Header.LeftItem>
                <Breadcrumbs>
                  <Breadcrumbs.Item
                    component={
                      <BreadcrumbLink
                        label={t("agent_teams_breadcrumb")}
                        href={agentTeamsPath}
                        icon={<Users className="size-4 text-tertiary" />}
                      />
                    }
                  />
                  {activeTeamName && active ? (
                    <Breadcrumbs.Item
                      component={
                        <BreadcrumbLink
                          label={activeTeamName}
                          href={`/${workspaceSlug}/agent-teams/${active.teamId}`}
                          icon={<Users className="size-4 text-tertiary" />}
                        />
                      }
                    />
                  ) : null}
                  <Breadcrumbs.Item
                    component={
                      <BreadcrumbLink
                        label={t("agent_teams_chat_title")}
                        icon={<MessageSquare className="size-4 text-tertiary" />}
                      />
                    }
                  />
                </Breadcrumbs>
              </Header.LeftItem>
            </Header>
          }
        />
        <ContentWrapper>
          <div className="flex h-full w-full overflow-hidden">
            <ConversationSidebar
              group={activeGroup}
              activeId={activeId}
              loading={loading}
              onSelect={setActiveId}
              onNewSession={handleNewSession}
            />

            {/* 会话面板：key 保证切换即换实例，会话状态互不渗透 */}
            {active ? (
              <ConversationPane
                key={active.id}
                workspaceSlug={workspaceSlug}
                session={active}
                onSessionsRefresh={refreshSessions}
                onOpenCard={(projectId, issueId) =>
                  navigate(`/${workspaceSlug}/projects/${projectId}/issues/${issueId}`)
                }
              />
            ) : (
              <div className="flex h-full min-w-0 flex-grow flex-col">
                <div className="m-auto text-body-sm-regular text-tertiary">
                  {t(activeGroup ? "agent_teams_chat_no_session" : "agent_teams_chat_pick_agent")}
                </div>
              </div>
            )}
          </div>
        </ContentWrapper>
      </div>
    </>
  );
}

export default observer(AgentTeamsChatPage);
