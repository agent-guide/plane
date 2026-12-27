/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 驳回 = 把工作退回给上游某一步的负责人：退给谁 → 要他做什么 → 理由 → 确认。
 * 工作卡、收件箱详情、子卡就地确认共用这一张面板。
 */
import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useTranslation } from "@plane/i18n";
import { Button } from "@makeplane/propel/components/button";
import { RadioGroupField, RadioGroupFieldOption } from "@makeplane/propel/components/radio-group-field";
import { TextArea } from "@/core/ui-compat";
import { FormSelect } from "@/components/agent-teams/form-select";
import {
  orchestrationService,
  type ApprovalAnswer,
  type ApprovalReturnNote,
  type RedoAction,
  type RedoPreviewScope,
  type RedoTarget,
} from "@/services/agent-teams/orchestration.service";

type RedoRequestError = Error & {
  code?: string;
  candidates?: Array<{ key: string; name: string }>;
  targets?: RedoTarget[];
};

/** 目标定不下来时服务端回的两个码：由面板带最新的可退回步骤回到第一步。 */
const PANEL_ERROR_CODES = new Set(["redo_target_required", "workflow_node_invalid"]);

/** 这次作答是否经过退回面板——其中的目标类错误已由面板说明。 */
export function isReturnPanelError(answer: ApprovalAnswer, code?: string): boolean {
  return (
    !!code &&
    PANEL_ERROR_CODES.has(code) &&
    answer.decision === "rejected" &&
    !answer.retryRouting &&
    !!answer.redoAction
  );
}

const kindKey = (nodeType?: string) =>
  nodeType === "ai"
    ? "agent_teams_kind_agent"
    : nodeType === "tool"
      ? "agent_teams_kind_tool"
      : "agent_teams_kind_human";

/** 确认单为什么重新出现：工作被退回到这一步，或上游被退回。 */
export function ApprovalReturnNote({ note }: { note: ApprovalReturnNote }) {
  const { t } = useTranslation();
  return (
    <p
      className="rounded-md border border-subtle bg-layer-1 px-3 py-2 text-body-xs-regular leading-5 whitespace-pre-wrap text-secondary"
      data-testid="approval-return-note"
    >
      {note.kind === "return"
        ? t("agent_teams_return_note_return", {
            by: note.by,
            from: note.fromName,
            action: t(note.action === "redispatch" ? "agent_teams_redispatch" : "agent_teams_redo_content"),
            reason: note.reason,
          })
        : t("agent_teams_return_note_upstream", {
            by: note.by,
            target: note.targetName ?? "",
            reason: note.reason,
          })}
    </p>
  );
}

type Props = {
  workspaceSlug: string;
  approvalId: string;
  /** 进行中的作答键（防重复点击 + 按钮内 loading 态）。 */
  answering: string;
  /** 理由与附件沿用确认单的草稿：返回后不丢。 */
  textAnswer: string;
  onTextChange: (value: string) => void;
  attachmentSlot?: ReactNode;
  attachmentIds?: string[];
  onAnswer: (answer: ApprovalAnswer) => void | Promise<void>;
  onBack: () => void;
};

export function ApprovalReturnPanel({
  workspaceSlug,
  approvalId,
  answering,
  textAnswer,
  onTextChange,
  attachmentSlot,
  attachmentIds,
  onAnswer,
  onBack,
}: Props) {
  const { t, currentLocale } = useTranslation();
  const labelId = useId();
  const listSeparator = /^(zh|ja)/.test(currentLocale) ? "、" : ", ";
  const requestSeq = useRef(0);
  const [targets, setTargets] = useState<RedoTarget[]>([]);
  const [targetKey, setTargetKey] = useState("");
  const [action, setAction] = useState<RedoAction>("redo_content");
  const [scope, setScope] = useState<RedoPreviewScope | null>(null);
  /** 上游没有可退回的步骤：驳回后这项工作终止。 */
  const [terminal, setTerminal] = useState(false);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState<{ text: string; failed: boolean } | null>(null);

  const busy = answering !== "";
  const target = targets.find((item) => item.key === targetKey) ?? null;
  const contentReady = textAnswer.trim().length > 0 || (attachmentIds?.length ?? 0) > 0;

  const explain = useCallback(
    (error: RedoRequestError) => {
      if (error.targets) setTargets(error.targets);
      const code = error.code;
      if (!code || !PANEL_ERROR_CODES.has(code)) return;
      // 目标定不下来（例如并行的另一张确认单刚被答复）：带最新的步骤回到第一步。
      if (code === "redo_target_required") {
        setTargetKey("");
        setScope(null);
      }
      setMessage({ text: t(`agent_teams_error_${code}`), failed: code !== "redo_target_required" });
    },
    [t]
  );

  // 不带选择 = 看默认退给谁；带了选择 = 这次驳回的安排。
  const preview = useCallback(
    async (selection?: { key: string; action: RedoAction }) => {
      const seq = ++requestSeq.current;
      setLoading(true);
      if (selection) setMessage(null);
      try {
        const result = await orchestrationService.previewApprovalRedo(
          workspaceSlug,
          approvalId,
          selection ? { targetNodeRef: selection.key, redoAction: selection.action } : {}
        );
        if (seq !== requestSeq.current) return;
        if ("noTarget" in result) {
          setTargets([]);
          setTargetKey("");
          setScope(null);
          setTerminal(true);
          return;
        }
        setTerminal(false);
        setTargets(result.targets ?? []);
        setScope(result);
        // 默认退给最近的一步；多个步骤同样近时服务端要求先选。
        if (!selection) setTargetKey(result.target.key);
      } catch (error) {
        if (seq === requestSeq.current) explain(error as RedoRequestError);
      } finally {
        if (seq === requestSeq.current) setLoading(false);
      }
    },
    [workspaceSlug, approvalId, explain]
  );

  useEffect(() => {
    void preview();
  }, [preview]);

  const chooseTarget = (key: string) => {
    // 「重新判断下一步」只有负责决定下一步的步骤才能做。
    const canRedispatch = targets.some((item) => item.key === key && item.canRedispatch);
    const nextAction = canRedispatch ? action : "redo_content";
    setTargetKey(key);
    setAction(nextAction);
    void preview({ key, action: nextAction });
  };

  const chooseAction = (nextAction: RedoAction) => {
    setAction(nextAction);
    if (targetKey) void preview({ key: targetKey, action: nextAction });
  };

  const confirm = async () => {
    const answer: ApprovalAnswer = {
      decision: "rejected",
      reason: textAnswer.trim(),
      attachmentIds: attachmentIds ?? [],
      ...(target ? { targetNodeRef: target.key, redoAction: action } : {}),
    };
    setMessage(null);
    try {
      await onAnswer(answer);
    } catch (error) {
      // 面板说明不了的失败由调用方按既有方式提示。
      explain(error as RedoRequestError);
    }
  };

  const stepList = (steps: Array<{ name: string }>) => steps.map((step) => step.name).join(listSeparator);
  // 重派保留目标自己的工作结果，只把它之后已开始的步骤算作重新执行。
  const affected = (scope?.affectedSteps ?? []).filter(
    (step) => action !== "redispatch" || step.key !== scope?.target.key
  );
  const canConfirm = !busy && !loading && (terminal || !!target) && contentReady;

  return (
    <div className="flex flex-col gap-3" data-testid="approval-return-panel">
      <div role="group" aria-labelledby={`${labelId}-target`} className="grid gap-1.5">
        <span id={`${labelId}-target`} className="text-body-xs-medium text-secondary">
          {t("agent_teams_return_target_label")}
        </span>
        <FormSelect
          value={targetKey}
          placeholder={t("agent_teams_return_target_placeholder")}
          options={targets.map((item) => ({
            id: item.key,
            name: item.ownerName ? `${item.name} · ${item.ownerName}` : `${item.name} · ${t(kindKey(item.nodeType))}`,
          }))}
          onChange={chooseTarget}
          disabled={busy || terminal}
        />
      </div>
      {target ? (
        <RadioGroupField
          label={t("agent_teams_return_action_label")}
          name="return-action"
          density="comfortable"
          size="md"
          value={action}
          onValueChange={(value) => chooseAction(value as RedoAction)}
          disabled={busy}
          hint={target.canRedispatch ? undefined : t("agent_teams_return_redispatch_unavailable")}
        >
          <RadioGroupFieldOption
            value="redo_content"
            label={t("agent_teams_redo_content")}
            description={t("agent_teams_return_redo_hint")}
          />
          <RadioGroupFieldOption
            value="redispatch"
            label={t("agent_teams_redispatch")}
            description={t("agent_teams_return_redispatch_hint")}
            disabled={!target.canRedispatch}
          />
        </RadioGroupField>
      ) : null}
      <div role="group" aria-labelledby={`${labelId}-reason`} className="grid gap-1.5">
        <span id={`${labelId}-reason`} className="text-body-xs-medium text-secondary">
          {t("agent_teams_return_reason_label")}
          <span className="text-danger-primary" aria-hidden>
            {" "}
            *
          </span>
        </span>
        <TextArea
          value={textAnswer}
          onChange={(e) => onTextChange(e.target.value)}
          placeholder={t("agent_teams_return_reason_placeholder")}
          rows={3}
          className="min-h-[72px] w-full text-[13px]"
        />
        {attachmentSlot}
      </div>
      {/* 还没选退给谁时没有「安排」可说：由上面的提示请人先选。 */}
      {terminal || targetKey ? (
        <div
          className="rounded-md border border-subtle bg-layer-1 p-3 text-body-xs-regular leading-5"
          aria-busy={loading}
        >
          {terminal ? (
            <p className="text-secondary">{t("agent_teams_return_no_target")}</p>
          ) : loading || !scope ? (
            <p className="text-tertiary">{t("agent_teams_return_scope_loading")}</p>
          ) : (
            <>
              <p className="font-medium text-primary">{t("agent_teams_redo_preview_title")}</p>
              {action === "redispatch" ? (
                <p className="mt-1 text-secondary">
                  {t("agent_teams_return_keeps_result", { step: scope.target.name })}
                </p>
              ) : null}
              {affected.length ? (
                <p className="mt-1 text-secondary">
                  {t("agent_teams_redo_preview_affected", { steps: stepList(affected) })}
                </p>
              ) : null}
              <p className="mt-1 text-secondary">
                {scope.preservedSteps.length
                  ? t("agent_teams_redo_preview_preserved", { steps: stepList(scope.preservedSteps) })
                  : t("agent_teams_redo_preview_preserved_empty")}
              </p>
            </>
          )}
        </div>
      ) : null}

      {message ? (
        <p
          className={`text-body-xs-regular ${message.failed ? "text-danger-primary" : "text-secondary"}`}
          role={message.failed ? "alert" : "status"}
        >
          {message.text}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button
          stretch="auto"
          variant="danger-outline"
          size="lg"
          loading={busy}
          disabled={!canConfirm}
          title={contentReady ? undefined : t("agent_teams_error_approval_content_required")}
          onClick={() => void confirm()}
          label={t("agent_teams_return_confirm")}
        />
        <Button
          stretch="auto"
          variant="secondary"
          size="lg"
          disabled={busy}
          onClick={onBack}
          label={t("agent_teams_return_back")}
        />
      </div>
    </div>
  );
}
