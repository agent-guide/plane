/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * Agent Teams extension —— 侧边栏团队分区。结构层完全复用 SidebarSectionMenu
 * （2026-11-30 定案：与项目分区同一组件，杜绝再分叉）；本文件只负责
 * 数据（编排域团队列表 + localStorage 排序）与团队域差异（成员子菜单、
 * 列表页路由）。团队视图（showAll）传 headerless，栏头即标题，避免重复。
 */
"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useTranslation } from "@plane/i18n";
import { UserIcon } from "lucide-react";
import { ListItem, ListItemLabel } from "@makeplane/propel/components/list";
import { ListItemLink } from "@makeplane/propel/elements/list";
import { teamInk } from "@/components/agent-teams/helper";
import {
  SidebarSectionMenu,
  type TSectionMenuRow,
} from "@/components/sidebar/sidebar-section-menu";
import { agentTeamDetailPath, agentTeamsPath } from "@/components/agent-teams/helper";
// 数据源切换（阶段 2′）：团队列表改走编排域同源 API
import { orchestrationService, type OrchestrationTeam } from "@/services/agent-teams/orchestration.service";

const STORAGE_KEY = "isAgentTeamsSidebarOpen";
/** 侧栏直列上限（更多走列表页）。 */
const SIDEBAR_TEAM_LIMIT = 6;

/** 团队侧栏排序键（按工作区隔离）。 */
const orderKey = (workspaceSlug: string) => `agentTeamsSidebarOrder:${workspaceSlug}`;

/** 按已存顺序重排；未记录的团队（新建）按原顺序追加。 */
function sortByStoredOrder<T extends { id: string }>(teams: T[], workspaceSlug: string): T[] {
  if (typeof window === "undefined") return teams;
  let stored: string[] = [];
  try {
    stored = JSON.parse(window.localStorage.getItem(orderKey(workspaceSlug)) ?? "[]");
  } catch {
    stored = [];
  }
  if (!Array.isArray(stored) || stored.length === 0) return teams;
  const rank = new Map(stored.map((id, index) => [id, index]));
  // spread-then-sort: toSorted needs lib es2023; tsconfig targets older（项目
  // 排序同款处理）。
  // oxlint-disable-next-line unicorn/no-array-sort
  return [...teams].sort((a, b) => (rank.get(a.id) ?? stored.length) - (rank.get(b.id) ?? stored.length));
}

export function SidebarAgentTeamsList({
  workspaceSlug,
  /** 团队视图（轨道主菜单「团队」）：展示全部团队、无内置分区头。 */
  showAll = false,
}: {
  workspaceSlug: string;
  showAll?: boolean;
}) {
  const { t } = useTranslation();
  const pathname = usePathname();
  // 归一化尾斜杠：compat 的 useRouter/Link 会给所有导航补尾斜杠，
  // 而 href 构建为无尾斜杠，直接 === 会恒 false（项目子项用 includes 规避）。
  const path = pathname.replace(/\/+$/, "");
  const router = useRouter();
  const [isOpen, setIsOpen] = useState(true);
  const [teams, setTeams] = useState<OrchestrationTeam[]>([]);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    const stored = typeof window !== "undefined" ? window.localStorage.getItem(STORAGE_KEY) : null;
    if (stored !== null) setIsOpen(stored === "true");
  }, []);

  // 进入团队相关路由时自动展开；路由变化即刷新列表（新建团队跳详情后
  // 侧栏即时出现，无需手动刷新页面）
  useEffect(() => {
    if (pathname.includes("/agent-teams")) {
      setIsOpen(true);
      window.localStorage.setItem(STORAGE_KEY, "true");
    }
  }, [pathname]);
  useEffect(() => {
    if (isOpen && loaded) load();
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [pathname]);

  const load = useCallback(() => {
    orchestrationService
      .listTeams(workspaceSlug)
      .then((items) => {
        setTeams(sortByStoredOrder(items, workspaceSlug));
        setLoaded(true);
        return null;
      })
      .catch(() => {
        /* 编排域不可达时静默（与团队页一致），组内容保持空态 */
      });
  }, [workspaceSlug]);

  // 拖拽排序：runtime 无团队排序字段，顺序持久化在 localStorage（按工作区分键），
  // 新团队追加在末尾。
  const handleTeamReorder = useCallback(
    (sourceId: string | undefined, destinationId: string | undefined, dropAtEnd: boolean) => {
      if (!sourceId) return;
      setTeams((prev) => {
        const next = [...prev];
        const si = next.findIndex((team) => team.id === sourceId);
        if (si < 0) return prev;
        const [moved] = next.splice(si, 1);
        if (dropAtEnd) next.push(moved);
        else {
          const di = next.findIndex((team) => team.id === destinationId);
          if (di >= 0) next.splice(di, 1, moved);
          else next.push(moved);
        }
        window.localStorage.setItem(orderKey(workspaceSlug), JSON.stringify(next.map((team) => team.id)));
        return next;
      });
    },
    [workspaceSlug]
  );

  useEffect(() => {
    if (!isOpen || showAll) return;
    load();
  }, [isOpen, showAll, load]);

  useEffect(() => {
    if (showAll) load();
  }, [showAll, load]);

  const toggle = (next: boolean) => {
    setIsOpen(next);
    window.localStorage.setItem(STORAGE_KEY, String(next));
  };

  const visible = showAll ? teams : teams.slice(0, SIDEBAR_TEAM_LIMIT);
  const overflow = teams.length - visible.length;

  const rows: TSectionMenuRow[] = visible.map((team) => {
    const href = agentTeamDetailPath(workspaceSlug, team.id);
    const membersHref = `/${workspaceSlug}/agent-teams/${team.id}/members`;
    return {
      id: team.id,
      href,
      title: team.name,
      /* 标识与项目行同规（2026-11-30 统一）：16px 纯色 swatch，无字形；
         色取名字 hash 墨色（与团队横幅/概览徽章同源） */
      leading: (
        <span
          className="size-4 shrink-0 rounded-[5px]"
          style={{ backgroundColor: teamInk(team.name) }}
          aria-hidden
        />
      ),
      isRouteActive: path === href,
      highlight: path === href,
      dragPreview: <p className="truncate text-secondary">{team.name}</p>,
      /* 子项与项目子菜单同构：ListItem 行 + lucide 14px 图标 + 13px 文字 */
      submenu: (
        <ListItem density="compact">
          <ListItemLink
            href={membersHref}
            render={<Link href={membersHref} />}
            aria-current={path === membersHref ? "page" : undefined}
          >
            <UserIcon className="size-3.5 flex-shrink-0" aria-hidden />
            <ListItemLabel>{t("agent_teams_members_title")}</ListItemLabel>
          </ListItemLink>
        </ListItem>
      ),
    };
  });

  return (
    <SidebarSectionMenu
      title={t("agent_teams_sidebar_title")}
      listHref={agentTeamsPath(workspaceSlug)}
      onAdd={() => router.push(agentTeamsPath(workspaceSlug))}
      addLabel={t("agent_teams_create_team")}
      rows={rows}
      onReorder={handleTeamReorder}
      dragInstanceId="AGENT_TEAMS"
      overflowCount={loaded && overflow > 0 ? overflow : 0}
      overflowLabel={t("agent_teams_sidebar_more", { count: overflow })}
      headerless={showAll}
      isOpen={isOpen}
      onOpenChange={toggle}
    />
  );
}
