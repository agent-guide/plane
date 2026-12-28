# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""编排域路由（挂 /api/workspaces/<slug>/orchestration/**）。"""

from django.urls import path

from .chat_views import (
    ConversationsEndpoint, ConversationDetailEndpoint, ConversationConfirmEndpoint,
    ConversationShareEndpoint,
    ConversationMessagesEndpoint, ConversationStopEndpoint, ConversationStreamEndpoint,
)
from .views import (
    WorkspaceOrchestrationBindingEndpoint,
    ConnectionsEndpoint, ConnectionDetailEndpoint, ConnectionTestEndpoint, ConnectionResolveEndpoint,
    ApprovalsEndpoint, ApprovalAttachmentsEndpoint, DagNodeFailView, DagNodeFinishView, DagNodeStartView, DagNodeView,
    EngineEventEndpoint, ProjectBindingsEndpoint, ProjectExecutionsEndpoint,
    StartExecutionEndpoint, TeamQuotaEndpoint, TeamProjectsEndpoint, TeamActiveTasksEndpoint, TeamMemberWorkloadEndpoint,
    WorkItemNodeRetryEndpoint,
    TeamAgentCatalogEndpoint, ProjectTeamPanelEndpoint, WorkItemRuntimeEndpoint, WorkItemStatusRepairEndpoint,
    WorkItemStatusActionsEndpoint,
    ProjectRuntimeOverviewEndpoint,
    ProjectWorkflowDetailEndpoint, ProjectWorkflowsEndpoint, TeamDetailEndpoint,
    TeamLifecycleEndpoint, TeamMemberDetailEndpoint, TeamMembersEndpoint, TeamShareableIssuesEndpoint,
    TeamsEndpoint, WorkflowPublishEndpoint, WorkflowVersionsEndpoint, ToolCatalogEndpoint,
    ExecutionSupplementsView,
    PlatformAskRegisterView,
    PlatformAttachmentReadView,
    PlatformAskStatusView,
    PlatformSupplementsByTicketView,
    PlatformUploadView,
)

urlpatterns = [
    path("workspaces/<str:slug>/agent-teams/", TeamsEndpoint.as_view(), name="orchestration-teams"),
    path("workspaces/<str:slug>/agent-teams/approvals/", ApprovalsEndpoint.as_view(), name="orchestration-approvals"),
    path("workspaces/<str:slug>/agent-teams/approvals/<str:approval_id>/", ApprovalsEndpoint.as_view(http_method_names=["post", "patch"]), name="orchestration-approval-answer"),
    path("workspaces/<str:slug>/agent-teams/approvals/<str:approval_id>/attachments/", ApprovalAttachmentsEndpoint.as_view(), name="orchestration-approval-attachments"),
    # quota / agent-catalog / conversations 必须排在 <team_id> 通配之前，否则会被当成 team_id
    path("workspaces/<str:slug>/orchestration/binding/", WorkspaceOrchestrationBindingEndpoint.as_view(), name="orchestration-workspace-binding"),
    path("workspaces/<str:slug>/agent-teams/tool-catalog/", ToolCatalogEndpoint.as_view(), name="orchestration-tool-catalog"),
    path("workspaces/<str:slug>/agent-teams/agent-catalog/", TeamAgentCatalogEndpoint.as_view(), name="orchestration-agent-catalog"),
    path("workspaces/<str:slug>/agent-teams/conversations/", ConversationsEndpoint.as_view(), name="orchestration-conversations"),
    path("workspaces/<str:slug>/agent-teams/conversations/<str:conversation_id>/", ConversationDetailEndpoint.as_view(), name="orchestration-conversation-detail"),
    path("workspaces/<str:slug>/agent-teams/conversations/<str:conversation_id>/messages/", ConversationMessagesEndpoint.as_view(), name="orchestration-conversation-messages"),
        path("internal/platform-tools/ask/", PlatformAskRegisterView.as_view(), name="platform-tools-ask-register"),
    path("internal/platform-tools/ask/<str:ticket>/", PlatformAskStatusView.as_view(), name="platform-tools-ask-status"),
    path("internal/platform-tools/supplements/<str:ticket>/", PlatformSupplementsByTicketView.as_view(), name="platform-tools-supplements"),
    path("internal/platform-tools/uploads/", PlatformUploadView.as_view(http_method_names=["post"]), name="platform-tools-uploads"),
    path(
        "internal/platform-tools/attachments/read/",
        PlatformAttachmentReadView.as_view(http_method_names=["post"]),
        name="platform-tools-attachments-read-v2",
    ),
    path("internal/platform-tools/attachments/<str:file_id>/", PlatformAttachmentReadView.as_view(http_method_names=["get"]), name="platform-tools-attachments-read"),
path("workspaces/<str:slug>/agent-teams/conversations/<str:conversation_id>/messages/<str:message_id>/confirm/", ConversationConfirmEndpoint.as_view(), name="orchestration-conversation-confirm"),
    path("workspaces/<str:slug>/agent-teams/conversations/<str:conversation_id>/messages/<str:message_id>/share/", ConversationShareEndpoint.as_view(), name="orchestration-conversation-share"),
    path("workspaces/<str:slug>/agent-teams/conversations/<str:conversation_id>/stream/", ConversationStreamEndpoint.as_view(), name="orchestration-conversation-stream"),
    path("workspaces/<str:slug>/agent-teams/conversations/<str:conversation_id>/messages/<str:message_id>/stop/", ConversationStopEndpoint.as_view(), name="orchestration-conversation-stop"),
    path("workspaces/<str:slug>/agent-teams/quota/", TeamQuotaEndpoint.as_view(), name="orchestration-team-quota"),
    # 连接管理（工作区级外部系统凭据，设计 §4）
    path("workspaces/<str:slug>/connections/", ConnectionsEndpoint.as_view(), name="orchestration-connections"),
    path("workspaces/<str:slug>/connections/<str:conn_id>/", ConnectionDetailEndpoint.as_view(), name="orchestration-connection-detail"),
    path("workspaces/<str:slug>/connections/<str:conn_id>/test/", ConnectionTestEndpoint.as_view(), name="orchestration-connection-test"),
    path("internal/orchestration/connections/resolve/", ConnectionResolveEndpoint.as_view(http_method_names=["post"]), name="orchestration-connection-resolve"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/", TeamDetailEndpoint.as_view(), name="orchestration-team-detail"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/members/", TeamMembersEndpoint.as_view(), name="orchestration-team-members"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/members/<str:member_id>/", TeamMemberDetailEndpoint.as_view(), name="orchestration-team-member-detail"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/projects/", TeamProjectsEndpoint.as_view(), name="orchestration-team-projects"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/active-tasks/", TeamActiveTasksEndpoint.as_view(), name="orchestration-team-active-tasks"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/member-workload/", TeamMemberWorkloadEndpoint.as_view(http_method_names=["get"]), name="orchestration-team-member-workload"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/shareable-issues/", TeamShareableIssuesEndpoint.as_view(), name="orchestration-team-shareable-issues"),
    path("workspaces/<str:slug>/agent-teams/<str:team_id>/<str:action>/", TeamLifecycleEndpoint.as_view(), name="orchestration-team-lifecycle"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/workflows/", ProjectWorkflowsEndpoint.as_view(), name="orchestration-workflows"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/workflows/<str:workflow_id>/", ProjectWorkflowDetailEndpoint.as_view(), name="orchestration-workflow-detail"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/workflows/<str:workflow_id>/versions/", WorkflowVersionsEndpoint.as_view(), name="orchestration-workflow-versions"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/workflows/<str:workflow_id>/versions/<str:version_id>/publish/", WorkflowPublishEndpoint.as_view(), name="orchestration-workflow-publish"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/team-bindings/", ProjectBindingsEndpoint.as_view(), name="orchestration-bindings"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/team-panel/", ProjectTeamPanelEndpoint.as_view(), name="orchestration-team-panel"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/runtime-overview/", ProjectRuntimeOverviewEndpoint.as_view(), name="orchestration-runtime-overview"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/executions/", ProjectExecutionsEndpoint.as_view(), name="orchestration-executions"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/executions/start/", StartExecutionEndpoint.as_view(), name="orchestration-execution-start"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:issue_id>/status-actions/", WorkItemStatusActionsEndpoint.as_view(), name="orchestration-work-item-status-actions"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:issue_id>/runtime/", WorkItemRuntimeEndpoint.as_view(), name="orchestration-work-item-runtime"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:issue_id>/nodes/<str:node_key>/retry/", WorkItemNodeRetryEndpoint.as_view(), name="orchestration-work-item-node-retry"),
    path("workspaces/<str:slug>/projects/<uuid:project_id>/work-items/<uuid:issue_id>/status-repair/", WorkItemStatusRepairEndpoint.as_view(), name="orchestration-work-item-status-repair"),
    path("internal/agent-teams/events/", EngineEventEndpoint.as_view(http_method_names=["post"]), name="orchestration-engine-events"),
]

urlpatterns += [
    path("internal/workflow-runs/<str:run_ref>/nodes/<str:node_key>/", DagNodeView.as_view(http_method_names=["get"]), name="dag-node-view"),
    path("internal/workflow-runs/<str:run_ref>/nodes/<str:node_key>/start/", DagNodeStartView.as_view(http_method_names=["post"]), name="dag-node-start"),
    path("internal/workflow-runs/<str:run_ref>/nodes/<str:node_key>/finish/", DagNodeFinishView.as_view(http_method_names=["post"]), name="dag-node-finish"),
    path("internal/workflow-runs/<str:run_ref>/nodes/<str:node_key>/fail/", DagNodeFailView.as_view(http_method_names=["post"]), name="dag-node-fail"),
    # 执行中补料自取（C8-B）：短期签名鉴权（不用共享 token——不进 prompt）
    path("internal/executions/<str:execution_id>/supplements/", ExecutionSupplementsView.as_view(http_method_names=["get"]), name="execution-supplements"),
]
