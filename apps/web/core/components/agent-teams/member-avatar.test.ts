// Copyright © 2026 agent-guide contributors
// SPDX-License-Identifier: AGPL-3.0-only
/** MemberAvatar 身份规格测试（DESIGN.md Sage Presence Rule，12-12 终态）：
 * agent = sage-100 底 + 轨道徽记 glyph、human = zinc-100 底 + 墨字
 * monogram、统一圆角方形剪影、尺寸阶梯 md/lg、monogram 兜底链。
 * 测的是 memberAvatarSpec 纯决策函数（规则层单测约定，node 环境，
 * 与 agent-turn-trace.test.ts 同款形态）；渲染效果由截图验收另行覆盖。 */
import { describe, expect, it } from "vitest";
import { memberAvatarSpec } from "./avatar-identity";

describe("MemberAvatar 身份规格（12-12 终态）", () => {
  it("agent：sage-100 浅底 + glyph 变体（轨道徽记由组件渲染）", () => {
    const spec = memberAvatarSpec({ kind: "agent", role: "analyst", displayName: "通关助手" });
    expect(spec.style.backgroundColor).toBe("var(--sage-100)");
    expect(spec.variant).toBe("glyph");
    expect(spec.className).toContain("rounded-");
    expect(spec.className).not.toContain("rounded-full");
  });

  it("human：layer-3 淡灰底 + 墨字 monogram", () => {
    const spec = memberAvatarSpec({ kind: "human", role: "dev", displayName: "张三" });
    expect(spec.style.backgroundColor).toContain("bg-layer-3");
    expect(spec.style.color).toContain("text-primary");
    expect(spec.variant).toBe("monogram");
    expect(spec.monogram).toBe("张");
  });

  it("统一圆角方形剪影（与品牌块同形，md=8px/lg=9px）", () => {
    const md = memberAvatarSpec({ kind: "human", role: "dev", displayName: "李四" });
    const lg = memberAvatarSpec({ kind: "agent", role: "x", displayName: "通" }, "lg");
    expect(md.className).toContain("rounded-[8px]");
    expect(lg.className).toContain("rounded-[9px]");
  });

  it("尺寸阶梯 sm=16/md=28/lg=32", () => {
    const sm = memberAvatarSpec({ kind: "agent", role: "x", displayName: "X" }, "sm");
    const md = memberAvatarSpec({ kind: "agent", role: "x", displayName: "X" });
    const lg = memberAvatarSpec({ kind: "agent", role: "x", displayName: "X" }, "lg");
    expect(sm.className).toContain("size-4");
    expect(sm.className).toContain("rounded-[5px]");
    expect(md.className).toContain("size-7");
    expect(lg.className).toContain("size-8");
  });

  it("displayName 缺失时回退 role 首字符", () => {
    const spec = memberAvatarSpec({ kind: "human", role: "analyst" });
    expect(spec.monogram).toBe("A");
  });

  it("displayName 与 role 皆空时 monogram 兜底 '?'（绝不渲染空头像）", () => {
    const spec = memberAvatarSpec({ kind: "human", role: "" });
    expect(spec.monogram).toBe("?");
  });

  it("monogram 排印规格（半粗、46% 字号、CJK 光学修正）", () => {
    const md = memberAvatarSpec({ kind: "human", role: "dev", displayName: "张三" });
    const lg = memberAvatarSpec({ kind: "human", role: "x", displayName: "通" }, "lg");
    expect(md.monogramClassName).toContain("font-semibold");
    expect(md.monogramClassName).toContain("text-[13px]");
    expect(lg.monogramClassName).toContain("text-[15px]");
    expect(md.monogramClassName).toContain("pt-[0.5px]");
  });
});
