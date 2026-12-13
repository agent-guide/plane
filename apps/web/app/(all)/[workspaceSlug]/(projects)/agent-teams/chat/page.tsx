/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 数字员工会话页（redesign 12-12 §7.2 三竖栏）——薄壳：选中态、三竖栏布局
 * 与页面标题。第一竖栏（通讯录）在主侧栏，本页是第二竖栏（会话列表）与第三
 * 竖栏（会话内容）。会话内的一切（消息流/流式/发送/确认卡/贴回卡片）在
 * ConversationPane——以 key={会话id} 挂载，切换会话即销毁重建实例，状态隔离
 * 是结构保证（2026-11-19 重构：曾为页面级单例 state 泄漏所困）。
 *
 * 选中态即 URL：`?session=<会话 id>` 是唯一契约，本页不另持选中 state——
 * 列表怎么刷新、两栏谁先渲染，都改变不了「地址栏里的会话就是打开的会话」。
 *
 * 「发起对话」深链（成员简介页 → ?team=&member=）是一次性意图而非选中态：
 * 列表到位后解析成具体会话，随即把地址改写为 ?session=；失败则清掉意图
 * 参数并提示。任一时刻 URL 里只有一种东西，刷新与分享链接都不会重放意图。
 */
import { useCallback, useEffect, useRef } from "react";
import { observer } from "mobx-react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { useTranslation } from "@plane/i18n";
import { ContentWrapper, ERowVariant } from "@/core/ui-compat";

import { PageHead } from "@/components/core/page-title";
import { chatPath, conversationPath } from "@/components/agent-teams/helper";
import { ConversationPane } from "@/components/agent-teams/chat/conversation-pane";
import {
  ConversationHeader,
  ConversationSidebar,
  ConversationSidebarSkeleton,
} from "@/components/agent-teams/chat/sidebars";
import { findConversationForMember, type ChatStartIntent } from "@/components/agent-teams/chat/session-groups";
import { createConversation } from "@/services/agent-teams/agent-chat.service";
import { useChatConversations } from "@/services/agent-teams/conversation-swr";
import { useWorkspace } from "@/hooks/store/use-workspace";
import { TOAST_TYPE, setToast } from "@/plane-compat/toast";

/** 意图参数齐备才算「发起对话」深链；半截参数按普通访问处理。 */
const startIntentFrom = (searchParams: URLSearchParams): ChatStartIntent | null => {
  const teamId = searchParams.get("team");
  const memberId = searchParams.get("member");
  return teamId && memberId ? { teamId, memberId } : null;
};

function AgentTeamsChatPage() {
  const { t } = useTranslation();
  const { currentWorkspace } = useWorkspace();
  const navigate = useNavigate();
  const { workspaceSlug: slugParam } = useParams<{ workspaceSlug: string }>();
  const workspaceSlug = slugParam ?? "";
  const [searchParams] = useSearchParams();
  const { conversations, isLoading, mutate } = useChatConversations(workspaceSlug);

  const sessionId = searchParams.get("session");
  const startIntent = startIntentFrom(searchParams);
  const active = conversations.find((c) => c.id === sessionId) ?? null;
  // 列表已到位却找不到地址栏里的会话（已删除 / 不是本人的）：明说，不落到
  // 「请选择员工」的引导文案上
  const sessionMissing = Boolean(sessionId) && !isLoading && !active;

  const pageTitle = currentWorkspace?.name ? `${currentWorkspace.name} - ${t("agent_teams_chat_title")}` : undefined;

  // 「发起对话」意图只消费一次：handledIntent 记下已处理的意图，列表轮询
  // 重跑本 effect 时直接返回，不会再次新建或再次跳转
  const intentKey = startIntent ? `${startIntent.teamId}:${startIntent.memberId}` : null;
  const handledIntent = useRef<string | null>(null);
  useEffect(() => {
    if (!startIntent || isLoading || handledIntent.current === intentKey) return;
    handledIntent.current = intentKey;
    const { teamId, memberId } = startIntent;
    void (async () => {
      try {
        // 已有会话 → 打开最近的一个（不在既有会话之外再堆空会话）
        const existing = findConversationForMember(conversations, { teamId, memberId });
        const conversation = existing ?? (await createConversation(workspaceSlug, teamId, memberId));
        if (!existing) {
          // 创建响应即权威数据：本地落位后两栏立刻可见，不再触发一次列表请求
          await mutate((previous) => [conversation, ...(previous ?? [])], { revalidate: false });
        }
        navigate(conversationPath(workspaceSlug, conversation.id), { replace: true });
      } catch (error) {
        // 后端对已停用/不存在的成员回 member_not_found——说清楚原因，不给笼统失败
        const message = /member_not_found/.test((error as Error).message)
          ? t("agent_teams_chat_member_disabled")
          : t("agent_teams_action_failed");
        setToast({ type: TOAST_TYPE.ERROR, title: t("common.error.label"), message });
        navigate(chatPath(workspaceSlug), { replace: true });
      }
    })();
  }, [startIntent, intentKey, isLoading, conversations, workspaceSlug, mutate, navigate, t]);

  // 会话内变化（已读 / 新消息的预览与标题）→ 重拉会话列表
  const refreshConversations = useCallback(() => {
    void mutate().catch(() => undefined);
  }, [mutate]);

  return (
    <>
      <PageHead title={pageTitle} />
      <div className="flex h-full w-full flex-col overflow-hidden">
        {/* 贴边：三竖栏靠发丝线分隔，页面上下不留白，分隔线贯通顶底 */}
        <ContentWrapper variant={ERowVariant.HUGGING}>
          <div className="flex h-full w-full overflow-hidden">
            {/* 地址栏指定了会话但列表还在途（刷新/直达链接）：先占住第二竖栏的
                位置，不让「请选择员工」的引导文案闪一下再被替换 */}
            {sessionId && isLoading ? (
              <ConversationSidebarSkeleton />
            ) : active ? (
              <>
                <ConversationSidebar workspaceSlug={workspaceSlug} conversation={active} />
                {/* 会话面板：身份头 + 消息区。key 保证切换即换实例，会话状态互不渗透 */}
                <div className="flex h-full min-h-0 min-w-0 flex-grow flex-col">
                  <ConversationHeader workspaceSlug={workspaceSlug} conversation={active} />
                  <ConversationPane
                    key={active.id}
                    workspaceSlug={workspaceSlug}
                    session={active}
                    disabled={active.member?.enabled === false}
                    onSessionsRefresh={refreshConversations}
                    onOpenCard={(projectId, issueId) =>
                      navigate(`/${workspaceSlug}/projects/${projectId}/issues/${issueId}`)
                    }
                  />
                </div>
              </>
            ) : (
              <div className="flex h-full min-w-0 flex-grow flex-col">
                <div className="m-auto text-body-sm-regular text-tertiary">
                  {sessionMissing ? t("agent_teams_chat_session_not_found") : t("agent_teams_chat_pick_agent")}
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
