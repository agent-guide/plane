/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import React, { cloneElement, useCallback, useState } from "react";
import { observer } from "mobx-react";
import type { FileRejection } from "react-dropzone";
import { useDropzone } from "react-dropzone";
import { Tooltip } from "@makeplane/propel/components/tooltip";
import { AddOutline } from "@makeplane/propel/icons";
// plane imports
import { useTranslation } from "@plane/i18n";
import { setToast } from "@plane/blocks/toast";
import { EFileAssetType, type TFileSignedURLResponse, type TIssueServiceType } from "@plane/types";
// helpers
import { showUploadErrorToast, showUploadFailedToast } from "@/helpers/upload-feedback";// hooks
import { useIssueDetail } from "@/hooks/store/use-issue-detail";
// plane web hooks
import { useFileSize } from "@/hooks/use-file-size";
// services
import { FileService } from "@/services/file.service";
// local imports
import { useAttachmentOperations } from "./helper";

const fileService = new FileService();

type Props = {
  workspaceSlug: string;
  projectId: string;
  /** 软依赖：新建态无 issueId，走「先上传 → 建卡 → bulk 关联」（延迟绑定） */
  issueId?: string;
  /** Rendered as the button itself; clicking it opens the file picker. */
  customButton?: React.ReactNode;
  /** Hover label for `customButton`. */
  tooltip?: string;
  disabled?: boolean;
  issueServiceType: TIssueServiceType;
  /** 新建态：上传成功后回报资产元数据（由调用方建卡后 bulk 关联 + 回显）。
      走「先上传 → 建卡 → bulk 关联」的延迟绑定路径。 */
  onDeferredAsset?: (asset: { id: string; name: string; size?: number }) => void;
};

export const IssueAttachmentActionButton = observer(function IssueAttachmentActionButton(props: Props) {
  const {
    workspaceSlug,
    projectId,
    issueId,
    customButton,
    tooltip,
    disabled = false,
    issueServiceType,
    onDeferredAsset,
  } = props;  // state
  const [isLoading, setIsLoading] = useState(false);
  // i18n
  const { t } = useTranslation();
  // store hooks
  const { setLastWidgetAction, fetchActivities } = useIssueDetail(issueServiceType);
  // file size
  const { maxFileSize } = useFileSize();
  // operations
  const { operations: attachmentOperations } = useAttachmentOperations(
    workspaceSlug,
    projectId,
    issueId ?? "",
    issueServiceType
  );
  // handlers
  const handleFetchPropertyActivities = useCallback(() => {
    fetchActivities(workspaceSlug, projectId, issueId ?? "");
  }, [fetchActivities, workspaceSlug, projectId, issueId]);

  const onDrop = useCallback(
    (acceptedFiles: File[], rejectedFiles: FileRejection[]) => {
      // 超限文件单独报错，但仍处理同批里的有效文件（不因一个超大丢弃其余）
      if (rejectedFiles.length > 0) {
        showUploadErrorToast(t, "too-large", maxFileSize);
      }
      if (acceptedFiles.length === 0 || !workspaceSlug) return;

      // 多选：逐个串行上传（进度可控、避免并发占满带宽）
      setIsLoading(true);
      const uploadOne = async (currentFile: File) => {
        // 新建态（无 issueId）：延迟上传，回报 asset_id，建卡后由 base bulk 关联
        if (!issueId) {
          try {
            const res: TFileSignedURLResponse = await fileService.uploadProjectAsset(
              workspaceSlug,
              projectId,
              { entity_identifier: "", entity_type: EFileAssetType.ISSUE_ATTACHMENT },
              currentFile
            );
            onDeferredAsset?.({ id: res.asset_id, name: currentFile.name, size: currentFile.size });
          } catch {
            showUploadFailedToast(t);
          }
          return;
        }

        try {
          await attachmentOperations.create(currentFile);
        } catch {
          setToast({
            type: "error",
            title: "Error!",
            message: "File could not be attached. Try uploading again.",
          });
        }
      };
      (async () => {
        for (const file of acceptedFiles) {
          // eslint-disable-next-line no-await-in-loop
          await uploadOne(file);
        }
        if (issueId) {
          handleFetchPropertyActivities();
          setLastWidgetAction("attachments");
        }
        setIsLoading(false);
      })();
    },
    [attachmentOperations, maxFileSize, workspaceSlug, issueId, projectId, onDeferredAsset, handleFetchPropertyActivities, setLastWidgetAction, t]
  );

  const { getRootProps, getInputProps, open } = useDropzone({
    onDrop,
    maxSize: maxFileSize,
    multiple: true,
    disabled: isLoading || disabled,
    // A custom button opens the picker itself, so the drop zone around it stays out of the tab order.
    noClick: !!customButton,
    noKeyboard: !!customButton,
  });

  if (customButton) {
    const button = cloneElement(customButton as React.ReactElement<Record<string, unknown>>, {
      onClick: open,
      disabled: isLoading || disabled,
    });
    return (
      // the wrapper keeps files dropped on the button working
      <span {...getRootProps({ className: "inline-flex", onClick: (e) => e.stopPropagation() })}>
        <input {...getInputProps()} />
        {tooltip ? <Tooltip label={tooltip}>{button}</Tooltip> : button}
      </span>
    );
  }

  return (
    <div
      onClick={(e) => {
        // TODO: Remove extra div and move event propagation to button
        e.stopPropagation();
      }}
    >
      <button {...getRootProps()} type="button" disabled={disabled}>
        <input {...getInputProps()} />
        <AddOutline className="size-3.5" />
      </button>
    </div>
  );
});
