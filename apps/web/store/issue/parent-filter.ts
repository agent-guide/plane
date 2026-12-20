/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 「只看某张主卡的子工作项」（issue-workflow-status-design §9）：主卡上的「查看子项」带
 * `?parent=<主卡>` 进入工作项页。网址是唯一依据——每次取数都从当前网址读，
 * 刷新、前进后退、页面重新挂载都不会丢；离开这个页面网址里没有它，自然就不生效，
 * 不需要任何会在卸载时被清掉的页面级状态。
 */
export const PARENT_FILTER_PARAM = "parent";

/** The parent a `?parent=` on the current page restricts the list to, if any. */
export function parentFilterFromUrl(): string | null {
  if (typeof window === "undefined") return null;
  return new URLSearchParams(window.location.search).get(PARENT_FILTER_PARAM);
}
