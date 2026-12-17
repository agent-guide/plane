/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 */

export type RedoAction = "redo_content" | "redispatch";

export function suggestRedoAction(reason: string): RedoAction | null {
  const text = reason.trim().toLocaleLowerCase();
  if (!text) return null;
  if (/(分派|分支|路径|路线|流向|route|branch|dispatch)/.test(text)) return "redispatch";
  if (/(金额|内容|重新生成|修改)/.test(text)) return "redo_content";
  return null;
}
