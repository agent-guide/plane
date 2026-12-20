/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 只看某张主卡的子工作项（issue-workflow-status-design §9）：主卡上的「查看子项」带
 * `?parent=<主卡>` 进入工作项页。这里把它落成取数参数并触发重取，同时在工具行下方显示
 * 一条可关闭的提示；关闭即恢复显示全部工作项。筛选只在当前页面有效，不写入用户的筛选配置。
 */
import { useEffect } from "react";
import { observer } from "mobx-react";
import { useParams, useSearchParams } from "next/navigation";
// i18n
import { useTranslation } from "@plane/i18n";
// hooks
import { useIssueDetail } from "@/hooks/store/use-issue-detail";
import { useIssues } from "@/hooks/store/use-issues";
import { EIssuesStoreType } from "@plane/types";
import { parentFilterStore } from "@/store/issue/parent-filter.store";

export const IssueParentFilterBar = observer(function IssueParentFilterBar() {
  const { t } = useTranslation();
  const searchParams = useSearchParams();
  const { workspaceSlug: slugParam, projectId } = useParams();
  const workspaceSlug = slugParam?.toString();
  const {
    issue: { getIssueById },
    fetchIssue,
  } = useIssueDetail();
  const { issues } = useIssues(EIssuesStoreType.PROJECT);
  const parentId = parentFilterStore.parentId;
  const urlParent = searchParams.get("parent");

  const reload = () => {
    if (!workspaceSlug || !projectId || !issues?.fetchIssues) return;
    issues.fetchIssues(workspaceSlug, projectId.toString(), "init-loader", { canGroup: true, perPageCount: 30 });
  };

  // 进入：记住主卡、重取列表并读取主卡标题；同时清参，避免刷新或返回时重复叠加。
  useEffect(() => {
    if (!urlParent || parentId === urlParent) return;
    parentFilterStore.setParentFilter(urlParent);
    reload();
    if (workspaceSlug && projectId) void fetchIssue(workspaceSlug, projectId.toString(), urlParent);
    const next = new URLSearchParams(searchParams.toString());
    next.delete("parent");
    window.history.replaceState(null, "", `?${next.toString()}`);
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- 参数出现即应用一次
  }, [urlParent]);

  // 离开工作项页即失效，筛选不会带到别的项目或别的页面。
  useEffect(() => () => parentFilterStore.setParentFilter(null), []);

  if (!parentId) return null;
  return (
    <div
      className="flex items-center justify-between gap-3 border-b border-subtle bg-layer-2 px-4 py-1.5 text-body-sm-regular text-secondary"
      data-testid="issue-parent-filter-bar"
    >
      <span className="truncate">{t("agent_teams_parent_filter", { name: getIssueById(parentId)?.name ?? "" })}</span>
      <button
        type="button"
        className="text-custom-primary-100 shrink-0 font-medium hover:underline"
        onClick={() => {
          parentFilterStore.setParentFilter(null);
          reload();
        }}
      >
        {t("agent_teams_parent_filter_clear")}
      </button>
    </div>
  );
});
