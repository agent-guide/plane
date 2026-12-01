/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useState } from "react";
import { observer } from "mobx-react";
import { useParams, usePathname, useRouter } from "next/navigation";
import {
  ArchiveOutline,
  LinkOutline,
  LogOutOutline,
  MoreHorizontalOutline,
  SettingsOutline,
} from "@makeplane/propel/icons";
// plane imports
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { Logo } from "@plane/blocks/emoji-icon-picker";
import { IconButton } from "@makeplane/propel/components/icon-button";
import { Icon } from "@makeplane/propel/components/icon";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@makeplane/propel/components/menu";
import { cn } from "@plane/utils";
// components
import { getTabUrl } from "@/components/navigation/tab-navigation-utils";
import { GitBranch } from "lucide-react";
import { LeaveProjectModal } from "@/components/project/leave-project-modal";
import { PublishProjectModal } from "@/components/project/publish-project/modal";
// hooks
import { useAppTheme } from "@/hooks/store/use-app-theme";
import { useCommandPalette } from "@/hooks/store/use-command-palette";
import { useProject } from "@/hooks/store/use-project";
import { useUserPermissions } from "@/hooks/store/user";
import { useProjectNavigationPreferences } from "@/hooks/use-navigation-preferences";
// 统一行组件（2026-11-30 收敛）：项目行与团队行复用同一 SidebarDraggableRow
//（拖拽排序 / 手风琴子菜单 / 行几何全部同源），本组件只保留项目域的差异：
// 菜单/弹层/高亮白卡/默认 tab 跳转。
import { SidebarDraggableRow } from "@/components/sidebar/sidebar-draggable-row";
import { teamInk } from "@/core/components/agent-teams/helper";
// local imports
import { ProjectNavigation } from "./project-navigation";

type Props = {
  projectId: string;
  handleCopyText: () => void;
  handleOnProjectDrop?: (
    sourceId: string | undefined,
    destinationId: string | undefined,
    shouldDropAtEnd: boolean
  ) => void;
  projectListType: "JOINED" | "FAVORITES";
  disableDrag?: boolean;
  disableDrop?: boolean;
  isLastChild: boolean;
  renderInExtendedSidebar?: boolean;
};

/** 项目流程库入口（Agent Teams extension，2026-10-29 方案 A）：与「工作项」
 * 对称的子菜单项，直达项目流程库；文案复用既有 agent_teams_workflows_title。 */
const PROJECT_WORKFLOW_NAV_ITEM = (workspaceSlug: string, projectId: string) => [
  {
    i18n_key: "agent_teams_workflows_title",
    key: "workflows",
    name: "Workflows",
    href: `/${workspaceSlug}/projects/${projectId}/workflows`,
    icon: GitBranch,
    access: [EUserPermissions.ADMIN, EUserPermissions.MEMBER, EUserPermissions.GUEST],
    shouldRender: true,
    sortOrder: 1.5,
  },
];

export const SidebarProjectsListItem = observer(function SidebarProjectsListItem(props: Props) {
  const {
    projectId,
    handleCopyText,
    disableDrag,
    disableDrop,
    isLastChild,
    handleOnProjectDrop,
    projectListType,
  } = props;
  // store hooks
  const { t } = useTranslation();
  const { getPartialProjectById } = useProject();
  const { allowPermissions } = useUserPermissions();
  const { getIsProjectListOpen, toggleProjectListOpen } = useCommandPalette();
  const { preferences: projectPreferences } = useProjectNavigationPreferences();
  const { isExtendedProjectSidebarOpened, toggleExtendedProjectSidebar, toggleSidebar, toggleAnySidebarDropdown } =
    useAppTheme();

  // states
  const [leaveProjectModalOpen, setLeaveProjectModal] = useState(false);
  const [publishModalOpen, setPublishModal] = useState(false);
  const [isMenuActive, setIsMenuActive] = useState(false);
  const isProjectListOpen = getIsProjectListOpen(projectId);
  // router
  const { workspaceSlug } = useParams();
  /* 当前项目 id 从路径解析（2026-12-01 修复）：useParams() 在本路由层
     取不到 projectId（返回 undefined），导致「当前项目」永远不成立——
     手风琴模式没有高亮块兜底，父行完全没有当前标记。路径解析稳定可靠。 */
  const pathname = usePathname();
  const URLProjectId = pathname?.split("/projects/")[1]?.split("/")[0];
  const router = useRouter();
  // derived values
  const project = getPartialProjectById(projectId);


  // fork 定案（2026-11-30 修正落地）：项目名点击 = 概览页——此前走用户
  // default_tab 偏好，默认 tab 即当前页时点击表现为「没反应」。
  const overviewUrl = project ? getTabUrl(workspaceSlug.toString(), project.id, "overview") : "";

  // toggle project list open
  const setIsProjectListOpen = (value: boolean) => toggleProjectListOpen(projectId, value);
  // auth
  const isAdmin = allowPermissions(
    [EUserPermissions.ADMIN],
    EUserPermissionsLevel.PROJECT,
    workspaceSlug.toString(),
    project?.id
  );
  const isAuthorized = allowPermissions(
    [EUserPermissions.ADMIN, EUserPermissions.MEMBER],
    EUserPermissionsLevel.PROJECT,
    workspaceSlug.toString(),
    project?.id
  );

  const handleLeaveProject = () => {
    setLeaveProjectModal(true);
  };

  // 菜单开合期间锁住侧栏滚动穿透（老行为保留）
  useEffect(() => {
    toggleAnySidebarDropdown(isMenuActive);
  }, [isMenuActive, toggleAnySidebarDropdown]);

  if (!project) return null;

  const isAccordionMode = projectPreferences.navigationMode === "ACCORDION";

  const handleItemClick = () => {
    // fork 定案：项目名点击 = 打开项目概览页（手风琴模式下展开/收起由行尾箭头承担）
    router.push(overviewUrl);
    // the sidebar overlays the page on mobile, so collapse it once a project is opened
    if (window.innerWidth < 768) toggleSidebar(true);
    // close the extended sidebar if it is open
    if (isExtendedProjectSidebarOpened && !isAccordionMode) {
      toggleExtendedProjectSidebar(false);
    }
  };

  const shouldHighlightProject = URLProjectId === project?.id && projectPreferences.navigationMode !== "ACCORDION";

  return (
    <>
      <PublishProjectModal isOpen={publishModalOpen} projectId={projectId} onClose={() => setPublishModal(false)} />
      <LeaveProjectModal project={project} isOpen={leaveProjectModalOpen} onClose={() => setLeaveProjectModal(false)} />
      <SidebarDraggableRow
        rowId={projectId}
        dragInstanceId="PROJECTS"
        href={overviewUrl}
        title={project.name}
        leading={
          /* 标识降维（2026-11-30，Linear 式 swatch）：16px 纯色采样块——颜色承担
           * 「这是哪个项目」，身份由文字承担；色取项目名 hash 墨色（与团队行同源）。 */
          <span
            /* 14px（2026-12-01 对位）：与行首图标同宽——色块/图标/文字列
               三者在导航组与项目组之间严格同一竖线，不再有 2px 抖动。 */
            className="size-3.5 shrink-0 rounded-[4.5px]"
            style={{ backgroundColor: teamInk(project.name) }}
            aria-hidden
          />
        }
        dragPreview={
          <div className="flex items-center gap-1.5">
            <Logo logo={project.logo_props} size={14} />
            <p className="truncate text-secondary">{project.name}</p>
          </div>
        }
        actions={
          <div
            className={cn(
              "pointer-events-none flex-shrink-0 opacity-0 group-focus-within/draggable-row:pointer-events-auto group-focus-within/draggable-row:opacity-100 group-hover/draggable-row:pointer-events-auto group-hover/draggable-row:opacity-100",
              { "pointer-events-auto opacity-100": isMenuActive }
            )}
          >
            <Menu onOpenChange={setIsMenuActive}>
              <MenuTrigger
                render={
                  <IconButton
                    variant="ghost"
                    size="xs"
                    icon={<Icon icon={MoreHorizontalOutline} />}
                    aria-label={t("aria_labels.projects_sidebar.toggle_quick_actions_menu")}
                    render={<button type="button" className="text-placeholder" />}
                  />
                }
              />
              <MenuContent side="bottom" align="start">
                {/* TODO: Removed is_favorite logic due to the optimization in projects API */}
                <MenuItem icon={<Icon icon={LinkOutline} />} label={t("copy_link")} onClick={handleCopyText} />
                {isAuthorized && (
                  <MenuItem
                    icon={<Icon icon={ArchiveOutline} />}
                    label={t("archives")}
                    onClick={() => {
                      router.push(`/${workspaceSlug}/projects/${project?.id}/archives/issues`);
                    }}
                  />
                )}
                <MenuItem
                  icon={<Icon icon={SettingsOutline} />}
                  label={t("settings")}
                  onClick={() => {
                    router.push(`/${workspaceSlug}/settings/projects/${project?.id}`);
                  }}
                />
                {/* leave project */}
                {!isAuthorized && (
                  <MenuItem
                    icon={<Icon icon={LogOutOutline} />}
                    label={t("leave_project")}
                    onClick={handleLeaveProject}
                  />
                )}
              </MenuContent>
            </Menu>
          </div>
        }
        isRouteActive={URLProjectId === project?.id}
        highlight={shouldHighlightProject}
        highlightClassName="bg-white shadow-[0_0_0_1px_#e4e4e7]"
        ariaCurrent={shouldHighlightProject}
        isLastChild={isLastChild}
        disableDrag={disableDrag}
        disableDrop={disableDrop}
        onReorder={handleOnProjectDrop}
        onNavigate={handleItemClick}
        open={isProjectListOpen}
        onOpenChange={setIsProjectListOpen}
        collapsible={isAccordionMode}
        submenu={
          <ProjectNavigation
            workspaceSlug={workspaceSlug.toString()}
            projectId={projectId.toString()}
            additionalNavigationItems={PROJECT_WORKFLOW_NAV_ITEM}
          />
        }
      />
    </>
  );
});
