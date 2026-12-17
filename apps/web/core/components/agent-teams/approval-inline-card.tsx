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
import { useState } from "react";
import { useTranslation } from "@plane/i18n";
// components
import { ApprovalAnswerArea } from "@/components/agent-teams/approval-answer";
import { ApprovalAttachmentUpload, type AnswerAttachment } from "@/components/agent-teams/approval-attachments";
import { MarkdownPreview } from "@/components/agent-teams/markdown-preview";
import { Button } from "@makeplane/propel/components/button";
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
  onAnswer: (
    decision: "approved" | "rejected",
    reason: string,
    attachmentIds?: string[],
    selectedBranches?: string[],
    retryRouting?: boolean
  ) => void;
}

export function ApprovalInlineCard(props: ApprovalInlineCardProps) {
  const { approval, workspaceSlug, answering, textAnswer, onTextChange, attachments, onAttachmentsChange, onAnswer } =
    props;
  const { t } = useTranslation();
  const [selectedBranches, setSelectedBranches] = useState<string[]>([]);
  if (!approval) return null;
  // 求助（自由文本）= 琥珀「需要你补充」；人工确认 = 「等你确认」——
  // 两类审批视觉区分（设计稿 §内联卡，方案 §4.3 两类不混同）
  const isAsk = !!approval.freeText;
  return (
    <div
      data-approval-id={approval.id}
      className={`mt-2 flex flex-col gap-2 rounded-lg border px-3 py-2.5 ${
        isAsk ? "border-warning-subtle bg-warning-subtle" : "border-subtle bg-layer-2"
      }`}
    >
      <p className={`text-caption-sm-medium font-semibold ${isAsk ? "text-warning-primary" : "text-tertiary"}`}>
        {t(
          approval.kind === "branch_selection"
            ? "agent_teams_branch_selection_title"
            : isAsk
              ? "agent_teams_ask_label"
              : "agent_teams_status_waiting_human"
        )}
      </p>
      <MarkdownPreview content={approval.question || approval.taskTitle || ""} />
      {approval.kind === "branch_selection" && (approval.contextArtifacts?.length ?? 0) > 0 ? (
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
      ) : approval.kind === "branch_selection" ? (
        <fieldset className="grid gap-2" disabled={!!answering}>
          <legend className="sr-only">{approval.question}</legend>
          {approval.options.map((option) => {
            const multiple = approval.selectionMode === "multiple";
            const checked = selectedBranches.includes(option.value);
            return (
              <label
                key={option.value}
                className="flex cursor-pointer items-center gap-2 rounded-md border border-subtle bg-layer-1 px-3 py-2 text-13"
              >
                <input
                  type={multiple ? "checkbox" : "radio"}
                  name={`branches-${approval.id}`}
                  checked={checked}
                  onChange={() =>
                    setSelectedBranches(
                      multiple
                        ? checked
                          ? selectedBranches.filter((v) => v !== option.value)
                          : [...selectedBranches, option.value]
                        : [option.value]
                    )
                  }
                />
                <span>{option.label}</span>
              </label>
            );
          })}
          <div className="flex gap-2">
            <Button
              stretch="auto"
              variant="primary"
              size="sm"
              disabled={selectedBranches.length === 0 || !!answering}
              loading={!!answering}
              label={t("agent_teams_branch_selection_confirm")}
              onClick={() => onAnswer("approved", "", [], selectedBranches)}
            />
            <Button
              stretch="auto"
              variant="secondary"
              size="sm"
              disabled={!!answering}
              label={t("agent_teams_branch_selection_retry")}
              onClick={() => onAnswer("rejected", "", [], undefined, true)}
            />
          </div>
        </fieldset>
      ) : (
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
      )}
    </div>
  );
}
