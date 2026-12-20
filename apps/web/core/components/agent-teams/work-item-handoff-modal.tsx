/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 工作项交接确认（状态专项设计 §10）：把一张没有在跑流程的工作项拖进流程入口，
 * 或在详情里选择入口步骤，都要先看清「启动哪一步、谁来处理、工作项去哪一列」，
 * 确认后才真正启动。看板与详情共用，保证两处的后果说明一致。
 */
import { useTranslation } from "@plane/i18n";
import { AlertModalCore } from "@/core/ui-compat";

export type WorkItemHandoffRequest = {
  issueId: string;
  projectId: string;
  /** 明确的流程动作标识；状态本身不决定启动哪个节点。 */
  actionId: string;
  stepName: string;
  agentName?: string | null;
  targetStateName?: string | null;
  /** 上次执行失败且已有完成的步骤：启动会沿用续跑语义，卡片不会停在入口栏。 */
  resumesIncompleteRun?: boolean;
};

type Props = {
  handoff: WorkItemHandoffRequest | null;
  submitting: boolean;
  onClose: () => void;
  onConfirm: () => void;
};

export function WorkItemHandoffModal({ handoff, submitting, onClose, onConfirm }: Props) {
  const { t } = useTranslation();
  return (
    <AlertModalCore
      handleClose={onClose}
      handleSubmit={onConfirm}
      isSubmitting={submitting}
      isOpen={handoff !== null}
      variant="primary"
      title={t("agent_teams_handoff_confirm_title")}
      primaryButtonText={{
        loading: t("agent_teams_handoff_starting"),
        default: t("agent_teams_handoff_confirm_button"),
      }}
      secondaryButtonText={t("cancel")}
      content={
        <div className="grid gap-2 text-body-sm-regular text-secondary">
          {handoff?.resumesIncompleteRun ? (
            // Resume keeps finished steps: the card lands on the unfinished step,
            // not on the entry column, so the entry step and its owner are not promised.
            <span>{t("agent_teams_handoff_confirm_resume")}</span>
          ) : (
            <>
              <span>{t("agent_teams_handoff_confirm_step", { step: handoff?.stepName ?? "" })}</span>
              <span>
                {handoff?.agentName
                  ? t("agent_teams_handoff_confirm_agent", { name: handoff.agentName })
                  : t("agent_teams_handoff_confirm_team")}
              </span>
              {handoff?.targetStateName ? (
                <span>{t("agent_teams_handoff_confirm_state", { state: handoff.targetStateName })}</span>
              ) : null}
            </>
          )}
          <span className="text-tertiary">{t("agent_teams_handoff_confirm_hint")}</span>
        </div>
      }
    />
  );
}
