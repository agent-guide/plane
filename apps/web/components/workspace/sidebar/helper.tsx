/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import {
  Archive,
  BarChart3,
  Briefcase,
  FileText,
  FolderKanban,
  Home,
  Inbox,
  Layers,
  RefreshCw,
  StickyNote,
} from "lucide-react";
import { cn } from "@plane/utils";

/* 图标语言切换（2026-11-30 概念稿对齐）：propel *Outline 系具象厚描边
 * （公文包/软盘造型）→ Lucide 极简线稿 14px，与概念稿 ctx-item 的
 * 14px/1.8 描边几何同族；描边统一由主题层 #main-sidebar svg 规则接管。 */
export const getSidebarNavigationItemIcon = (key: string, className: string = "") => {
  const base = "size-3.5 flex-shrink-0";
  switch (key) {
    case "home":
      return <Home className={cn(base, className)} />;
    case "inbox":
      return <Inbox className={cn(base, className)} />;
    case "projects":
      return <FolderKanban className={cn(base, className)} />;
    case "views":
      return <Layers className={cn(base, className)} />;
    case "active_cycles":
      return <RefreshCw className={cn(base, className)} />;
    case "analytics":
      return <BarChart3 className={cn(base, className)} />;
    case "your_work":
      return <Briefcase className={cn(base, className)} />;
    case "drafts":
      return <FileText className={cn(base, className)} />;
    case "archives":
      return <Archive className={cn(base, className)} />;
    case "stickies":
      return <StickyNote className={cn(base, className)} />;
  }
};
