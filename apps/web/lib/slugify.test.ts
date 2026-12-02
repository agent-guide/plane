/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * slugify 单测——中文工作区名 400 修复的回归锁。
 */
import { describe, expect, it } from "vitest";

import { slugify } from "./slugify";

describe("slugify", () => {
  it("中文名 → 无声调拼音连字符（飞书惯例）", () => {
    expect(slugify("平台绑定测试区")).toBe("ping-tai-bang-ding-ce-shi-qu");
  });

  it("中英混排 → 拼音与拉丁词各自保留", () => {
    expect(slugify("测试 Workspace")).toBe("ce-shi-workspace");
  });

  it("纯拉丁维持原行为：小写 + 空白转连字符，非法字符剥离", () => {
    expect(slugify("My Team 2026")).toBe("my-team-2026");
    // 分隔符（./）转连字符；非分隔符的非法字符（!）剥除且不留连字符
    expect(slugify("a.b/c!d")).toBe("a-b-cd");
  });

  it("空串返回空（交由必填校验报错，不制造幽灵 slug）", () => {
    expect(slugify("")).toBe("");
    expect(slugify("   ")).toBe("");
  });

  it("纯符号名回退 ws-<短码>（保证能建区，用户可手改）", () => {
    const result = slugify("🎉✨###");
    expect(result).toMatch(/^ws-[a-z0-9]{6}$/);
  });

  it("超长中文名截断到 42 字符且尾连字符修剪", () => {
    const result = slugify("测".repeat(60));
    expect(result.length).toBeLessThanOrEqual(42);
    expect(result).not.toMatch(/-$/);
    expect(result.startsWith("ce-")).toBe(true);
  });
});
