/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 第二栏（主侧栏）视图状态：轨道主菜单「项目 / 团队」入口切换第二栏内容。
 * 跨树共享（轨道在 WorkspaceContentWrapper、第二栏在 (projects) 布局，无共同
 * 祖先可挂 Context），故用模块级单例 + useSyncExternalStore；localStorage
 * 持久化，路由进入对应区块时自动跟随（见 useSidebarViewRouteSync）。
 */

import { useEffect, useSyncExternalStore } from "react";

export type TSidebarView = "projects" | "teams";

const STORAGE_KEY = "sidebarView";

function readStored(): TSidebarView {
  if (typeof window === "undefined") return "projects";
  return window.localStorage.getItem(STORAGE_KEY) === "teams" ? "teams" : "projects";
}

let current: TSidebarView = "projects";
let hydrated = false;
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((listener) => listener());
}

function hydrate() {
  if (hydrated || typeof window === "undefined") return;
  hydrated = true;
  current = readStored();
  emit();
}

export function setSidebarView(view: TSidebarView) {
  hydrate();
  if (current === view) return;
  current = view;
  window.localStorage.setItem(STORAGE_KEY, view);
  emit();
}

function subscribe(listener: () => void) {
  hydrate();
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): TSidebarView {
  return current;
}

/** 服务端快照（SSR 首帧默认项目视图，与客户端默认一致）。 */
function getServerSnapshot(): TSidebarView {
  return "projects";
}

export function useSidebarView(): TSidebarView {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}

/**
 * 路由跟随：进入团队区块（/agent-teams/**，除团队助手会话）自动切团队视图，
 * 进入项目区块（/projects/**）自动切回项目视图。区块内导航不翻转视图，
 * 用户手动点击轨道入口的选择在区块内保持。
 */
export function useSidebarViewRouteSync(workspaceSlug: string | undefined, pathname: string | undefined) {
  useEffect(() => {
    if (!workspaceSlug || !pathname) return;
    const teamsBase = `/${workspaceSlug}/agent-teams/`;
    const projectsBase = `/${workspaceSlug}/projects/`;
    // 会话页（/agent-teams/chat）不在其列：它自己接管主侧栏内容（见
    // AppSidebar），轨道主菜单也不把它点亮为「团队」——进入它不该翻转
    // 用户上次在「项目 / 团队」之间选的视图。
    if (pathname.startsWith(teamsBase) && !pathname.includes("/chat/")) {
      setSidebarView("teams");
    } else if (pathname.startsWith(projectsBase)) {
      setSidebarView("projects");
    }
  }, [workspaceSlug, pathname]);
}
