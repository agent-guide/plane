/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 主卡的子项进度（issue-workflow-status-design §8.2 / §9）：主卡留在整体执行状态，
 * 用这一行说明四个部门各自到哪了——已完成几个、还有几个待确认、有没有失败——并提供
 * 「查看子项」进入只看这张主卡子项的视图。看板不画跨列连线，父子关系靠它和子卡上的父项行表达。
 */
import { useTranslation } from "@plane/i18n";
import type { TIssue } from "@plane/types";
import { cn } from "@plane/utils";

type Props = { issue: TIssue; workspaceSlug?: string; className?: string };

export function ChildProgress({ issue, workspaceSlug, className }: Props) {
  const { t } = useTranslation();
  const total = issue.child_total ?? 0;
  if (issue.parent_id || total <= 0) return null;

  const parts: { tone: string; text: string }[] = [
    { tone: "text-secondary", text: t("agent_teams_child_progress", { done: issue.child_done ?? 0, total }) },
  ];
  if (issue.child_waiting) parts.push({ tone: "text-warning-primary", text: t("agent_teams_child_waiting", { count: issue.child_waiting }) });
  if (issue.child_failed) parts.push({ tone: "text-danger-primary", text: t("agent_teams_child_failed", { count: issue.child_failed }) });

  return (
    <div className={cn("flex flex-wrap items-center gap-x-2 gap-y-0.5 text-caption-sm-regular", className)} data-testid="child-progress">
      {parts.map((part) => (
        <span key={part.text} className={part.tone}>
          {part.text}
        </span>
      ))}
      <a
        href={`/${workspaceSlug ?? ""}/projects/${issue.project_id}/issues/?parent=${issue.id}`}
        onClick={(event) => event.stopPropagation()}
        className="text-custom-primary-100 font-medium hover:underline"
      >
        {t("agent_teams_view_children")}
      </a>
    </div>
  );
}
