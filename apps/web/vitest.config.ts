/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * web 单测（2026-12-01 起步）：先覆盖纯函数层（对账/态机等无 React 依赖的
 * 规则代码）——竞态类 bug 的回归保护。组件测试等仓库引入 jsdom 环境后再扩展。
 */
import path from "node:path";
import { defineConfig } from "vitest/config";

export default defineConfig({
  resolve: {
    // 与 tsconfig paths 同源（@/* → apps/web 根与 ./core/*）——2026-12-12 起
    // agent-teams 组件的规则函数（memberAvatarSpec 等）进规则层单测，
    // 组件经 @/ 别名引 helper/tool 等模块，无别名则 vitest 解析失败
    alias: {
      "@": path.resolve(__dirname),
      "@plane/i18n": path.resolve(__dirname, "../i18n"), // 指包根（main=dist 构建产物）
    },
  },
  test: {
    include: ["core/**/*.test.ts", "components/**/*.test.ts", "hooks/**/*.test.ts", "lib/**/*.test.ts"],
    environment: "node",
  },
});
