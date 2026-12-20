/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 只看某张主卡的子工作项（issue-workflow-status-design §9）：主卡上的「查看子项」带
 * `?parent=<主卡>` 进入工作项页。过滤始终以网址为依据（见 parent-filter.ts），这里只做
 * 两件事：告诉用户现在看的是哪张主卡的子项，并提供「显示全部工作项」把网址里的参数去掉。
 */
import { useEffect, useRef } from "react";
import { observer } from "mobx-react";
import { useParams, useSearchParams } from "next/navigation";
// i18n
import { useTranslation } from "@plane/i18n";
// hooks
import { useAppRouter } from "@/hooks/use-app-router";
import { useIssueDetail } from "@/hooks/store/use-issue-detail";
import { useIssues } from "@/hooks/store/use-issues";
import { EIssuesStoreType } from "@plane/types";
import { PARENT_FILTER_PARAM } from "@/store/issue/parent-filter";

export const IssueParentFilterBar = observer(function IssueParentFilterBar() {
  const { t } = useTranslation();
  const router = useAppRouter();
  const searchParams = useSearchParams();
  const { workspaceSlug: slugParam, projectId } = useParams();
  const workspaceSlug = slugParam?.toString();
  const parentId = searchParams.get(PARENT_FILTER_PARAM);
  const {
    issue: { getIssueById },
    fetchIssue,
  } = useIssueDetail();
  const { issues } = useIssues(EIssuesStoreType.PROJECT);
  // The page's own first read already uses the URL. Only a later change (showing everything
  // again) needs a second read, this time without the parent.
  const mounted = useRef(false);

  useEffect(() => {
    if (!workspaceSlug || !projectId) return;
    if (parentId) void fetchIssue(workspaceSlug, projectId.toString(), parentId);
    if (mounted.current) issues?.fetchIssues(workspaceSlug, projectId.toString(), "init-loader", { canGroup: true, perPageCount: 30 });
    mounted.current = true;
    // Runs when the parent on the URL changes: entering the filtered view and leaving it.
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- deliberately keyed to the URL only
  }, [parentId, workspaceSlug, projectId]);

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
          const next = new URLSearchParams(searchParams.toString());
          next.delete(PARENT_FILTER_PARAM);
          const query = next.toString();
          router.replace(`/${workspaceSlug}/projects/${projectId}/issues/${query ? `?${query}` : ""}`);
        }}
      >
        {t("agent_teams_parent_filter_clear")}
      </button>
    </div>
  );
});
