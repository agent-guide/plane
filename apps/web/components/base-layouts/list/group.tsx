/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { useTranslation } from "@plane/i18n";
import type { IBaseLayoutsListItem, IBaseLayoutsListGroupProps } from "@plane/types";
import { cn } from "@plane/utils";
import { useGroupDropTarget } from "../hooks/use-group-drop-target";
import { BaseListItem } from "./item";

export const BaseListGroup = observer(function BaseListGroup<T extends IBaseLayoutsListItem>(
  props: IBaseLayoutsListGroupProps<T>
) {
  const {
    group,
    itemIds,
    items,
    isCollapsed,
    onToggleGroup,
    renderItem,
    renderGroupHeader,
    enableDragDrop = false,
    onDrop,
    canDrag,
    loadMoreItems: _loadMoreItems,
  } = props;

  const { t } = useTranslation();
  const { groupRef, isDraggingOver } = useGroupDropTarget({
    groupId: group.id,
    enableDragDrop,
    onDrop,
  });

  return (
    <div
      ref={groupRef}
      className={cn("relative flex flex-shrink-0 flex-col", {
        "bg-layer-1": isDraggingOver,
      })}
    >
      {/* Group Header —— 列表分组行 = 分区标（ui-overhaul-plan §5.4）：吸顶实底白 +
          11px 分区标字阶，与看板列头的「锚点」规格（13/500+计数胶囊）分野 */}
      <div className="sticky top-0 z-10 w-full shrink-0 cursor-pointer border-b border-subtle bg-surface-1 px-6 py-1.5 hover:bg-layer-transparent-hover">
        {renderGroupHeader ? (
          renderGroupHeader({ group, itemCount: itemIds.length, isCollapsed, onToggleGroup })
        ) : (
          <div className="flex w-full items-center gap-1.5 text-left">
            {group.icon ? (
              <span className="flex size-3.5 flex-shrink-0 items-center justify-center overflow-hidden">
                {group.icon}
              </span>
            ) : null}
            <span className="sb-section-label line-clamp-1 truncate">{group.name}</span>
            <span className="flex-shrink-0 text-[11px] font-medium text-tertiary tabular-nums">{itemIds.length}</span>
          </div>
        )}
      </div>

      {/* Group Items */}
      {!isCollapsed && (
        <div className="relative">
          {itemIds.map((itemId: string, index: number) => {
            const item = items[itemId];
            if (!item) return null;

            return (
              <BaseListItem
                key={itemId}
                item={item}
                index={index}
                groupId={group.id}
                renderItem={renderItem}
                enableDragDrop={enableDragDrop}
                canDrag={canDrag}
                onDrop={onDrop}
                isLast={index === itemIds.length - 1}
              />
            );
          })}
        </div>
      )}

      {isDraggingOver && enableDragDrop && (
        <div className="absolute top-0 left-0 z-[2] flex h-full w-full items-center justify-center rounded-sm border-[1px] border-strong bg-layer-1/85 text-body-xs-medium text-tertiary">
          <div className="my-8 flex flex-col items-center rounded-sm p-3 text-secondary">
            {t("common.drop_here_to_move")}
          </div>
        </div>
      )}
    </div>
  );
});
