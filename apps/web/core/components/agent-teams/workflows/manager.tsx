/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * Agent Teams extension — 项目流程库整页编排（流程归项目所有，团队负责执行：
 * 2026-10-29 方案 A，自团队维度迁移）。持全部数据与操作状态，行/弹层拆到
 * workflows/ 下各组件。数据走编排域同源 API。
 */
import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { useTranslation } from "@plane/i18n";
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { enableBranchCards, unownedStatusSteps, type BranchEdge, type BranchNode } from "../workflow-parallel";
import { useParams } from "react-router";
import { EmptyStateDetailed } from "@/plane-compat/empty-state";
import { Table } from "@/core/ui-compat";
// services
import {
  orchestrationService,
  type OrchestrationWorkflow,
  type OrchestrationWorkflowVersion,
} from "@/services/agent-teams/orchestration.service";
import { classifyRuntimeFailure, type RuntimeFailureKind } from "@/services/agent-teams/runtime-errors";
// components
import { useWorkflowColumns } from "./workflow-columns";
import { useUserPermissions } from "@/hooks/store/user";
import { WorkflowFormModal, EMPTY_WORKFLOW_FORM, type WorkflowForm } from "./workflow-form-modal";
import { WorkflowHistoryModal } from "./workflow-history-modal";
import { WorkflowDeleteModal } from "./workflow-delete-modal";

export type WorkflowsManagerHandle = {
  openCreate: () => void;
};

/** The canvas graph of a workflow draft, in the canvas' own shape. */
function draftOf(workflow: OrchestrationWorkflow) {
  const draft = (workflow.draft ?? {}) as { nodes?: BranchNode[]; edges?: BranchEdge[] };
  return { nodes: draft.nodes ?? [], edges: draft.edges ?? [] };
}

export const ProjectWorkflowsManager = forwardRef<WorkflowsManagerHandle, { projectId: string }>(
  function ProjectWorkflowsManager({ projectId }, ref) {
    const { t } = useTranslation();
    const { allowPermissions } = useUserPermissions();
    const { workspaceSlug } = useParams<{ workspaceSlug: string }>();

    const [workflows, setWorkflows] = useState<OrchestrationWorkflow[]>([]);
    const [loading, setLoading] = useState(true);
    // 存失败分类而非译文/key——避免把 t 放进回调依赖（t 每渲染新引用会触发
    // effect 重跑 → loading 反复置位 → 区块闪烁，10-09 实证修复）。
    const [failure, setFailure] = useState<RuntimeFailureKind | null>(null);

    // 目录（弹层打开时取一次——agent 目录经编排域代理 agwmngr）

    const [isModalOpen, setIsModalOpen] = useState(false);
    const [editing, setEditing] = useState<OrchestrationWorkflow | null>(null);
    const [form, setForm] = useState<WorkflowForm>(EMPTY_WORKFLOW_FORM);
    const [formError, setFormError] = useState("");
    const [submitting, setSubmitting] = useState(false);
    const [publishingId, setPublishingId] = useState("");
    const [message, setMessage] = useState("");
    // 版本历史（选中流程的版本列表弹层）
    const [historyFor, setHistoryFor] = useState<OrchestrationWorkflow | null>(null);
    const [historyOpen, setHistoryOpen] = useState(false);
    const [historyVersions, setHistoryVersions] = useState<OrchestrationWorkflowVersion[]>([]);
    const [historyLoading, setHistoryLoading] = useState(false);
    // 删除确认
    const [deleteFor, setDeleteFor] = useState<OrchestrationWorkflow | null>(null);
    const [deleting, setDeleting] = useState(false);

    const canvasPath = (workflowId: string) => `/${workspaceSlug}/projects/${projectId}/workflows/${workflowId}`;

    // 关闭时先让弹层收起再清数据——直接置 null 会让收起动画期间标题闪成「· 版本历史」。
    const closeHistory = useCallback(() => {
      setHistoryOpen(false);
      setTimeout(() => setHistoryFor(null), 200);
    }, []);

    const loadedOnce = useRef(false);
    const load = useCallback(async () => {
      // 只有首帧（无数据）展示加载态；发布/删除后的刷新静默换数据，不闪。
      if (!loadedOnce.current) setLoading(true);
      try {
        const items = await orchestrationService.listWorkflows(workspaceSlug!, projectId);
        setWorkflows(items);
        setFailure(null);
        loadedOnce.current = true;
      } catch (error) {
        setFailure(classifyRuntimeFailure(error));
      } finally {
        setLoading(false);
      }
    }, [workspaceSlug, projectId]);

    useEffect(() => {
      void load();
    }, [load]);

    function openHistory(workflow: OrchestrationWorkflow) {
      setHistoryFor(workflow);
      setHistoryOpen(true);
      setHistoryVersions([]);
      setHistoryLoading(true);
      orchestrationService
        .getWorkflow(workspaceSlug!, projectId, workflow.id)
        .then((wf) => setHistoryVersions(wf.versions ?? []))
        .catch(() => setHistoryVersions([]))
        .finally(() => setHistoryLoading(false));
    }

    function openCreate() {
      setEditing(null);
      setForm(EMPTY_WORKFLOW_FORM);
      setFormError("");
      setIsModalOpen(true);
    }

    function openEdit(workflow: OrchestrationWorkflow) {
      setEditing(workflow);
      setForm({
        name: workflow.name,
        description: workflow.description ?? "",
      });
      setFormError("");
      setIsModalOpen(true);
    }

    useImperativeHandle(ref, () => ({ openCreate }));

    async function handleSubmit() {
      setFormError("");
      const name = form.name.trim();
      if (!name) {
        setFormError(t("agent_teams_wf_form_incomplete"));
        return;
      }
      setSubmitting(true);
      try {
        if (editing) {
          // 元数据编辑：名称/描述（引擎连接不再显式管理——env 承载，终局方案）。
          await orchestrationService.updateWorkflowInfo(workspaceSlug!, projectId, editing.id, {
            name,
            description: form.description.trim() || "",
          });
          setIsModalOpen(false);
          await load();
        } else {
          const created = await orchestrationService.createWorkflow(workspaceSlug!, projectId, {
            name,
            description: form.description.trim() || undefined,
          });
          setIsModalOpen(false);
          // 建完直达画布——创建只是起点，编排才是主体。
          window.location.assign(canvasPath(created.id));
        }
      } catch (err) {
        setFormError(t("agent_teams_wf_save_failed") + `：${(err as Error).message ?? ""}`);
      } finally {
        setSubmitting(false);
      }
    }

    // 发布被拦下时待修复的流程：并行步骤设了看板状态但还没有子工作项（状态专项设计 §5、§8.2）。
    const [branchFix, setBranchFix] = useState<{ workflow: OrchestrationWorkflow; nodes: BranchNode[] } | null>(null);

    async function handlePublish(workflow: OrchestrationWorkflow) {
      setPublishingId(workflow.id);
      setMessage("");
      setBranchFix(null);
      try {
        const version = await orchestrationService.saveDraftVersion(workspaceSlug!, projectId, workflow.id);
        const published = await orchestrationService.publishVersion(workspaceSlug!, projectId, workflow.id, version.id);
        // 发布预览（状态专项设计 §8.2）：告诉用户有几张子工作项（一条分支一张）。
        const childSteps = draftOf(workflow).nodes.filter((node) => node.data?.childIssue === true).length;
        const childNote =
          childSteps > 0 ? ` ${t("agent_teams_workflows_publish_children", { count: childSteps })}` : "";
        setMessage(
          published.status === "published"
            ? `${t("agent_teams_workflows_publish_ok", { version: String(published.version) })}${childNote}`
            : `${t("agent_teams_workflows_publish_failed")}：${published.status}`
        );
        await load();
      } catch (err) {
        // 错误面契约：按结构化 code 匹配（不再正则解析消息文本）
        const code = (err as { code?: string }).code;
        if ((err as { status?: number }).status === 403) {
          setMessage(t("agent_teams_workflows_publish_forbidden"));
          return;
        }
        if (code === "workflow_graph_invalid") {
          // 并行分支里设了看板状态的步骤必须属于子工作项：用用户的语言说明，并给一键修复。
          const { nodes: draftNodes, edges: draftEdges } = draftOf(workflow);
          const unowned = unownedStatusSteps(draftNodes, draftEdges);
          const fixed = enableBranchCards(draftNodes, draftEdges, unowned);
          if (unowned.length > 0 && fixed.some((node, index) => node !== draftNodes[index])) {
            setMessage(t("agent_teams_workflows_publish_branch_status"));
            setBranchFix({ workflow, nodes: fixed });
            return;
          }
        }
        setMessage(publishFailure(code));
      } finally {
        setPublishingId("");
      }
    }

    /** Why publishing was refused, in the user's language: every code has its own line of copy. */
    function publishFailure(code?: string) {
      return t(code ? `agent_teams_error_${code}` : "agent_teams_workflows_publish_failed");
    }

    // 一键修复：把分支的子工作项打开、保存草稿，再按原流程发布。
    async function handleBranchFix() {
      if (!branchFix) return;
      const { workflow, nodes } = branchFix;
      setPublishingId(workflow.id);
      setBranchFix(null);
      try {
        await orchestrationService.saveDraft(workspaceSlug!, projectId!, workflow.id, {
          ...(workflow.draft as Record<string, unknown>),
          nodes,
        });
        const fresh = { ...workflow, draft: { ...(workflow.draft as Record<string, unknown>), nodes } };
        await load();
        await handlePublish(fresh);
      } catch (err) {
        setMessage(publishFailure((err as { code?: string }).code));
      } finally {
        setPublishingId("");
      }
    }

    async function handleDelete() {
      if (!deleteFor) return;
      setDeleting(true);
      try {
        await orchestrationService.deleteWorkflow(workspaceSlug!, projectId, deleteFor.id);
        setDeleteFor(null);
        await load();
      } catch {
        setMessage(t("agent_teams_workflows_delete_failed"));
      } finally {
        setDeleting(false);
      }
    }

    const busy = submitting || publishingId !== "";

    // 发布=写操作，要求项目管理员或工作区管理员（与后端同口径）；不够权限禁用入口。
    const canPublish =
      allowPermissions([EUserPermissions.ADMIN], EUserPermissionsLevel.WORKSPACE) ||
      allowPermissions([EUserPermissions.ADMIN], EUserPermissionsLevel.PROJECT, workspaceSlug, projectId);
    const columns = useWorkflowColumns({
      canvasPath,
      publishingId,
      busy,
      canPublish,
      onOpenHistory: openHistory,
      onOpenEdit: openEdit,
      onPublish: (workflow) => void handlePublish(workflow),
      onDelete: setDeleteFor,
    });

    return (
      <>
        {message ? (
          <span className="inline-flex flex-wrap items-center gap-x-3 text-caption-sm-regular text-tertiary">
            {message}
            {branchFix ? (
              <button
                type="button"
                onClick={handleBranchFix}
                className="text-custom-primary-100 underline-offset-2 hover:underline"
              >
                {t("agent_teams_workflows_publish_branch_fix")}
              </button>
            ) : null}
          </span>
        ) : null}
        {loading ? (
          <div className="rounded-lg border border-subtle px-4 py-6 text-center text-body-sm-regular text-tertiary">
            {t("agent_teams_inbox_loading")}
          </div>
        ) : failure ? (
          <EmptyStateDetailed
            assetKey="server-error"
            assetClassName="size-40"
            title={t(
              failure === "unavailable" ? "agent_teams_runtime_unavailable_title" : "agent_teams_workflows_load_failed"
            )}
            description={failure === "unavailable" ? t("agent_teams_runtime_unavailable_hint") : undefined}
            actions={[{ label: t("agent_teams_project_retry"), variant: "secondary", onClick: () => void load() }]}
          />
        ) : workflows.length === 0 ? (
          // 空态不放「新建流程」按钮：与右上角主操作重复（新增/空态共用 header 入口）。
          <EmptyStateDetailed assetKey="module" assetClassName="size-40" title={t("agent_teams_workflows_empty")} />
        ) : (
          <div className="overflow-x-auto">
            <Table
              data={workflows}
              columns={columns}
              keyExtractor={(workflow) => workflow.id}
              tHeadClassName="border-b border-subtle"
              tHeadTrClassName="divide-x-0"
              thClassName="text-left font-medium text-placeholder"
              tBodyTrClassName="divide-x-0"
            />
          </div>
        )}

        <WorkflowFormModal
          isOpen={isModalOpen}
          editing={editing}
          form={form}
          formError={formError}
          submitting={submitting}
          onClose={() => setIsModalOpen(false)}
          onChange={(patch) => setForm((prev) => ({ ...prev, ...patch }))}
          onSubmit={() => void handleSubmit()}
        />

        <WorkflowHistoryModal
          isOpen={historyOpen}
          workflow={historyFor}
          versions={historyVersions}
          loading={historyLoading}
          onClose={closeHistory}
        />

        <WorkflowDeleteModal
          workflow={deleteFor}
          deleting={deleting}
          onClose={() => setDeleteFor(null)}
          onConfirm={() => void handleDelete()}
        />
      </>
    );
  }
);
