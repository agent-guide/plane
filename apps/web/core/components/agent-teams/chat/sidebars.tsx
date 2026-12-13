/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 会话页的两处列表栏（redesign 12-12 §7.2 三竖栏）：
 * - AgentChatSidebar     第一竖栏（渲染在主侧栏内）：按数字员工聚合的通讯录；
 * - ConversationSidebar  第二竖栏：选中员工的会话列表。
 *
 * 两栏都是链接列表，选中态只住在 URL（?session=，见 helper.ts
 * conversationPath）：点哪一行就把哪一行写进地址栏，刷新、前进后退、
 * 分享链接都能还原，栏与栏之间不需要互相通知。数据同出
 * useChatConversations 一份缓存（主侧栏与会话页分属两棵 React 树）。
 *
 * 视觉：flat + 发丝线，无阴影；行沿用侧栏行系统（36px 起、9px 圆角、
 * hover 5% 水洗）。选中态分两档——第一竖栏 7% 水洗，第二竖栏墨色反转：
 * 每屏只许一个墨锚，强选中态留给「正在看的这个会话」。
 */
import { useEffect, useMemo, useReducer, useState } from "react";
import Link from "next/link";
import { useNavigate } from "react-router";
import { useSearchParams } from "next/navigation";
import { useTranslation } from "@plane/i18n";
import { Badge } from "@makeplane/propel/components/badge";
import { Button } from "@makeplane/propel/components/button";
import { Trash2 } from "lucide-react";
import { calculateTimeAgoShort, cn, renderFormattedDate, renderFormattedTime } from "@plane/utils";

import { TOAST_TYPE, setToast } from "@/plane-compat/toast";
import { Loader } from "@/core/ui-compat";
import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { agentTeamsPath, chatPath, conversationPath } from "@/components/agent-teams/helper";
import {
  createConversation,
  deleteConversation,
  type AgentConversation,
} from "@/services/agent-teams/agent-chat.service";
import { useChatConversations } from "@/services/agent-teams/conversation-swr";
import { chatErrorText } from "./chat-error";
import { conversationPreview, conversationTitle, groupConversationsByAgent } from "./session-groups";

const SKELETON_ROWS = 4;
/** 相对时间（「3m」「2h」）每分钟重算一次，否则「59s」会挂到下一次数据变化。 */
const CLOCK_TICK_MS = 60_000;

/** 行壳：与侧栏行系统同规格。 */
const ROW_SHELL =
  "flex min-h-11 w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left transition-colors duration-150";
const ROW_HOVER = "hover:bg-layer-transparent-hover";

function SidebarSkeleton() {
  return (
    <Loader className="flex flex-col gap-0.5">
      {Array.from({ length: SKELETON_ROWS }, (_, index) => (
        <Loader.Item key={index} height="44px" className="rounded-lg bg-layer-3" />
      ))}
    </Loader>
  );
}

/** 第二竖栏的加载态：与真实栏同几何（固定宽 + 发丝线），列表到位前不跳版。 */
export function ConversationSidebarSkeleton() {
  return (
    <aside className="flex w-64 shrink-0 flex-col border-r border-subtle px-2 pt-2 pb-2">
      <SidebarSkeleton />
    </aside>
  );
}

function SidebarLoadError({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-col items-start gap-2 px-2.5 py-2">
      <p className="text-body-xs-regular text-danger-primary">{t("agent_teams_load_failed")}</p>
      <Button stretch="auto" variant="secondary" size="sm" onClick={onRetry} label={t("agent_teams_project_retry")} />
    </div>
  );
}

/** 第一竖栏的一行：一位数字员工，点开即其最近的会话。 */
function AgentRow({
  href,
  active,
  name,
  role,
  unread,
  preview,
}: {
  href: string;
  active: boolean;
  name: string;
  role: string;
  unread: number;
  preview: string;
}) {
  const { t } = useTranslation();
  return (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      className={cn(ROW_SHELL, active ? "bg-layer-transparent-selected" : ROW_HOVER)}
    >
      <MemberAvatar member={{ kind: "agent", role, displayName: name }} />
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5">
          <span className="truncate text-body-xs-medium text-primary">{name}</span>
          {unread > 0 && (
            <span className="ml-auto shrink-0">
              <Badge
                label={String(unread)}
                size="xs"
                variant="brand"
                aria-label={t("agent_teams_chat_unread_count", { count: unread })}
              />
            </span>
          )}
        </span>
        <span className="block truncate text-caption-sm-regular text-tertiary">{preview}</span>
      </span>
    </Link>
  );
}

/** 第一竖栏：跟哪些数字员工有会话（按员工聚合，最近活跃在前）。 */
export function AgentChatSidebar({ workspaceSlug }: { workspaceSlug: string }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const searchParams = useSearchParams();
  const { conversations, isLoading, error, mutate } = useChatConversations(workspaceSlug);
  const groups = useMemo(() => groupConversationsByAgent(conversations), [conversations]);
  const textOptions = {
    errorText: (code: string, detail: string | null | undefined) => chatErrorText(code, detail, t),
    emptyTitleText: t("agent_teams_chat_new_session"),
    emptyPreviewText: t("agent_teams_chat_send_first"),
  };
  // 当前会话属于哪位员工 → 第一竖栏的选中行（选中态只在 URL）
  const selectedId = searchParams.get("session");
  const activeDefinitionId = conversations.find((c) => c.id === selectedId)?.agentDefinitionId;

  if (isLoading) return <SidebarSkeleton />;
  if (groups.length === 0) {
    // 拉取失败不能显示成「还没有对话」（假空态）：给错误文案和重试
    if (error) return <SidebarLoadError onRetry={() => void mutate()} />;
    return (
      <div className="flex flex-col items-start gap-2 px-2.5 py-2">
        <p className="text-body-xs-regular text-tertiary">{t("agent_teams_chat_empty_history")}</p>
        <Button
          stretch="auto"
          variant="secondary"
          size="sm"
          onClick={() => navigate(agentTeamsPath(workspaceSlug))}
          label={t("agent_teams_chat_start_from_team")}
        />
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-0.5">
      {groups.map((group) => (
        <AgentRow
          key={group.agentDefinitionId}
          href={conversationPath(workspaceSlug, group.conversations[0].id)}
          active={group.agentDefinitionId === activeDefinitionId}
          name={group.name}
          role={group.member?.role ?? ""}
          unread={group.unread}
          preview={conversationPreview(group.conversations[0], textOptions)}
        />
      ))}
    </div>
  );
}

/** 第二竖栏的一行：一个会话。选中 = 墨色反转；行尾「删除」悬停浮现。 */
function ConversationRow({
  href,
  active,
  conversation,
  onDelete,
}: {
  href: string;
  active: boolean;
  conversation: AgentConversation;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  const textOptions = {
    errorText: (code: string, detail: string | null | undefined) => chatErrorText(code, detail, t),
    emptyTitleText: t("agent_teams_chat_new_session"),
    emptyPreviewText: t("agent_teams_chat_send_first"),
  };
  const preview = conversationPreview(conversation, textOptions);
  // 打开中的会话挂载即标记已读，未读标记只在未打开的行上有意义
  const unread = conversation.unread && !active;
  return (
    <div className={cn("group/row", ROW_SHELL, active ? "bg-inverse text-on-color hover:bg-inverse-hover" : ROW_HOVER)}>
      <Link
        href={href}
        aria-current={active ? "page" : undefined}
        className="flex min-w-0 flex-1 items-center self-stretch"
      >
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            {unread && (
              <span
                className="size-1.5 shrink-0 rounded-full bg-accent-primary"
                role="img"
                aria-label={t("agent_teams_chat_unread")}
              />
            )}
            <span className={cn("truncate text-body-xs-medium", unread && "font-semibold")}>
              {conversationTitle(conversation, textOptions)}
            </span>
            {conversation.lastMessageAt && (
              <span
                className={cn("ml-auto shrink-0 text-caption-sm-regular", active ? "opacity-70" : "text-tertiary")}
                title={`${renderFormattedDate(conversation.lastMessageAt)}, ${renderFormattedTime(conversation.lastMessageAt, "12-hour")}`}
              >
                {calculateTimeAgoShort(conversation.lastMessageAt)}
              </span>
            )}
          </span>
          <span className={cn("block truncate text-caption-sm-regular", active ? "opacity-70" : "text-tertiary")}>
            {preview}
          </span>
        </span>
      </Link>
      {/* 删除与链接平级（按钮不能嵌在 <a> 里）；常驻占位，浮现时不挤动文字 */}
      <span className="flex w-6 shrink-0 justify-end opacity-0 transition-opacity group-hover/row:opacity-100 focus-within:opacity-100">
        <button
          type="button"
          onClick={onDelete}
          aria-label={t("agent_teams_chat_delete")}
          className={cn(
            "grid size-6 cursor-pointer place-items-center rounded-md transition-colors",
            active
              ? "text-on-color/80 hover:bg-on-color/10 hover:text-on-color"
              : "text-tertiary hover:bg-layer-2-hover hover:text-danger-primary"
          )}
        >
          <Trash2 className="size-3.5" aria-hidden />
        </button>
      </span>
    </div>
  );
}
/** 会话面板的头部：正在和谁说话（头像 + 名 + 角色）+「新会话」。
 * 身份放这里而不是第二竖栏：第一竖栏选中行已经标出是谁，列表栏再写一遍
 * 是重复；而会话面板本身没有它就不成立——主侧栏折叠后，这里仍是唯一
 * 能看出「对方是谁」的地方（Slack/微信同构：身份头在对话区上方）。 */
export function ConversationHeader({
  workspaceSlug,
  conversation,
}: {
  workspaceSlug: string;
  conversation: AgentConversation;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { mutate } = useChatConversations(workspaceSlug);
  const [creating, setCreating] = useState(false);
  const name = conversation.member?.displayName || conversation.agentName || conversation.agentRole;
  // 已停用的员工后端拒绝新建会话与发消息（member_not_found）：入口直接收起，
  // 不让用户点了才失败
  const enabled = conversation.member?.enabled !== false;

  const handleCreate = async () => {
    setCreating(true);
    try {
      const created = await createConversation(workspaceSlug, conversation.teamId, conversation.agentMemberId);
      // 本地先落位再跳转：两栏立刻出现新会话，选中态解析不用等重拉
      // （创建响应即权威数据，不再触发一次列表请求）
      await mutate((previous) => [created, ...(previous ?? [])], { revalidate: false });
      navigate(conversationPath(workspaceSlug, created.id));
    } catch {
      setToast({ type: TOAST_TYPE.ERROR, title: t("common.error.label"), message: t("agent_teams_action_failed") });
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="flex h-14 shrink-0 items-center gap-2.5 border-b border-subtle px-5">
      <MemberAvatar member={{ kind: "agent", role: conversation.agentRole, displayName: name }} />
      <div className="min-w-0 flex-1">
        <span className="truncate text-body-sm-medium text-primary">{name}</span>
        {enabled ? (
          conversation.agentRole && (
            <span className="text-caption-sm-regular text-tertiary"> · {conversation.agentRole}</span>
          )
        ) : (
          <span className="text-caption-sm-regular text-warning-primary">
            {" "}
            · {t("agent_teams_member_status_inactive")}
          </span>
        )}
      </div>
      <Button
        stretch="auto"
        variant="secondary"
        size="sm"
        loading={creating}
        disabled={!enabled}
        onClick={() => void handleCreate()}
        label={t("agent_teams_chat_new_session")}
      />
    </div>
  );
}

/** 第二竖栏：选中员工的会话列表（纯列表——身份在面板头部，不在这里重复）。 */
export function ConversationSidebar({
  workspaceSlug,
  conversation,
}: {
  workspaceSlug: string;
  /** 当前打开的会话（URL ?session= 解析所得） */
  conversation: AgentConversation;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { conversations, mutate } = useChatConversations(workspaceSlug);
  const [, tick] = useReducer((value: number) => value + 1, 0);

  useEffect(() => {
    const timer = setInterval(tick, CLOCK_TICK_MS);
    return () => clearInterval(timer);
  }, [tick]);

  const group = useMemo(
    () =>
      groupConversationsByAgent(conversations).find((g) => g.agentDefinitionId === conversation.agentDefinitionId) ??
      null,
    [conversations, conversation.agentDefinitionId]
  );

  const handleDelete = async (target: AgentConversation) => {
    if (!window.confirm(t("agent_teams_chat_delete_confirm"))) return;
    try {
      await deleteConversation(workspaceSlug, target.id);
      // 删的是打开中的会话 → 先回到未选中态再刷列表。顺序不能反：重拉要等
      // 一次请求，期间地址栏还指向已删的会话，页面会先闪一下「会话不存在」
      if (target.id === conversation.id) navigate(chatPath(workspaceSlug), { replace: true });
      void mutate((previous) => (previous ?? []).filter((item) => item.id !== target.id), { revalidate: true });
    } catch {
      setToast({ type: TOAST_TYPE.ERROR, title: t("common.error.label"), message: t("agent_teams_action_failed") });
    }
  };

  return (
    <aside className="flex w-64 shrink-0 flex-col border-r border-subtle">
      <div className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-2 pt-2 pb-2">
        {(group?.conversations ?? []).map((item) => (
          <ConversationRow
            key={item.id}
            href={conversationPath(workspaceSlug, item.id)}
            active={item.id === conversation.id}
            conversation={item}
            onDelete={() => void handleDelete(item)}
          />
        ))}
      </div>
    </aside>
  );
}
