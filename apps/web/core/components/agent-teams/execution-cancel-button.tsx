/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 取消当前执行的唯一交互入口：确认单操作区与消息流底部共用按钮、确认弹层和请求回调。
 */
import { useState } from "react";
import { useTranslation } from "@plane/i18n";
import { Button } from "@makeplane/propel/components/button";
import { Dialog, DialogContent, DialogTitle } from "@makeplane/propel/components/dialog";

type Props = {
  onCancel: () => Promise<void>;
  disabled?: boolean;
};

export function ExecutionCancelButton({ onCancel, disabled = false }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const confirm = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await onCancel();
      setOpen(false);
    } catch {
      // 调用方展示结构化错误；失败时保留弹窗，不能假装已取消。
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Button
        stretch="auto"
        variant="secondary"
        size="lg"
        disabled={disabled || busy}
        label={t("agent_teams_panel_cancel")}
        onClick={() => setOpen(true)}
      />
      <Dialog open={open} onOpenChange={(nextOpen) => !busy && setOpen(nextOpen)}>
        <DialogContent size="sm" aria-label={t("agent_teams_cancel_execution_confirm_title")}>
          <div className="flex flex-col gap-4 p-5">
            <DialogTitle>{t("agent_teams_cancel_execution_confirm_title")}</DialogTitle>
            <p className="text-13 text-secondary">{t("agent_teams_cancel_execution_confirm_description")}</p>
            <div className="flex justify-end gap-2 border-t border-subtle pt-4">
              <Button
                stretch="auto"
                variant="secondary"
                size="lg"
                disabled={busy}
                label={t("agent_teams_cancel")}
                onClick={() => setOpen(false)}
              />
              <Button
                stretch="auto"
                variant="danger"
                size="lg"
                loading={busy}
                disabled={busy}
                label={t("agent_teams_panel_cancel")}
                onClick={() => void confirm()}
              />
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
