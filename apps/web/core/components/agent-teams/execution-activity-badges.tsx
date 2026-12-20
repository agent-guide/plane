/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 流程活动标记（issue-workflow-status-design §9 卡片标记）：工作项的看板栏目只表达
 * 它所在阶段，流程此刻在做什么由这里的标记表达。注意力顺序固定——需要我操作 >
 * 等待他人 > 正在执行——所以「一条分支等我确认、另一条还在跑」时，卡片第一眼
 * 看到的是等我确认。
 */
import { useTranslation } from "@plane/i18n";
import type { TIssue } from "@plane/types";
import { cn } from "@plane/utils";

type Tone = "attention" | "waiting" | "running" | "managed";

const TONE_CLASS: Record<Tone, string> = {
  managed: "bg-layer-2 text-tertiary",
  attention: "bg-warning-subtle text-warning-primary",
  waiting: "bg-layer-2 text-secondary",
  running: "bg-layer-1 text-tertiary",
};

export function ExecutionActivityBadges({ issue, className }: { issue: TIssue; className?: string }) {
  const { t } = useTranslation();
  if (!issue.execution_active) return null;

  // 「由流程管理」说明这张卡的身份，排在流程活动前面。
  const badges: { tone: Tone; text: string }[] = issue.execution_managed_active
    ? [{ tone: "managed", text: t("agent_teams_card_managed") }]
    : [];
  if (issue.execution_waiting_for_user)
    badges.push({ tone: "attention", text: t("agent_teams_activity_waiting_for_you") });
  else if (issue.execution_waiting)
    badges.push({ tone: "waiting", text: t("agent_teams_activity_waiting_for_others") });
  if (issue.execution_running_steps)
    badges.push({
      tone: "running",
      text: t("agent_teams_activity_running_steps", { count: issue.execution_running_steps }),
    });
  if (badges.length === 0) return null;

  return (
    <div className={cn("flex flex-wrap gap-1", className)} data-testid="execution-activity-badges">
      {badges.map((badge) => (
        <span key={badge.text} className={cn("rounded px-1.5 py-0.5 text-caption-sm-regular", TONE_CLASS[badge.tone])}>
          {badge.text}
        </span>
      ))}
    </div>
  );
}
