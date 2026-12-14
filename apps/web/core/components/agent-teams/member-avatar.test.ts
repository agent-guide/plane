// Copyright © 2026 agent-guide contributors
// SPDX-License-Identifier: AGPL-3.0-only
/** MemberAvatar 身份规格测试（DESIGN.md The Agent Face Rule，2026-12-14 终态）：
 * agent = 吉祥物脸（形状 × 颜色，按名字固定分配，同名同脸）；human = 淡灰底 +
 * 墨字 monogram；尺寸阶梯 sm/md/lg/xl；名字兜底链。
 * 测的是 memberAvatarSpec 纯决策函数（规则层单测约定，node 环境，
 * 与 agent-turn-trace.test.ts 同款形态）；渲染效果由截图验收另行覆盖。 */
import { describe, expect, it } from "vitest";
import { AGENT_FACE_COLORS, AGENT_FACE_SHAPES, agentFace, memberAvatarSpec } from "./avatar-identity";

const SAMPLE_NAMES = [
  "通关助手",
  "执行员工",
  "制单员",
  "审单员",
  "报关员",
  "单证审校员",
  "任务单创建助手",
  "任务单新增报关记录",
  "任务单新增操作记录",
  "WMS入库计划单暂存",
  "出口报关单录入",
  "接口调用",
  "物流通关",
  "客服",
  "财务",
  "内容运营",
  "产品研发",
  "admin",
  "测试员工",
];

describe("数字员工的脸（形状 × 颜色，按名字固定）", () => {
  it("agent：mascot 变体 + 一张脸；不再带青绿底色（sage 退回状态色）", () => {
    const spec = memberAvatarSpec({ kind: "agent", role: "analyst", displayName: "通关助手" });
    expect(spec.variant).toBe("mascot");
    expect(spec.face).not.toBeNull();
    expect(Object.keys(spec.style)).toHaveLength(0);
  });

  it("同名同脸：名字、角色、尺寸怎么变，脸都不变", () => {
    const a = memberAvatarSpec({ kind: "agent", role: "analyst", displayName: "通关助手" });
    const b = memberAvatarSpec({ kind: "agent", role: "worker", displayName: "通关助手" }, "xl");
    const c = memberAvatarSpec({ kind: "agent", role: "", displayName: " 通关助手 " }, "sm");
    expect(a.face).toEqual(b.face);
    expect(a.face).toEqual(c.face);
  });

  it("名字缺失时回退角色名；都缺失时回退 '?'（绝不渲染空头像）", () => {
    const byRole = memberAvatarSpec({ kind: "agent", role: "审单员" });
    expect(byRole.face).toEqual(agentFace("审单员"));
    const none = memberAvatarSpec({ kind: "agent", role: "" });
    expect(none.face).toEqual(agentFace("?"));
  });

  it("脸只取自调色板与形状库（规范外不存在第三种值）", () => {
    const shapeIds = new Set(AGENT_FACE_SHAPES.map((s) => s.id));
    const colors = new Set(AGENT_FACE_COLORS);
    for (const name of SAMPLE_NAMES) {
      const { shapeId, color } = agentFace(name);
      expect(shapeIds.has(shapeId)).toBe(true);
      expect(colors.has(color)).toBe(true);
    }
  });

  it("调色板不含 sage 色相（青绿是状态色，不进身份）", () => {
    for (const color of AGENT_FACE_COLORS) {
      const hue = Number(/oklch\([\d.]+ [\d.]+ (\d+)\)/.exec(color)?.[1]);
      expect(Number.isFinite(hue)).toBe(true);
      expect(hue < 160 || hue > 185).toBe(true);
    }
  });

  it("不同员工拿得到不同的脸：20 个名字至少 12 种组合、形状与颜色都用得上多种", () => {
    const faces = SAMPLE_NAMES.map((n) => agentFace(n));
    const combos = new Set(faces.map((f) => `${f.shapeId}|${f.color}`));
    expect(combos.size).toBeGreaterThanOrEqual(12);
    expect(new Set(faces.map((f) => f.shapeId)).size).toBeGreaterThanOrEqual(5);
    expect(new Set(faces.map((f) => f.color)).size).toBeGreaterThanOrEqual(6);
  });
});

describe("人类成员（灰底墨字，与彩色脸形成第二重区分）", () => {
  it("human：layer-3 淡灰底 + 墨字 monogram", () => {
    const spec = memberAvatarSpec({ kind: "human", role: "dev", displayName: "张三" });
    expect(spec.style.backgroundColor).toContain("bg-layer-3");
    expect(spec.style.color).toContain("text-primary");
    expect(spec.variant).toBe("monogram");
    expect(spec.face).toBeNull();
    expect(spec.monogram).toBe("张");
  });

  it("displayName 缺失时回退 role 首字符；皆空时回退 '?'", () => {
    expect(memberAvatarSpec({ kind: "human", role: "analyst" }).monogram).toBe("A");
    expect(memberAvatarSpec({ kind: "human", role: "" }).monogram).toBe("?");
  });

  it("monogram 排印规格（半粗、随尺寸阶梯）", () => {
    const md = memberAvatarSpec({ kind: "human", role: "dev", displayName: "张三" });
    const lg = memberAvatarSpec({ kind: "human", role: "x", displayName: "通" }, "lg");
    const xl = memberAvatarSpec({ kind: "human", role: "x", displayName: "通" }, "xl");
    expect(md.monogramClassName).toContain("font-semibold");
    expect(md.monogramClassName).toContain("text-[13px]");
    expect(lg.monogramClassName).toContain("text-[15px]");
    expect(xl.monogramClassName).toContain("text-[20px]");
  });
});

describe("尺寸与剪影", () => {
  it("尺寸阶梯 sm=16 / md=28 / lg=32 / xl=48，两类成员一致", () => {
    const box = { sm: "size-4", md: "size-7", lg: "size-8", xl: "size-12" } as const;
    for (const [size, cls] of Object.entries(box)) {
      expect(memberAvatarSpec({ kind: "agent", role: "x", displayName: "X" }, size as "sm").className).toContain(cls);
      expect(memberAvatarSpec({ kind: "human", role: "x", displayName: "X" }, size as "sm").className).toContain(cls);
    }
  });

  it("人类是圆角方形容器；数字员工的脸自带形状，容器不再加圆角底板", () => {
    const human = memberAvatarSpec({ kind: "human", role: "x", displayName: "X" }, "xl").className;
    const agent = memberAvatarSpec({ kind: "agent", role: "x", displayName: "X" }, "xl").className;
    expect(human).toContain("rounded-[12px]");
    expect(agent).not.toContain("rounded-");
  });
});
