import type { AttachmentFile } from "@/components/attachments/attachment-input";

export function chatComposerCanSend({
  draft,
  attachments,
  sending,
  disabled,
}: {
  draft: string;
  attachments: Pick<AttachmentFile, "status">[];
  sending: boolean;
  disabled: boolean;
}): boolean {
  if (sending || disabled) return false;
  // 上传中和失败附件都不能被静默排除；失败项需由用户移除或重试。
  if (attachments.some((attachment) => attachment.status !== "done")) return false;
  return Boolean(draft.trim() || attachments.some((attachment) => attachment.status === "done"));
}
