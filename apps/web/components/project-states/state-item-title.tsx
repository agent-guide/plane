/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState, type SetStateAction } from "react";
import { observer } from "mobx-react";
import { Badge } from "@makeplane/propel/components/badge";
import { DragDropOutline } from "@makeplane/propel/icons";
// plane imports
import { StateGroupIcon } from "@plane/blocks/icons";
import { useTranslation } from "@plane/i18n";
import type { IState, TStateOperationsCallbacks } from "@plane/types";
import { cn } from "@plane/utils";
// local imports
import { useProjectState } from "@/hooks/store/use-project-state";
import { StateQuickActions } from "./options";
import { StateLifecycleModal, type TStateLifecycleMode } from "@/components/project-states/state-lifecycle-modal";

const ROLE_LABEL_KEY: Record<string, string> = {
  queued: "agent_teams_state_role_queued",
  running: "agent_teams_state_role_running",
  waiting_human: "agent_teams_state_role_waiting_human",
  blocked: "agent_teams_state_role_blocked",
  completed: "agent_teams_state_role_completed",
  failed: "agent_teams_state_role_failed",
  cancelled: "agent_teams_state_role_cancelled",
};

type TBaseStateItemTitleProps = {
  stateCount: number;
  state: IState;
  shouldShowDescription?: boolean;
  setUpdateStateModal: (value: SetStateAction<boolean>) => void;
};

type TEnabledStateItemTitleProps = TBaseStateItemTitleProps & {
  disabled: false;
  stateOperationsCallbacks: Pick<TStateOperationsCallbacks, "markStateAsDefault">;
};

type TDisabledStateItemTitleProps = TBaseStateItemTitleProps & {
  disabled: true;
};

export type TStateItemTitleProps = TEnabledStateItemTitleProps | TDisabledStateItemTitleProps;

export const StateItemTitle = observer(function StateItemTitle(props: TStateItemTitleProps) {
  const { stateCount, setUpdateStateModal, disabled, state, shouldShowDescription = true } = props;
  // plane hooks
  const { t } = useTranslation();
  // store hooks
  const { getStatePercentageInGroup } = useProjectState();
  const [lifecycleMode, setLifecycleMode] = useState<TStateLifecycleMode | null>(null);
  // derived values
  const statePercentage = getStatePercentageInGroup(state.id);
  const percentage = statePercentage ? statePercentage / 100 : undefined;
  const hasDescription = shouldShowDescription && !!state.description && state.description.trim() !== "";

  return (
    <>
      <StateLifecycleModal mode={lifecycleMode} state={state} onClose={() => setLifecycleMode(null)} />
      <div className={cn("flex w-full items-center justify-between gap-2", { "items-start": hasDescription })}>
        <div className={cn("flex items-center gap-2", { "items-start": hasDescription })}>
          {/* drag handle */}
          {!disabled && stateCount != 1 && (
            <div className="absolute top-1/2 -left-1.5 hidden -translate-y-1/2 items-center justify-center rounded-sm border border-subtle bg-layer-2 py-0.5 text-secondary transition-colors group-hover:flex hover:bg-layer-2-hover hover:text-primary">
              <DragDropOutline className="size-3" />
            </div>
          )}
          {/* state icon */}
          <StateGroupIcon
            stateGroup={state.group}
            color={state.color}
            size="lg"
            percentage={percentage}
            className={cn({ "mt-1": hasDescription })}
          />
          {/* state title and description */}
          <div className={cn({ "opacity-60": state.is_archived })}>
            <h6 className="text-body-sm-medium">{state.name}</h6>
            {hasDescription && <p className="text-caption-sm-regular text-secondary">{state.description}</p>}
            {/* 状态专项设计 §3.1：改状态前先看清「哪些流程、多少工作卡正在使用」。 */}
            {state.usage ? (
              <p className="text-caption-sm-regular text-tertiary" data-testid="state-usage">
                {state.usage.issue_count > 0 || state.usage.workflow_count > 0
                  ? [
                      state.usage.issue_count > 0 ? t("agent_teams_state_usage_issues", { count: state.usage.issue_count }) : "",
                      state.usage.workflow_count > 0
                        ? t("agent_teams_state_usage_flows", { flows: state.usage.workflow_count, steps: state.usage.step_count })
                        : "",
                    ]
                      .filter(Boolean)
                      .join(" · ")
                  : t("agent_teams_state_usage_none")}
              </p>
            ) : null}
          </div>
        </div>
        <div className={cn("flex shrink-0 items-center gap-2", { "mt-1": hasDescription })}>
          {state.is_archived && <Badge size="xs" variant="neutral" label={t("agent_teams_state_archived_badge")} />}
          {state.workflow_role && !state.is_archived ? (
            <Badge
              size="xs"
              variant="neutral"
              label={t("agent_teams_state_role_badge", {
                role: t(ROLE_LABEL_KEY[state.workflow_role] ?? state.workflow_role),
              })}
            />
          ) : null}
          {state.default && <Badge size="xs" variant="neutral" label={t("common.default")} />}
          {!disabled && (
            <StateQuickActions
              totalStates={stateCount}
              state={state}
              onEdit={() => setUpdateStateModal(true)}
              stateOperationsCallbacks={props.stateOperationsCallbacks}
              onLifecycle={setLifecycleMode}
            />
          )}
        </div>
      </div>
    </>
  );
});
