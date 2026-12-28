/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 当前确认单直接上游答复的附件：工作卡与收件箱详情共用；文件名可下载，
 * 不把节点 output 里供数字员工使用的 file_id 带给人。
 */
import { getEditorAssetDownloadSrc } from "@plane/utils";

type Props = {
  workspaceSlug: string;
  attachments: Array<{ id: string; name: string }>;
};

export function ApprovalContextAttachments({ workspaceSlug, attachments }: Props) {
  if (!attachments.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {attachments.map((attachment) => (
        <a
          key={attachment.id}
          href={getEditorAssetDownloadSrc({ assetId: attachment.id, workspaceSlug }) ?? "#"}
          download={attachment.name}
          className="rounded bg-layer-3/60 px-1.5 py-0.5 text-caption-sm-regular text-secondary transition-colors hover:bg-layer-3 hover:text-accent-primary"
          title={attachment.name}
        >
          📎 {attachment.name}
        </a>
      ))}
    </div>
  );
}
