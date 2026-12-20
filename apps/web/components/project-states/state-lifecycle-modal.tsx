/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 状态生命周期对话框（issue-workflow-status-design §3.1）：移交执行状态、移动工作项、
 * 归档、删除共用一套流程。每一步都以服务端当时返回的引用情况为准来决定去向，所以
 * 用户看到的「为什么不行、接下来做什么」始终和实际数据一致；发布过的流程版本、
 * 进行中的执行在这里只解释，从不被改写。
 */
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { observer } from "mobx-react";
import { useParams } from "next/navigation";
import { STATE_GROUPS } from "@plane/constants";
// plane imports
import { StateGroupIcon } from "@plane/blocks/icons";
import { Banner } from "@makeplane/propel/components/banner";
import { Button as PropelButton } from "@makeplane/propel/components/button";
import { useTranslation } from "@plane/i18n";
import type { IState, TStateReferences } from "@plane/types";
import { cn } from "@plane/utils";
import { EModalPosition, EModalWidth, ModalCore } from "@/core/ui-compat";
import { useProjectState } from "@/hooks/store/use-project-state";

/** handover: 移交执行状态；archive: 归档；delete: 引导式删除（占用的先移交/移动，再归档或删除）。 */
export type TStateLifecycleMode = "handover" | "archive" | "delete";

type Phase = "loading" | "blocked" | "handover" | "move" | "confirm" | "moved" | "done" | "failed";
/** How the flow ends. A deletion ends in archival while history still refers to the State. */
type Outcome = "handover" | "archive" | "delete";

type Props = {
  mode: TStateLifecycleMode | null;
  state: IState | null;
  onClose: () => void;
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

/** Upper bound on pages per run, so a list that keeps changing can never loop forever. */
const MAX_PAGES_PER_RUN = 200;

type Cursor = { sequence_id: number; id: string };

const errorCode = (error: unknown): string | null => (error as { data?: { code?: string } } | null)?.data?.code ?? null;
const messageKey = (code: string | null) => (code ? `agent_teams_error_${code}` : "agent_teams_state_action_failed");

export const StateLifecycleModal = observer(function StateLifecycleModal(props: Props) {
  const { mode, state, onClose } = props;
  const { workspaceSlug } = useParams();
  const { t } = useTranslation();
  const stateStore = useProjectState();

  const [phase, setPhase] = useState<Phase>("loading");
  const [outcome, setOutcome] = useState<Outcome>("archive");
  const [references, setReferences] = useState<TStateReferences | null>(null);
  const [replacement, setReplacement] = useState<IState | null>(null);
  const [target, setTarget] = useState<IState | null>(null);
  const [busy, setBusy] = useState(false);
  const [errorKey, setErrorKey] = useState<string | null>(null);
  const [movedCount, setMovedCount] = useState(0);
  const [batchIds, setBatchIds] = useState<string[]>([]);

  const slug = workspaceSlug?.toString();
  const projectId = state?.project_id ?? "";
  const stateId = state?.id ?? "";
  const liveStates = state ? (stateStore.getProjectStates(projectId) ?? []).filter((item) => !item.is_archived) : [];

  const run = useCallback(async (work: () => Promise<void>) => {
    setBusy(true);
    setErrorKey(null);
    try {
      await work();
    } catch (error) {
      setErrorKey(messageKey(errorCode(error)));
      setPhase("failed");
    } finally {
      setBusy(false);
    }
  }, []);

  const readReferences = useCallback(async () => {
    const refs = await stateStore.getStateReferences(slug ?? "", projectId, stateId);
    setReferences(refs);
    return refs;
  }, [projectId, slug, stateId, stateStore]);

  /** Retiring is only final once nothing runs against the State any more. */
  const retireStep = useCallback((refs: TStateReferences) => {
    if (refs.published_workflows.length > 0 || refs.active_executions.length > 0) return setPhase("blocked");
    if (refs.runtime_role) return setPhase("handover");
    if (refs.issue_count > 0) return setPhase("move");
    setOutcome(refs.can_delete ? "delete" : "archive");
    setPhase(refs.can_delete || refs.can_archive ? "confirm" : "blocked");
  }, []);

  const handover = () =>
    run(async () => {
      if (!replacement) return;
      await stateStore.moveStateRole(slug ?? "", projectId, stateId, replacement.id);
      setTarget(replacement);
      const refs = await readReferences();
      if (refs.issue_count > 0) setPhase("move");
      else if (mode === "delete") retireStep(refs);
      else setPhase("done");
    });

  /** Moves every card in pages of at most 100; each page is one reversible batch. */
  const move = () =>
    run(async () => {
      if (!target) return;
      let cursor: Cursor | null = null;
      const ids: string[] = [];
      let moved = 0;
      // Pages run one after another on purpose: each cursor is only valid once the
      // previous batch has actually left the State.
      for (let page = 0; page < MAX_PAGES_PER_RUN; page += 1) {
        // oxlint-disable-next-line eslint(no-await-in-loop)
        const batch = await stateStore.getStateWorkItems(slug ?? "", projectId, stateId, cursor);
        if (batch.work_items.length === 0) break;
        // oxlint-disable-next-line eslint(no-await-in-loop)
        const migration = await stateStore.migrateStateIssues(
          slug ?? "",
          projectId,
          stateId,
          target.id,
          batch.work_items.map((item) => item.id)
        );
        ids.push(migration.id);
        moved += migration.issue_ids.length;
        if (!batch.next_cursor) break;
        cursor = batch.next_cursor;
      }
      await stateStore.fetchProjectStates(slug ?? "", projectId);
      setBatchIds(ids);
      setMovedCount(moved);
      await readReferences();
      setPhase("moved");
    });

  const undo = () =>
    run(async () => {
      // Batches are undone newest first, one at a time, so each rollback sees the State the previous one left.
      for (const id of batchIds.toReversed()) {
        // oxlint-disable-next-line eslint(no-await-in-loop)
        await stateStore.rollbackStateMigration(slug ?? "", projectId, id);
      }
      await stateStore.fetchProjectStates(slug ?? "", projectId);
      setBatchIds([]);
      setMovedCount(0);
      const refs = await readReferences();
      if (mode === "delete") retireStep(refs);
      else setPhase(refs.issue_count > 0 ? "move" : "done");
    });

  /** After the cards are dealt with: retire when possible, otherwise explain what still blocks it. */
  const continueAfterMove = () =>
    run(async () => {
      if (mode === "delete") retireStep(await readReferences());
      else setPhase("done");
    });

  const retire = (action: Outcome) =>
    run(async () => {
      if (action === "archive") await stateStore.archiveState(slug ?? "", projectId, stateId);
      else await stateStore.deleteState(slug ?? "", projectId, stateId);
      setOutcome(action);
      setPhase("done");
    });

  useEffect(() => {
    if (!mode || !state) return;
    setPhase("loading");
    setReferences(null);
    setReplacement(null);
    setTarget(null);
    setErrorKey(null);
    setBatchIds([]);
    setMovedCount(0);
    setOutcome(mode === "delete" ? "delete" : mode);
    void run(async () => {
      // Handing a role over never breaks workflow references, so it has no blocking step.
      if (mode === "handover") {
        await readReferences();
        setPhase("handover");
        return;
      }
      retireStep(await readReferences());
    });
    // Re-run only when another State or another action is opened.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, stateId]);

  if (!mode || !state) return null;

  const refs = references;
  const roleName = (role: string | null | undefined) => (role ? t(ROLE_LABEL_KEY[role] ?? role) : "");
  const handoverCandidates = liveStates.filter(
    (item) => item.id !== state.id && item.group === state.group && !item.workflow_role
  );
  const moveCandidates = liveStates.filter((item) => item.id !== state.id);

  const titles: Record<TStateLifecycleMode, string> = {
    handover: t("agent_teams_state_handover_title"),
    archive: t("agent_teams_state_archive_title"),
    delete: t("agent_teams_state_delete_title"),
  };

  const blockingReasons = (current: TStateReferences) => (
    <div className="grid gap-2 text-body-sm-regular text-secondary">
      <p className="text-primary">{t("agent_teams_state_blocked_heading", { state: state.name })}</p>
      {current.published_workflows.length > 0 ? (
        <p>
          {t("agent_teams_state_blocked_workflows", { count: current.published_workflows.length })}
          <span className="text-tertiary">
            {" "}
            {current.published_workflows.map((item) => `${item.workflow_name} v${item.version}`).join("、")}
          </span>
        </p>
      ) : null}
      {current.active_executions.length > 0 ? (
        <p>{t("agent_teams_state_blocked_executions", { count: current.active_executions.length })}</p>
      ) : null}
      {current.is_default ? <p>{t("agent_teams_state_blocked_default")}</p> : null}
      {mode === "archive" && current.runtime_role ? (
        <p>{t("agent_teams_state_blocked_role", { role: roleName(current.runtime_role) })}</p>
      ) : null}
      {!current.can_delete &&
      current.issue_count === 0 &&
      current.archived_issue_count + current.migration_count > 0 ? (
        <p>
          {t("agent_teams_state_blocked_history", {
            archived: current.archived_issue_count,
            migrations: current.migration_count,
          })}
        </p>
      ) : null}
    </div>
  );

  const pickList = (candidates: IState[], selected: IState | null, onSelect: (item: IState) => void) => (
    <div
      className="grid max-h-60 gap-1 overflow-y-auto"
      role="radiogroup"
      aria-label={t("agent_teams_state_pick_label")}
    >
      {candidates.map((item) => (
        <button
          key={item.id}
          type="button"
          role="radio"
          aria-checked={selected?.id === item.id}
          onClick={() => onSelect(item)}
          className={cn(
            "flex items-center gap-2 rounded-md border px-3 py-2 text-left text-body-sm-regular text-primary transition-colors",
            selected?.id === item.id
              ? "border-accent-strong bg-layer-transparent-hover"
              : "border-subtle hover:bg-layer-transparent-hover"
          )}
        >
          <StateGroupIcon stateGroup={item.group} color={item.color} size="lg" />
          <span className="min-w-0 flex-1 truncate">{item.name}</span>
          {item.workflow_role ? (
            <span className="shrink-0 text-caption-sm-regular text-tertiary">
              {t("agent_teams_state_role_badge", { role: roleName(item.workflow_role) })}
            </span>
          ) : null}
        </button>
      ))}
    </div>
  );

  const primaryButton = (label: string, onClick: () => void, disabled = false) => (
    <PropelButton
      stretch="auto"
      variant="primary"
      size="lg"
      loading={busy}
      disabled={disabled}
      onClick={onClick}
      label={label}
    />
  );

  const footer = (primary?: ReactNode, secondary?: ReactNode) => (
    <div className="flex items-center justify-end gap-2 border-t border-subtle pt-4">
      {secondary}
      <PropelButton stretch="auto" variant="secondary" size="lg" onClick={onClose} label={t("common.close")} />
      {primary}
    </div>
  );

  const undoButton = () => (
    <PropelButton
      stretch="auto"
      variant="secondary"
      size="lg"
      disabled={busy}
      onClick={undo}
      label={t("agent_teams_state_move_undo")}
    />
  );

  const doneMessage: Record<Outcome, string> = {
    handover: t("agent_teams_state_handover_done", { state: state.name }),
    archive: t("agent_teams_state_archive_done", { state: state.name }),
    delete: t("agent_teams_state_delete_done", { state: state.name }),
  };

  const confirmLabel: Record<Outcome, string> = {
    handover: t("agent_teams_state_handover_confirm"),
    archive: t("agent_teams_state_archive_confirm"),
    delete: t("agent_teams_state_delete_confirm"),
  };

  // After a move in a deletion, what happens next depends on what the server reports now.
  const nextAfterMove =
    mode === "delete" && refs
      ? refs.can_delete
        ? "delete"
        : refs.can_archive &&
            refs.published_workflows.length === 0 &&
            refs.active_executions.length === 0 &&
            !refs.is_default
          ? "archive"
          : "blocked"
      : "done";

  return (
    <ModalCore isOpen handleClose={() => !busy && onClose()} position={EModalPosition.CENTER} width={EModalWidth.LG}>
      <div className="flex flex-col gap-4 p-5">
        <h3 className="text-body-lg-medium m-0 text-primary">{titles[mode]}</h3>
        {errorKey ? <Banner placement="inline" variant="danger" role="alert" description={t(errorKey)} /> : null}
        {phase === "failed" ? footer() : null}

        {phase === "loading" ? (
          <p className="text-body-sm-regular text-secondary">{t("agent_teams_state_checking")}</p>
        ) : null}

        {phase === "blocked" && refs ? (
          <div className="grid gap-3">
            {blockingReasons(refs)}
            {footer()}
          </div>
        ) : null}

        {phase === "handover" ? (
          <div className="grid gap-3">
            <p className="text-body-sm-regular text-secondary">
              {t("agent_teams_state_handover_pick", { state: state.name, role: roleName(refs?.runtime_role) })}
            </p>
            {handoverCandidates.length > 0 ? (
              pickList(handoverCandidates, replacement, setReplacement)
            ) : (
              <p className="text-body-sm-regular text-danger-primary">
                {t("agent_teams_state_handover_no_candidate", {
                  group: STATE_GROUPS[state.group]?.label ?? state.group,
                })}
              </p>
            )}
            <p className="text-caption-sm-regular text-tertiary">{t("agent_teams_state_handover_hint")}</p>
            {footer(primaryButton(t("agent_teams_state_handover_confirm"), handover, !replacement))}
          </div>
        ) : null}

        {phase === "move" && refs ? (
          <div className="grid gap-3">
            <p className="text-body-sm-regular text-secondary">
              {t("agent_teams_state_move_pick", { state: state.name, count: refs.issue_count })}
            </p>
            {moveCandidates.length > 0 ? (
              pickList(moveCandidates, target, setTarget)
            ) : (
              <p className="text-body-sm-regular text-danger-primary">{t("agent_teams_state_move_no_target")}</p>
            )}
            <p className="text-caption-sm-regular text-tertiary">{t("agent_teams_state_move_hint")}</p>
            {footer(
              primaryButton(t("agent_teams_state_move_button", { count: refs.issue_count }), move, !target),
              <PropelButton
                stretch="auto"
                variant="secondary"
                size="lg"
                disabled={busy}
                onClick={continueAfterMove}
                label={t("agent_teams_state_move_skip")}
              />
            )}
          </div>
        ) : null}

        {phase === "confirm" && refs ? (
          <div className="grid gap-3 text-body-sm-regular text-secondary">
            {outcome === "archive" ? (
              <>
                <p>{t("agent_teams_state_archive_body", { state: state.name })}</p>
                {refs.issue_count > 0 ? (
                  <p>{t("agent_teams_state_archive_cards", { state: state.name, count: refs.issue_count })}</p>
                ) : null}
              </>
            ) : (
              <p>{t("agent_teams_state_delete_body", { state: state.name })}</p>
            )}
            {footer(primaryButton(confirmLabel[outcome], () => retire(outcome)))}
          </div>
        ) : null}

        {phase === "moved" && target ? (
          <div className="grid gap-3 text-body-sm-regular text-secondary">
            <p>{t("agent_teams_state_move_done", { count: movedCount, state: target.name })}</p>
            {nextAfterMove === "blocked" && refs ? blockingReasons(refs) : null}
            {footer(
              nextAfterMove === "delete"
                ? primaryButton(t("agent_teams_state_delete_confirm"), () => retire("delete"))
                : nextAfterMove === "archive"
                  ? primaryButton(t("agent_teams_state_archive_confirm"), () => retire("archive"))
                  : nextAfterMove === "done"
                    ? primaryButton(t("agent_teams_state_finish"), () => setPhase("done"))
                    : undefined,
              undoButton()
            )}
          </div>
        ) : null}

        {phase === "done" ? (
          <div className="grid gap-3">
            <p className="text-body-sm-regular text-secondary">{doneMessage[outcome]}</p>
            {footer()}
          </div>
        ) : null}
      </div>
    </ModalCore>
  );
});
