/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 列表行上的流程标记（issue-workflow-status-design §8.3）：注意力顺序和看板卡片一致——
 * 需要我操作 > 等待他人；再加「由流程管理」说明这张卡的身份。行高有限，所以压成一枚小标记。
 */
import { useTranslation } from "@plane/i18n";
import type { TIssue } from "@plane/types";
import { cn } from "@plane/utils";

export function RowActivity({ issue, className }: { issue: TIssue; className?: string }) {
  const { t } = useTranslation();
  const parts: { tone: string; text: string }[] = [];
  if (issue.execution_managed_active) parts.push({ tone: "bg-layer-2 text-tertiary", text: t("agent_teams_card_managed") });
  if (issue.execution_waiting_for_user)
    parts.push({ tone: "bg-warning-subtle text-warning-primary", text: t("agent_teams_activity_waiting_for_you") });
  else if (issue.execution_waiting)
    parts.push({ tone: "bg-layer-2 text-secondary", text: t("agent_teams_activity_waiting_for_others") });
  if (parts.length === 0) return null;
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-1", className)} data-testid="row-activity">
      {parts.map((part) => (
        <span key={part.text} className={cn("rounded px-1.5 py-0.5 text-caption-sm-regular", part.tone)}>
          {part.text}
        </span>
      ))}
    </span>
  );
}
