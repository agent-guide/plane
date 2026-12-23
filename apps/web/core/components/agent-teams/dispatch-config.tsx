/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 出边分派（画布上叫「下一步怎么走」）：
 * - 人工确认节点：全部执行，或由处理人在通过前明确选择一步/几步；不做系统判断。
 * - 数字员工、工具节点：系统判断；判断不了时由指定的人兜底选择。
 */
import { useTranslation } from "@plane/i18n";
import type { WorkflowDispatch } from "@/services/agent-teams/workflow.service";
import { FormSelect } from "./form-select";
import { TextArea } from "@/core/ui-compat";

export type DispatchValue = WorkflowDispatch;

type Props = {
  value?: DispatchValue;
  employees: Array<{ id: string; name: string; categoryName?: string }>;
  /** 系统判断失败时，可以负责选下一步的真人。 */
  users: Array<{ id: string; name: string }>;
  /** 出边来自人工确认节点：只提供人工选择，不展示系统判断配置。 */
  humanStep: boolean;
  /** 节点没有出边：走向下拉框禁用，提示先拉出连线。 */
  disabled?: boolean;
  onChange: (value?: DispatchValue) => void;
};

export function DispatchConfig({ value, employees, users, humanStep, disabled, onChange }: Props) {
  const { t } = useTranslation();
  return (
    <div className="grid gap-2.5 rounded-md border border-subtle bg-surface-1 p-3.5">
      <div className="grid gap-1.5">
        <span className="block text-12 font-medium text-secondary">{t("agent_teams_canvas_selection_mode")}</span>
        <FormSelect
          value={value?.mode ?? ""}
          placeholder={t("agent_teams_canvas_dispatch_optional")}
          options={[
            { id: "", name: t("agent_teams_canvas_dispatch_optional") },
            { id: "single", name: t("agent_teams_canvas_selection_single") },
            { id: "multiple", name: t("agent_teams_canvas_selection_multiple") },
          ]}
          onChange={(mode) =>
            mode ? onChange({ ...value, mode: mode as DispatchValue["mode"] }) : onChange(undefined)
          }
          disabled={disabled}
        />
        {disabled ? (
          <p className="font-normal text-11 leading-relaxed text-tertiary">
            {t("agent_teams_canvas_dispatch_no_edges_hint")}
          </p>
        ) : null}
      </div>
      {value && humanStep ? (
        <div className="grid gap-1">
          <p className="font-normal text-11 leading-relaxed text-tertiary">
            {t("agent_teams_canvas_dispatch_by_human_hint")}
          </p>
          <p className="font-normal text-11 leading-relaxed text-tertiary">
            {t("agent_teams_canvas_dispatch_by_human_names_hint")}
          </p>
        </div>
      ) : null}
      {value && !humanStep ? (
        <>
          <p className="font-normal text-11 leading-relaxed text-tertiary">
            {t(
              value.expertId ? "agent_teams_canvas_dispatch_custom_hint" : "agent_teams_canvas_dispatch_internal_hint"
            )}
          </p>
          <div className="grid gap-1.5">
            <span className="block text-12 font-medium text-secondary">
              {t("agent_teams_canvas_dispatch_fallback_person")}
            </span>
            <FormSelect
              value={value.approverUserIds?.[0] ?? ""}
              placeholder={t("agent_teams_canvas_dispatch_fallback_person_pick")}
              options={[
                { id: "", name: t("agent_teams_canvas_dispatch_fallback_person_pick") },
                ...users.map((user) => ({ id: user.id, name: user.name })),
              ]}
              onChange={(userId) => {
                const next: DispatchValue = { ...value };
                if (userId) next.approverUserIds = [userId];
                else delete next.approverUserIds;
                onChange(next);
              }}
            />
            <span className="font-normal block text-11 leading-relaxed text-tertiary">
              · {t("agent_teams_canvas_dispatch_fallback_person_hint")}
            </span>
          </div>
          <div className="grid gap-1.5">
            <span className="block text-12 font-medium text-secondary">
              {t("agent_teams_canvas_dispatch_guidance")}
            </span>
            <TextArea
              mode="primary"
              textAreaSize="sm"
              className="font-normal min-h-20 w-full resize-y text-13"
              value={value.prompt ?? ""}
              onChange={(event) => onChange({ ...value, prompt: event.target.value })}
              placeholder={t("agent_teams_canvas_dispatch_guidance_placeholder")}
            />
          </div>
          <details className="text-12 text-secondary">
            <summary className="cursor-pointer py-1">{t("agent_teams_canvas_dispatch_advanced")}</summary>
            <div className="grid gap-1.5 pt-2">
              <span>{t("agent_teams_canvas_dispatch_employee")}</span>
              <FormSelect
                value={value.expertId ?? ""}
                placeholder={t("agent_teams_canvas_dispatch_employee_default")}
                options={[
                  { id: "", name: t("agent_teams_canvas_dispatch_employee_default") },
                  ...employees.map((employee) => ({ id: employee.id, name: employee.name })),
                ]}
                onChange={(expertId) => onChange({ ...value, expertId: expertId || undefined })}
              />
            </div>
          </details>
        </>
      ) : null}
    </div>
  );
}
