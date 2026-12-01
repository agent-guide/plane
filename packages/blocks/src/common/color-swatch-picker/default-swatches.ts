/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

/** 预设色板（2026-11-30 重设计，对齐 Linear/Radix 现代状态色系统）：
 *  - 色相环均匀铺开（相邻色相差 ≥25°），消除旧板「橙黄/薄荷绿/天蓝蓝」三对粘连；
 *  - 等权重：统一中饱和/明度（≈HSL 65%/52% 档），任一色块视觉重量一致；
 *  - 中饱和（非霓虹）：白底小圆点不刺眼，8% color-mix 底色也干净；
 *  - 收尾锌灰，承载 backlog/无色语义。
 * 旧板为 WordPress 系霓虹色（#FF6900 等），高亮低质且多对近似。 */
export const DEFAULT_SWATCH_COLORS: readonly string[] = [
  /* 2026-11-30 和谐化重调：彩度压进品牌 sage 的频段（S 28-38%），
   * 明度对齐 sage-700 深档——状态色与 zinc 墨阶/墨黑 CTA 同音量，
   * 保持 11 色相分离。旧值（Radix 高饱和系）彩度是界面的 20-30 倍，
   * 在哑光墨阶里显糖果感。 */
  "#ab4f48", // red
  "#b26a43", // orange
  "#a3803a", // amber
  "#4c8a63", // green
  "#357f72", // teal（品牌 sage 邻位）
  "#3d7e8e", // cyan
  "#4f7cad", // blue
  "#636b9e", // indigo
  "#7a68a0", // purple
  "#9d6390", // magenta
  "#6f6f76", // zinc（backlog/中性）
];
