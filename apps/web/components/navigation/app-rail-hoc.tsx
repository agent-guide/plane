/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// hoc/withDockItems.tsx
import React from "react";
import { observer } from "mobx-react";
import { useParams, usePathname } from "next/navigation";
import { InboxOutline } from "@makeplane/propel/icons";
import type { AppSidebarItemData } from "@/components/sidebar/sidebar-item";
import { usePendingApprovals } from "@/services/agent-teams/runtime-swr";
import { useWorkspaceNotifications } from "@/hooks/store/notifications/use-workspace-notifications";

type WithDockItemsProps = {
  dockItems: (AppSidebarItemData & { shouldRender: boolean })[];
};

export function withDockItems<P extends WithDockItemsProps>(WrappedComponent: React.ComponentType<P>) {
  const ComponentWithDockItems = observer(function ComponentWithDockItems(props: Omit<P, keyof WithDockItemsProps>) {
    const { workspaceSlug } = useParams();
    const pathname = usePathname();
    const ws = workspaceSlug?.toString();
    const { count: pendingApprovals } = usePendingApprovals(workspaceSlug?.toString());
    const { unreadNotificationsCount } = useWorkspaceNotifications();
    const hasAttention =
      (pendingApprovals ?? 0) > 0 || (unreadNotificationsCount?.total_unread_notifications_count ?? 0) > 0;

    /* 轨道导航组：全部 propel 图标；激活判定按当前路径 */
    const dockItems: (AppSidebarItemData & { shouldRender: boolean })[] = [
      {
        label: "收件箱",
        icon: (
          <span className="relative flex">
            <InboxOutline className="size-[17px]" />
            {hasAttention && (
              <span className="absolute -top-0.5 -right-0.5 size-[7px] rounded-full bg-[#c08420] shadow-[0_0_0_2px_#f4f4f5]" />
            )}
          </span>
        ),
        href: `/${ws}/notifications/`,
        isActive: !!pathname?.includes(`/${ws}/notifications/`),
        shouldRender: true,
      },
      /* 「团队」入口已上提为轨道主菜单视图切换（app-rail-root，2026-11-30）：
         点击切换第二栏团队列表，不再直达 /agent-teams/ 页面。 */
    ];

    return <WrappedComponent {...(props as P)} dockItems={dockItems} />;
  });

  return ComponentWithDockItems;
}
