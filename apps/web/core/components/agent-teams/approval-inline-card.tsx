/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 流内审批卡（12-07 执行看板消息流 · 阶段 3，方案 §4.3）：
 * 审批是「协作流的等待节点」——不弹模态，流内突出（higher 层级底色）。
 * 卡内：待拍板内容（agent 归纳 markdown）+ 作答区（选项/自由文本/附件，
 * ApprovalAnswerArea 复用）。前几步已在流里逐步呈现，卡不重复罗列过程。
 */
// i18n
import { useTranslation } from "@plane/i18n";
// components
import { ApprovalAnswerArea } from "@/components/agent-teams/approval-answer";
import { ApprovalAttachmentUpload, type AnswerAttachment } from "@/components/agent-teams/approval-attachments";
import { MarkdownPreview } from "@/components/agent-teams/markdown-preview";
// services
import type { OrchestrationApproval } from "@/services/agent-teams/orchestration.service";

export interface ApprovalInlineCardProps {
  /** 待拍板内容 + 作答形态（选项/自由文本/自定义终止选项）。 */
  approval: OrchestrationApproval | null;
  workspaceSlug: string;
  answering: string;
  textAnswer: string;
  onTextChange: (value: string) => void;
  attachments: AnswerAttachment[];
  onAttachmentsChange: (attachments: AnswerAttachment[]) => void;
  onAnswer: (decision: "approved" | "rejected", reason: string, attachmentIds?: string[]) => void;
}

export function ApprovalInlineCard(props: ApprovalInlineCardProps) {
  const { approval, workspaceSlug, answering, textAnswer, onTextChange, attachments, onAttachmentsChange, onAnswer } =
    props;
  const { t } = useTranslation();
  if (!approval) return null;
  // 求助（自由文本）= 琥珀「需要你补充」；人工确认 = 「等你确认」——
  // 两类审批视觉区分（设计稿 §内联卡，方案 §4.3 两类不混同）
  const isAsk = !!approval.freeText;
  return (
    <div
      className={`mt-2 flex flex-col gap-2 rounded-lg border px-3 py-2.5 ${
        isAsk ? "border-warning-subtle bg-warning-subtle" : "border-subtle bg-layer-2"
      }`}
    >
      <p className={`text-caption-sm-medium font-semibold ${isAsk ? "text-warning-primary" : "text-tertiary"}`}>
        {t(isAsk ? "agent_teams_ask_label" : "agent_teams_status_waiting_human")}
      </p>
      <MarkdownPreview content={approval.question || approval.taskTitle || ""} />
      <ApprovalAnswerArea
        approval={{
          freeText: approval.freeText,
          options: approval.options ?? [],
          humanNode: approval.humanNode,
          customOptions: approval.customOptions,
        }}
        answering={answering}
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
        onAnswer={(decision, reason, _key, attachmentIds) => onAnswer(decision, reason, attachmentIds ?? [])}
      />
    </div>
  );
}
