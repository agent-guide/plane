/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 子卡的父项标识（issue-workflow-status-design §9）：子卡次要行显示「↳ 父项标题」，
 * 点一下进入父卡。看板不画跨列连线，父子关系只靠这一行表达。
 */
import { observer } from "mobx-react";
import { useTranslation } from "@plane/i18n";
import type { TIssue } from "@plane/types";
import { cn, generateWorkItemLink } from "@plane/utils";
// hooks
import { useProject } from "@/hooks/store/use-project";
import { useIssueDetail } from "@/hooks/store/use-issue-detail";

type Props = { issue: TIssue; workspaceSlug?: string; className?: string };

export const KanbanParentLine = observer(function KanbanParentLine({ issue, workspaceSlug, className }: Props) {
  const { t } = useTranslation();
  const {
    issue: { getIssueById },
  } = useIssueDetail();
  const { getProjectIdentifierById } = useProject();
  if (!issue.parent_id) return null;
  const parent = getIssueById(issue.parent_id);
  const label = parent?.name ?? t("agent_teams_managed_open_root");
  const href = generateWorkItemLink({
    workspaceSlug,
    projectId: issue.project_id,
    issueId: issue.parent_id,
    projectIdentifier: getProjectIdentifierById(issue.project_id),
    sequenceId: parent?.sequence_id,
  });
  return (
    <a
      href={href}
      onClick={(event) => event.stopPropagation()}
      className={cn(
        "flex items-center gap-1 truncate text-caption-sm-regular text-tertiary hover:text-primary",
        className
      )}
      title={label}
    >
      <span aria-hidden>↳</span>
      <span className="truncate">{label}</span>
    </a>
  );
});
