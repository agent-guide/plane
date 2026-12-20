/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { useParams } from "next/navigation";
import useSWR from "swr";
// plane constants
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { ISSUE_DISPLAY_FILTERS_BY_PAGE } from "@plane/constants";
import { EIssueLayoutTypes, EIssuesStoreType } from "@plane/types";
import { Spinner } from "@plane/blocks/spinner";
// components
import { ProjectLevelWorkItemFiltersHOC } from "@/components/work-item-filters/filters-hoc/project-level";
import { WorkItemFiltersRow } from "@/components/work-item-filters/filters-row";
// ui
/* Element tier on purpose: components/button 的类型 omit children（窄屏短文案
   需要两段 span 切换），与页头原实现同款。 */
import { Button } from "@makeplane/propel/elements/button";
import { useTranslation } from "@plane/i18n";
// hooks
import { useCommandPalette } from "@/hooks/store/use-command-palette";
import { useIssues } from "@/hooks/store/use-issues";
import { useProject } from "@/hooks/store/use-project";
import { useUserPermissions } from "@/hooks/store/user";
import { IssuesStoreContext } from "@/hooks/use-issue-layout-store";
// components
import { HeaderFilters } from "@/components/issues/filters";
// local imports
import { IssuePeekOverview } from "../../peek-overview";
import { IssueStateDeepLink } from "@/components/issues/issue-state-deep-link";
import { IssueParentFilterBar } from "@/components/issues/issue-parent-filter-bar";
import { CalendarLayout } from "../calendar/roots/project-root";
import { BaseGanttRoot } from "../gantt";
import { KanBanLayout } from "../kanban/roots/project-root";
import { ListLayout } from "../list/roots/project-root";
import { ProjectSpreadsheetLayout } from "../spreadsheet/roots/project-root";

function ProjectIssueLayout(props: { activeLayout: EIssueLayoutTypes | undefined }) {
  switch (props.activeLayout) {
    case EIssueLayoutTypes.LIST:
      return <ListLayout />;
    case EIssueLayoutTypes.KANBAN:
      return <KanBanLayout />;
    case EIssueLayoutTypes.CALENDAR:
      return <CalendarLayout />;
    case EIssueLayoutTypes.GANTT:
      return <BaseGanttRoot />;
    case EIssueLayoutTypes.SPREADSHEET:
      return <ProjectSpreadsheetLayout />;
    default:
      return null;
  }
}

export const ProjectLayoutRoot = observer(function ProjectLayoutRoot() {
  // router
  const { workspaceSlug: routerWorkspaceSlug, projectId: routerProjectId } = useParams();
  const workspaceSlug = routerWorkspaceSlug ? routerWorkspaceSlug.toString() : undefined;
  const projectId = routerProjectId ? routerProjectId.toString() : undefined;
  // hooks
  const { issues, issuesFilter } = useIssues(EIssuesStoreType.PROJECT);
  const { getProjectById } = useProject();
  const { allowPermissions } = useUserPermissions();
  const { toggleCreateIssueModal } = useCommandPalette();
  const { t } = useTranslation();
  // derived values
  const workItemFilters = projectId ? issuesFilter?.getIssueFilters(projectId) : undefined;
  const activeLayout = workItemFilters?.displayFilters?.layout;
  // 工具条常驻控件簇（2026-12-01 页头定案：布局/显示/分析/筛选入口唯一居所 =
  // 工具条右端；筛选行隐藏时控件仍在，不再依赖页头，避免功能死锁）。
  const projectDetails = projectId ? getProjectById(projectId) : undefined;
  const canUserCreateIssue = allowPermissions(
    [EUserPermissions.ADMIN, EUserPermissions.MEMBER],
    EUserPermissionsLevel.PROJECT
  );

  useSWR(
    workspaceSlug && projectId ? `PROJECT_ISSUES_${workspaceSlug}_${projectId}` : null,
    async () => {
      if (workspaceSlug && projectId) {
        await issuesFilter?.fetchFilters(workspaceSlug, projectId);
      }
    },
    { revalidateIfStale: false, revalidateOnFocus: false }
  );

  if (!workspaceSlug || !projectId || !workItemFilters) return <></>;
  return (
    <IssuesStoreContext.Provider value={EIssuesStoreType.PROJECT}>
      <ProjectLevelWorkItemFiltersHOC
        enableSaveView
        entityType={EIssuesStoreType.PROJECT}
        entityId={projectId}
        filtersToShowByLayout={ISSUE_DISPLAY_FILTERS_BY_PAGE.issues.filters}
        initialWorkItemFilters={workItemFilters}
        updateFilters={issuesFilter?.updateFilterExpression.bind(issuesFilter, workspaceSlug, projectId)}
        projectId={projectId}
        workspaceSlug={workspaceSlug}
      >
        {({ filter: projectWorkItemsFilter }) => (
          <div className="relative flex h-full w-full flex-col overflow-hidden">
            {/* 状态深链（概览计数跳转，#4）：实例就绪后应用一次 */}
            <IssueStateDeepLink filter={projectWorkItemsFilter ?? null} />
            <IssueParentFilterBar />
            {/* data-board-toolbar：工具行样式作用域锚点（theme-uikit.css 毯式幽灵化） */}
            {projectWorkItemsFilter && (
              <div data-board-toolbar className="sticky top-0 z-[3] bg-white/80 backdrop-blur-md">
                <WorkItemFiltersRow
                  filter={projectWorkItemsFilter}
                  endSlot={
                    workspaceSlug && projectId ? (
                      <>
                        <HeaderFilters
                          currentProjectDetails={projectDetails}
                          projectId={projectId}
                          workspaceSlug={workspaceSlug}
                          canUserCreateIssue={canUserCreateIssue}
                        />
                        {/* 新建主钮并入命令行（2026-12-01 单一右锚定案）：页头
                            整行撤销，动作贴近工作区；发丝分隔线隔开「呈现控制」
                            与「实体动作」，墨色主钮是行内唯一实体。 */}
                        {canUserCreateIssue && (
                          <>
                            <span aria-hidden className="mx-1 h-4 w-px shrink-0 bg-subtle" />
                            <Button
                              variant="primary"
                              size="lg"
                              stretch="auto"
                              type="button"
                              onClick={() => {
                                toggleCreateIssueModal(true, EIssuesStoreType.PROJECT);
                              }}
                            >
                              <div className="block sm:hidden">{t("issue.label", { count: 1 })}</div>
                              <div className="hidden sm:block">{t("issue.add.label")}</div>
                            </Button>
                          </>
                        )}
                      </>
                    ) : null
                  }
                />
              </div>
            )}
            <div className="relative h-full w-full overflow-auto bg-white">
              {/* mutation loader */}
              {issues?.getIssueLoader() === "mutation" && (
                <div className="shadow-sm fixed top-[70px] right-[20px] z-50 flex h-[40px] w-[40px] items-center justify-center rounded-sm bg-layer-1">
                  <Spinner className="h-4 w-4" />
                </div>
              )}
              <ProjectIssueLayout activeLayout={activeLayout} />
            </div>
            {/* peek overview */}
            <IssuePeekOverview />
          </div>
        )}
      </ProjectLevelWorkItemFiltersHOC>
    </IssuesStoreContext.Provider>
  );
});
