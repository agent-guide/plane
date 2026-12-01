/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 侧栏分区菜单（完整封装，2026-11-30 定案）：项目组/团队组共用的唯一结构——
 * 分区头（标题链接 → 列表页 / 新建钮 / 展开箭头）+ SidebarDraggableRow 行列表
 * + 「更多 N」提示。两侧只传行描述符与回调，结构层不再可能分叉
 * （此前项目走 propel Collapsible、团队走手写 Disclosure，子菜单行又各一套，
 *  屡次「统一了又冒出不一致」的根源）。
 *
 * 无障碍/水合注意：箭头与加号都是 span[role=button]——分区头若在
 * Collapsible/button 上下文中使用，原生 button 嵌套会引发水合失败
 * （2026-11-30 实测教训）。
 */
"use client";

import { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Transition } from "@headlessui/react";
import { ChevronRight, Plus } from "lucide-react";
import { cn } from "@plane/utils";
import { Tooltip } from "@/core/ui-compat";
import { SidebarDraggableRow, type TSidebarRowReorder } from "./sidebar-draggable-row";

export type TSectionMenuRow = {
  id: string;
  href: string;
  title: string;
  /** 行首标识（swatch 等）。 */
  leading?: React.ReactNode;
  dragPreview?: React.ReactNode;
  submenu?: React.ReactNode;
  actions?: React.ReactNode;
  isRouteActive?: boolean;
  highlight?: boolean;
  highlightClassName?: string;
  ariaCurrent?: boolean;
  collapsible?: boolean;
  /** 行展开态（受控；不传则行内自管）。 */
  open?: boolean;
  onOpenChange?: (value: boolean) => void;
};

type TSidebarSectionMenuProps = {
  /** 分区标题（如「项目」「团队」）。 */
  title: string;
  /** 标题点击跳转（列表页——两侧交互一致：点标题进列表）。 */
  listHref: string;
  /** 新建入口（省略则不渲染 + 钮）；点击由调用方决定（跳列表页或开弹层）。 */
  onAdd?: () => void;
  addLabel?: string;
  /** 行描述符（与 children 二选一）。 */
  rows?: TSectionMenuRow[];
  onReorder?: TSidebarRowReorder;
  dragInstanceId: string;
  /** 超出行数提示（传 null 不渲染）。 */
  overflowCount?: number | null;
  overflowLabel?: string | null;
  /** 无内置分区头（栏头已承载标题，如团队视图），列表恒展开。 */
  headerless?: boolean;
  /** 受控展开（缺省内部 state，路由命中自动展开由行自身处理）。 */
  isOpen?: boolean;
  onOpenChange?: (value: boolean) => void;
  /** 行列表下方插槽（加载态 / 更多行等）。 */
  footer?: React.ReactNode;
  loading?: React.ReactNode;
  /** 行内容直供（行描述符之外的另一通道：行内逻辑重的调用方——如项目行的
   *  弹层/菜单——自行渲染行，但行必须仍是 SidebarDraggableRow，结构不破）。 */
  children?: React.ReactNode;
};

export function SidebarSectionMenu({
  title,
  listHref,
  onAdd,
  addLabel,
  rows = [],
  onReorder,
  dragInstanceId,
  overflowCount,
  overflowLabel,
  headerless = false,
  isOpen: isOpenControlled,
  onOpenChange,
  footer,
  loading,
  children,
}: TSidebarSectionMenuProps) {
  const pathname = usePathname();
  const [internalOpen, setInternalOpen] = useState(true);
  const isOpen = isOpenControlled ?? internalOpen;
  const setOpen = (value: boolean) => {
    setInternalOpen(value);
    onOpenChange?.(value);
  };

  const list = (
    <div className="mt-0.5 flex flex-col gap-0.5">
      {loading}
      {children}
      {rows.map((row, index) => (
        <SidebarDraggableRow
          key={row.id}
          rowId={row.id}
          dragInstanceId={dragInstanceId}
          href={row.href}
          title={row.title}
          leading={row.leading}
          dragPreview={row.dragPreview}
          submenu={row.submenu}
          actions={row.actions}
          isRouteActive={row.isRouteActive ?? pathname === row.href}
          highlight={row.highlight}
          highlightClassName={row.highlightClassName}
          ariaCurrent={row.ariaCurrent}
          isLastChild={index === rows.length - 1}
          onReorder={onReorder}
          open={row.open}
          onOpenChange={row.onOpenChange}
          collapsible={row.collapsible}
        />
      ))}
      {overflowLabel && overflowCount ? (
        <div className="px-2 py-1 text-11 text-tertiary">{overflowLabel}</div>
      ) : null}
      {footer}
    </div>
  );

  if (headerless) return <div className="flex flex-col">{list}</div>;

  return (
    <div className="flex flex-col">
      {/* L2 分区标（2026-12-01）：11px/600 ink-4 + tracking，静态分组感——
          不再是 hover 水洗的「按钮行」；标题仍可点（列表页入口），hover 只变色。 */}
      <div className="group sb-section-header flex w-full items-center justify-between px-2.5 py-1">
        <Link href={listHref} className="sb-section-label flex w-full items-center gap-1 text-left whitespace-nowrap">
          <span>{title}</span>
        </Link>
        <div className="flex items-center gap-1">
          {onAdd ? (
            <Tooltip tooltipHeading={addLabel ?? title} tooltipContent="">
              <span
                role="button"
                tabIndex={0}
                aria-label={addLabel ?? title}
                className="hidden cursor-pointer rounded-sm p-1 text-placeholder outline-none group-hover:inline-flex focus-visible:ring-2 focus-visible:ring-accent-strong"
                onClick={(event) => {
                  event.stopPropagation();
                  onAdd();
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    event.stopPropagation();
                    onAdd();
                  }
                }}
              >
                <Plus />
              </span>
            </Tooltip>
          ) : null}
          <span
            role="button"
            tabIndex={0}
            aria-label={isOpen ? "collapse" : "expand"}
            className="cursor-pointer rounded-sm p-1 text-placeholder outline-none focus-visible:ring-2 focus-visible:ring-accent-strong"
            onClick={() => setOpen(!isOpen)}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                setOpen(!isOpen);
              }
            }}
          >
            <ChevronRight className={cn("transition-transform", { "rotate-90": isOpen })} />
          </span>
        </div>
      </div>
      <Transition
        as="div"
        show={isOpen}
        /* 2026-12-01：scale 缩放在文字列表上读作「弹跳」；改用 4px 位移淡入 */
        enter="transition duration-150 ease-out"
        enterFrom="-translate-y-1 opacity-0"
        enterTo="translate-y-0 opacity-100"
        leave="transition duration-100 ease-in"
        leaveFrom="translate-y-0 opacity-100"
        leaveTo="-translate-y-1 opacity-0"
      >
        {list}
      </Transition>
    </div>
  );
}
