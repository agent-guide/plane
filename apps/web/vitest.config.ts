/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * web 单测（2026-12-01 起步）：先覆盖纯函数层（对账/态机等无 React 依赖的
 * 规则代码）——竞态类 bug 的回归保护。组件测试等仓库引入 jsdom 环境后再扩展。
 */
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["core/**/*.test.ts", "components/**/*.test.ts", "hooks/**/*.test.ts", "lib/**/*.test.ts"],
    environment: "node",
  },
});
