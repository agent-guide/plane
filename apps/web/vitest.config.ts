/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * web 单测：规则层 + 组件真实渲染（renderToStaticMarkup）。
 * - @/ 双根解析（web 根与 core 根），与 tsconfig paths 一致——此前单根别名导致
 *   引了组件的测试解析失败（12-29 实证）；
 * - @plane/i18n 用 test/shims/plane-i18n（zh-CN 文案 + 参数替换）：生产 i18next-icu
 *   的加载链路不进单测进程，组件传参与文案正确性由语言包直读保证；
 * - next/link、next/navigation 用轻量替身（fork 是 React Router，组件只取路径与跳转）。
 */
import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vitest/config";

const exts = ["", ".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx", "/index.js"];
function resolveAt(source: string) {
  if (!source.startsWith("@/")) return null;
  const rest = source.slice(2);
  for (const base of [__dirname, path.join(__dirname, "core")]) {
    for (const ext of exts) {
      const candidate = path.join(base, rest) + ext;
      if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate;
    }
  }
  return null;
}

export default defineConfig({
  plugins: [{ name: "at-dual-root", resolveId: resolveAt }],
  resolve: {
    alias: {
      "@plane/i18n": path.resolve(__dirname, "test/shims/plane-i18n.ts"),
      "next/link": path.resolve(__dirname, "test/shims/next-link.tsx"),
      "next/navigation": path.resolve(__dirname, "test/shims/next-navigation.ts"),
    },
  },
  esbuild: { jsx: "automatic" },
  test: {
    include: ["core/**/*.test.ts", "components/**/*.test.ts", "hooks/**/*.test.ts", "lib/**/*.test.ts"],
    environment: "node",
  },
});
