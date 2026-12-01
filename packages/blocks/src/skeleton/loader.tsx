/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import React from "react";
// helpers
import { cn } from "@plane/utils";

type Props = {
  children: React.ReactNode;
  className?: string;
};

function Loader({ children, className = "" }: Props) {
  return (
    <div className={cn(className)} role="status">
      {children}
    </div>
  );
}

type ItemProps = {
  height?: string;
  width?: string;
  className?: string;
};

function Item({ height = "auto", width = "auto", className = "" }: ItemProps) {
  /* 2026-11-30 质感升级：静态灰块+全局 pulse → shimmer 微光扫过
     （高光带 1.6s 巡扫，reduced-motion 降级为静态浅灰）。 */
  return (
    <div
      className={cn(
        "relative overflow-hidden rounded-md bg-[#f1f1f3]",
        "after:absolute after:inset-0 after:-translate-x-full after:animate-[shimmer_1.6s_infinite] after:bg-gradient-to-r after:from-transparent after:via-white/70 after:to-transparent",
        className
      )}
      style={{ height: height, width: width }}
    />
  );
}

Loader.Item = Item;

Loader.displayName = "plane-ui-loader";

export { Loader };
