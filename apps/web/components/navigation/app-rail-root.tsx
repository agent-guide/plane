/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

"use client";
import { observer } from "mobx-react";
import { useParams, usePathname, useRouter } from "next/navigation";
import { CubeOutline, MembersOutline, MessageSupportOutline, SearchOutline } from "@makeplane/propel/icons";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@makeplane/propel/components/context-menu";
import { cn } from "@plane/utils";
// components
import { AppSidebarItem } from "@/components/sidebar/sidebar-item";
import { WorkspaceMenuRoot } from "@/components/workspace/sidebar/workspace-menu-root";
import { UserMenuRoot } from "@/components/workspace/sidebar/user-menu-root";
// hooks
import { useAppRailPreferences } from "@/hooks/use-navigation-preferences";
import { useAppRailVisibility } from "@/lib/app-rail/context";
import { setSidebarView, useSidebarViewRouteSync } from "@/lib/sidebar-view";
// local imports
import { AppSidebarItemsRoot } from "./items-root";


/** 用户头像入轨（40px 容器，与全轨同几何） */
const UserMenuRootRail = () => (
  <div className="flex w-full justify-center [&_button]:flex [&_button]:size-10 [&_button]:items-center [&_button]:justify-center [&_button]:rounded-[11px] [&_button]:transition-colors">
    <UserMenuRoot />
  </div>
);

export const AppRailRoot = observer(() => {
  // router
  const { workspaceSlug, projectId } = useParams();
  const pathname = usePathname();
  const router = useRouter();
  const ws = workspaceSlug?.toString();
  // preferences
  const { preferences, updateDisplayMode } = useAppRailPreferences();
  const { isCollapsed, toggleAppRail } = useAppRailVisibility();
  /* 第二栏视图：轨道「项目 / 团队」主菜单入口切换；路由进入对应区块自动跟随 */
  useSidebarViewRouteSync(workspaceSlug?.toString(), pathname);
  /* 主菜单高亮跟路由区块走（不跟视图状态）：收件箱/会话/设置等第三方区块
     两个入口都不点亮；第二栏内容仍按上次选择的视图显示。 */
  const p = pathname ?? "";
  const activeSection = p.startsWith(`/${ws}/agent-teams/`) && !p.includes("/chat/")
    ? "teams"
    : p === `/${ws}/` || p.startsWith(`/${ws}/projects/`)
      ? "projects"
      : null;
  // derived values
  // 概念稿定案：固定 56px 纯图标轨（无文字模式），右键菜单保留但不再提供标签切换
  const showLabel = false;
  const railWidth = "3.625rem";

  return (
    <div
      className="z-[26] h-full flex-shrink-0 border-r border-[#e4e4e7] bg-[#f4f4f5] transition-all duration-300 ease-in-out"
      style={{
        width: railWidth,
        display: "block",
      }}
    >
      <ContextMenu>
        <ContextMenuTrigger render={<div className="h-full" />}>
          <div className="flex h-full flex-col justify-between px-2 py-[13px] pb-[15px]">
            <div className="flex flex-col gap-[3px]" >
            {/* 工作区切换（顶栏整合进轨道）：品牌位，下方 16px 呼吸（概念稿 .brand） */}
            <div className="mb-4 flex w-full justify-center">
              <WorkspaceMenuRoot variant="sidebar" />
            </div>

              {/* 主菜单：切第二栏视图 + 跳对应列表页（沿用原直达路由） */}
              <AppSidebarItem
                item={{
                  label: "项目",
                  icon: <CubeOutline className="size-[17px]" />,
                  showLabel: false,
                  isActive: activeSection === "projects",
                  onClick: () => {
                    setSidebarView("projects");
                    router.push(`/${ws}/`);
                  },
                }}
                variant="button"
              />
              <AppSidebarItem
                item={{
                  label: "团队",
                  icon: <MembersOutline className="size-[17px]" />,
                  showLabel: false,
                  isActive: activeSection === "teams",
                  onClick: () => {
                    setSidebarView("teams");
                    router.push(`/${ws}/agent-teams/`);
                  },
                }}
                variant="button"
              />
              <AppSidebarItemsRoot showLabel={showLabel} />
              {/* 团队助手会话入口 */}
              <AppSidebarItem
                item={{
                  label: "会话",
                  href: `/${workspaceSlug}/agent-teams/chat/`,
                  icon: <MessageSupportOutline className="size-[17px]" />,
                  showLabel: false,
                  isActive: !!pathname?.includes(`/${workspaceSlug}/agent-teams/chat/`),
                }}
                variant="link"
              />
              <div className="my-1 border-t border-[#e4e4e7]" />
              {/* ⌘K 搜索（顶栏整合）：唤起全局命令面板 */}
              <AppSidebarItem
                item={{
                  label: "搜索",
                  icon: <SearchOutline className="size-[17px]" />,
                  showLabel: false,
                  onClick: () => {
                    /* 全局快捷键监听挂 document（power-k/global-shortcuts），
                       window 派发不会下传 document，须派发到 document 本身 */
                    document.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true, bubbles: true }));
                  },
                }}
                variant="button"
              />
            </div>
            {/* 底区位：用户头像（2026-11-29 用户定案：头像置轨道最底） */}
            <UserMenuRootRail />
          </div>
        </ContextMenuTrigger>
        <ContextMenuContent>
          <ContextMenuItem
            onClick={() => updateDisplayMode("icon_only")}
            label="Icon only"
            selected={preferences.displayMode === "icon_only"}
          />
          <ContextMenuItem
            onClick={() => updateDisplayMode("icon_with_label")}
            label="Icon with name"
            selected={preferences.displayMode === "icon_with_label"}
          />
          <ContextMenuSeparator />
          <ContextMenuItem onClick={toggleAppRail} label={isCollapsed ? "Dock App Rail" : "Undock App Rail"} />
        </ContextMenuContent>
      </ContextMenu>
    </div>
  );
});
