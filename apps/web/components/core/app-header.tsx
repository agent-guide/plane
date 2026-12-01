/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { ReactNode } from "react";
import { observer } from "mobx-react";
// plane imports
import { Row } from "@plane/blocks/layout";
// components
import { cn } from "@plane/utils";
import { ExtendedAppHeader } from "@/components/common/extended-app-header";

export interface AppHeaderProps {
  header: ReactNode;
  mobileHeader?: ReactNode;
  className?: string;
  rowClassName?: string;
}

export const AppHeader = observer(function AppHeader(props: AppHeaderProps) {
  const { header, mobileHeader, className, rowClassName } = props;

  return (
    /* data-app-header：页头工具行样式作用域锚点（theme-uikit.css）。
       Row 带 empty:hidden：header 渲染为空（如工作项页页头已撤销）时
       不占 56px 空位（2026-12-01 单一命令行定案）。header prop 是 React
       元素恒 truthy，判空必须在渲染产物层做——ExtendedAppHeader 空内容
       返回 null，Row 无子节点即被 empty:hidden 收起。 */
    <div data-app-header className={cn("z-[18]", className)}>
      <Row className={cn("empty:hidden flex h-14 w-full items-center gap-2 bg-white/75 backdrop-blur-md", rowClassName)}>
        <ExtendedAppHeader header={header} />
      </Row>
      {/* eslint-disable-next-line oxc/const-comparisons */}
      {mobileHeader && mobileHeader}
    </div>
  );
});
