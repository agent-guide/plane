/**
 * Copyright © 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 */

import { useState } from "react";
import { observer } from "mobx-react";
import { Icon } from "@makeplane/propel/components/icon";
import { IconButton } from "@makeplane/propel/components/icon-button";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "@makeplane/propel/components/menu";
import {
  ArchiveOutline,
  DefaultTabOutline,
  DeleteOutline,
  EditOutline,
  MoreHorizontalOutline,
  TransferWorkItemOutline,
} from "@makeplane/propel/icons";
// plane imports
import { useTranslation } from "@plane/i18n";
import type { IState, TStateOperationsCallbacks } from "@plane/types";
import type { TStateLifecycleMode } from "@/components/project-states/state-lifecycle-modal";

type TStateQuickActions = {
  totalStates: number;
  state: IState;
  onEdit: () => void;
  stateOperationsCallbacks: Pick<TStateOperationsCallbacks, "markStateAsDefault">;
  /** Archive and delete go through the lifecycle dialog: it reads what still depends on the State first. */
  onLifecycle: (mode: TStateLifecycleMode) => void;
};

const ROLE_LABEL_KEY: Record<string, string> = {
  queued: "agent_teams_state_role_queued",
  running: "agent_teams_state_role_running",
  waiting_human: "agent_teams_state_role_waiting_human",
  blocked: "agent_teams_state_role_blocked",
  completed: "agent_teams_state_role_completed",
  failed: "agent_teams_state_role_failed",
  cancelled: "agent_teams_state_role_cancelled",
};

/** The state row's "…" menu: edit, mark as default, hand over the execution status, archive and delete. */
export const StateQuickActions = observer(function StateQuickActions(props: TStateQuickActions) {
  const { state, onEdit, stateOperationsCallbacks, onLifecycle } = props;
  // plane hooks
  const { t } = useTranslation();
  // states
  const [isMarkingAsDefault, setIsMarkingAsDefault] = useState(false);
  // derived values
  const isDeleteDisabled = !!state.default;
  const deleteDisabledReason = state.default ? t("agent_teams_state_blocked_default") : undefined;
  const isArchiveDisabled = !!state.default;

  const handleMarkAsDefault = async () => {
    if (state.default || isMarkingAsDefault) return;
    setIsMarkingAsDefault(true);
    try {
      await stateOperationsCallbacks.markStateAsDefault(state.id);
    } catch {
      // a failed update leaves the current default in place
    } finally {
      setIsMarkingAsDefault(false);
    }
  };

  return (
    <Menu>
      <MenuTrigger
        render={
          <IconButton
            type="button"
            variant="ghost"
            size="xs"
            aria-label={t("aria_labels.common.more_actions")}
            icon={<Icon icon={MoreHorizontalOutline} />}
          />
        }
      />
      <MenuContent side="bottom" align="end">
        <MenuItem icon={<Icon icon={EditOutline} />} label={t("common.actions.edit")} onClick={onEdit} />
        {!state.default && (
          <MenuItem
            icon={<Icon icon={DefaultTabOutline} />}
            label={isMarkingAsDefault ? t("agent_teams_state_marking_default") : t("agent_teams_state_mark_default")}
            disabled={isMarkingAsDefault}
            onClick={() => void handleMarkAsDefault()}
          />
        )}
        {state.workflow_role && !state.is_archived ? (
          <MenuItem
            icon={<Icon icon={TransferWorkItemOutline} />}
            label={t("agent_teams_state_action_handover")}
            description={t("agent_teams_state_role_badge", {
              role: t(ROLE_LABEL_KEY[state.workflow_role] ?? state.workflow_role),
            })}
            onClick={() => onLifecycle("handover")}
          />
        ) : null}
        <MenuSeparator />
        {!state.is_archived ? (
          <MenuItem
            icon={<Icon icon={ArchiveOutline} />}
            label={t("agent_teams_state_action_archive")}
            description={isArchiveDisabled ? t("agent_teams_state_blocked_default") : undefined}
            disabled={isArchiveDisabled}
            onClick={() => onLifecycle("archive")}
          />
        ) : null}
        <MenuItem
          variant="danger"
          icon={<Icon icon={DeleteOutline} />}
          label={t("common.actions.delete")}
          description={deleteDisabledReason}
          disabled={isDeleteDisabled}
          onClick={() => onLifecycle("delete")}
        />
      </MenuContent>
    </Menu>
  );
});
