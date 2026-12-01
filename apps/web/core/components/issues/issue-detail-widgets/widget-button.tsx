/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import React from "react";
// helpers
import { Button } from "@makeplane/propel/components/button";

type Props = React.ButtonHTMLAttributes<HTMLButtonElement> & {
  icon: React.ReactNode;
  title: string;
};

/* 必须透传 rest（含 onClick/disabled）：调用方（附件/链接 ActionButton）用
   cloneElement 注入点击处理器，旧实现只挑 icon/title/disabled 三样，注入的
   onClick 被丢弃 → 按钮渲染正常但点击无反应（2026-12-01 修复）。 */
export function IssueDetailWidgetButton(props: Props) {
  const { icon, title, ...rest } = props;
  return <Button stretch="auto" variant={"secondary"} size="lg" {...rest} icon={icon ?? undefined} label={title} />;
}
