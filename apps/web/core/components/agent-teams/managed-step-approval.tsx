/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 流程托管的子卡就地答复（issue-workflow-status-design §8.2）：子卡由所属步骤驱动，
 * 用户在这张卡上直接确认它那一步，不必跳回主工作项。答复后卡片状态随步骤变化。
 */
import { useState } from "react";
import { observer } from "mobx-react";
import useSWR from "swr";
import { useTranslation } from "@plane/i18n";
import { TOAST_TYPE, setToast } from "@/plane-compat/toast";
import { ApprovalInlineCard } from "@/components/agent-teams/approval-inline-card";
import type { AnswerAttachment } from "@/components/agent-teams/approval-attachments";
import { orchestrationService } from "@/services/agent-teams/orchestration.service";

type Props = { workspaceSlug: string; projectId: string; issueId: string };

export const ManagedStepApproval = observer(function ManagedStepApproval({ workspaceSlug, projectId, issueId }: Props) {
  const { t } = useTranslation();
  const [answering, setAnswering] = useState("");
  const [textAnswer, setTextAnswer] = useState("");
  const [attachments, setAttachments] = useState<AnswerAttachment[]>([]);
  const { data, mutate } = useSWR(
    ["orchestration", "managed-step-approval", workspaceSlug, projectId, issueId],
    () => orchestrationService.getWorkItemStatusActions(workspaceSlug, projectId, issueId),
    { revalidateOnFocus: true }
  );
  const approval = data?.pendingApproval ?? null;
  const stepName = approval?.question?.trim() || approval?.nodeRef || "";
  if (!approval) return null;

  return (
    <div className="grid gap-1.5" data-testid="managed-step-approval">
      <p className="text-body-xs-medium text-secondary">
        {t("agent_teams_step_approval_title", { step: stepName })}
      </p>
      <ApprovalInlineCard
        approval={approval}
        workspaceSlug={workspaceSlug}
        answering={answering}
        textAnswer={textAnswer}
        onTextChange={setTextAnswer}
        attachments={attachments}
        onAttachmentsChange={setAttachments}
        onAnswer={async (decision, reason, attachmentIds) => {
          setAnswering(decision);
          try {
            await orchestrationService.answerApproval(workspaceSlug, approval.id, decision, reason, attachmentIds);
            await mutate();
          } catch {
            setToast({ type: TOAST_TYPE.ERROR, title: t("common.error.label"), message: t("agent_teams_inbox_answer_failed") });
          } finally {
            setAnswering("");
          }
        }}
      />
    </div>
  );
});
