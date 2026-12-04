/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { IGroupHeaderProps } from "@plane/types";

export function GroupHeader({ group, itemCount, onToggleGroup }: IGroupHeaderProps) {
  return (
    <button
      type="button"
      onClick={() => onToggleGroup(group.id)}
      className="group/kanban-header relative flex w-full flex-shrink-0 flex-row items-center gap-1.5 py-1.5 text-left"
    >
      {group.icon ? (
        <span className="flex size-4 flex-shrink-0 items-center justify-center overflow-hidden rounded-xs">
          {group.icon}
        </span>
      ) : null}
      <span className="relative flex w-full min-w-0 flex-row items-center gap-1.5 overflow-hidden">
        {/* 列头 = 泳道的锚（ui-overhaul-plan §5.2）：13/500 墨字 + 计数灰底胶囊，
            替代旧 12px 次灰 + 裸数字（撑不起 tint 泳道） */}
        <span className="line-clamp-1 inline-block truncate overflow-hidden text-[13px] font-medium text-primary">
          {group.name}
        </span>
        <span className="bg-surface-3 flex-shrink-0 rounded-full px-1.5 py-px text-[11px] font-medium text-tertiary tabular-nums">
          {itemCount}
        </span>
      </span>
    </button>
  );
}
