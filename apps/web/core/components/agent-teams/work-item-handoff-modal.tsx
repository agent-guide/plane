/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 工作项交接确认（状态专项设计 §10）：把一张没有在跑流程的工作项拖进流程入口，
 * 或在详情里选择入口步骤，都要先看清「启动哪一步、谁来处理、工作项去哪一列」，
 * 确认后才真正启动。看板与详情共用，保证两处的后果说明一致。
 */
import { useEffect, useState } from "react";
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
  /** 有活动执行：确认后会停止当前流程，并从这一步继续。 */
  active?: boolean;
  /** 同一个状态对应多个可启动的步骤时，让用户选一个（状态专项设计 §10）。 */
  choices?: { actionId: string; stepName: string; agentName?: string | null }[];
};

type Props = {
  handoff: WorkItemHandoffRequest | null;
  submitting: boolean;
  onClose: () => void;
  onConfirm: (actionId?: string, reason?: string) => void;
};

export function WorkItemHandoffModal({ handoff, submitting, onClose, onConfirm }: Props) {
  const { t } = useTranslation();
  const [skipReason, setSkipReason] = useState("");
  const [reasonMissing, setReasonMissing] = useState(false);
  const [chosenActionId, setChosenActionId] = useState<string | undefined>(undefined);
  // 每次弹出新请求都回到默认选项，不沿用上一次的选择。
  useEffect(() => {
    setChosenActionId(undefined);
    setSkipReason("");
    setReasonMissing(false);
  }, [handoff?.issueId, handoff?.targetStateName]);
  const choices = handoff?.choices ?? [];
  const selectedActionId = chosenActionId ?? choices[0]?.actionId;
  // 选了哪个步骤，下面的说明就说哪个步骤。
  const stepName = choices.find((choice) => choice.actionId === selectedActionId)?.stepName ?? handoff?.stepName;
  const agentName = choices.find((choice) => choice.actionId === selectedActionId)?.agentName ?? handoff?.agentName;
  return (
    <AlertModalCore
      handleClose={onClose}
      handleSubmit={() => {
        // 跳过前面的步骤必须写原因，空着不提交。
        if (handoff?.active && !skipReason.trim()) {
          setReasonMissing(true);
          return;
        }
        onConfirm(selectedActionId, skipReason.trim());
      }}
      isSubmitting={submitting}
      isOpen={handoff !== null}
      variant="primary"
      title={handoff?.active ? t("agent_teams_handoff_active_title") : t("agent_teams_handoff_confirm_title")}
      primaryButtonText={{
        loading: t("agent_teams_handoff_starting"),
        default: handoff?.active ? t("agent_teams_handoff_active_button") : t("agent_teams_handoff_confirm_button"),
      }}
      secondaryButtonText={t("cancel")}
      content={
        <div className="grid gap-2 text-body-sm-regular text-secondary">
          {choices.length > 1 ? (
            <fieldset className="grid gap-1.5">
              <legend className="sr-only">{t("agent_teams_handoff_choose_action")}</legend>
              <span>{t("agent_teams_handoff_choose_action")}</span>
              {choices.map((choice) => (
                <label key={choice.actionId} className="flex cursor-pointer items-center gap-2 rounded-md border border-subtle px-3 py-2 hover:bg-layer-2">
                  <input
                    type="radio"
                    name="handoff-action"
                    value={choice.actionId}
                    checked={selectedActionId === choice.actionId}
                    onChange={() => setChosenActionId(choice.actionId)}
                  />
                  <span className="text-primary">{choice.stepName}</span>
                  {choice.agentName ? (
                    <span className="text-tertiary">{t("agent_teams_handoff_confirm_agent", { name: choice.agentName })}</span>
                  ) : null}
                </label>
              ))}
            </fieldset>
          ) : null}
          {handoff?.active ? (
            <>
              <span>{t("agent_teams_handoff_active_stop")}</span>
              <span>{t("agent_teams_handoff_confirm_step", { step: stepName ?? "" })}</span>
              <label className="mt-1 grid gap-1">
                <span className="text-body-sm-medium text-primary">{t("agent_teams_handoff_reason")}</span>
                <textarea
                  value={skipReason}
                  onChange={(event) => {
                    setSkipReason(event.target.value);
                    if (event.target.value.trim()) setReasonMissing(false);
                  }}
                  rows={2}
                  maxLength={2000}
                  className="rounded-md border border-strong bg-layer-1 px-3 py-2 text-body-sm-regular text-primary outline-none focus:border-accent-strong"
                  data-testid="handoff-skip-reason"
                />
                <span className="text-caption-sm-regular text-tertiary">{t("agent_teams_handoff_reason_hint")}</span>
                {reasonMissing ? <span className="text-caption-sm-regular text-danger-primary">{t("agent_teams_handoff_reason")}</span> : null}
              </label>
            </>
          ) : handoff?.resumesIncompleteRun ? (
            // Resume keeps finished steps: the card lands on the unfinished step,
            // not on the entry column, so the entry step and its owner are not promised.
            <span>{t("agent_teams_handoff_confirm_resume")}</span>
          ) : (
            <>
              <span>{t("agent_teams_handoff_confirm_step", { step: stepName ?? "" })}</span>
              <span>
                {agentName
                  ? t("agent_teams_handoff_confirm_agent", { name: agentName })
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
