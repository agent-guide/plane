/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 管理员调整待确认单候选人；复用成员多选，不新建第二套成员表单。
 */
import { useEffect, useState } from "react";
import { Button } from "@makeplane/propel/components/button";
import { useTranslation } from "@plane/i18n";
import { MemberMultiSelect } from "@/components/agent-teams/member-multi-select";
import { orchestrationService, type OrchestrationApproval } from "@/services/agent-teams/orchestration.service";

type Props = {
  approval: OrchestrationApproval;
  workspaceSlug: string;
  onSaved: () => Promise<void>;
};

export function ApprovalCandidateEditor({ approval, workspaceSlug, onSaved }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [users, setUsers] = useState<Array<{ id: string; name: string }>>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open) return;
    let active = true;
    void (async () => {
      try {
        const team = await orchestrationService.getTeam(workspaceSlug, approval.teamId);
        if (!active) return;
        setUsers(
          (team.members ?? [])
            .filter((member) => member.kind === "human" && member.enabled && member.userId)
            .map((member) => ({ id: member.userId!, name: member.displayName || member.userId! }))
        );
      } catch {
        if (active) setUsers([]);
      }
    })();
    return () => {
      active = false;
    };
  }, [open, workspaceSlug, approval.teamId]);
  const save = async () => {
    setSaving(true);
    setError("");
    try {
      await orchestrationService.updateApprovalCandidates(workspaceSlug, approval.id, selected);
      await onSaved();
      setOpen(false);
    } catch (cause) {
      const code = (cause as { code?: string } | null)?.code;
      setError(code ? t(`agent_teams_error_${code}`) : String((cause as Error)?.message ?? cause));
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="mt-2">
      <Button
        stretch="auto"
        variant="secondary"
        size="sm"
        label={t("agent_teams_manage_candidates")}
        onClick={() => {
          setSelected((approval.candidates ?? []).map((candidate) => candidate.id));
          setOpen(!open);
        }}
      />
      {open && (
        <div className="mt-2 grid gap-2 rounded-md border border-subtle bg-layer-1 p-3">
          <MemberMultiSelect
            users={users}
            value={selected}
            onChange={setSelected}
            searchPlaceholder={t("agent_teams_canvas_approver_search")}
            emptyLabel={t("agent_teams_canvas_approver_no_match")}
          />
          {error && <p className="text-12 text-danger-primary">{error}</p>}
          <div className="flex justify-end gap-2">
            <Button
              stretch="auto"
              variant="secondary"
              size="sm"
              label={t("agent_teams_panel_cancel")}
              onClick={() => setOpen(false)}
            />
            <Button
              stretch="auto"
              variant="primary"
              size="sm"
              label={t("agent_teams_panel_save")}
              disabled={saving}
              onClick={() => void save()}
            />
          </div>
        </div>
      )}
    </div>
  );
}
