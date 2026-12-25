# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""流程域服务（阶段 2′）——定义草稿/版本/发布状态流转。

语义来源（等价性清单 §2 + 校验链清单 §1 流程段）：
- 流程归项目所有，项目内 name 唯一；编辑态存 draft JSON
- 发布前置：存在 draft 版本 + 引擎能力校验（fail-closed，校验器由 worker 发布适配注入）
- publishing → published 由 finish_publish 完成（引擎侧结果回写，轮询在 worker）
- publishing 失败可从 publishing 状态重新发布（re-publish-from-publishing）
- 版本一旦 published 不可变（服务层拒绝改 definition）
"""

import hashlib
import json

from django.db import transaction

from .models import WorkflowDefinition, WorkflowVersion
from .services import TeamDomainError


def _digest(definition: dict) -> str:
    return hashlib.sha256(json.dumps(definition, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def create_workflow(*, project, user_id, name: str, description: str = "", engine_kind: str = "airflow") -> WorkflowDefinition:
    if not (name or "").strip():
        raise TeamDomainError("workflow_name_required", "Workflow name is required")
    try:
        return WorkflowDefinition.objects.create(
            project=project, created_by_id=user_id, name=name.strip(), description=description, engine_kind=engine_kind,
        )
    except Exception as e:
        if "uniq_workflow_name" in str(e):
            raise TeamDomainError("workflow_name_conflict", "Workflow name already exists in this project")
        raise


def update_draft(*, workflow: WorkflowDefinition, user_id, draft: dict) -> WorkflowDefinition:
    if not isinstance(draft, dict):
        raise TeamDomainError("workflow_definition_invalid", "Draft must be a JSON object")
    workflow.draft = draft
    workflow.save(update_fields=["draft", "updated_at"])
    return workflow


def save_draft_version(*, workflow: WorkflowDefinition, user_id) -> WorkflowVersion:
    """把当前编辑态存为 draft 版本（发布的前置）。

    画布 graph 在此处编译为可执行 definition（编译器保证视图数据不进执行路径、
    等值草稿哈希稳定）；非法图（环/空图/坏节点）在存版本时即拒绝。
    """
    from .graph_compiler import compile_graph
    if not workflow.draft:
        raise TeamDomainError("workflow_draft_empty", "Workflow draft is empty")
    from .agent_directory import internal_router_id
    definition = compile_graph(workflow.draft, internal_router_id=internal_router_id(str(workflow.project.workspace_id)))
    digest = _digest(definition)
    latest = workflow.versions.order_by("-version").first()
    # 同内容草稿重复保存 → 复用既有 draft 版本（幂等），不堆叠空版本
    if latest and latest.status == WorkflowVersion.Status.DRAFT and latest.content_hash == digest:
        return latest
    version = (latest.version + 1) if latest else 1
    return WorkflowVersion.objects.create(
        workflow=workflow, version=version, status=WorkflowVersion.Status.DRAFT,
        definition=definition, content_hash=digest,
    )


def start_publish(*, workflow: WorkflowDefinition, user_id, version_id=None,
                  capability_validator=None) -> WorkflowVersion:
    """校验 + 标记 publishing（引擎不在此触碰；生成/上传/轮询在 worker）。

    capability_validator: 引擎能力校验器（worker 发布适配注入；None 时跳过——
    本地无引擎场景；终局由 worker 侧注入 fail-closed 校验器）。
    """
    candidates = workflow.versions.filter(
        status__in=[WorkflowVersion.Status.DRAFT, WorkflowVersion.Status.PUBLISHING, WorkflowVersion.Status.FAILED]
    )
    # 路由显式指定版本时只发布该版本；否则保留现有“最新可发布版本”调用契约。
    # 防止旧版本请求因草稿更新而误发另一份内容。
    draft_version = (candidates.filter(id=version_id).first() if version_id is not None
                     else candidates.order_by("-version").first())
    if draft_version is None:
        raise TeamDomainError("workflow_draft_not_found", "A draft version is required before publication")
    # 状态引用在发布时 fail-closed：不能跨项目，也不能把失效 ID 留到执行期。
    from plane.db.models import State
    status_fields = ("issueStateId", "waitingIssueStateId", "failureIssueStateId")
    state_ids = {
        str(node[field]) for node in (draft_version.definition or {}).get("nodes") or []
        for field in status_fields if node.get(field)
    }
    from django.core.exceptions import ValidationError
    try:
        valid_state_references = not state_ids or State.objects.filter(
            project=workflow.project, id__in=state_ids, archived_at__isnull=True).count() == len(state_ids)
    except (ValueError, TypeError, ValidationError):
        valid_state_references = False
    if not valid_state_references:
        raise TeamDomainError(
            "workflow_definition_invalid", "Work item status references must belong to the current project")
    # A project that relies on runtime status roles must still have every role assigned.
    from .issue_state_sync import missing_state_roles
    _missing_roles = missing_state_roles(workflow.project_id)
    if _missing_roles:
        raise TeamDomainError("state_role_missing", "Project status roles are not assigned: " + ", ".join(_missing_roles))
    # 成员收敛 §3.1（通用 Agent 取缔）：AI/条件节点的执行者必选——
    # 现状 worker 对空 expertId 直接报 no agent reference，发布期拦截属修复校验洞
    for node in ((draft_version.definition or {}).get("nodes") or []):
        dispatch = node.get("dispatch") or {}
        if dispatch and not dispatch.get("byHuman") and not (dispatch.get("expertId") or "").strip():
            message = ("Platform routing is not configured" if dispatch.get("internalRouter")
                       else f"Node '{node.get('name') or node.get('key')}' requires a dispatch agent")
            raise TeamDomainError("workflow_agent_required", message)
        if (node.get("type") in ("ai", "condition") and not node.get("byHuman")
                and not (node.get("expertId") or "").strip()):
            message = ("Platform routing is not configured" if node.get("internalRouter")
                       else f"Node '{node.get('name') or node.get('key')}' requires an assigned team agent")
            raise TeamDomainError("workflow_agent_required", message)
    if capability_validator is not None:
        try:
            capability_validator(draft_version.definition)
        except ValueError as exc:
            raise TeamDomainError("workflow_definition_invalid", str(exc))
    # Serialize publication with State archival. The state rows are locked only
    # after external capability validation; archive_state takes the same lock.
    with transaction.atomic():
        valid_locked_references = not state_ids or State.objects.select_for_update().filter(
            project=workflow.project, id__in=state_ids, archived_at__isnull=True,
        ).count() == len(state_ids)
        if not valid_locked_references:
            raise TeamDomainError(
                "workflow_definition_invalid", "Work item status references must be active in the current project")
        draft_version.status = WorkflowVersion.Status.PUBLISHING
        draft_version.save(update_fields=["status", "updated_at"])
    return draft_version


def finish_publish(*, version: WorkflowVersion, engine_deploy_ref: dict) -> WorkflowVersion:
    """worker 上传/轮询成功后回写：published + 引擎部署映射（只增不改）。"""
    if version.status != WorkflowVersion.Status.PUBLISHING:
        raise TeamDomainError("workflow_publish_state_conflict", "Version is not publishing")
    with transaction.atomic():
        version.status = WorkflowVersion.Status.PUBLISHED
        version.engine_deploy_ref = engine_deploy_ref
        from django.utils import timezone
        version.published_at = timezone.now()
        version.save(update_fields=["status", "engine_deploy_ref", "published_at", "updated_at"])
    return version


def fail_publish(*, version: WorkflowVersion) -> WorkflowVersion:
    if version.status != WorkflowVersion.Status.PUBLISHING:
        raise TeamDomainError("workflow_publish_state_conflict", "Version is not publishing")
    version.status = WorkflowVersion.Status.FAILED
    version.save(update_fields=["status", "updated_at"])
    return version


def require_published_immutable(*, version: WorkflowVersion) -> None:
    """published 版本不可变守卫（绑定/执行引用前的防线）。"""
    if version.status == WorkflowVersion.Status.PUBLISHED and not version.engine_deploy_ref.get("mutable", False):
        return  # 已发布且不可变 → 合法（本守卫用于拦截写入路径，读路径直接过）
    raise TeamDomainError("workflow_version_immutable", "Published versions are immutable")
