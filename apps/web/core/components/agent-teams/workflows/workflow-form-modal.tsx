/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * Agent Teams extension — 流程建/改弹层（流程归项目，2026-10-29 方案 A）。
 * 逐字对齐 Plane 周期创建表单（cycles/form.tsx）：p-5/space-y-5 外层、
 * text-18 标题、竖排 space-y-3 字段、Input md + text-14、错误 text-11 红字、
 * border-t-[0.5px] 页脚 + propel Button secondary/primary size lg。
 * 引擎连接字段已退役（终局 env 承载，引擎连接页删除方案）。
 */
import { useTranslation } from "@plane/i18n";
import { Button as PropelButton } from "@makeplane/propel/components/button";
import { EModalPosition, EModalWidth, ModalCore, TextArea } from "@/core/ui-compat";
// 控件统一：表单文本框迁 propel Input（2xl=输入件 40px + 13px 覆盖，2026-12-06）
import { Input as PropelInput, InputGroup } from "@makeplane/propel/components/input";
import type { OrchestrationWorkflow } from "@/services/agent-teams/orchestration.service";

export type WorkflowForm = {
  name: string;
  description: string;
};

export const EMPTY_WORKFLOW_FORM: WorkflowForm = {
  name: "",
  description: "",
};

type Props = {
  isOpen: boolean;
  editing: OrchestrationWorkflow | null;
  form: WorkflowForm;
  formError: string;
  submitting: boolean;
  onClose: () => void;
  onChange: (patch: Partial<WorkflowForm>) => void;
  onSubmit: () => void;
};

export function WorkflowFormModal({
  isOpen,
  editing,
  form,
  formError,
  submitting,
  onClose,
  onChange,
  onSubmit,
}: Props) {
  const { t } = useTranslation();
  return (
    <ModalCore isOpen={isOpen} handleClose={onClose} position={EModalPosition.TOP} width={EModalWidth.XXL}>
      <div className="space-y-5 p-5">
        <h3 className="text-18 font-medium text-secondary">
          {editing ? t("agent_teams_wf_modal_edit_title") : t("agent_teams_wf_modal_create_title")}
        </h3>
        <div className="space-y-3">
          <div className="space-y-1">
            <div
              className={
                formError
                  ? "[&_input]:text-body-sm-regular [&>div]:border-danger-strong"
                  : "[&_input]:text-body-sm-regular"
              }
            >
              <InputGroup size="2xl">
                <PropelInput
                  size="2xl"
                  name="name"
                  type="text"
                  placeholder={`${t("agent_teams_wf_field_name")} *`}
                  value={form.name}
                  onChange={(e) => onChange({ name: e.target.value })}
                />
              </InputGroup>
            </div>
            {formError ? <span className="text-11 text-danger-primary">{formError}</span> : null}
          </div>
          <div className="space-y-1">
            <TextArea
              name="description"
              mode="primary"
              textAreaSize="sm"
              className="font-normal min-h-16 w-full resize-none text-13"
              placeholder={t("agent_teams_wf_field_desc")}
              value={form.description}
              onChange={(e) => onChange({ description: e.target.value })}
            />
          </div>
        </div>
      </div>
      <div className="flex items-center justify-end gap-2 border-t-[0.5px] border-subtle px-5 py-4">
        <PropelButton stretch="auto" variant="secondary" size="lg" onClick={onClose} label={t("cancel")} />
        <PropelButton
          stretch="auto"
          variant="primary"
          size="lg"
          onClick={onSubmit}
          loading={submitting}
          label={submitting ? t("agent_teams_wf_saving") : t("save")}
        />
      </div>
    </ModalCore>
  );
}
