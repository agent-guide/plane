/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * Agent Teams extension — 审批作答区（收件箱详情/工作卡执行面板/流内审批卡共用）。
 *
 * 形态：
 * - 只选下一步：系统判断不了时的兜底单，以及人工决定的分派节点补发的确认单；
 * - 批准 / 驳回，或画布自定义表态选项，可带备注与附件；
 * - 由审批人选下一步的人工确认单：先选下一步再批准；
 * - 员工求助（纯自由文本）：答复任意内容，同一轮继续。
 *
 * 交互对标 HITL 确认区成熟实践（GitHub Actions 审批 / n8n 手动审批）：
 * - 批准=主按钮、驳回/终止=危险描边按钮（权重分层）
 * - 驳回 = 把工作退回给上游某一步：点「驳回」先进退回面板（退给谁 → 要他做什么 →
 *   理由 → 确认），说明或附件在面板里必填；旧快照的终止选项仍至少提供说明或附件
 * - 作答进行中走按钮 spinner（非「…」占位）
 * - 文本域最小高度 3 行；仅员工求助的自由文本形态 Enter 提交 / Shift+Enter 换行
 */
import { useState } from "react";
import type { ReactNode } from "react";
import { useTranslation } from "@plane/i18n";
import { Button } from "@makeplane/propel/components/button";
import { Dialog, DialogContent, DialogTitle } from "@makeplane/propel/components/dialog";
import { Paperclip } from "lucide-react";
import { TextArea } from "@/core/ui-compat";
import type { ApprovalAnswer, ApprovalDecision, BranchSupplement } from "@/services/agent-teams/orchestration.service";
import { saveApprovalBranchSupplement } from "@/services/agent-teams/orchestration.service";
import { NextStepPicker } from "@/components/agent-teams/next-step-picker";
import { ExecutionCancelButton } from "@/components/agent-teams/execution-cancel-button";
import { ApprovalReturnPanel } from "@/components/agent-teams/approval-redo-flow";
import { ApprovalAttachmentUpload, type AnswerAttachment } from "@/components/agent-teams/approval-attachments";

export type ApprovalAnswerOption = { label: string; value: string; terminal?: boolean };

export interface ApprovalAnswerPayload {
  freeText: boolean;
  options: ApprovalAnswerOption[];
  /** 人工确认节点（批准/驳回）：默认形态驳回=把工作退回上游某一步，可附理由/附件。 */
  humanNode?: boolean;
  /** 旧发布快照的自定义表态选项；新版本不再产生。 */
  customOptions?: boolean;
  /** 旧发布快照开启了「通过前需要确认人补充内容」。 */
  contentRequired?: boolean;
  /** 人工确认节点配置了分支走向：处理人批准前必须选一项。 */
  nextSteps?: { options: ApprovalAnswerOption[]; selectionMode: "single" | "multiple" } | null;
  /** 已挂载的方向草稿，刷新后恢复说明与附件摘要。 */
  initialSupplements?: BranchSupplement[];
  /** 只选下一步的确认单；humanDecided 的节点从不调模型，没有「让系统重新判断」。 */
  nextStepOnly?: { selectionMode: "single" | "multiple"; humanDecided: boolean };
}

const DEFAULT_ACTIONS = [
  { label: "approve", value: "approve" },
  { label: "reject", value: "reject", terminal: true },
];

type ApprovalAnswerAreaProps = {
  approval: ApprovalAnswerPayload;
  workspaceSlug: string;
  approvalId: string;
  /** 进行中的作答键（防重复点击 + 按钮内 loading 态）。 */
  answering: string;
  textAnswer: string;
  /** 附件上传区（随作答提交）。 */
  attachmentSlot?: ReactNode;
  /** 已上传附件 id（作答随行提交；>0 时空文本也可提交——纯附件作答是合法场景）。 */
  attachmentIds?: string[];
  onTextChange: (value: string) => void;
  onAnswer: (answer: ApprovalAnswer) => void | Promise<void>;
  /** 人工确认单可取消整个执行；由工作卡/收件箱入口接同一个既有取消链。 */
  onCancelExecution?: () => Promise<void>;
  /** 管理员操作入口（如调整确认人），与批准/驳回/取消同一操作行。 */
  actionSlot?: ReactNode;
};

export function ApprovalAnswerArea(props: ApprovalAnswerAreaProps) {
  // 审批中心会复用同一组件位置切换确认单；按确认单重建内部草稿，杜绝跨单串值。
  return <ApprovalAnswerAreaContent key={props.approvalId} {...props} />;
}

function ApprovalAnswerAreaContent(props: ApprovalAnswerAreaProps) {
  // 驳回 = 把工作退回给上游某一步：点「驳回」先进退回面板。
  // 旧快照的自定义选项驳回即终止，没有可退回的对象，不进面板。
  const [returning, setReturning] = useState(false);
  const returnsUpstream = props.approval.humanNode === true && props.approval.customOptions !== true;
  return (
    <>
      {/* 表单保持挂载：返回时已选的下一步与方向草稿不丢。 */}
      <div hidden={returning}>
        <ApprovalAnswerForm {...props} onReject={returnsUpstream ? () => setReturning(true) : undefined} />
      </div>
      {returning && returnsUpstream ? (
        <ApprovalReturnPanel
          key="return-panel"
          workspaceSlug={props.workspaceSlug}
          approvalId={props.approvalId}
          answering={props.answering}
          textAnswer={props.textAnswer}
          onTextChange={props.onTextChange}
          attachmentSlot={props.attachmentSlot}
          attachmentIds={props.attachmentIds}
          onAnswer={props.onAnswer}
          onBack={() => setReturning(false)}
        />
      ) : null}
    </>
  );
}

function ApprovalAnswerForm({
  approval,
  workspaceSlug,
  approvalId,
  answering,
  textAnswer,
  attachmentSlot,
  attachmentIds,
  onTextChange,
  onAnswer,
  onCancelExecution,
  actionSlot,
  onReject,
}: ApprovalAnswerAreaProps & { onReject?: () => void }) {
  const { t } = useTranslation();
  const [selectedSteps, setSelectedSteps] = useState<string[]>([]);
  const [stepMissing, setStepMissing] = useState(false);
  const [supplementBranch, setSupplementBranch] = useState<string | null>(null);
  const [supplementSaving, setSupplementSaving] = useState(false);
  const [supplementSaveFailed, setSupplementSaveFailed] = useState(false);
  const [supplementDrafts, setSupplementDrafts] = useState<
    Record<string, { reason: string; attachments: AnswerAttachment[] }>
  >(() =>
    Object.fromEntries(
      (approval.initialSupplements ?? []).map((item) => [
        item.branch,
        {
          reason: item.reason,
          attachments: (item.attachments ?? []).map((attachment) =>
            Object.assign({}, attachment, { status: "done" as const })
          ),
        },
      ])
    )
  );
  const busy = answering !== "";
  const attachmentCount = attachmentIds?.length ?? 0;

  // 受控输入契约：每次 input（含输入法组合中的输入）都必须把新值同步回 state。
  // 曾在组合期间跳过回写——但受控输入框在事件结束时若 state 未更新，React 会把
  // 输入框还原为旧值，等于每敲一个字母就清空一次、合成被静默取消（CDP
  // Input.imeSetComposition 实测复现）。只要 state 始终与输入框一致，
  // 重渲染不会改写输入框，输入法组合自然不被打断。
  const hasReason = textAnswer.trim().length > 0;
  const supplied = attachmentIds ?? [];
  const requiredMessage = t("agent_teams_next_step_required");
  const chooseSteps = (value: string[]) => {
    setSelectedSteps(value);
    setStepMissing(false);
  };

  // ── 批准 / 驳回 / 自定义表态 / 兜底选路共用同一确认单 ─────────────────────
  const options = approval.options ?? [];
  const actions = options.length > 0 ? options : DEFAULT_ACTIONS;
  // 人工确认节点的默认动作：后端只存 ASCII 语义值（Approve/Reject——库字符集
  // 不接受中文），用户文案由前端按 value 用 i18n 映射。
  const isDefaultHumanAction = (option: ApprovalAnswerOption) =>
    !!approval.humanNode && !approval.customOptions && (option.value === "approve" || option.value === "reject");
  const actionLabel = (option: ApprovalAnswerOption) =>
    isDefaultHumanAction(option)
      ? option.value === "approve"
        ? t("agent_teams_panel_approve")
        : t("agent_teams_inbox_confirm_reject")
      : option.label;
  const nextSteps = approval.nextStepOnly
    ? { options: approval.options, selectionMode: approval.nextStepOnly.selectionMode }
    : (approval.nextSteps ?? null);
  const submit = (decision: ApprovalDecision, option?: ApprovalAnswerOption) => {
    if (decision === "approved" && nextSteps && selectedSteps.length === 0) {
      // 驳回与终止选项不需要先选下一步，只有批准才拦。
      setStepMissing(true);
      // 方向选择组件在 invalid 后自行把焦点交回第一个选项。
      return;
    }
    onAnswer({
      decision,
      reason: textAnswer.trim(),
      attachmentIds: supplied,
      optionValue: option?.value,
      // 点的是哪个选项：数字员工求助的选项没有取值，服务端按选项文字作答。
      optionLabel: option?.label,
      selectedBranches: nextSteps ? selectedSteps : undefined,
      branchSupplements:
        decision === "approved" && nextSteps
          ? selectedSteps
              .map((branch) => {
                const draft = supplementDrafts[branch];
                return {
                  branch,
                  reason: draft?.reason.trim() ?? "",
                  attachmentIds: (draft?.attachments ?? [])
                    .filter((attachment) => attachment.status === "done")
                    .map((attachment) => attachment.id),
                };
              })
              .filter((item) => item.reason || item.attachmentIds.length > 0)
          : undefined,
    });
  };
  // 旧快照的内容必填约束仍生效；新人工节点通过时说明与附件均选填。
  const needsContent = approval.humanNode === true && approval.contentRequired === true;
  const contentReady = hasReason || attachmentCount > 0;
  const supplementUploadPending = selectedSteps.some((branch) =>
    (supplementDrafts[branch]?.attachments ?? []).some((attachment) => attachment.status !== "done")
  );
  const freeTextAsk = approval.freeText && options.length === 0 && !approval.humanNode;

  const returnsUpstream = approval.humanNode === true && approval.customOptions !== true && !!onReject;
  const actionButtons = approval.nextStepOnly ? (
    <div className="flex flex-wrap gap-2">
      <Button
        stretch="auto"
        variant="primary"
        size="lg"
        loading={busy}
        disabled={busy || supplementUploadPending}
        label={t("agent_teams_branch_selection_confirm")}
        onClick={() => submit("approved")}
      />
      {approval.nextStepOnly.humanDecided ? null : (
        <Button
          stretch="auto"
          variant="secondary"
          size="lg"
          disabled={busy}
          label={t("agent_teams_branch_selection_retry")}
          onClick={() =>
            onAnswer({
              decision: "rejected",
              reason: textAnswer.trim(),
              attachmentIds: supplied,
              retryRouting: true,
            })
          }
        />
      )}
    </div>
  ) : (
    <div className="flex flex-wrap gap-2">
      {actions.map((option) => {
        const terminal = option.terminal === true;
        return (
          <Button
            stretch="auto"
            key={option.value}
            variant={terminal ? "danger-outline" : "primary"}
            size="lg"
            loading={answering === option.value}
            disabled={
              busy ||
              // 退回上游的驳回不在这里卡说明：理由在退回面板里必填。
              (terminal && !(returnsUpstream ? true : approval.humanNode ? contentReady : hasReason)) ||
              (needsContent && !terminal && !contentReady) ||
              (!terminal && supplementUploadPending)
            }
            onClick={() => {
              if (terminal && isDefaultHumanAction(option) && onReject) onReject();
              else submit(terminal ? "rejected" : "approved", option);
            }}
            label={actionLabel(option)}
          />
        );
      })}
      {approval.humanNode && onCancelExecution ? (
        <ExecutionCancelButton disabled={busy} onCancel={onCancelExecution} />
      ) : null}
      {actionSlot}
    </div>
  );

  // 员工求助的纯自由文本形态：填好即提交，没有驳回。
  if (freeTextAsk) {
    const submitAnswer = () => {
      if (!busy && (hasReason || attachmentCount > 0))
        onAnswer({ decision: "approved", reason: textAnswer.trim(), attachmentIds: supplied });
    };
    return (
      <div className="flex flex-col gap-2">
        <TextArea
          value={textAnswer}
          onChange={(e) => onTextChange(e.target.value)}
          onKeyDown={(e) => {
            // 拼音选词回车是确认候选、非提交（chat-composer 同款防呆）
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submitAnswer();
            }
          }}
          placeholder={t("agent_teams_inbox_answer_placeholder")}
          rows={3}
          className="min-h-[72px] w-full text-[13px]"
        />
        {attachmentSlot}
        <p className="text-[13px] text-tertiary">{t("agent_teams_inbox_answer_attach_hint")}</p>
        <div className="flex items-center justify-end">
          <Button
            stretch="auto"
            variant="primary"
            size="lg"
            loading={busy}
            disabled={busy || (!hasReason && !attachmentCount)}
            onClick={submitAnswer}
            label={t("agent_teams_inbox_submit")}
          />
        </div>
      </div>
    );
  }

  const placeholder = needsContent
    ? t("agent_teams_content_required_placeholder")
    : approval.humanNode
      ? t("agent_teams_inbox_confirm_note_placeholder")
      : t("agent_teams_inbox_answer_placeholder");
  // 新人工节点始终提供说明与附件；旧快照中的自定义选项仍按原定义显示。
  const showNote = approval.humanNode || approval.freeText || options.length > 0;
  const activeDraft = supplementBranch ? supplementDrafts[supplementBranch] : undefined;
  const updateActiveDraft = (patch: Partial<{ reason: string; attachments: AnswerAttachment[] }>) => {
    if (!supplementBranch) return;
    setSupplementDrafts((current) => ({
      ...current,
      [supplementBranch]: {
        reason: current[supplementBranch]?.reason ?? "",
        attachments: current[supplementBranch]?.attachments ?? [],
        ...patch,
      },
    }));
  };
  const closeSupplement = async () => {
    if (!supplementBranch || supplementSaving) return;
    setSupplementSaving(true);
    setSupplementSaveFailed(false);
    try {
      await saveApprovalBranchSupplement(workspaceSlug, approvalId, supplementBranch, activeDraft?.reason ?? "");
      setSupplementBranch(null);
    } catch {
      setSupplementSaveFailed(true);
    } finally {
      setSupplementSaving(false);
    }
  };
  return (
    <>
      <div className="flex flex-col gap-2">
        {nextSteps ? (
          <div className="grid gap-1.5">
            <span className="text-body-xs-medium text-secondary">{t("agent_teams_next_step_label")}</span>
            <NextStepPicker
              options={nextSteps.options}
              value={selectedSteps}
              selectionMode={nextSteps.selectionMode}
              onChange={chooseSteps}
              invalid={stepMissing}
              requiredMessage={requiredMessage}
              renderAction={(option, checked) => {
                if (!checked) return null;
                const draft = supplementDrafts[option.value];
                const hasContent = Boolean(draft?.reason.trim() || draft?.attachments.length);
                return (
                  <button
                    type="button"
                    className="flex shrink-0 items-center px-3 text-body-xs-regular leading-5 text-secondary underline-offset-2 hover:text-primary hover:underline disabled:cursor-not-allowed disabled:opacity-50"
                    onClick={() => {
                      setSupplementSaveFailed(false);
                      setSupplementBranch(option.value);
                    }}
                    disabled={busy}
                  >
                    {t(hasContent ? "agent_teams_branch_supplement_edit" : "agent_teams_branch_supplement_add")}
                  </button>
                );
              }}
              renderContent={(option, checked) => {
                if (!checked) return null;
                const draft = supplementDrafts[option.value];
                const hasContent = Boolean(draft?.reason.trim() || draft?.attachments.length);
                if (!hasContent) return null;
                return (
                  <div className="grid gap-1.5 px-3 pb-2.5">
                    {draft?.reason.trim() ? (
                      <p className="line-clamp-2 text-body-xs-regular whitespace-pre-wrap text-secondary">
                        {draft.reason.trim()}
                      </p>
                    ) : null}
                    {draft?.attachments.length ? (
                      <div className="flex flex-wrap gap-x-3 gap-y-1">
                        {draft.attachments.map((attachment) => (
                          <span
                            key={attachment.id}
                            className="inline-flex min-w-0 items-center gap-1 text-body-xs-regular text-secondary"
                          >
                            <Paperclip className="size-3.5 shrink-0" aria-hidden />
                            <span className="max-w-48 truncate">{attachment.name}</span>
                          </span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                );
              }}
            />
            {supplementUploadPending ? (
              <p className="text-body-xs-regular text-danger-primary" role="alert">
                {t("agent_teams_branch_supplement_upload_pending")}
              </p>
            ) : null}
          </div>
        ) : null}
        {showNote ? (
          <>
            <TextArea
              value={textAnswer}
              onChange={(e) => onTextChange(e.target.value)}
              placeholder={placeholder}
              rows={3}
              className="min-h-[72px] w-full text-[13px]"
            />
            {attachmentSlot}
            {needsContent && !contentReady ? (
              <p className="text-body-xs-regular text-tertiary">{t("agent_teams_error_approval_content_required")}</p>
            ) : approval.freeText ? (
              <p className="text-[13px] text-tertiary">{t("agent_teams_inbox_answer_attach_hint")}</p>
            ) : null}
          </>
        ) : null}
        {actionButtons}
      </div>
      <Dialog
        open={supplementBranch !== null}
        onOpenChange={(open) => {
          if (!open) void closeSupplement();
        }}
      >
        {supplementBranch ? (
          <DialogContent size="sm" aria-label={supplementBranch}>
            <div className="flex flex-col gap-4 p-5">
              <DialogTitle>{supplementBranch}</DialogTitle>
              <label className="flex flex-col gap-1.5">
                <span className="text-caption-sm-medium text-secondary">{t("agent_teams_branch_supplement_note")}</span>
                <TextArea
                  mode="primary"
                  textAreaSize="sm"
                  className="min-h-24 w-full resize-y text-13"
                  value={activeDraft?.reason ?? ""}
                  onChange={(event) => updateActiveDraft({ reason: event.target.value })}
                  disabled={supplementSaving}
                />
              </label>
              <ApprovalAttachmentUpload
                workspaceSlug={workspaceSlug}
                approvalId={approvalId}
                branch={supplementBranch}
                attachments={activeDraft?.attachments ?? []}
                onAttachmentsChange={(attachments) => updateActiveDraft({ attachments })}
                disabled={busy || supplementSaving}
              />
              {supplementSaveFailed ? (
                <p className="text-body-xs-regular text-danger-primary" role="alert">
                  {t("agent_teams_branch_supplement_save_failed")}
                </p>
              ) : null}
              <div className="flex justify-end border-t border-subtle pt-4">
                <Button
                  stretch="auto"
                  variant="primary"
                  size="lg"
                  onClick={() => void closeSupplement()}
                  loading={supplementSaving}
                  disabled={busy || supplementSaving}
                  label={t("agent_teams_branch_supplement_done")}
                />
              </div>
            </div>
          </DialogContent>
        ) : null}
      </Dialog>
    </>
  );
}
