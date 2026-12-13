/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { isEmpty } from "lodash-es";
import { observer } from "mobx-react";
import { useParams, usePathname } from "next/navigation";
// plane helpers
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
// components
import { SidebarWrapper } from "@/components/sidebar/sidebar-wrapper";
import { SidebarAgentTeamsList } from "@/components/workspace/sidebar/agent-teams-list";
import { SidebarFavoritesMenu } from "@/components/workspace/sidebar/favorites/favorites-menu";
import { AgentChatSidebar } from "@/components/agent-teams/chat/sidebars";
import { isChatPath } from "@/components/agent-teams/helper";
import { SidebarProjectsList } from "@/components/workspace/sidebar/projects-list";
import { SidebarQuickActions } from "@/components/workspace/sidebar/quick-actions";
import { SidebarMenuItems } from "@/components/workspace/sidebar/sidebar-menu-items";
// hooks
import { useSidebarView } from "@/lib/sidebar-view";
import { useFavorite } from "@/hooks/store/use-favorite";
import { useUserPermissions } from "@/hooks/store/user";
import { useWorkspace } from "@/hooks/store/use-workspace";

export const AppSidebar = observer(function AppSidebar() {
  const { t } = useTranslation();
  // derived values
  const { workspaceSlug } = useParams<{ workspaceSlug: string }>();
  const pathname = usePathname();
  /* 第二栏视图：轨道主菜单「项目 / 团队」切换（路由跟随在轨道层统一驱动） */
  const sidebarView = useSidebarView();
  // store hooks
  const { allowPermissions } = useUserPermissions();
  const { groupedFavorites } = useFavorite();
  const { getWorkspaceBySlug } = useWorkspace();
  /* 栏标题 = 工作区名（2026-12-01）：原为「项目」，与下方「项目」分区标
     同词双写、层级倒挂，是侧栏顶部凌乱的主源；工作区名才是本栏的真实上下文。 */
  const workspaceName = workspaceSlug ? getWorkspaceBySlug(workspaceSlug)?.name : undefined;

  // derived values
  const canPerformWorkspaceMemberActions = allowPermissions(
    [EUserPermissions.ADMIN, EUserPermissions.MEMBER],
    EUserPermissionsLevel.WORKSPACE
  );

  const isFavoriteEmpty = isEmpty(groupedFavorites);

  /* 会话页（/agent-teams/chat）：主侧栏即第一竖栏——按数字员工聚合的通讯录
     （redesign 12-12 §7.2「聊天模式侧栏去掉项目结构」）。项目列表与团队列表
     都不在这里：找员工走成员简介页的「发起对话」。选中态在 URL（?session=），
     与会话页天然同步，不需要跨树通信。 */
  if (workspaceSlug && isChatPath(pathname, workspaceSlug)) {
    return (
      <SidebarWrapper title={t("agent_teams_chat_col_agents")}>
        <AgentChatSidebar workspaceSlug={workspaceSlug} />
      </SidebarWrapper>
    );
  }

  /* 团队视图：只渲染团队列表（组头即团队列表页入口）；项目视图保持原有
     「工作区菜单 + 收藏 + 项目列表」，团队组不再混排（已上提轨道主菜单）。 */
  if (sidebarView === "teams") {
    return (
      <SidebarWrapper title={t("agent_teams_sidebar_title")}>
        {typeof workspaceSlug === "string" && workspaceSlug && (
          <SidebarAgentTeamsList workspaceSlug={workspaceSlug} showAll />
        )}
      </SidebarWrapper>
    );
  }

  return (
    <SidebarWrapper
      title={workspaceName ?? t("projects")}
      /* 不再放工作区头像：轨道顶（z-[26]）已有工作区切换器头像，
          栏内再放一枚 = 同一身份两次，且两处色号不一（紫 vs 墨）。
          栏标题只承担「这是哪一栏」的文字职责。 */
      showCustomizeNav
      quickActions={<SidebarQuickActions />}
    >
      {/* 顺序（2026-12-01 修正为上游/Linear 惯例）：
          1) 工作区级固定入口（首页/草稿/我的工作/便签）在上——定长导航，
             永远在同一位置，落点（首页）无需下扫；
          2) 项目列表在下——变长列表，增长时不把固定导航推出视野；
          3) 收藏垫底。原「项目上下文栏置顶」使 7 个项目即把首页推至一屏以下，
             项目再多会直接推出视野。 */}
      <SidebarMenuItems />
      <SidebarProjectsList />
      {/* Favorites Menu */}
      {canPerformWorkspaceMemberActions && !isFavoriteEmpty && <SidebarFavoritesMenu />}
    </SidebarWrapper>
  );
});
