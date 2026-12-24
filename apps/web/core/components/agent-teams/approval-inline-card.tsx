/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 流内审批卡（12-07 执行看板消息流 · 阶段 3，方案 §4.3）：
 * 审批是「协作流的等待节点」——不弹模态，流内突出（higher 层级底色）。
 * 卡内：待拍板内容（agent 归纳 markdown）+ 作答区（选项/自由文本/附件/
 * 选下一步，ApprovalAnswerArea 复用）。前几步已在流里逐步呈现，卡不重复罗列过程。
 */
import { useTranslation } from "@plane/i18n";
import type { ReactNode } from "react";
// components
import { ApprovalAnswerArea } from "@/components/agent-teams/approval-answer";
import { ApprovalAttachmentUpload, type AnswerAttachment } from "@/components/agent-teams/approval-attachments";
import { MarkdownPreview } from "@/components/agent-teams/markdown-preview";
// services
import type { ApprovalAnswer, OrchestrationApproval } from "@/services/agent-teams/orchestration.service";

export interface ApprovalInlineCardProps {
  /** 待拍板内容 + 作答形态（选项/自由文本/自定义终止选项/选下一步）。 */
  approval: OrchestrationApproval | null;
  workspaceSlug: string;
  answering: string;
  textAnswer: string;
  onTextChange: (value: string) => void;
  attachments: AnswerAttachment[];
  onAttachmentsChange: (attachments: AnswerAttachment[]) => void;
  onAnswer: (answer: ApprovalAnswer) => void | Promise<void>;
  onCancelExecution?: () => Promise<void>;
  actionSlot?: ReactNode;
}

export function ApprovalInlineCard(props: ApprovalInlineCardProps) {
  const {
    approval,
    workspaceSlug,
    answering,
    textAnswer,
    onTextChange,
    attachments,
    onAttachmentsChange,
    onAnswer,
    onCancelExecution,
    actionSlot,
  } = props;
  const { t } = useTranslation();
  if (!approval) return null;
  const isNextStepOnly = approval.kind === "branch_selection";
  // 员工求助（自由文本）= 琥珀「需要你补充」；人工确认 = 「等你确认」——
  // 两类审批视觉区分（设计稿 §内联卡，方案 §4.3 两类不混同）
  const isAsk = !!approval.freeText && !approval.humanNode;
  return (
    <div
      data-approval-id={approval.id}
      className={`mt-2 flex flex-col gap-2 rounded-lg border px-3 py-2.5 ${
        isAsk ? "border-warning-subtle bg-warning-subtle" : "border-subtle bg-layer-2"
      }`}
    >
      <p className={`text-caption-sm-medium font-semibold ${isAsk ? "text-warning-primary" : "text-tertiary"}`}>
        {t(
          isNextStepOnly
            ? "agent_teams_branch_selection_title"
            : isAsk
              ? "agent_teams_ask_label"
              : "agent_teams_status_waiting_human"
        )}
      </p>
      <MarkdownPreview content={approval.question || approval.taskTitle || ""} />
      {isNextStepOnly && !approval.humanDecided && (approval.contextArtifacts?.length ?? 0) > 0 ? (
        <details className="rounded-md border border-subtle bg-layer-1 p-2.5">
          <summary className="cursor-pointer text-12 text-secondary">
            {t("agent_teams_branch_selection_evidence")}
          </summary>
          <div className="mt-2 grid gap-2">
            {(approval.contextArtifacts ?? []).map((artifact) => (
              <div key={artifact.id}>
                <p className="text-12 font-medium text-primary">{artifact.name}</p>
                {artifact.content ? <MarkdownPreview content={artifact.content.slice(0, 4000)} /> : null}
              </div>
            ))}
          </div>
        </details>
      ) : null}
      {approval.canAnswer === false ? (
        <p className="text-12 text-tertiary">
          {t("agent_teams_waiting_candidates", {
            names: (approval.candidates ?? []).map((c) => c.name).join("、"),
          })}
        </p>
      ) : (
        <ApprovalAnswerArea
          approval={
            isNextStepOnly
              ? {
                  freeText: false,
                  options: approval.options ?? [],
                  nextStepOnly: {
                    selectionMode: approval.selectionMode ?? "single",
                    humanDecided: approval.humanDecided === true,
                  },
                  initialSupplements: approval.branchSupplements ?? [],
                }
              : {
                  freeText: approval.freeText,
                  options: approval.options ?? [],
                  humanNode: approval.humanNode,
                  customOptions: approval.customOptions,
                  contentRequired: approval.contentRequired,
                  nextSteps: approval.nextSteps ?? null,
                  initialSupplements: approval.branchSupplements ?? [],
                }
          }
          answering={answering}
          workspaceSlug={workspaceSlug}
          approvalId={approval.id}
          textAnswer={textAnswer}
          onTextChange={onTextChange}
          attachmentIds={attachments.filter((a) => a.status === "done").map((a) => a.id)}
          attachmentSlot={
            <ApprovalAttachmentUpload
              workspaceSlug={workspaceSlug}
              approvalId={approval.id}
              attachments={attachments}
              onAttachmentsChange={onAttachmentsChange}
              disabled={answering !== ""}
            />
          }
          onAnswer={onAnswer}
          onCancelExecution={onCancelExecution}
          actionSlot={actionSlot}
        />
      )}
    </div>
  );
}
