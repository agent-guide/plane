/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — 成员头像（首字母标 + 类型点 overlay）。
 * 与项目成员列表形态一致（设计 2026-10-20 整改）。
 */
import { useTranslation } from "@plane/i18n";
import { teamAccent, teamInk } from "@/components/agent-teams/helper";
/** 头像渲染所需的最小成员结构（结构化接口，避免消费方强转完整类型）。 */
export type AvatarMember = {
  kind: string;
  role: string;
  displayName?: string | null;
  enabled?: boolean;
};

export function MemberAvatar({
  member,
  size = "md",
}: {
  member: AvatarMember;
  /** md=24px（列表/菜单默认）、lg=32px（团队概览成员行） */
  size?: "md" | "lg";
}) {
  const { t } = useTranslation();
  const isAgent = member.kind === "agent";
  // 身份色（visual-quality §7.3）：人 = teamAccent 哈希身份色（Gmail/Slack
  // initial 头像模式，TEAM_ACCENTS 既有色板复用）；agent = sage 青绿家族
  // （品牌规则「sage 专标记智能体在场」）。形状语义：人圆、agent 方。
  const identity = teamAccent(member.displayName ?? member.role);
  const sizeCls = size === "lg" ? "size-8 text-caption-sm-medium" : "size-7 text-caption-sm-medium";
  return (
    <span
      className={`flex ${sizeCls} flex-shrink-0 items-center justify-center ${
        isAgent ? "bg-sage-100 text-sage-700 rounded-md" : "rounded-full text-white"
      }`}
      style={!isAgent ? { backgroundColor: identity } : undefined}
      title={isAgent ? t("agent_teams_kind_agent") : t("agent_teams_kind_human")}
    >
      {(member.displayName ?? member.role).slice(0, 1).toUpperCase()}
    </span>
  );
}

/** 团队色标（与侧栏团队菜单/团队横幅同源：名字 hash 取墨色 + 白字 + 方形圆角）。 */
export function TeamAvatar({ name }: { name: string }) {
  return (
    <span
      className="grid size-7 flex-shrink-0 place-items-center rounded-full text-caption-sm-medium font-bold text-white"
      style={{ backgroundColor: teamInk(name) }}
      aria-hidden
    >
      {(name || "?").slice(0, 1).toUpperCase()}
    </span>
  );
}
