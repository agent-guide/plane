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

export type AvatarSize = "sm" | "md" | "lg";

/** 成员类型标签的 i18n 键（唯一口径）：成员页/团队页/头像 title 共用，
 * 消费方 t(memberKindLabelKey(kind))。此前三处各写各的（两套键 +
 * 硬编码 "AI"），同一成员在不同页显示不同类型（12-12 用户指正）。 */
export const memberKindLabelKey = (kind: string) =>
  kind === "agent" ? "agent_teams_kind_agent" : "agent_teams_kind_human";

export interface AvatarSpec {
  className: string;
  /** monogram 排印规格：半粗字重、字号=容器 46%、CJK 光学修正。 */
  monogramClassName: string;
  style: Record<string, string>;
  monogram: string;
  /** agent 渲染轨道徽记（SVG，消费方按此分支），human 渲染 monogram。 */
  variant: "glyph" | "monogram";
  isAgent: boolean;
}

/** 头像决策纯函数（12-12 终态，轨道徽记定案）：**浅底 tint + 同系深字/徽记**
 * ——与宪法 Macaron Status Rule 同一明度语法（淡底 + 同系深字），全站
 * 身份系统与状态 chip 同构。agent = sage-100 底 + sage-700 轨道徽记
 * （中心呼吸圆点 + 不闭合轨道环，与 kanban 状态胶囊 sage 呼吸圆点同源，
 * 语义「系统中的自主节点」）；human = zinc-100 底 + 墨字 monogram
 * （黑白灰是「人」的领域色）。统一圆角方形剪影（与品牌块同形），
 * 无边框无阴影无渐变；个体区分靠名字文字。
 * 外部依据：Atlassian（人圆/实体方、非人类用实体图标）、NN/g（sparkle
 * 与汉字无法承载「机器」语义）、2026 agent 头像共识（one family for
 * many agents）。零 React 依赖——规则层单测直接覆盖。 */
export function memberAvatarSpec(member: AvatarMember, size: AvatarSize = "md"): AvatarSpec {
  const isAgent = member.kind === "agent";
  // monogram 兜底链：displayName → role → "?"——空名绝不渲染空头像
  const monogram = ((member.displayName ?? member.role) || "?").slice(0, 1).toUpperCase();
  const sizeCls =
    size === "lg" ? "size-8 rounded-[9px]" : size === "sm" ? "size-4 rounded-[5px]" : "size-7 rounded-[8px]";
  const className = ["flex", sizeCls, "flex-shrink-0", "items-center", "justify-center"].join(" ");
  // monogram 排印：字号=容器 46%，半粗骨架，CJK 半像素光学修正
  const monogramClassName =
    size === "lg"
      ? "select-none leading-none font-semibold tracking-[-0.02em] text-[15px] pt-[0.5px]"
      : size === "sm"
        ? "select-none leading-none font-semibold text-[9px]"
        : "select-none leading-none font-semibold tracking-[-0.02em] text-[13px] pt-[0.5px]";
  // 浅底 tint：agent sage-100 底（徽记 sage-700，消费方 SVG 着色）、
  // human zinc-100 底（≈ layer-2 的 4% 黑）+ 墨字
  const style: Record<string, string> = isAgent
    ? { backgroundColor: "var(--sage-100)" }
    : { backgroundColor: "var(--bg-layer-3, #e4e4e7)", color: "var(--text-primary, #101012)" };
  return {
    className,
    monogramClassName,
    style,
    monogram,
    variant: isAgent ? "glyph" : "monogram",
    isAgent,
  };
}
