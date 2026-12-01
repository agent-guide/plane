/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import { observer } from "mobx-react";
// plane helpers
import { useOutsideClickDetector } from "@plane/hooks";
import { useTranslation } from "@plane/i18n";
import { PreferencesOutline } from "@makeplane/propel/icons";
import { ScrollArea } from "@makeplane/propel/components/scroll-area";
// components
import { CustomizeNavigationDialog } from "@/components/navigation/customize-navigation-dialog";
// hooks
import { useAppTheme } from "@/hooks/store/use-app-theme";
import useSize from "@/hooks/use-window-size";
// plane web components
import { AppSidebarToggleButton } from "./sidebar-toggle-button";
import { IconButton } from "@makeplane/propel/components/icon-button";
import { Icon } from "@makeplane/propel/components/icon";

type TSidebarWrapperProps = {
  title: string;
  /** 栏标题前身份锚（工作区字母牌；团队视图省略）。 */
  leading?: React.ReactNode;
  children: React.ReactNode;
  quickActions?: React.ReactNode;
  /** 项目视图才显示「自定义导航」入口（原以 title==="Projects" 判定，i18n 后改显式开关）。 */
  showCustomizeNav?: boolean;
};

export const SidebarWrapper = observer(function SidebarWrapper(props: TSidebarWrapperProps) {
  const { title, leading, children, quickActions, showCustomizeNav = false } = props;
  // translation
  const { t } = useTranslation();
  // state
  const [isCustomizeNavDialogOpen, setIsCustomizeNavDialogOpen] = useState(false);
  // store hooks
  const { toggleSidebar, sidebarCollapsed } = useAppTheme();
  const windowSize = useSize();
  // refs
  const ref = useRef<HTMLDivElement>(null);

  useOutsideClickDetector(ref, () => {
    if (sidebarCollapsed === false && window.innerWidth < 768) {
      toggleSidebar();
    }
  });

  useEffect(() => {
    if (windowSize[0] < 768 && !sidebarCollapsed) toggleSidebar();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [windowSize]);

  return (
    <>
      <CustomizeNavigationDialog isOpen={isCustomizeNavDialogOpen} onClose={() => setIsCustomizeNavDialogOpen(false)} />
      <div ref={ref} className="relative flex h-full w-full animate-fade-in flex-col pt-3.5">
        <div className="flex flex-col gap-3 px-3">
          {/* 栏标题（2026-12-01 质感精修）：L1 档 = 工作区名 12.5/600 墨，
              与 L2 分区标（11/600 ink-4）拉开层级；右侧操作钮 24px 安静态，
              不再与条目争视觉重量。 */}
          <div className="flex h-7 items-center justify-between gap-2 pl-2.5">
            <div className="flex min-w-0 items-center gap-2">
              {leading}
              {/* 与行首图标/色块同一竖线（实测对齐 80） */}
              <span className="sb-bar-title truncate">{title}</span>
            </div>
            <div className="flex items-center gap-0.5">
              {showCustomizeNav && (
                <IconButton
                  size="sm"
                  variant="ghost"
                  icon={<Icon icon={PreferencesOutline} />}
                  aria-label={t("customize_navigation")}
                  onClick={() => setIsCustomizeNavDialogOpen(true)}
                />
              )}
              <AppSidebarToggleButton />
            </div>
          </div>
          {/* Quick actions */}
          {quickActions}
        </div>

        <div className="flex min-h-0 flex-1 flex-col">
          <ScrollArea orientation="vertical" visibility="auto" size="sm">
            {/* 分组节奏：组间 20px（原 16 均匀）——区块之间呼吸，组内由各组件自管 */}
            <div className="flex min-h-full w-full flex-col gap-5 overflow-x-hidden px-3 pt-5 pb-4">{children}</div>
          </ScrollArea>
        </div>
      </div>
    </>
  );
});
