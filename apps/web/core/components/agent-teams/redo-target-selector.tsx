/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 驳回存在多个合法上级时，工作卡与收件箱共用同一候选节点选择器。
 */
import { useTranslation } from "@plane/i18n";
import { Button } from "@makeplane/propel/components/button";

type RedoTarget = { key: string; name: string };

type Props = {
  candidates: RedoTarget[];
  disabled?: boolean;
  onSelect: (targetNodeRef: string) => void;
};

export function RedoTargetSelector({ candidates, disabled = false, onSelect }: Props) {
  const { t } = useTranslation();
  if (candidates.length === 0) return null;
  return (
    <div className="mt-2 rounded-md border border-subtle bg-layer-1 p-3">
      <p className="mb-2 text-12 text-secondary">{t("agent_teams_error_redo_target_required")}</p>
      <div className="flex flex-wrap gap-2">
        {candidates.map((candidate) => (
          <Button
            key={candidate.key}
            stretch="auto"
            variant="secondary"
            size="sm"
            label={candidate.name}
            disabled={disabled}
            onClick={() => onSelect(candidate.key)}
          />
        ))}
      </div>
    </div>
  );
}
