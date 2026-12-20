/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 缺失的流程职责（issue-workflow-status-design §11）：项目用了默认状态职责、却缺了其中某个时，
 * 流程不能发布和启动。这条提醒把缺的是什么说清楚，并让项目管理员当场为每个缺失项指定一个状态——
 * 修复永远是一次显式的指定，系统不会替用户挑一个分类默认状态。
 */
import { useState } from "react";
import { observer } from "mobx-react";
// i18n
import { useTranslation } from "@plane/i18n";
import { setToast } from "@plane/blocks/toast";
// ui
import { Button } from "@makeplane/propel/components/button";
// types
import type { IState } from "@plane/types";
// services
import { FormSelect } from "@/core/components/agent-teams/form-select";
import { useProjectState } from "@/hooks/store/use-project-state";

export const ROLE_LABEL_KEY: Record<string, string> = {
  queued: "agent_teams_state_role_queued",
  running: "agent_teams_state_role_running",
  waiting_human: "agent_teams_state_role_waiting_human",
  blocked: "agent_teams_state_role_blocked",
  completed: "agent_teams_state_role_completed",
  failed: "agent_teams_state_role_failed",
  cancelled: "agent_teams_state_role_cancelled",
};

/** Statuses a flow relies on; "blocked" is reserved and never assigned today. */
export const REQUIRED_ROLES = ["queued", "running", "waiting_human", "completed", "failed", "cancelled"] as const;

const ROLE_GROUP: Record<string, string> = {
  queued: "backlog",
  running: "started",
  waiting_human: "started",
  blocked: "started",
  completed: "completed",
  failed: "cancelled",
  cancelled: "cancelled",
};

export function missingStateRoles(states: IState[] | undefined): string[] {
  if (!states?.some((state) => !!state.workflow_role)) return [];
  return REQUIRED_ROLES.filter((role) => !states.some((state) => state.workflow_role === role));
}

type Props = { workspaceSlug: string; projectId: string; canAssign: boolean };

export const MissingStateRolesBanner = observer(function MissingStateRolesBanner({
  workspaceSlug,
  projectId,
  canAssign,
}: Props) {
  const { t } = useTranslation();
  const { getProjectStates, fetchProjectStates, assignStateRole } = useProjectState();
  const states = getProjectStates(projectId) ?? [];
  const missing = missingStateRoles(states);
  const [picks, setPicks] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  if (missing.length === 0) return null;

  const assign = async (role: string) => {
    const stateId = picks[role];
    if (!stateId) return;
    setBusy(role);
    try {
      await assignStateRole(workspaceSlug, projectId, stateId, role);
      await fetchProjectStates(workspaceSlug, projectId);
      setToast({ type: "success", title: t("agent_teams_roles_assigned"), message: "" });
    } catch {
      setToast({ type: "error", title: t("common.error.label"), message: t("agent_teams_error_state_role_conflict") });
    } finally {
      setBusy("");
    }
  };

  return (
    <div
      className="mb-4 grid gap-3 rounded-md border border-warning-subtle bg-warning-subtle px-4 py-3"
      data-testid="missing-state-roles-banner"
    >
      <div className="grid gap-0.5">
        <p className="text-body-sm-medium text-warning-primary">
          {t("agent_teams_roles_missing_title", {
            roles: missing.map((role) => t(ROLE_LABEL_KEY[role] ?? role)).join("、"),
          })}
        </p>
        <p className="text-caption-sm-regular text-secondary">{t("agent_teams_roles_missing_hint")}</p>
      </div>
      {canAssign
        ? missing.map((role) => {
            const options = states
              .filter((state) => !state.is_archived && !state.workflow_role && state.group === ROLE_GROUP[role])
              .map((state) => ({ id: state.id, name: state.name }));
            return (
              <div key={role} className="flex flex-wrap items-center gap-2">
                <span className="text-body-sm-regular text-primary">{t(ROLE_LABEL_KEY[role] ?? role)}</span>
                <div className="w-64">
                  <FormSelect
                    value={picks[role] ?? ""}
                    placeholder={t("agent_teams_roles_assign_pick")}
                    options={options}
                    onChange={(value) => setPicks((previous) => ({ ...previous, [role]: value }))}
                  />
                </div>
                <Button
                  size="lg"
                  stretch="auto"
                  variant="primary"
                  label={t("agent_teams_roles_assign")}
                  disabled={!picks[role] || busy !== ""}
                  onClick={() => void assign(role)}
                />
              </div>
            );
          })
        : null}
    </div>
  );
});
