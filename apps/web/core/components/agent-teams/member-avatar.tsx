/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — 成员头像（首字母标 + 类型点 overlay）。
 * 与项目成员列表形态一致（设计 2026-10-20 整改）。
 *
 * 身份色体系（visual-quality-upgrade-design.md §7.3，12-12 宪法修正案）：
 * 人 = teamAccent 哈希身份色（Gmail/Slack initial 头像模式，复用既有
 * TEAM_ACCENTS 色板）、agent = sage 青绿家族（品牌规则「sage 专标记
 * 智能体在场」）；形状语义人圆/agent 方。
 * 决策逻辑抽为纯函数 memberAvatarSpec（规则层单测约定，与
 * agent-turn-trace 同款）；组件只做渲染。
 */
import { useTranslation } from "@plane/i18n";
import { memberAvatarSpec, type AvatarMember, type AvatarSize } from "./avatar-identity";

export type { AvatarMember, AvatarSize } from "./avatar-identity";

/** 头像渲染所需的最小成员结构（结构化接口，避免消费方强转完整类型）。 */

export interface AvatarSpec {
  className: string;
  style: Record<string, string>;
  monogram: string;
  isAgent: boolean;
}

/** 头像决策纯函数：身份色（人=teamAccent 哈希、agent=sage 家族）、形状
 * 语义（人圆/agent 方）、尺寸阶梯（md=24/lg=32）、首字符 monogram。
 * 无 React 依赖，规则层单测直接覆盖。 */

export function MemberAvatar({ member, size = "md" }: { member: AvatarMember; size?: AvatarSize }) {
  const { t } = useTranslation();
  const spec = memberAvatarSpec(member, size);
  return (
    <span
      className={spec.className}
      style={spec.style}
      title={spec.isAgent ? t("agent_teams_kind_agent") : t("agent_teams_kind_human")}
    >
      {spec.monogram}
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
