/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
// plane imports
import { FilterOutline, SelectedFilterOutline } from "@makeplane/propel/icons";
import { useTranslation } from "@plane/i18n";
import { cn } from "@plane/utils";
import type { IFilterInstance } from "@plane/shared-state";
import type { TExternalFilter, TFilterProperty } from "@plane/types";
// components
import { AddFilterButton } from "@/components/rich-filters/add-filters/button";

type TFiltersToggleProps<P extends TFilterProperty, E extends TExternalFilter> = {
  filter: IFilterInstance<P, E> | undefined;
};

export const FiltersToggle = observer(function FiltersToggle<P extends TFilterProperty, E extends TExternalFilter>(
  props: TFiltersToggleProps<P, E>
) {
  const { filter } = props;
  // plane hooks
  const { t } = useTranslation();
  // derived values
  const hasAnyConditions = (filter?.allConditionsForDisplay.length ?? 0) > 0;
  const isFilterRowVisible = filter?.isVisible ?? false;
  const hasUpdates = filter?.canUpdateView === true && filter?.hasChanges === true;
  const showFilterRowChangesPill = hasUpdates || hasAnyConditions === true;
  const showAddFilterButton = !hasAnyConditions && !isFilterRowVisible && !hasUpdates;

  const handleToggleFilter = () => {
    if (!filter) {
      // eslint-disable-next-line no-console
      console.error("Filters toggle error - filter instance not available");
      return;
    }
    filter.toggleVisibility();
  };

  // Show the add filter button when there are no active conditions, the filter row is hidden, and no unsaved changes exist.
  // 图标+文字与簇内「显示/分析」同构（2026-12-01）：纯图标在文字钮旁边识别度差。
  if (filter && showAddFilterButton) {
    return (
      <AddFilterButton
        filter={filter}
        buttonConfig={{
          variant: "secondary",
          size: "md",
          label: t("common.filters"),
        }}
        onFilterSelect={() => filter?.toggleVisibility(true)}
      />
    );
  }

  const FilterIcon = showFilterRowChangesPill ? SelectedFilterOutline : FilterOutline;

  return (
    // filter 实例由布局根在 fetchFilters 就绪后创建（10-23 定位：刷新
    // 进入到数据就绪之间是竞态窗口）——未就绪时禁用置灰而非报错，数据
    // 到达后 mobx 响应式自动恢复。
    // 图标+文字与簇内「显示/分析」同构。激活态（行展开/有条件）只做
    // 「墨字 + 实心图标」——不加底色不加描边：簇内已有布局分段的墨底
    // 锚点，筛选再用填充态会两强相争（2026-12-01 走查定案）；水洗只留给
    // hover。aria-pressed 供辅助技术读出展开状态。
    <button
      type="button"
      onClick={handleToggleFilter}
      aria-label={t("common.filters")}
      aria-pressed={isFilterRowVisible}
      disabled={!filter}
      className={cn(
        /* 尺寸规格对齐 propel md 控件（px-2.5 ≈ --control-padding-x-md），
           与簇内「显示/分析」同宽同距——状态切换只变字色，几何零抖动 */
        "group relative inline-flex h-7 min-w-12 shrink-0 cursor-pointer items-center justify-center gap-1.5 px-2.5 whitespace-nowrap rounded-md outline-none transition-colors duration-150 ease-out focus-visible:ring-2 focus-visible:ring-accent-strong focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:text-disabled",
        {
          "text-txt-primary": isFilterRowVisible || showFilterRowChangesPill,
        }
      )}
    >
      <FilterIcon className="size-3.5" />
      {t("common.filters")}
    </button>
  );
});
