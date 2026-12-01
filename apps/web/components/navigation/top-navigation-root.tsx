/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// components
import { observer } from "mobx-react";
import { useParams, usePathname } from "next/navigation";
import Link from "next/link";
import { useTranslation } from "@plane/i18n";
import { cn } from "@plane/utils";
import { TopNavPowerK } from "@/components/navigation";
import { UserMenuRoot } from "@/components/workspace/sidebar/user-menu-root";
import { WorkspaceMenuRoot } from "@/components/workspace/sidebar/workspace-menu-root";
import { useAppRailPreferences } from "@/hooks/use-navigation-preferences";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { IconButton } from "@makeplane/propel/elements/icon-button";
import { InboxOutline } from "@makeplane/propel/icons";
import useSWR from "swr";
// agent teams extension (§12.6.4 inbox badge)
import { usePendingApprovals } from "@/services/agent-teams/runtime-swr";
import { useWorkspaceNotifications } from "@/hooks/store/notifications";
// local imports

export const TopNavigationRoot = observer(function TopNavigationRoot() {
  const { t } = useTranslation();
  // router
  const { workspaceSlug } = useParams();
  const pathname = usePathname();

  // store hooks
  const { unreadNotificationsCount, getUnreadNotificationsCount } = useWorkspaceNotifications();
  const { preferences } = useAppRailPreferences();

  const showLabel = preferences.displayMode === "icon_with_label";

  // Fetch notification count
  useSWR(
    workspaceSlug ? "WORKSPACE_UNREAD_NOTIFICATION_COUNT" : null,
    workspaceSlug ? () => getUnreadNotificationsCount(workspaceSlug.toString()) : null
  );

  // Calculate notification count
  const isMentionsEnabled = unreadNotificationsCount.mention_unread_notifications_count > 0;
  const totalNotifications = isMentionsEnabled
    ? unreadNotificationsCount.mention_unread_notifications_count
    : unreadNotificationsCount.total_unread_notifications_count;
  // Agent teams approvals (§12.6.4) light the same dot — same SWR key as the
  // notifications-inbox tab, so the count costs no extra request.
  const { count: pendingApprovals } = usePendingApprovals(workspaceSlug?.toString());

  return (
    <div
      className={cn(
        "desktop-header z-27 flex h-12 w-full items-center gap-2 bg-[#f8f9fa] px-3 transition-all duration-300 md:gap-0",
        {
          "px-2": !showLabel,
        }
      )}
    >
      <div className="flex shrink-0 items-center gap-1.5 md:flex-1">
        {/* Workspace Menu */}
        <div className="shrink-0">
          <WorkspaceMenuRoot variant="top-navigation" />
        </div>
      </div>
      {/* Power K Search */}
      <div className="desktop-header-actions min-w-0 flex-1 md:flex-none">
        <TopNavPowerK />
      </div>
      {/* Additional Actions */}
      <div className="desktop-header-actions flex shrink-0 items-center justify-end gap-1 md:flex-1">
        <Tooltip label={t("sidebar.inbox")} side="bottom">
          <Link
            href={`/${workspaceSlug?.toString()}/notifications/`}
            aria-label={t("sidebar.inbox")}
            aria-current={pathname?.includes("/notifications/") ? "page" : undefined}
            className={cn(
              "relative flex size-10 items-center justify-center rounded-[11px] no-underline transition-colors duration-150",
              pathname?.includes("/notifications/")
                ? "bg-[#131619] text-white shadow-[0_1px_2px_rgba(19,22,25,.28),0_6px_16px_rgba(19,22,25,.2)]"
                : "text-[#52525b] hover:bg-black/[.055] hover:text-[#3f3f46]"
            )}
          >
            <InboxOutline className="size-[17px]" />
            {(totalNotifications > 0 || pendingApprovals > 0) && (
              <span className="absolute top-[9px] right-[9px] size-2 rounded-full bg-[#c08420] shadow-[0_0_0_2px_#f8f9fa]" />
            )}
          </Link>
        </Tooltip>
        <UserMenuRoot />
      </div>
    </div>
  );
});
