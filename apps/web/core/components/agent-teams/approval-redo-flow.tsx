/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 完整驳回流程：方式选择 → 合法上级消歧 → 影响预览 → 确认提交。
 * 作为独立组件组合进共享确认单，工作卡与收件箱不再各写一套。
 */
import { useState } from "react";
import type { ReactNode } from "react";
import { useTranslation } from "@plane/i18n";
import { Button } from "@makeplane/propel/components/button";
import { suggestRedoAction, type RedoAction } from "@/components/agent-teams/redo-action";
import { RedoTargetSelector } from "@/components/agent-teams/redo-target-selector";
import {
  orchestrationService,
  type ApprovalAnswer,
  type RedoPreview,
} from "@/services/agent-teams/orchestration.service";

type Props = {
  workspaceSlug: string;
  approvalId: string;
  enabled: boolean;
  answering: string;
  onAnswer: (answer: ApprovalAnswer) => Promise<void>;
  children: (submit: (answer: ApprovalAnswer) => void) => ReactNode;
};

export function ApprovalRedoFlow({ workspaceSlug, approvalId, enabled, answering, onAnswer, children }: Props) {
  const { t } = useTranslation();
  const [candidates, setCandidates] = useState<Array<{ key: string; name: string }>>([]);
  const [preview, setPreview] = useState<RedoPreview | null>(null);
  const [previewError, setPreviewError] = useState("");
  const [lastReject, setLastReject] = useState<ApprovalAnswer | null>(null);
  const [action, setAction] = useState<RedoAction>("redispatch");
  const [actionTouched, setActionTouched] = useState(false);

  const submit = async (answer: ApprovalAnswer, confirmedRedo = false) => {
    if (!enabled) {
      try {
        await onAnswer(answer);
      } catch {
        // 调用方负责展示结构化错误；这里只防止事件回调形成未处理拒绝。
      }
      return;
    }
    const { decision, reason = "" } = answer;
    let selectedAction = action;
    if (decision === "rejected") {
      setLastReject(answer);
      if (!actionTouched) {
        selectedAction = suggestRedoAction(reason) ?? action;
        setAction(selectedAction);
      }
    }
    if (decision === "rejected" && !confirmedRedo && !answer.retryRouting) {
      setPreviewError("");
      try {
        const result = await orchestrationService.previewApprovalRedo(
          workspaceSlug,
          approvalId,
          reason,
          answer.targetNodeRef,
          selectedAction
        );
        setCandidates([]);
        setPreview(result);
      } catch (error) {
        const typed = error as { code?: string; candidates?: Array<{ key: string; name: string }> };
        if (typed.code === "redo_target_required") setCandidates(typed.candidates ?? []);
        else setPreviewError(t("agent_teams_redo_preview_failed"));
      }
      return;
    }
    try {
      await onAnswer({ ...answer, redoAction: selectedAction });
      setCandidates([]);
      setPreview(null);
      setLastReject(null);
    } catch (error) {
      const typed = error as { code?: string; candidates?: Array<{ key: string; name: string }> };
      if (typed.code === "redo_target_required") setCandidates(typed.candidates ?? []);
    }
  };

  return (
    <>
      {enabled ? (
        <div
          className="mb-2 flex flex-wrap items-center gap-2 text-12 text-tertiary"
          role="group"
          aria-label={t("agent_teams_redo_action_hint")}
        >
          <span>{t("agent_teams_redo_action_hint")}</span>
          {(["redo_content", "redispatch"] as const).map((item) => (
            <Button
              key={item}
              stretch="auto"
              variant={action === item ? "secondary" : "ghost"}
              size="sm"
              aria-pressed={action === item}
              onClick={() => {
                setPreview(null);
                setCandidates([]);
                setAction(item);
                setActionTouched(true);
              }}
              label={t(item === "redo_content" ? "agent_teams_redo_content" : "agent_teams_redispatch")}
            />
          ))}
        </div>
      ) : null}
      {children((answer) => void submit(answer))}
      {previewError ? (
        <p className="mt-2 text-12 text-danger-primary" role="alert">
          {previewError}
        </p>
      ) : null}
      {preview && lastReject ? (
        <div className="mt-2 grid gap-2 rounded-md border border-warning-subtle bg-warning-subtle p-3" role="alert">
          <p className="text-12 font-medium text-primary">{t("agent_teams_redo_preview_title")}</p>
          <p className="text-12 text-secondary">
            {t("agent_teams_redo_preview_affected", {
              steps: preview.affectedSteps.map((step) => step.name).join("、"),
            })}
          </p>
          <p className="text-12 text-secondary">
            {preview.preservedSteps.length
              ? t("agent_teams_redo_preview_preserved", {
                  steps: preview.preservedSteps.map((step) => step.name).join("、"),
                })
              : t("agent_teams_redo_preview_preserved_empty")}
          </p>
          <div className="flex gap-2">
            <Button
              stretch="auto"
              variant="primary"
              size="lg"
              disabled={!!answering}
              label={t("agent_teams_redo_preview_confirm")}
              onClick={() => void submit({ ...lastReject, targetNodeRef: preview.target.key }, true)}
            />
            <Button
              stretch="auto"
              variant="secondary"
              size="lg"
              label={t("agent_teams_cancel")}
              onClick={() => setPreview(null)}
            />
          </div>
        </div>
      ) : null}
      {candidates.length > 0 && lastReject ? (
        <RedoTargetSelector
          candidates={candidates}
          disabled={!!answering}
          onSelect={(targetNodeRef) => void submit({ ...lastReject, targetNodeRef })}
        />
      ) : null}
    </>
  );
}
