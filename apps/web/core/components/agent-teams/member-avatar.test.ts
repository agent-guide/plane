// Copyright © 2026 agent-guide contributors
// SPDX-License-Identifier: AGPL-3.0-only
/** MemberAvatar 身份色规格测试（visual-quality-upgrade-design §7.3）：
 * 人 = teamAccent 哈希身份色（确定性、复用 12 色板）、agent = sage 家族、
 * 形状语义人圆/agent 方、尺寸阶梯 md/lg、同对象恒同色。
 * 测的是 memberAvatarSpec 纯决策函数（规则层单测约定，node 环境，
 * 与 agent-turn-trace.test.ts 同款形态）；渲染效果由截图验收另行覆盖。 */
import { describe, expect, it } from "vitest";
import { memberAvatarSpec } from "./avatar-identity";

describe("MemberAvatar 身份色体系", () => {
  it("人类成员：teamAccent 哈希身份色底 + 圆形 + 首字母", () => {
    const spec = memberAvatarSpec({ kind: "human", role: "dev", displayName: "张三" });
    expect(spec.className).toContain("rounded-full");
    expect(spec.style.backgroundColor).toBeTruthy();
    expect(spec.monogram).toBe("张");
  });

  it("agent 成员：sage 青绿家族 macaron + 方形", () => {
    const spec = memberAvatarSpec({ kind: "agent", role: "analyst", displayName: "单证审核员DS4" });
    expect(spec.className).toContain("rounded-md");
    expect(spec.className).toContain("bg-sage-100");
    expect(spec.className).toContain("text-sage-700");
    expect(spec.monogram).toBe("单");
  });

  it("同一对象恒同色（确定性分配）", () => {
    const bg1 = memberAvatarSpec({ kind: "human", role: "dev", displayName: "李四" }).style.backgroundColor;
    const bg2 = memberAvatarSpec({ kind: "human", role: "dev", displayName: "李四" }).style.backgroundColor;
    expect(bg1).toBe(bg2);
  });

  it("不同人哈希散度覆盖色板（≥4 色）", () => {
    const names = ["张三", "李四", "王五", "赵六", "钱七", "孙八", "周九", "吴十", "郑一", "王二", "冯三", "陈四"];
    const colors = new Set(
      names.map((n) => memberAvatarSpec({ kind: "human", role: "dev", displayName: n }).style.backgroundColor)
    );
    expect(colors.size).toBeGreaterThanOrEqual(4);
  });

  it("lg 尺寸阶梯", () => {
    const spec = memberAvatarSpec({ kind: "agent", role: "analyst", displayName: "X" }, "lg");
    expect(spec.className).toContain("size-8");
  });

  it("displayName 缺失时回退 role 首字符", () => {
    const spec = memberAvatarSpec({ kind: "agent", role: "analyst" });
    expect(spec.monogram).toBe("A");
  });
});
