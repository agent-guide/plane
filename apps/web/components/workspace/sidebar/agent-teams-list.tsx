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

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useTranslation } from "@plane/i18n";
import { ListItem, ListItemLabel } from "@makeplane/propel/components/list";
import { ListItemLink } from "@makeplane/propel/elements/list";
import { MemberAvatar } from "@/components/agent-teams/member-avatar";
import { teamInk } from "@/components/agent-teams/helper";
import { SidebarSectionMenu, type TSectionMenuRow } from "@/components/sidebar/sidebar-section-menu";
import { agentTeamDetailPath, agentTeamsPath } from "@/components/agent-teams/helper";
// 数据源切换（阶段 2′）：团队列表改走编排域同源 API
import {
  orchestrationService,
  type OrchestrationTeam,
  type OrchestrationTeamMember,
} from "@/services/agent-teams/orchestration.service";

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
  // 侧栏成员菜单化（redesign 12-12 §五 终态）：所有可见团队直出通讯录，
  // 点成员 → 团队域简介页。membersByTeam 按 teamId 缓存，load() 时失效
  // 重拉（简介页启停/移除成员后侧栏同步）。
  const [membersByTeam, setMembersByTeam] = useState<Record<string, OrchestrationTeamMember[]>>({});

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
        // 通讯录缓存不再整体清空（2026-12-14 修复「切成员时菜单折叠一下」）：
        // 清空会让 submenu 瞬间变 undefined、菜单闪折叠；改为后台静默重拉、
        // 到达后原位更新（stale-while-revalidate），简介页的启停/移除依然经由
        // 本链路反映到侧栏。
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

  const visible = showAll ? teams : teams.slice(0, SIDEBAR_TEAM_LIMIT);
  const overflow = teams.length - visible.length;
  // 路由变化时的通讯录重校验：只对已缓存团队后台重拉（首拉由下方缓存缺失
  // effect 负责），避免跳过渲染帧——菜单不再闪折叠。
  const lastPathRef = useRef<string | null>(null);
  useEffect(() => {
    if (lastPathRef.current === null) {
      lastPathRef.current = pathname;
      return;
    }
    if (lastPathRef.current === pathname) return;
    lastPathRef.current = pathname;
    if (!isOpen) return;
    visible.forEach((team) => {
      orchestrationService
        .listMembers(workspaceSlug, team.id)
        .then((items) => setMembersByTeam((prev) => ({ ...prev, [team.id]: items })))
        .catch(() => {
          /* 静默 */
        });
    });
  }, [pathname, isOpen, visible, workspaceSlug]); // eslint-disable-line react-hooks/exhaustive-deps

  // 通讯录数据（12-12 菜单化终态）：所有可见团队直出成员（侧栏上限 6 团队
  // × 个位数成员，全量拉取可接受）；拉取失败该团队回退原「成员」链接。
  useEffect(() => {
    if (!isOpen) return;
    let alive = true;
    visible.forEach((team) => {
      if (membersByTeam[team.id]) return;
      orchestrationService
        .listMembers(workspaceSlug, team.id)
        .then((items) => {
          if (alive) setMembersByTeam((prev) => ({ ...prev, [team.id]: items }));
          return null;
        })
        .catch(() => {
          /* 静默：该团队无通讯录 */
        });
    });
    return () => {
      alive = false;
    };
  }, [isOpen, visible, workspaceSlug]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (showAll) load();
  }, [showAll, load]);

  const toggle = (next: boolean) => {
    setIsOpen(next);
    window.localStorage.setItem(STORAGE_KEY, String(next));
  };

  const rows: TSectionMenuRow[] = visible.map((team) => {
    const href = agentTeamDetailPath(workspaceSlug, team.id);
    return {
      id: team.id,
      href,
      title: team.name,
      /* 标识与项目行同规（2026-11-30 统一）：16px 纯色 swatch，无字形；
         色取名字 hash 墨色（与团队横幅/概览徽章同源） */
      leading: (
        <span className="size-4 shrink-0 rounded-[5px]" style={{ backgroundColor: teamInk(team.name) }} aria-hidden />
      ),
      isRouteActive: path === href || path.startsWith(`${href}/`),
      highlight: path === href || path.startsWith(`${href}/`),
      dragPreview: <p className="truncate text-secondary">{team.name}</p>,
      /* 子菜单（redesign 12-12 §五 菜单化）：通讯录直出，点成员 → 团队域
          简介页；空团队显示浅灰「暂无成员」。 */
      submenu:
        membersByTeam[team.id] !== undefined && membersByTeam[team.id].length === 0 ? (
          // 空态小字提示：不占菜单行组件（避免继承行的墨色与行高），
          // 直接用 SidebarSubmenu 容器内的小字浅提示。
          <div className="px-2 py-1.5 text-11 text-placeholder">{t("agent_teams_sidebar_no_members")}</div>
        ) : (membersByTeam[team.id]?.length ?? 0) > 0 ? (
          <>
            {/* 与 project-navigation 同构：一行一个 ListItem（12-12 用户指正
                「挤在一个色块里」——多个行塞进同一 ListItem 会丢失行距） */}
            {(membersByTeam[team.id] ?? []).map((member) => {
              // §7.3：点成员 → 成员简介页（团队域内，human/agent 同规则）
              const memberHref = `/${workspaceSlug}/agent-teams/${team.id}/members/${member.id}`;
              const isCurrent = path === memberHref.replace(/\/+$/, "");
              return (
                <ListItem key={member.id} density="compact">
                  <ListItemLink
                    href={memberHref}
                    render={<Link href={memberHref} />}
                    aria-current={isCurrent ? "page" : undefined}
                  >
                    <MemberAvatar
                      member={{ kind: member.kind, role: member.role, displayName: member.displayName }}
                      size="sm"
                    />
                    <ListItemLabel>{member.displayName ?? member.role}</ListItemLabel>
                  </ListItemLink>
                </ListItem>
              );
            })}
          </>
        ) : undefined,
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
