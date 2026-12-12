/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * 头像身份色体系（visual-quality-upgrade-design.md §7.3，2026-12-12 宪法
 * 修正案「彩色用途白名单」）：结构强调墨色、身份色受控承载信息。
 *
 * 零依赖纯模块——规则层单测约定（node 环境 vitest），helper.ts 从这里
 * 再导出以保持既有消费方兼容。
 */

/* 莫奈清晨色板（团队列表/详情/项目概览共用同源同值）：起色/雾止色/墨色
 * 三元组，按团队名稳定散列取色。原为列表页与详情页各自复制，抽到此处
 * 供三页共享（2026-10-22）。 */
export const TEAM_ACCENTS: Array<[string, string, string]> = [
  ["#a3c6de", "#b7d2e6", "#3a668c"],
  ["#aed8d8", "#bfe4dc", "#3a7a70"],
  ["#b7abe0", "#cac8ec", "#5a4a94"],
  ["#eec3a4", "#f1d4c6", "#96603a"],
  ["#e6cf9c", "#ecdfc4", "#8a7333"],
  ["#aebfd6", "#c4d0e8", "#47598a"],
  ["#e2b1b6", "#ecd2d4", "#964a55"],
  ["#e4bcc9", "#ead8e6", "#8d5a78"],
  ["#b1cf9f", "#c6e0cf", "#4a7a3a"],
  ["#a4d1c5", "#bcdeeb", "#3a6e82"],
  ["#e8c6a2", "#eeded0", "#8a6a42"],
  ["#bcb6d2", "#ced2e8", "#5a5480"],
];

export const teamHash = (name: string) => {
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
  return hash % TEAM_ACCENTS.length;
};

export const teamAccent = (name: string) => TEAM_ACCENTS[teamHash(name)][0];
export const teamAccentDark = (name: string) => TEAM_ACCENTS[teamHash(name)][1];
export const teamInk = (name: string) => TEAM_ACCENTS[teamHash(name)][2];

/** 头像渲染所需的最小成员结构（结构化接口，避免消费方强转完整类型）。 */
export type AvatarMember = {
  kind: string;
  role: string;
  displayName?: string | null;
  enabled?: boolean;
};

export type AvatarSize = "md" | "lg";

export interface AvatarSpec {
  className: string;
  style: Record<string, string>;
  monogram: string;
  isAgent: boolean;
}

/** 头像决策纯函数：身份色（人=teamAccent 哈希、agent=sage 家族）、形状
 * 语义（人圆/agent 方）、尺寸阶梯（md=24/lg=32）、首字符 monogram。
 * 归属职责（12-12 UI 改版定案）：agent 头像 sage 青绿家族遵守品牌规则
 * 「sage 专标记智能体在场」；人类成员用其余莫奈色板哈希分配（颜色冗余
 * 编码叠加形状语义，人圆/agent 方）。
 * 零 React 依赖——规则层单测直接覆盖（member-avatar.test.ts）。 */
export function memberAvatarSpec(member: AvatarMember, size: AvatarSize = "md"): AvatarSpec {
  const isAgent = member.kind === "agent";
  const monogram = (member.displayName ?? member.role).slice(0, 1).toUpperCase();
  const sizeCls = size === "lg" ? "size-8 text-caption-sm-medium" : "size-7 text-caption-sm-medium";
  const className = [
    "flex",
    sizeCls,
    "flex-shrink-0",
    "items-center",
    "justify-center",
    isAgent ? "rounded-md bg-sage-100 text-sage-700" : "rounded-full text-white",
  ].join(" ");
  const style = isAgent ? {} : { backgroundColor: teamAccent(member.displayName ?? member.role) };
  return { className, style, monogram, isAgent };
}
