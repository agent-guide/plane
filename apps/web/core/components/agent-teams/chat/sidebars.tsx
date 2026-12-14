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
 * 视觉（manus-world-spec 三竖栏样张 `.m-nav-item` / `.sr`，2026-12-14 对齐）：
 * flat + 发丝线，无阴影；圆角 8；hover 水洗。选中态两栏同一语言——浅灰水洗
 * + 标题加重：此前第二竖栏用墨色反转，是全屏最重的元素，比正在读的对话
 * 还抢眼，且贴顶出现时像一条系统通知。第二竖栏的「更强调」由标题字重承担
 * （600，第一栏 500），不再靠反色。
 * 字重只用整数档（规范 §一′）：主题的 medium 是 450 半档，中英混排会粗细
 * 不一，所以 500 一律显式写 font-[500]，不用 font-medium。
 */
import { useEffect, useMemo, useReducer, useState } from "react";
import Link from "next/link";
import { useNavigate } from "react-router";
import { useSearchParams } from "next/navigation";
import { useTranslation } from "@plane/i18n";
import { Plus, Trash2 } from "lucide-react";
import { calculateTimeAgoShort, cn, renderFormattedDate, renderFormattedTime } from "@plane/utils";

import { TOAST_TYPE, setToast } from "@/plane-compat/toast";
import { Loader } from "@/core/ui-compat";
import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { memberKindLabelKey } from "@/components/agent-teams/avatar-identity";
import { chatPath, conversationPath } from "@/components/agent-teams/helper";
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

/** 行壳（两栏共用）：圆角 8 + 水洗过渡；内边距与行高各栏按样张另给。 */
const ROW_SHELL = "flex w-full items-center rounded-lg text-left transition-colors duration-150";
/** 第一竖栏行（`.m-nav-item`）：8px 10px、间距 9 → 52 高（20 + 16）。 */
const NAV_ROW = `${ROW_SHELL} gap-[9px] px-2.5 py-2`;
/** 第二竖栏行（`.sr`）：9px 10px → 56 高（20 + 18）。 */
const SESSION_ROW = `${ROW_SHELL} px-2.5 py-[9px]`;
const ROW_HOVER = "hover:bg-layer-transparent-hover";
/** 行主文字：13px / 20（body-xs）+ 整数字重与墨色由调用处按状态给。 */
const ROW_TITLE = "truncate text-body-xs-regular";
/** 栏头标题（三栏共用）：主侧栏 L1 栏标题同规格——12.5px / 600 / -0.01em
 * （theme-uikit `.sb-bar-title`）。那条规则限定在 #main-sidebar 作用域内，
 * 栏 2、栏 3 在其外，所以按同值显式声明；三栏标题落在同一条文字中线。 */
const COLUMN_TITLE_CLASS = "truncate text-[12.5px] leading-[18.75px] font-semibold tracking-[-0.01em] text-primary";

function SidebarSkeleton({ rowHeight = 52 }: { rowHeight?: number }) {
  return (
    <Loader className="flex flex-col gap-0.5">
      {Array.from({ length: SKELETON_ROWS }, (_, index) => (
        <Loader.Item key={index} height={`${rowHeight}px`} className="rounded-lg bg-layer-3" />
      ))}
    </Loader>
  );
}

/** 第二竖栏的加载态：与真实栏同几何（固定宽 + 发丝线），列表到位前不跳版。 */
export function ConversationSidebarSkeleton() {
  return (
    <aside className="flex w-[264px] shrink-0 flex-col border-r border-subtle px-3 pt-[62px] pb-3">
      <SidebarSkeleton rowHeight={56} />
    </aside>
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
      className={cn("group/nav", NAV_ROW, active ? "bg-layer-transparent-selected" : ROW_HOVER)}
    >
      <MemberAvatar member={{ kind: "agent", role, displayName: name }} />
      <span className="min-w-0 flex-1">
        <span
          className={cn(
            "block",
            ROW_TITLE,
            active ? "font-[500] text-primary" : "text-secondary group-hover/nav:text-primary"
          )}
        >
          {name}
        </span>
        <span className="block truncate text-caption-md-regular leading-4 text-tertiary">{preview}</span>
      </span>
      {unread > 0 && (
        <span
          className="ml-auto grid h-5 min-w-5 shrink-0 place-items-center rounded-full bg-accent-primary px-1.5 text-caption-md-semibold leading-none text-on-color"
          aria-label={t("agent_teams_chat_unread_count", { count: unread })}
        >
          {unread}
        </span>
      )}
    </Link>
  );
}

/** 第一竖栏：跟哪些数字员工有会话（按员工聚合，最近活跃在前）。 */
export function AgentChatSidebar({ workspaceSlug }: { workspaceSlug: string }) {
  const { t } = useTranslation();
  const searchParams = useSearchParams();
  const { conversations, isLoading } = useChatConversations(workspaceSlug);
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
    // 没有会话 / 拉取失败：本栏不渲染。此态下旁边必然是主区域的空态
    // （未选会话），「为什么是空的 + 出路」由那里一处讲清——此前这里也摆
    // 一块空态，同一图标同一句标题左右各出现一次；失败与「还没有」的区分
    // 也在主区域（重试 vs 去团队页发起），不会把失败显示成「还没有对话」
    return null;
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

/** 第二竖栏的一行：一个会话。选中 = 水洗 + 标题加重；「删除」悬停时在
 * 右上角浮现（压在时间上，不占常驻位——此前常驻留一列 24px，标题与副行
 * 一路短一截）。 */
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
    <div className={cn("group/row relative", SESSION_ROW, active ? "bg-layer-transparent-selected" : ROW_HOVER)}>
      <Link
        href={href}
        aria-current={active ? "page" : undefined}
        className="flex min-w-0 flex-1 items-center self-stretch"
      >
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            {unread && (
              <span
                className="bg-sage-500 size-1.5 shrink-0 rounded-full"
                role="img"
                aria-label={t("agent_teams_chat_unread")}
              />
            )}
            <span className={cn(ROW_TITLE, "text-primary", unread || active ? "font-semibold" : "font-[500]")}>
              {conversationTitle(conversation, textOptions)}
            </span>
            {conversation.lastMessageAt && (
              <span
                className="font-normal ml-auto shrink-0 text-caption-md-regular leading-5 text-tertiary transition-opacity group-focus-within/row:opacity-0 group-hover/row:opacity-0"
                title={`${renderFormattedDate(conversation.lastMessageAt)}, ${renderFormattedTime(conversation.lastMessageAt, "12-hour")}`}
              >
                {calculateTimeAgoShort(conversation.lastMessageAt)}
              </span>
            )}
          </span>
          <span
            className={cn(
              "block truncate pr-6 text-caption-md-regular leading-[18px]",
              conversation.lastMessageError?.code ? "text-danger-primary" : "text-tertiary"
            )}
          >
            {preview}
          </span>
        </span>
      </Link>
      {/* 删除与链接平级（按钮不能嵌在 <a> 里）：绝对定位压在右上角，浮现时不挤动文字。
          focus-within 兜底键盘触达——Tab 到它时必须现形。 */}
      <span className="absolute top-2 right-2 opacity-0 transition-opacity group-hover/row:opacity-100 focus-within:opacity-100">
        <button
          type="button"
          onClick={onDelete}
          aria-label={t("agent_teams_chat_delete")}
          className="grid size-[22px] cursor-pointer place-items-center rounded-md bg-canvas text-tertiary transition-colors hover:bg-danger-subtle hover:text-danger-primary"
        >
          <Trash2 className="size-3.5" aria-hidden />
        </button>
      </span>
    </div>
  );
}
/** 会话面板的头部：正在和谁说话（头像 + 名 + 类型 · 角色）。
 * 身份放这里而不是第二竖栏：第一竖栏选中行已经标出是谁，列表栏再写一遍
 * 是重复；而会话面板本身没有它就不成立——主侧栏折叠后，这里仍是唯一
 * 能看出「对方是谁」的地方（Slack/微信/Mira 同构：身份头在对话区上方）。
 * 「新会话」不在这里——它作用于会话列表，入口在列表标题栏（2026-12-14）；
 * 此前两处各放一个，同一动作两个入口。 */
export function ConversationHeader({ conversation }: { conversation: AgentConversation }) {
  const { t } = useTranslation();
  const name = conversation.member?.displayName || conversation.agentName || conversation.agentRole;
  // 已停用的员工后端拒绝新建会话与发消息（member_not_found）：显性告知
  const enabled = conversation.member?.enabled !== false;
  // 副标用「类型 · 角色」而不是「名字 · 角色」：角色与名字相同（如都叫
  // 「执行员工」）时，后者会读成「执行员工 · 执行员工」
  const subParts = [
    t(memberKindLabelKey("agent")),
    conversation.agentRole && conversation.agentRole !== name ? conversation.agentRole : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className="flex h-14 shrink-0 items-center gap-2.5 border-b border-subtle px-[22px]">
      <MemberAvatar member={{ kind: "agent", role: conversation.agentRole, displayName: name }} />
      {/* 单行：名字 + 「类型 · 角色」同行——名字与栏 1 / 栏 2 标题同中线、同字号 */}
      <div className="flex min-w-0 flex-1 items-baseline gap-1.5">
        <span className={`${COLUMN_TITLE_CLASS} max-w-[60%] shrink-0`}>{name}</span>
        {enabled ? (
          <span className="min-w-0 truncate text-caption-md-regular text-tertiary">· {subParts}</span>
        ) : (
          <span className="min-w-0 truncate text-caption-md-regular text-warning-primary">
            · {subParts ? `${subParts} · ` : ""}
            {t("agent_teams_member_status_inactive")}
          </span>
        )}
      </div>
    </div>
  );
}

/** 第二竖栏：选中员工的会话列表（纯列表——身份在面板头部，不在这里重复）。
 * 标题栏与主侧栏分区标题同一水平线（标题行 y=14–42、行从 y=62 起），
 * 两栏的行上下对齐；「新会话」在标题栏右侧——它往这张列表里加一行。 */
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

  // 已停用的员工后端拒绝新建会话（member_not_found）：入口直接收起
  const enabled = conversation.member?.enabled !== false;
  const [creating, setCreating] = useState(false);
  const handleCreate = async () => {
    setCreating(true);
    try {
      const created = await createConversation(workspaceSlug, conversation.teamId, conversation.agentMemberId);
      // 本地先落位再跳转：列表立刻出现新会话，选中态解析不用等重拉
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
    <aside className="flex w-[264px] shrink-0 flex-col border-r border-subtle">
      <div className="mt-3.5 mb-5 flex h-7 shrink-0 items-center justify-between gap-2 pr-3 pl-[22px]">
        <span className={COLUMN_TITLE_CLASS}>{t("agent_teams_chat_title")}</span>
        {enabled ? (
          <button
            type="button"
            disabled={creating}
            onClick={() => void handleCreate()}
            className="inline-flex h-7 shrink-0 cursor-pointer items-center gap-1 rounded-md px-1.5 text-body-xs-regular text-tertiary transition-colors hover:bg-layer-transparent-hover hover:text-primary disabled:opacity-50"
          >
            <Plus className="size-3.5" aria-hidden />
            {t("agent_teams_chat_new_session")}
          </button>
        ) : null}
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-3 pb-3">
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
