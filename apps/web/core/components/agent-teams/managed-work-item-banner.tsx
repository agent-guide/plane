/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 执行绑定子卡的说明条（issue-workflow-status-design §8.2）：告诉用户这张卡为什么不能
 * 手工改状态、它属于哪个主工作项的哪一步，并给出回到主工作项的入口——确认、重做、
 * 取消这些推进动作都在主工作项里完成。
 */
import { useTranslation } from "@plane/i18n";
import type { TIssue } from "@plane/types";
import { generateWorkItemLink } from "@plane/utils";
// hooks
import { useProject } from "@/hooks/store/use-project";
import { useIssueDetail } from "@/hooks/store/use-issue-detail";

export function ManagedWorkItemBanner({ issue, workspaceSlug }: { issue: TIssue; workspaceSlug?: string }) {
  const { t } = useTranslation();
  const { getProjectIdentifierById } = useProject();
  const {
    issue: { getIssueById },
  } = useIssueDetail();
  const managed = issue.execution_managed;
  if (!managed) return null;
  const root = getIssueById(managed.rootIssueId);
  return (
    <div
      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-subtle bg-layer-2 px-4 py-2.5 text-body-sm-regular text-secondary"
      data-testid="managed-work-item-banner"
    >
      <span>
        {managed.managed
          ? t("agent_teams_managed_banner", { step: managed.stepName || managed.nodeName, root: managed.rootIssueName })
          : t("agent_teams_managed_created", { step: managed.nodeName, root: managed.rootIssueName })}
      </span>
      <a
        href={generateWorkItemLink({
          workspaceSlug,
          projectId: issue.project_id,
          issueId: managed.rootIssueId,
          projectIdentifier: getProjectIdentifierById(issue.project_id),
          sequenceId: root?.sequence_id,
        })}
        className="text-custom-primary-100 font-medium hover:underline"
      >
        {t("agent_teams_managed_open_root")}
      </a>
    </div>
  );
}
