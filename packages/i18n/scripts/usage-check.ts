/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 翻译键用法检查：代码里字面量写死的 i18n 键，必须在英文语言包里解析为一个
 * 字符串。
 *
 * 为什么需要：t() 不校验键——键不存在、或指向一组文案（对象）时，界面直接
 * 显示键名（`common.error`、`profile.stats.workload` 都这样上过线）。开发态
 * 只有一条控制台警告，测试和类型检查都拦不住。sync-check 只比较语言包之间
 * 是否一致，看不到「代码在用、语言包没有」这一类；本检查补上这一半。
 *
 * 用法：
 *   tsx packages/i18n/scripts/usage-check.ts          # 只报告
 *   tsx packages/i18n/scripts/usage-check.ts --ci     # 有问题退出码 1
 *
 * 覆盖范围：apps/* 下源码里的 `t("a.b.c")` / `translate("a.b.c")` 字面量键。
 * 动态拼接的键（模板字符串）无法静态判断，不在覆盖范围内。
 */

import fs from "node:fs";
import path from "node:path";
import { LOCALES_DIR, readJsonFile } from "./lib/locale-io.js";

const REPO_ROOT = path.resolve(import.meta.dirname, "../../..");
const APPS_DIR = path.join(REPO_ROOT, "apps");
const SCAN_EXTENSIONS = new Set([".ts", ".tsx"]);
const SKIP_DIRS = new Set(["node_modules", "build", "dist", ".next", ".react-router", ".turbo"]);
/** 与 app 内 useTranslation().t / translate 的调用形态一致：t("key") / translate("key") */
const CALL_PATTERN = /(?<![\w$.])(?:t|translate)\(\s*(["'])([a-z][a-z0-9]*(?:[._-][a-z0-9]+)+)\1/g;

interface Usage {
  key: string;
  location: string;
}

function* walk(dir: string): Generator<string> {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (!SKIP_DIRS.has(entry.name)) yield* walk(path.join(dir, entry.name));
    } else if (SCAN_EXTENSIONS.has(path.extname(entry.name)) && !/\.test\.tsx?$/.test(entry.name)) {
      yield path.join(dir, entry.name);
    }
  }
}

/** 收集代码里的字面量键用法（键 → 出现位置）。 */
function collectUsages(): Map<string, string[]> {
  const usages = new Map<string, string[]>();
  if (!fs.existsSync(APPS_DIR)) return usages;
  for (const file of walk(APPS_DIR)) {
    const lines = fs.readFileSync(file, "utf-8").split("\n");
    lines.forEach((line, index) => {
      for (const match of line.matchAll(CALL_PATTERN)) {
        const location = `${path.relative(REPO_ROOT, file)}:${index + 1}`;
        const key = match[2];
        usages.set(key, [...(usages.get(key) ?? []), location]);
      }
    });
  }
  return usages;
}

/** 英文语言包里每个键解析到的值类型；叶子统一记为 "string" 或 "object"。 */
function englishLeafTypes(): Map<string, "string" | "object"> {
  const types = new Map<string, "string" | "object">();
  const enDir = path.join(LOCALES_DIR, "en");
  for (const file of fs.readdirSync(enDir).filter((f) => f.endsWith(".json"))) {
    const data = readJsonFile(path.join(enDir, file));
    // 键路径上的每个中间节点也算「存在」——t() 取到它时拿到的是对象
    const mark = (obj: Record<string, unknown>, prefix: string) => {
      for (const [k, v] of Object.entries(obj)) {
        const full = prefix ? `${prefix}.${k}` : k;
        types.set(full, v !== null && typeof v === "object" && !Array.isArray(v) ? "object" : "string");
        if (types.get(full) === "object") mark(v as Record<string, unknown>, full);
      }
    };
    mark(data, "");
  }
  return types;
}

function fmt(n: number): string {
  return n.toLocaleString("en-US");
}

function main() {
  const ciMode = process.argv.includes("--ci");
  const leafTypes = englishLeafTypes();
  const usages = collectUsages();

  const missing: Usage[] = [];
  const notString: Usage[] = [];
  for (const [key, locations] of usages) {
    const type = leafTypes.get(key);
    if (type === undefined) missing.push({ key, location: locations.join(", ") });
    else if (type === "object") notString.push({ key, location: locations.join(", ") });
  }

  console.log("\n=== Usage Check Results ===\n");
  console.log(`  English keys: ${fmt(leafTypes.size)}`);
  console.log(`  Literal keys used in apps: ${fmt(usages.size)}`);
  console.log("");

  if (notString.length > 0) {
    console.log("--- Key resolves to a group, not a string (UI shows the key) ---\n");
    for (const { key, location } of notString.toSorted((a, b) => a.key.localeCompare(b.key))) {
      console.log(`  ${key}`);
      console.log(`    at ${location}`);
    }
    console.log("");
  }
  if (missing.length > 0) {
    console.log("--- Key missing from English locale (UI shows the key) ---\n");
    for (const { key, location } of missing.toSorted((a, b) => a.key.localeCompare(b.key))) {
      console.log(`  ${key}`);
      console.log(`    at ${location}`);
    }
    console.log("");
  }

  if (missing.length === 0 && notString.length === 0) {
    console.log("All literal keys used in apps resolve to strings. No issues found.");
    return;
  }
  if (ciMode) {
    console.error("CI mode: exiting with code 1 due to unusable keys.");
    process.exit(1);
  }
}

main();
