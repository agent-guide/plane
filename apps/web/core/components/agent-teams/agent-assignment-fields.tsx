/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 普通执行节点与条件分派节点共用的员工/判断要求编辑器。
 */
import { useTranslation } from "@plane/i18n";
import { FormSelect } from "./form-select";
import { Input as PropelInput, InputGroup } from "@makeplane/propel/components/input";
import { TextArea } from "@/core/ui-compat";

type Employee = { id: string; name: string; categoryName?: string };
type Props = {
  data: { expertId?: string; prompt?: string };
  employees: Employee[];
  onChange: (patch: { expertId?: string; prompt?: string }) => void;
};

const LABEL = "block text-12 font-normal text-secondary";
const HINT = "block text-11 font-normal leading-relaxed text-tertiary";

export function AgentAssignmentFields({ data, employees, onChange }: Props) {
  const { t } = useTranslation();
  return (
    <>
      <div className="grid gap-1.5">
        <span className={LABEL}>{t("agent_teams_canvas_field_employee")}</span>
        {employees.length > 0 ? (
          <span className="block">
            <FormSelect
              value={data.expertId ?? ""}
              placeholder={t("agent_teams_canvas_generic_agent")}
              options={employees.map((emp) => ({
                id: emp.id,
                name: emp.categoryName ? `${emp.name} (${emp.categoryName})` : emp.name,
              }))}
              onChange={(expertId) => onChange({ expertId })}
            />
          </span>
        ) : (
          <>
            <div className="[&_input]:text-body-sm-regular">
              <InputGroup size="2xl">
                <PropelInput
                  size="2xl"
                  value={data.expertId ?? ""}
                  onChange={(e) => onChange({ expertId: e.target.value })}
                  placeholder="expert_…"
                />
              </InputGroup>
            </div>
            {t("agent_teams_canvas_field_employee_empty_hint") ? (
              <span className={HINT}>{t("agent_teams_canvas_field_employee_empty_hint")}</span>
            ) : null}
          </>
        )}
        {(() => {
          const picked = (data.expertId ?? "").trim();
          if (employees.some((emp) => emp.id === picked))
            return <span className={HINT}>{t("agent_teams_canvas_employee_persona_injected")}</span>;
          if (picked && employees.length > 0 && t("agent_teams_canvas_employee_out_of_roster"))
            return (
              <span className="font-normal block text-11 leading-relaxed text-danger-primary">
                {t("agent_teams_canvas_employee_out_of_roster")}
              </span>
            );
          return null;
        })()}
        {t("agent_teams_canvas_member_source_hint") ? (
          <span className={HINT}>{t("agent_teams_canvas_member_source_hint")}</span>
        ) : null}
      </div>
      <div className="grid gap-1.5">
        <span className={LABEL}>{t("agent_teams_canvas_field_prompt")}</span>
        <TextArea
          mode="primary"
          textAreaSize="sm"
          className="font-normal min-h-28 w-full resize-y text-13"
          value={data.prompt ?? ""}
          onChange={(e) => onChange({ prompt: e.target.value })}
          placeholder={t("agent_teams_canvas_field_prompt_placeholder")}
        />
        <span className={HINT}>{t("agent_teams_canvas_field_prompt_hint")}</span>
      </div>
    </>
  );
}
