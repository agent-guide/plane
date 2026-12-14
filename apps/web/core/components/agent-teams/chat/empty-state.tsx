/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 会话页的空态 / 异常态（manus-world-spec「状态样张」`.es`）：
 * 图标块 + 一句标题 + 一句说明 + 至多一个动作。
 *
 * 空态要「教学」：说清为什么空、下一步去哪（规范 §L3）。此前会话页有
 * 五处空态各写各的——一行灰字、红字、句子加按钮——没有一处给出下一步。
 * 一律走本组件：标题说现状，说明补一句缘由，动作是唯一的出路；
 * 没有出路的空态（如员工已停用）不摆放不动的按钮。
 */
import type { ReactNode } from "react";

import { cn } from "@plane/utils";

export function ChatEmptyState({
  icon,
  title,
  description,
  action,
  align = "center",
}: {
  /** 22px 线性图标（调用方传 lucide 图标元素）。 */
  icon: ReactNode;
  /** 一句现状（13px / 600）。 */
  title: string;
  /** 一句缘由或去向（13px，墨 3，限宽 260 防长句铺满）。 */
  description?: string;
  /** 唯一的下一步（至多一个）。 */
  action?: ReactNode;
  /** center：内容区垂直居中；top：窄栏里贴标题下方（垂直居中会离标题太远）。 */
  align?: "center" | "top";
}) {
  return (
    <div
      className={cn("flex flex-col items-center gap-2 px-6 py-8 text-center", align === "center" ? "m-auto" : "mt-2")}
    >
      <span className="grid size-12 place-items-center rounded-[14px] bg-accent-subtle text-tertiary">{icon}</span>
      <span className="text-[13px] leading-5 font-semibold text-primary">{title}</span>
      {description ? <p className="m-0 max-w-[260px] text-[13px] leading-5 text-tertiary">{description}</p> : null}
      {action ? <div className="mt-1.5">{action}</div> : null}
    </div>
  );
}
