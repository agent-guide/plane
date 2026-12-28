# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""全系统错误码单一注册表（错误面设计 §3，docs/v2/error-surfacing-design.md）。

本模块是错误码的唯一事实源：
- 后端抛错（TeamDomainError / AgentTurnError）只允许使用注册表内的码；
- HTTP 信封的 user_action/retryable 从此查表；
- 构建脚本由此生成前端 TS 类型与 i18n 键清单（契约测试对齐）。

规则（§3.2-3 演进策略）：码只增不删；语义变更=新码+旧码标 deprecated。
命名统一 lowercase_snake；detail 为英文排障文本（永不进 UI，UI 走 i18n 键）。
user_action 语义：self（用户可自助）/ admin（找管理员）/ retry（稍后重试）/
none（内部码，不面向用户）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ErrorSpec:
    name: str
    category: str        # team/binding/workflow/execution/connection/runtime
    http_status: int     # 0 = 非 HTTP 通道（运行时错误，落库/事件流）
    user_action: str     # self/admin/retry/none
    retryable: bool
    user_visible: bool
    detail: str          # 英文排障默认文本（调用方可带上下文覆盖）


def _spec(name, category, status, action, retryable, visible, detail):
    return name, ErrorSpec(name, category, status, action, retryable, visible, detail)


_RAW: list[tuple[str, ErrorSpec]] = [
    # ---------------------------------------------------------------- 团队域（services.py）
    _spec("agent_team_forbidden", "team", 403, "none", False, False,
          "Only the creator or an admin can manage this team"),
    _spec("agent_team_archive_forbidden", "team", 403, "admin", False, True,
          "Only admins can archive teams"),
    _spec("agent_team_name_required", "team", 400, "self", False, True,
          "Team name is required"),
    _spec("agent_team_quota_exceeded", "team", 409, "admin", False, True,
          "Team quota reached"),
    _spec("agent_team_name_conflict", "team", 409, "self", False, True,
          "Team name already exists in this workspace"),
    _spec("agent_team_archived_immutable", "team", 409, "self", False, True,
          "Archived teams are immutable"),
    _spec("agent_team_empty", "team", 409, "self", False, True,
          "An active team requires at least one enabled member"),
    _spec("agent_team_not_found", "team", 404, "none", False, False,
          "Team not found in this workspace"),
    _spec("agent_team_inactive", "team", 409, "admin", False, True,
          "Team is not active"),
    _spec("agent_team_member_ref_required", "team", 400, "self", False, True,
          "Team member requires a user or agent definition reference"),
    _spec("agent_team_member_conflict", "team", 409, "self", False, True,
          "Member already exists in this team"),
    # ---------------------------------------------------------------- 绑定/版本域（services.py/execution.py）
    _spec("project_team_binding_conflict", "binding", 409, "self", False, True,
          "Project already has an active team binding"),
    _spec("project_team_binding_not_found", "binding", 409, "admin", False, True,
          "No active binding"),
    _spec("workflow_version_not_found", "binding", 404, "self", False, True,
          "Workflow version not found for this project"),
    _spec("workflow_version_not_published", "binding", 409, "admin", False, True,
          "Workflow version is not published"),
    _spec("workflow_agent_not_in_team", "binding", 409, "self", False, True,
          "Node references an agent outside the team roster"),
    _spec("workflow_approver_not_in_team", "binding", 409, "self", False, True,
          "Node references an approver outside the team roster"),
    # ---------------------------------------------------------------- 流程/图域（workflows.py/graph_compiler.py）
    _spec("workflow_name_required", "workflow", 400, "self", False, True,
          "Workflow name is required"),
    _spec("workflow_name_conflict", "workflow", 409, "self", False, True,
          "Workflow name already exists in this project"),
    _spec("workflow_definition_invalid", "workflow", 400, "self", False, True,
          "Workflow definition is invalid"),
    _spec("workflow_draft_empty", "workflow", 400, "self", False, True,
          "Workflow draft is empty"),
    _spec("workflow_draft_not_found", "workflow", 409, "self", False, True,
          "A draft version is required before publication"),
    _spec("workflow_publish_state_conflict", "workflow", 409, "self", False, True,
          "Version is not publishing"),
    _spec("workflow_version_immutable", "workflow", 409, "self", False, True,
          "Published versions are immutable"),
    _spec("workflow_agent_required", "workflow", 400, "self", False, True,
          "Node requires an assigned team agent"),
    _spec("workflow_graph_invalid", "workflow", 400, "self", False, True,
          "Workflow graph is invalid"),
    _spec("workflow_empty", "workflow", 400, "self", False, True,
          "A workflow needs at least one node"),
    _spec("workflow_cycle", "workflow", 400, "self", False, True,
          "Workflow graph is not a DAG: graph contains a cycle"),
    _spec("workflow_node_invalid", "workflow", 400, "self", False, True,
          "Workflow node is invalid"),
    _spec("workflow_node_type_unknown", "workflow", 400, "self", False, True,
          "Unknown canvas node type"),
    _spec("workflow_in_use", "workflow", 409, "admin", False, True,
          "Workflow is bound to a project team"),
    # ---------------------------------------------------------------- State 配置生命周期
    _spec("state_replacement_required", "workflow", 409, "self", False, True,
          "Move this State role to a compatible active State first"),
    _spec("state_group_migration_required", "workflow", 409, "self", False, True,
          "State lifecycle groups cannot be changed by generic update"),
    _spec("state_role_reserved", "workflow", 409, "admin", False, True,
          "A workflow status role can only be assigned by moving an existing role to this State"),
    _spec("state_archived", "workflow", 409, "self", False, True,
          "Archived States cannot be selected or modified"),
    _spec("state_referenced", "workflow", 409, "self", False, True,
          "Referenced States must be archived rather than physically deleted"),
    _spec("state_workflow_referenced", "workflow", 409, "self", False, True,
          "Publish and bind a replacement Workflow version, and finish or migrate active executions first"),
    _spec("state_replacement_invalid", "workflow", 409, "self", False, True,
          "Choose a different active State from this project"),
    _spec("state_role_not_found", "workflow", 409, "self", False, True,
          "This State does not carry a runtime role"),
    _spec("state_role_missing", "workflow", 409, "admin", False, True,
          "A workflow status role has no Status in this project; hand the role to a compatible Status first"),
    _spec("state_role_conflict", "workflow", 409, "self", False, True,
          "The replacement State already carries another role"),
    _spec("state_role_group_incompatible", "workflow", 409, "self", False, True,
          "The replacement State must have the same lifecycle group"),
    _spec("state_issue_migration_batch_invalid", "workflow", 400, "self", False, True,
          "Choose between 1 and 100 work items for each migration batch"),
    _spec("state_issue_migration_conflict", "workflow", 409, "retry", True, True,
          "Some work items changed State; refresh and retry the explicit migration"),
    # ---------------------------------------------------------------- 执行域（execution.py/views.py/chat_views.py）
    _spec("project_not_bound", "binding", 409, "admin", False, True,
          "Project is not bound to a team workflow"),
    _spec("binding_immutable", "binding", 409, "admin", False, True,
          "Workspace binding is immutable once created"),
    _spec("binding_locked_by_teams", "binding", 409, "admin", False, True,
          "Binding locked by active teams"),
    # 绑定写入前探真（12-06 hong-dou-shan 503 根因：跨租户凭据静默落库，
    # 直到首次目录调用才暴露）——错凭据当场拒，不留静默坏绑定
    _spec("binding_credentials_rejected", "binding", 400, "self", False, True,
          "Gateway rejected the tenant/credential pair"),
    _spec("binding_probe_unreachable", "binding", 502, "retry", True, True,
          "Gateway unreachable while verifying binding"),
    _spec("agent_catalog_unavailable", "binding", 503, "retry", True, True,
          "Agent catalog unavailable"),
    _spec("approval_already_settled", "execution", 409, "self", False, True,
          "Approval already answered"),
    _spec("next_step_required", "execution", 400, "self", False, True,
          "Choose a valid next step before approving"),
    _spec("approval_content_required", "execution", 400, "self", False, True,
          "This step needs a note or an attachment before it can be approved"),
    _spec("client_duplicate", "execution", 409, "none", False, False,
          "Duplicate client submission"),
    _spec("confirm_settled", "execution", 409, "none", False, False,
          "Confirmation already settled"),
    _spec("member_not_found", "execution", 404, "none", False, False,
          "Member not found"),
    _spec("project_ambiguous", "execution", 409, "self", False, True,
          "Multiple projects match the request"),
    _spec("team_not_found", "execution", 404, "none", False, False,
          "Team not found"),
    _spec("execution_conflict", "execution", 409, "self", False, True,
          "Issue already has an active execution"),
    _spec("execution_transition_conflict", "execution", 409, "none", False, False,
          "Execution state changed concurrently"),
    _spec("execution_not_found", "execution", 404, "none", False, False,
          "Execution not found"),
    _spec("execution_resume_conflict", "execution", 409, "none", False, False,
          "Execution is not waiting for a human"),
    _spec("execution_already_terminal", "execution", 409, "self", False, True,
          "Execution already terminal"),
    _spec("execution_reconcile_skipped", "execution", 409, "none", False, False,
          "Execution is not queued"),
    _spec("execution_cancel_conflict", "execution", 409, "none", False, False,
          "Execution state changed concurrently during cancel"),
    _spec("redo_no_upstream", "execution", 409, "none", False, False,
          "No upstream AI node to redo from"),
    _spec("redo_target_required", "execution", 409, "self", False, True,
          "Choose which upstream step to redo"),
    _spec("rerun_conflict", "execution", 409, "retry", True, True,
          "Another rerun is already being prepared"),
    _spec("engine_clear_failed", "execution", 500, "retry", True, True,
          "The workflow engine could not prepare the requested rerun"),
    _spec("engine_status_unknown", "execution", 400, "none", False, False,
          "Unknown engine terminal status"),
    _spec("workflow_approver_unavailable", "workflow", 400, "admin", False, True,
          "A human confirmation step has no eligible responder"),
    _spec("workflow_version_invalid", "execution", 400, "self", False, True,
          "Selected workflow version not found in project or not published"),
    _spec("execution_state_locked", "execution", 409, "self", False, True,
          "This work item is being executed by a team workflow; "
          "its state is maintained by the workflow. Cancel the execution first."),
    _spec("handoff_confirmation_required", "workflow", 409, "self", False, True,
          "This status starts a workflow step; confirm the handoff from the work item or board first"),
    _spec("transition_target_required", "workflow", 409, "self", False, True,
          "Several workflow steps lead to this status; choose which step to start"),
    _spec("work_item_status_conflict", "workflow", 409, "retry", True, True,
          "The work item changed since it was opened; review it and try again"),
    _spec("workflow_action_forbidden", "workflow", 403, "self", False, True,
          "You are not allowed to start this workflow step"),
    _spec("execution_not_active", "execution", 409, "self", False, True,
          "This work item has no running workflow execution to repair"),
    _spec("handoff_blocked_by_step", "workflow", 409, "self", False, True,
          "A step that waits for a person or failed lies before the target; deal with it first"),
    # ---------------------------------------------------------------- 连接域（connections.py）
    _spec("connection_forbidden", "connection", 403, "admin", False, True,
          "Workspace admin permission required for connection management"),
    _spec("unknown_connection", "connection", 400, "admin", False, True,
          "Unknown connection key"),
    _spec("connection_type_invalid", "connection", 400, "self", False, True,
          "Unsupported connection type"),
    _spec("connection_name_required", "connection", 400, "self", False, True,
          "Connection name is required"),
    _spec("connection_url_required", "connection", 400, "self", False, True,
          "Connection URL is required"),
    _spec("workspace_not_found", "connection", 404, "none", False, False,
          "Workspace not found"),
    _spec("connection_name_conflict", "connection", 409, "self", False, True,
          "A connection with this name already exists"),
    _spec("connection_in_use", "connection", 409, "admin", False, True,
          "Connection is referenced by a workspace binding"),
    # ---------------------------------------------------------------- 运行时（AgentTurnError / 免费文本收敛，§A.4）
    _spec("rate_limit", "runtime", 0, "retry", True, True,
          "Upstream rate limit or quota exhausted"),
    _spec("timeout", "runtime", 0, "retry", True, True,
          "Upstream timeout or interrupted stream"),
    _spec("empty_reply", "runtime", 0, "retry", True, True,
          "Agent returned an empty reply"),
    _spec("not_deployed", "runtime", 409, "admin", False, True,
          "No active deployment for the agent definition"),
    _spec("configuration_error", "runtime", 0, "admin", False, True,
          "Node or runtime configuration is incomplete"),
    _spec("agent_error", "runtime", 0, "retry", True, True,
          "Agent execution failed"),
    _spec("branch_unmatched", "runtime", 0, "retry", True, True,
          "Condition node reply matches no branch"),
    # 运行时基础设施错误（engine_start 失败路径可见；internal/gateway 为运维码）
    _spec("engine_unconfigured", "runtime", 0, "admin", False, True,
          "Engine (Airflow) credentials or base URL not configured"),
    _spec("connection_unconfigured", "runtime", 0, "admin", False, True,
          "Execution platform connection missing from deployment config"),
    _spec("internal_call_failed", "runtime", 0, "none", False, False,
          "Internal endpoint call rejected"),
    # ------------------------------------------------ 直调网关（direct_call.py，设计 gateway-direct-call-design-v2 §六）
    _spec("direct_binding_missing", "runtime", 0, "admin", False, True,
          "Direct-call access not provisioned for this agent (external access binding missing)"),
    _spec("direct_binding_unauthorized", "runtime", 403, "admin", False, True,
          "Direct-call authorization revoked or invalid"),
    _spec("deployment_not_ready", "runtime", 0, "retry", True, True,
          "Agent deployment not ready yet"),
    _spec("gateway_credential_unavailable", "runtime", 0, "admin", False, True,
          "Access key unavailable for the agent"),
    _spec("gateway_credential_expired", "runtime", 401, "admin", False, True,
          "Gateway credential expired and rotation is required"),
    _spec("gateway_credential_unclaimed", "runtime", 409, "admin", False, True,
          "Gateway credential was delivered once but is not retained by this system; rotation is required"),
    _spec("gateway_route_forbidden", "runtime", 403, "admin", False, True,
          "Not allowed to use this agent route"),
    _spec("gateway_unreachable", "runtime", 0, "admin", True, True,
          "Gateway or manager unreachable"),
    _spec("connection_contract_mismatch", "runtime", 0, "retry", True, True,
          "Consumer API response shape mismatch (contract drift)"),
    _spec("gateway_credential_pending", "runtime", 0, "admin", False, True,
          "Gateway credential exists but has not completed verification yet"),
    _spec("gateway_server_error", "runtime", 0, "retry", True, True,
          "Gateway or manager returned a server error (5xx)"),
    _spec("gateway_rejected", "runtime", 0, "admin", False, True,
          "Upstream rejected the request (unclassified, admin should check logs)"),
    _spec("connection_verification_failed", "runtime", 0, "admin", False, True,
          "External connection verification failed before the agent turn"),
]

REGISTRY: dict[str, ErrorSpec] = dict(_RAW)

# 运行时码集合（AgentTurnError 合法值）——单一定义，worker/chat 引用此处
RUNTIME_ERROR_CODES: frozenset[str] = frozenset(
    name for name, spec in REGISTRY.items() if spec.category == "runtime")


def spec(name: str) -> ErrorSpec:
    """查表；未注册码直接 KeyError——注册表外抛码是契约违规，尽早爆。"""
    return REGISTRY[name]


def i18n_key(name: str) -> str:
    """用户可见码的 i18n 键；内部码无键（user_visible=False 时调用方不得渲染文案）。"""
    return f"agent_teams_error_{name}"


def user_visible_codes() -> list[str]:
    return [name for name, s in REGISTRY.items() if s.user_visible]
