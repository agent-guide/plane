/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 工作区 slug 生成（2026-12-02：中文工作区名 400 修复）。
 *
 * 现状缺陷：名称→slug 只做小写+空格转连字符，中文名原样透传——后端
 * slug 校验（字母/数字/下划线/连字符）直接 400，中文用户建区必失败。
 *
 * 修复口径（对标飞书/Lark 的中文产品惯例）：
 * - 含 CJK：转无声调拼音连字符拼接（「平台绑定测试区」→ ping-tai-bang-ding-ce-shi-qu）；
 * - 纯拉丁：维持原行为（小写、空白转连字符），顺带剥离非法字符；
 * - 结果为空（纯符号名）：回退 ws-<随机短码>，用户可手改；
 * - 上限 42 字符（Plane slug 字段约束内留余量），尾连字符修剪。
 * 用户手填 slug 时同样过本函数——输入态即时清洗而非提交才报错。
 */
import { pinyin } from "pinyin-pro";

const MAX_SLUG_LENGTH = 42;

export const slugify = (name: string): string => {
  const source = name.toLocaleLowerCase().trim();
  if (!source) return "";
  const base = /[一-鿿]/.test(source)
    ? pinyin(source, { toneType: "none", type: "array", nonZh: "consecutive" }).join("-")
    : source;
  const slug = base
    // 分隔符类字符（空白/点/下划线/斜杠）转连字符，其余非法字符直接剥离
    .replace(/[\s._/-]+/g, "-")
    .replace(/[^a-z0-9-]/g, "")
    .replace(/-+/g, "-")
    .replace(/^-+/, "")
    .slice(0, MAX_SLUG_LENGTH)
    .replace(/-+$/, "");
  if (slug) return slug;
  // 纯符号/表情名：拼音与剥离后皆空——回退短码，保住「能建」
  return `ws-${Math.random().toString(36).slice(2, 8)}`;
};
