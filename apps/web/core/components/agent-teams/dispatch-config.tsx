/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 出边分派：只配置选择方式与可选判断规则；员工覆盖在高级配置中。
 */
import { useTranslation } from "@plane/i18n";
import { FormSelect } from "./form-select";
import { TextArea } from "@/core/ui-compat";

export type DispatchValue = {
  mode: "single" | "multiple";
  prompt?: string;
  expertId?: string;
};

type Props = {
  value?: DispatchValue;
  employees: Array<{ id: string; name: string; categoryName?: string }>;
  onChange: (value?: DispatchValue) => void;
};

export function DispatchConfig({ value, employees, onChange }: Props) {
  const { t } = useTranslation();
  return (
    <div className="grid gap-2.5 rounded-md border-[0.5px] border-subtle-1 bg-layer-1 p-3.5">
      <div className="grid gap-1.5">
        <span className="font-normal block text-12 text-secondary">{t("agent_teams_canvas_selection_mode")}</span>
        <FormSelect
          value={value?.mode ?? ""}
          placeholder={t("agent_teams_canvas_dispatch_optional")}
          options={[
            { id: "", name: t("agent_teams_canvas_dispatch_optional") },
            { id: "single", name: t("agent_teams_canvas_selection_single") },
            { id: "multiple", name: t("agent_teams_canvas_selection_multiple") },
          ]}
          onChange={(mode) =>
            onChange(
              mode
                ? { mode: mode as DispatchValue["mode"], prompt: value?.prompt, expertId: value?.expertId }
                : undefined
            )
          }
        />
        {value ? (
          <span className="font-normal block text-11 leading-relaxed text-tertiary">
            ·{" "}
            {t(
              value.expertId ? "agent_teams_canvas_dispatch_custom_hint" : "agent_teams_canvas_dispatch_internal_hint"
            )}
          </span>
        ) : null}
      </div>
      {value ? (
        <div className="grid gap-1.5">
          <span className="font-normal block text-12 text-secondary">{t("agent_teams_canvas_dispatch_guidance")}</span>
          <TextArea
            mode="primary"
            textAreaSize="sm"
            className="font-normal min-h-20 w-full resize-y text-13"
            value={value.prompt ?? ""}
            onChange={(event) => onChange({ ...value, prompt: event.target.value })}
            placeholder={t("agent_teams_canvas_dispatch_guidance_placeholder")}
          />
        </div>
      ) : null}
      {value ? (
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
      ) : null}
    </div>
  );
}
