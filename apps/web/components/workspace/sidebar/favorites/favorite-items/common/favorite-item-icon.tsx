/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { IconGlyph } from "@makeplane/propel/components/icon";
// plane imports
import type { TLogoProps } from "@plane/types";
import { FavoriteFolderIcon } from "@plane/blocks/icons";
/* 图标语言（2026-11-30 概念稿对齐）：Lucide 线稿替代 propel *Outline */
import { Boxes, CalendarClock, Notebook, SquareStack, FolderKanban } from "lucide-react";
import type { ISvgIcons } from "@plane/blocks/icons";
import { Logo } from "@plane/blocks/emoji-icon-picker";

const ICON_MAP: Record<string, React.FC<ISvgIcons> | IconGlyph> = {
  page: Notebook,
  project: FolderKanban,
  view: SquareStack,
  module: Boxes,
  cycle: CalendarClock,
  folder: FavoriteFolderIcon,
};

type Props = {
  type: string;
  logo?: TLogoProps;
};

export const FavoriteItemIcon = ({ type, logo }: Props) => {
  const Icon = ICON_MAP[type] ?? Notebook;

  return (
    <>
      <div className="hidden size-5 items-center justify-center group-hover:flex">
        <Icon className="m-auto size-3.5 flex-shrink-0" />
      </div>
      <div className="flex size-5 items-center justify-center group-hover:hidden">
        {logo?.in_use ? (
          <Logo logo={logo} size={16} type={type === "project" ? "material" : "lucide"} />
        ) : (
          <Icon className="m-auto size-3.5 flex-shrink-0" />
        )}
      </div>
    </>
  );
};
