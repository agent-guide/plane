/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 出边分派（画布上叫「下一步怎么走」）：走向、由谁来选、可选判断规则。
 *
 * 谁来选下一步有两种，同一个配置位置：
 * - 默认由系统判断；判断不了时由「系统判断不了时由谁来选」里的人兜底；
 * - 人工确认节点可以勾选「由审批人选下一步」，确认时直接选，不经过系统判断。
 */
import { useTranslation } from "@plane/i18n";
import type { WorkflowDispatch } from "@/services/agent-teams/workflow.service";
import { FormSelect } from "./form-select";
import { TextArea } from "@/core/ui-compat";
import { Checkbox } from "@/core/ui-compat";

export type DispatchValue = WorkflowDispatch;

type Props = {
  value?: DispatchValue;
  employees: Array<{ id: string; name: string; categoryName?: string }>;
  /** 可以负责选下一步的真人（与人工确认节点的审批人同一份名单）。 */
  users: Array<{ id: string; name: string }>;
  /** 出边来自人工确认节点：才有「由审批人选下一步」，兜底的人默认同审批人。 */
  humanStep: boolean;
  /** 人工确认节点已指定审批人：兜底的人可以不选，默认同审批人。 */
  hasApprovers: boolean;
  /** 节点没有出边：走向下拉框禁用，提示先拉出连线。 */
  disabled?: boolean;
  onChange: (value?: DispatchValue) => void;
};

export function DispatchConfig({ value, employees, users, humanStep, hasApprovers, disabled, onChange }: Props) {
  const { t } = useTranslation();
  const byHuman = value?.byHuman === true;
  const unsetLabel = !humanStep
    ? t("agent_teams_canvas_dispatch_fallback_person_pick")
    : hasApprovers
      ? t("agent_teams_canvas_dispatch_fallback_person_same")
      : t("agent_teams_canvas_approver_team_hint");
  return (
    <div className="grid gap-2.5 rounded-md border-[0.5px] border-subtle-1 bg-layer-1 p-3.5">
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
          <label className="flex cursor-pointer items-start gap-2 text-12 font-medium text-secondary">
            <Checkbox
              checked={byHuman}
              onChange={(event) => onChange({ ...value, byHuman: event.target.checked || undefined })}
            />
            <span>{t("agent_teams_canvas_dispatch_by_human")}</span>
          </label>
          <p className="font-normal ml-6 text-11 leading-relaxed text-tertiary">
            {t(
              byHuman
                ? "agent_teams_canvas_dispatch_by_human_hint"
                : value.expertId
                  ? "agent_teams_canvas_dispatch_custom_hint"
                  : "agent_teams_canvas_dispatch_internal_hint"
            )}
          </p>
          {byHuman ? (
            <p className="font-normal ml-6 text-11 leading-relaxed text-tertiary">
              {t("agent_teams_canvas_dispatch_by_human_names_hint")}
            </p>
          ) : null}
        </div>
      ) : null}
      {value && !humanStep ? (
        <p className="font-normal text-11 leading-relaxed text-tertiary">
          {t(value.expertId ? "agent_teams_canvas_dispatch_custom_hint" : "agent_teams_canvas_dispatch_internal_hint")}
        </p>
      ) : null}
      {value && !byHuman ? (
        <>
          <div className="grid gap-1.5">
            <span className="block text-12 font-medium text-secondary">
              {t("agent_teams_canvas_dispatch_fallback_person")}
            </span>
            <FormSelect
              value={value.approverUserIds?.[0] ?? ""}
              placeholder={unsetLabel}
              options={[{ id: "", name: unsetLabel }, ...users.map((user) => ({ id: user.id, name: user.name }))]}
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
