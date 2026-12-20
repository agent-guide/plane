/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 「只看某张主卡的子工作项」（issue-workflow-status-design §9）：主卡上的「查看子项」
 * 带 `?parent=<主卡>` 进入工作项页，这里记住它，由项目筛选的取数参数带上，并强制显示子工作项。
 * 只在当前页面有效，离开工作项页即清空，不写入用户的筛选配置。
 */
class ParentFilterStore {
  parentId: string | null = null;

  setParentFilter(parentId: string | null) {
    this.parentId = parentId;
  }
}

export const parentFilterStore = new ParentFilterStore();
