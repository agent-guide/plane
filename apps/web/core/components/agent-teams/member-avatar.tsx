/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Agent Teams extension — 成员头像（浅底 tint 终态，12-12 轨道徽记定案）。
 * agent = sage-100 底 + 轨道徽记 SVG；human = zinc-100 底 + 墨字 monogram；
 * 统一圆角方形剪影。决策逻辑抽为纯函数 memberAvatarSpec（规则层单测
 * 约定，与 agent-turn-trace 同款）；组件只做渲染。
 */
import { useTranslation } from "@plane/i18n";
import { memberAvatarSpec, memberKindLabelKey, teamInk, type AvatarMember, type AvatarSize } from "./avatar-identity";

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
    <span className={spec.className} style={spec.style} title={t(memberKindLabelKey(member.kind))}>
      {spec.variant === "glyph" ? (
        // 轨道徽记（12-12 定案）：中心呼吸圆点 + 不闭合轨道环，
        // 与 kanban 状态胶囊 sage 呼吸圆点同源——「系统中的自主节点」。
        // 24 viewBox，笔画随容器阶梯。
        <svg
          width={size === "lg" ? 18 : size === "sm" ? 10 : 16}
          height={size === "lg" ? 18 : size === "sm" ? 10 : 16}
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden
        >
          <circle cx="12" cy="12" r="2.6" fill="var(--sage-700)" />
          <path
            d="M18.5 9.2A7.2 7.2 0 0 0 12 4.8"
            stroke="var(--sage-700)"
            strokeWidth={size === "lg" ? 1.9 : size === "sm" ? 2.6 : 2}
            strokeLinecap="round"
          />
          <path
            d="M5.5 14.8A7.2 7.2 0 0 0 12 19.2"
            stroke="var(--sage-700)"
            strokeWidth={size === "lg" ? 1.9 : size === "sm" ? 2.6 : 2}
            strokeLinecap="round"
            opacity=".55"
          />
        </svg>
      ) : (
        <span className={spec.monogramClassName}>{spec.monogram}</span>
      )}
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
