/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * 头像身份体系（DESIGN.md The Agent Face Rule，2026-12-14 定案）：数字员工每个
 * 一张认得出来的脸（形状 × 颜色，按名字固定分配），人类灰底墨字；结构强调
 * 墨色，颜色只出现在身份上。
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

export type AvatarSize = "sm" | "md" | "lg" | "xl";

/** 成员类型标签的 i18n 键（唯一口径）：成员页/团队页/头像 title 共用，
 * 消费方 t(memberKindLabelKey(kind))。此前三处各写各的（两套键 +
 * 硬编码 "AI"），同一成员在不同页显示不同类型（2026-12-12 用户指正）。 */
export const memberKindLabelKey = (kind: string) =>
  kind === "agent" ? "agent_teams_kind_agent" : "agent_teams_kind_human";

/* ════════════ 数字员工头像：每个员工一张认得出来的脸（2026-12-14）════════════
 * 背景：12-12 定案「全 agent 共用一枚青绿轨道徽记、个体区分靠名字」——解决了
 * 「一眼看出是数字员工」，代价是「看不出是哪一个」。对标 Mira Bot（产品研发=
 * 黄星、内容运营=紫心、客服=紫菱形）后修订：身份 = 形状 × 颜色，按名字哈希
 * 固定分配（同名永远同脸、零配置）；「是数字员工」改由整套头像的统一风格表达
 * （实色剪影 + 一对白眼睛的吉祥物家族），不再靠青绿——sage 退回纯状态色。
 * 人类保持灰底墨字 monogram（黑白灰 = 人），与彩色脸形成第二重区分。 */

export interface AgentFaceShape {
  id: string;
  /** 24×24 viewBox 的剪影路径。 */
  d: string;
  /** 同色描边宽度（圆角连接，把尖角软化成与家族一致的圆润感；0 = 不描）。 */
  stroke: number;
  /** 眼睛：中心 y、宽、高、两眼中心距（均以 12 为水平中心）。 */
  eye: { cy: number; w: number; h: number; gap: number };
}

export const AGENT_FACE_SHAPES: readonly AgentFaceShape[] = [
  {
    id: "squircle",
    stroke: 0,
    d: "M8 2.5h8A5.5 5.5 0 0 1 21.5 8v8A5.5 5.5 0 0 1 16 21.5H8A5.5 5.5 0 0 1 2.5 16V8A5.5 5.5 0 0 1 8 2.5Z",
    eye: { cy: 12, w: 2.6, h: 5.8, gap: 5.4 },
  },
  { id: "circle", stroke: 0, d: "M12 2a10 10 0 1 0 0 20a10 10 0 1 0 0-20Z", eye: { cy: 12, w: 2.6, h: 5.8, gap: 5.4 } },
  { id: "diamond", stroke: 3, d: "M12 2.4L21.6 12L12 21.6L2.4 12Z", eye: { cy: 12, w: 2.4, h: 5.2, gap: 4.6 } },
  {
    id: "star",
    stroke: 1.6,
    d: "M12 1.4L15.29 7.87L22.46 9L17.33 14.13L18.47 21.3L12 18L5.53 21.3L6.67 14.13L1.54 9L8.71 7.87Z",
    eye: { cy: 12.4, w: 2.3, h: 4.4, gap: 4.4 },
  },
  {
    id: "heart",
    stroke: 1.5,
    d: "M12 21.2C11.4 21.2 10.9 21 10.5 20.6L4.2 14.6C2.6 13.1 2 11.3 2 9.3C2 5.9 4.6 3.2 7.9 3.2C9.6 3.2 11 3.9 12 5.1C13 3.9 14.4 3.2 16.1 3.2C19.4 3.2 22 5.9 22 9.3C22 11.3 21.4 13.1 19.8 14.6L13.5 20.6C13.1 21 12.6 21.2 12 21.2Z",
    eye: { cy: 10.2, w: 2.4, h: 5, gap: 4.8 },
  },
  {
    id: "hexagon",
    stroke: 3,
    d: "M8.2 2.6H15.8L21.1 12L15.8 21.4H8.2L2.9 12Z",
    eye: { cy: 12, w: 2.5, h: 5.4, gap: 5 },
  },
];

/** 脸的调色板（OKLCH 固定明度带、饱和度封顶 0.19——鲜活但不刺眼）。
 * 刻意避开 sage 色相段（160–185）：青绿是状态色，不进身份。 */
export const AGENT_FACE_COLORS: readonly string[] = [
  "oklch(0.55 0.16 255)", // 海蓝
  "oklch(0.52 0.17 293)", // 紫
  "oklch(0.62 0.19 350)", // 玫红
  "oklch(0.62 0.18 25)", // 珊瑚红
  "oklch(0.66 0.15 75)", // 杏黄
  "oklch(0.60 0.14 145)", // 草绿
  "oklch(0.58 0.10 215)", // 雾蓝
  "oklch(0.48 0.15 268)", // 靛蓝
];

export interface AgentFace {
  shapeId: string;
  color: string;
}

/** FNV-1a 32 位（逐字节，CJK 按 code point 拆三个字节）。 */
function hash32(key: string): number {
  let h = 0x811c9dc5;
  for (const ch of key) {
    const cp = ch.codePointAt(0) ?? 0;
    for (const shift of [0, 8, 16]) {
      h ^= (cp >> shift) & 0xff;
      h = Math.imul(h, 0x01000193) >>> 0;
    }
  }
  return h >>> 0;
}

/** 名字 → 脸（确定性）。形状取 h % 6、颜色取 ⌊h / 6⌋ % 8，组合周期 48，
 * 48 种「形状 × 颜色」等概率出现。空名回退 "?"（永远有一张脸，绝不渲染空头像）。 */
export function agentFace(name: string): AgentFace {
  const h = hash32((name ?? "").trim().toLowerCase() || "?");
  const shape = AGENT_FACE_SHAPES[h % AGENT_FACE_SHAPES.length];
  const color = AGENT_FACE_COLORS[Math.floor(h / AGENT_FACE_SHAPES.length) % AGENT_FACE_COLORS.length];
  return { shapeId: shape.id, color };
}

export interface AvatarSpec {
  className: string;
  /** monogram 排印规格（人类）：半粗字重、字号≈容器 46%、CJK 光学修正。 */
  monogramClassName: string;
  style: Record<string, string>;
  monogram: string;
  /** agent 渲染吉祥物脸（消费方按 face 画剪影 + 眼睛），human 渲染 monogram。 */
  variant: "mascot" | "monogram";
  isAgent: boolean;
  face: AgentFace | null;
}

const _HUMAN_RADIUS: Record<AvatarSize, string> = {
  sm: "rounded-[5px]",
  md: "rounded-[8px]",
  lg: "rounded-[9px]",
  // xl 与团队概览页页头的团队标识块同尺寸同圆角（48px / 12px），两页页头对齐
  xl: "rounded-[12px]",
};

/** 头像决策纯函数（2026-12-14 终态）。
 * agent = 吉祥物脸（实色剪影 + 白眼睛，形状与颜色按名字固定）；
 * human = layer-3 淡灰底 + 墨字 monogram（600 字重、字号 = 容器 46%、CJK 半像素
 * 光学修正）。尺寸阶梯 sm=16 / md=28 / lg=32 / xl=48。零 React 依赖——规则层单测
 * 直接覆盖。 */
export function memberAvatarSpec(member: AvatarMember, size: AvatarSize = "md"): AvatarSpec {
  const isAgent = member.kind === "agent";
  // 名字兜底链：displayName → role → "?"——空名绝不渲染空头像
  const name = ((member.displayName ?? member.role) || "").toString();
  const box = size === "xl" ? "size-12" : size === "lg" ? "size-8" : size === "sm" ? "size-4" : "size-7";
  const className = ["flex", box, isAgent ? "" : _HUMAN_RADIUS[size], "flex-shrink-0", "items-center", "justify-center"]
    .filter(Boolean)
    .join(" ");
  const monogramClassName =
    size === "xl" || size === "lg"
      ? "select-none leading-none font-semibold tracking-[-0.02em] text-[15px] pt-[0.5px]"
      : size === "sm"
        ? "select-none leading-none font-semibold text-[9px]"
        : "select-none leading-none font-semibold tracking-[-0.02em] text-[13px] pt-[0.5px]";
  const xlMonogramClassName = "select-none leading-none font-semibold text-[20px]";
  if (!isAgent) {
    return {
      className,
      monogramClassName: size === "xl" ? xlMonogramClassName : monogramClassName,
      style: { backgroundColor: "var(--bg-layer-3, #e4e4e7)", color: "var(--text-primary, #101012)" },
      monogram: (name || "?").slice(0, 1).toUpperCase(),
      variant: "monogram",
      isAgent: false,
      face: null,
    };
  }
  return {
    className,
    monogramClassName,
    style: {},
    monogram: (name || "?").slice(0, 1).toUpperCase(),
    variant: "mascot",
    isAgent: true,
    face: agentFace(name),
  };
}
