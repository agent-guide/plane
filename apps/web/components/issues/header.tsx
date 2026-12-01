/**
 * Copyright (c) 2026-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { useParams } from "react-router";
// components
import { AppSidebarToggleButton } from "@/components/sidebar/sidebar-toggle-button";
// hooks
import { useAppTheme } from "@/hooks/store/use-app-theme";
import { useProjectNavigationPreferences } from "@/hooks/use-navigation-preferences";

/* 2026-12-01 单一命令行定案：新建主钮并入看板工具条右端（project-layout-root
 * 的 endSlot），页头整行撤销——全页唯一右锚 = 命令行。面包屑行更早已移除
 * （Linear 模式：项目名在侧栏）。AppHeader 对 null header 不再渲染 56px Row；
 * 本组件仅在「侧栏已折叠 + 手风琴导航」时兜底渲染侧栏开关（否则该入口
 * 在本页消失），其余情况返回 null。 */
export const IssuesHeader = observer(function IssuesHeader() {
  const { projectId, workItem } = useParams();
  const { preferences } = useProjectNavigationPreferences();
  const { sidebarCollapsed } = useAppTheme();
  const shouldShowSidebarToggleButton =
    preferences.navigationMode === "ACCORDION" || (!projectId && !workItem);
  if (!(sidebarCollapsed && shouldShowSidebarToggleButton)) return null;
  return <AppSidebarToggleButton />;
});
