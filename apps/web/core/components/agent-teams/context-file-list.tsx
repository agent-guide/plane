/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * 工作过程中的上下文文件：来源消息/节点内查看与下载，不暴露内部存储字段。
 */
import { useTranslation } from "@plane/i18n";
import { Download, ExternalLink, FileText } from "lucide-react";
import { convertBytesToSize, getFileURL } from "@plane/utils";

export type ContextFileEntry = {
  id: string;
  name: string;
  size?: number | null;
  url: string;
  complete?: boolean;
};

export function ContextFileList({ files, title }: { files: ContextFileEntry[]; title?: string }) {
  const { t } = useTranslation();
  if (files.length === 0) return null;
  return (
    <section className="mt-2 grid gap-1.5" aria-label={title ?? t("agent_teams_context_files")}>
      {title ? <p className="text-12 font-medium text-secondary">{title}</p> : null}
      {files.map((file) => {
        const url = getFileURL(file.url) ?? file.url;
        const previewUrl = `${url}${url.includes("?") ? "&" : "?"}disposition=inline`;
        return (
          <div
            key={file.id}
            className="flex flex-wrap items-center gap-2 rounded-md border border-subtle bg-layer-1 px-2.5 py-2"
          >
            <FileText className="size-4 shrink-0 text-tertiary" aria-hidden />
            <span className="min-w-0 flex-1 truncate text-12 font-medium text-primary">{file.name}</span>
            {file.size != null ? <span className="text-11 text-tertiary">{convertBytesToSize(file.size)}</span> : null}
            {file.complete ? <span className="text-11 text-tertiary">{t("agent_teams_file_complete")}</span> : null}
            <a
              href={previewUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-12 text-accent-primary"
            >
              <ExternalLink className="size-3.5" aria-hidden />
              {t("agent_teams_file_view")}
            </a>
            <a
              href={url}
              download={file.name}
              aria-label={`${t("agent_teams_file_download")} ${file.name}`}
              className="inline-flex items-center gap-1 text-12 text-accent-primary"
            >
              <Download className="size-3.5" aria-hidden />
              {t("agent_teams_file_download")}
            </a>
          </div>
        );
      })}
    </section>
  );
}
