# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE.txt file in the repository root for details.
"""编排域业务模型（阶段 2′，设计稿 docs/orchestration-plane-models-design.md）。

不变式（等价性清单 §4/规格同步）：
- WorkflowVersion published 后不可变；ProjectTeamBinding 每项目一条活跃；
- WorkItemExecution 每 issue 一条非终态 + 冻结上下文 + 乐观锁 transition_version；
- 两类人工交互独立；Agent 成员仅存 agwmngr 不可变引用。
"""

import uuid

from django.conf import settings
from django.db import models

from plane.db.models.workspace import Workspace
from plane.db.models.project import Project
from plane.db.models.issue import Issue

from .state_machine import STATUS_CHOICES


def _uuid() -> str:
    return uuid.uuid4().hex


class OrchestrationBaseModel(models.Model):
    id = models.CharField(primary_key=True, max_length=64, default=_uuid)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


# ---------------------------------------------------------------- 团队域


class WorkspaceOrchestrationBinding(OrchestrationBaseModel):
    """工作区 ↔ 执行平台租户绑定（2026-12-04 定案：创建时填写租户ID+应用凭据）。

    - 创建工作区时必填（agwmngr 管理端签发的应用凭据）；历史工作区由
      backfill_workspace_bindings 命令以 env 值物化对齐——运行时**只看绑定，
      无 fallback 分支**，缺绑定显式报错。
    - tenant_id 终身不可改（换租户=孤儿化全部既有引用）；凭据可轮换
      （换钥匙≠换房子，PUT 同租户更新 token 走此豁免）。
    - token 经 license.encryption Fernet 加密落库，API 只写不回显。
    """

    workspace = models.OneToOneField(Workspace, on_delete=models.CASCADE,
                                     related_name="orchestration_binding")
    tenant_id = models.CharField(max_length=64, default="")
    token_encrypted = models.TextField(help_text="应用凭据（Fernet 加密，只写不读）", default="")
    # 应用 id（12-08 凭据自助）：自助签发走 members/applications/{appId} 路径，
    # 需知道应用 id——与 tenant_id/token 一起在创建时填写（application_id 稳定
    # 不敏感，明文存即可，与 token 的 Fernet 加密不同）。
    application_id = models.CharField(max_length=128, default="")
    token_expires_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, related_name="orchestration_bindings")


class DirectCallCredential(OrchestrationBaseModel):
    """网关直调数据凭证（VK）——按 (application, tenant, deployment) 一行，Fernet 加密落库。

    - 领取一次性（consumer API），丢失须管理员轮换——故领取成功先持久化再使用
      （设计 gateway-direct-call-design-v2 §三）
    - expires_at 来自领取响应 credential.expiresAt；到期前 60s 视为不可用
    - binding_id 快照自 connection 情报（管理员重建绑定时旧 VK 失效走 401 重领路径）

    归属键 = (application_id, tenant_id, deployment_id)，与上游一致（2026-12-15）：
    上游一张数据凭证属于「应用 × 部署」且只交付一次，不含工作区。多个工作区
    绑定同一租户与应用时，它们在上游眼里是同一个调用方，必须共用同一把钥匙。
    此前按 (workspace, deployment) 各存各领，先到的工作区领走后其余工作区再领
    必撞 already delivered（12-14 生产实证：review / test 共用应用）。
    workspace 仅记录首次领取方（审计），不参与归属判定，也不随工作区删除而丢钥匙。
    历史工作区未记录 application_id 时，以 workspace:<工作区 id> 隔离保存（迁移 0027），
    防止不同应用被空值误并；补录真实应用 ID 后由读取路径收编到真实应用归属。
    """

    application_id = models.CharField(max_length=128, default="")
    tenant_id = models.CharField(max_length=64, default="")
    deployment_id = models.CharField(max_length=128)
    binding_id = models.CharField(max_length=128, default="")
    credential_id = models.CharField(max_length=128, default="")
    bearer_encrypted = models.TextField(help_text="VK（Fernet 加密，只写不读）", default="")
    expires_at = models.DateTimeField(null=True, blank=True)
    workspace = models.ForeignKey(Workspace, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name="direct_call_credentials")

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["application_id", "tenant_id", "deployment_id"],
            name="uniq_direct_cred_app_tenant_deployment")]


class AgentTeam(OrchestrationBaseModel):
    """工作区级执行团队（↔ 旧 agent_teams；权限矩阵与配额在服务层）。"""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="agent_teams")
    name = models.CharField(max_length=200)
    objective = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="created_agent_teams")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workspace", "name"], name="uniq_agent_team_name_per_workspace"),
        ]


class AgentTeamMember(OrchestrationBaseModel):
    """团队成员：人类=Plane 用户；数字员工=agwmngr 不可变引用（无本地身份表）。"""

    class Kind(models.TextChoices):
        HUMAN = "human", "Human"
        AGENT = "agent", "Agent"

    team = models.ForeignKey(AgentTeam, on_delete=models.CASCADE, related_name="members")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name="agent_team_memberships")
    # agwmngr AgentDefinition 不可变引用（agent 必填；含发布/部署指纹快照）
    agent_definition_id = models.CharField(max_length=200, blank=True, default="")
    agent_release_digest = models.CharField(max_length=128, blank=True, default="")
    role = models.CharField(max_length=100)
    capabilities = models.JSONField(default=list, blank=True)
    sequence = models.PositiveIntegerField(default=1)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["team", "user"], condition=models.Q(kind="human"), name="uniq_team_human_member"),
            models.UniqueConstraint(fields=["team", "agent_definition_id"], condition=models.Q(kind="agent"), name="uniq_team_agent_member"),
        ]
        indexes = [models.Index(fields=["team", "enabled"])]


# ---------------------------------------------------------------- 流程域


class WorkflowDefinition(OrchestrationBaseModel):
    """项目所有的流程编辑态（引擎连接引用走 env，库里仅存引用名）。"""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="workflow_definitions")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    engine_kind = models.CharField(max_length=32, default="airflow")
    engine_connection_ref = models.CharField(max_length=128, blank=True, default="")
    draft = models.JSONField(default=dict)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="created_workflows")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="uniq_workflow_name_per_project"),
        ]


class WorkflowVersion(OrchestrationBaseModel):
    """不可变发布快照（published 后 definition/content_hash 只读，服务层强制）。"""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHING = "publishing", "Publishing"
        PUBLISHED = "published", "Published"
        FAILED = "failed", "Failed"

    workflow = models.ForeignKey(WorkflowDefinition, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    definition = models.JSONField(default=dict)
    content_hash = models.CharField(max_length=128, blank=True, default="")
    engine_deploy_ref = models.JSONField(default=dict, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workflow", "version"], name="uniq_workflow_version"),
        ]


# ---------------------------------------------------------------- 绑定与执行域


class ProjectTeamBinding(OrchestrationBaseModel):
    """项目-团队绑定（先绑团队，后挂发布版本；升级=显式改引用，不自动跟随）。

    成员收敛时序（team-member-scoping-design §3.1）：绑定只定「谁执行」，
    workflow_version 可空 = 已绑团队待配置流程——该态下建卡被 PROJECT_NOT_BOUND
    闸门拒绝（base.py 编排域闸门）、auto_start 不启动。
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        RETIRED = "retired", "Retired"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="team_bindings")
    team = models.ForeignKey(AgentTeam, on_delete=models.PROTECT, related_name="project_bindings")
    # null = 已绑团队、未挂流程（两步绑定中间态）；挂载/切换见 upgrade_binding
    workflow_version = models.ForeignKey(WorkflowVersion, on_delete=models.SET_NULL, null=True, blank=True, related_name="bindings")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        # 库级兜底（↔ idx_project_team_bindings_active）：每项目至多一条活跃
        constraints = [
            models.UniqueConstraint(fields=["project"], condition=models.Q(status="active"), name="uniq_active_binding_per_project"),
        ]


class WorkItemExecution(OrchestrationBaseModel):
    """工作项执行（↔ 旧 task_bindings + 冻结上下文）。

    business_status 仅由 inbox 事件消费推进（转移表见 state_machine.py）；
    transition_version 为乐观锁；frozen_context 启动后不可变。
    """

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="executions")
    binding = models.ForeignKey(ProjectTeamBinding, on_delete=models.PROTECT, related_name="executions")
    engine_run_ref = models.CharField(max_length=200, blank=True, default="")
    business_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="queued")
    # 运行时实际创建的 IssueAssignee id（投影所有权，不是负责人事实源）。
    projected_assignee_ids = models.JSONField(default=list, blank=True)
    frozen_context = models.JSONField(default=dict, blank=True)
    transition_version = models.PositiveIntegerField(default=0)
    last_event_id = models.CharField(max_length=200, blank=True, default="")
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # 库级兜底（↔ idx_task_bindings_nonterminal）：每 issue 至多一条非终态
        constraints = [
            models.UniqueConstraint(
                fields=["issue"],
                condition=~models.Q(business_status__in=["failed", "completed", "cancelled"]),
                name="uniq_nonterminal_execution_per_issue",
            ),
        ]
        indexes = [models.Index(fields=["binding", "business_status"])]


# ---------------------------------------------------------------- 人工交互域


class ExecutionRerun(OrchestrationBaseModel):
    """驳回引发的持久子图重跑操作（数据库与引擎 clear 的恢复锚点）。"""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CLEARING = "clearing", "Clearing"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    execution = models.ForeignKey(WorkItemExecution, on_delete=models.CASCADE, related_name="reruns")
    target_node_key = models.CharField(max_length=200)
    affected_node_keys = models.JSONField(default=list)
    kind = models.CharField(max_length=16, default="redo")
    feedback = models.TextField(blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True, default="")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                     null=True, blank=True, related_name="requested_execution_reruns")
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["execution"], condition=models.Q(status__in=["pending", "clearing"]),
                name="uniq_active_rerun_per_execution"),
        ]


class BusinessApproval(OrchestrationBaseModel):
    """业务审批（§5.3 类型一；与工具权限请求互不代偿）。"""

    class Result(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        EXPIRED = "expired", "Expired"
        CANCELLED = "cancelled", "Cancelled"
        SUPERSEDED = "superseded", "Superseded"

    class Kind(models.TextChoices):
        HUMAN = "human", "Human"
        BRANCH_SELECTION = "branch_selection", "Branch Selection"

    kind = models.CharField(max_length=24, choices=Kind.choices, default=Kind.HUMAN)
    selected_branches = models.JSONField(default=list, blank=True)
    # 方向专属的可选补充：[{branch, reason, attachmentIds}]；公共答复仍用 reason/attachment_ids。
    branch_supplements = models.JSONField(default=list, blank=True)
    # 驳回退回时工作退给了哪一步、要它做什么（key/name/action）；过程流里本人这条话据此说全。
    return_target = models.JSONField(null=True, blank=True)
    execution = models.ForeignKey(WorkItemExecution, on_delete=models.CASCADE, related_name="approvals")
    node_ref = models.CharField(max_length=200)  # 含引擎步骤/尝试，答复绑定当前步骤
    # 空候选人 = 团队 human 成员均可处理；显式候选见 candidates 关联。
    options = models.JSONField(default=list, blank=True)
    # 审批呈现面（handoff 时自发布版本 definition 快照）
    question = models.TextField(blank=True, default="")
    free_text = models.BooleanField(default=False)
    result = models.CharField(max_length=16, choices=Result.choices, default=Result.PENDING)
    reason = models.TextField(blank=True, default="")
    answered_at = models.DateTimeField(null=True, blank=True)
    # 实际作答人（12-08 单一真值：答复不再投影评论，答者身份落到事实源——
    # 消息流决策气泡显成员名/判「我 vs 他人」靠它。assignee 是目标审批人，
    # 未指派时任何人可答，二者不同）
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        related_name="business_approvals_answered", null=True, blank=True)
    # 答复附件挂载（C7，2026-11-15）：作答前随传随挂到审批——刷新不丢，
    # 作答时与请求附件合并；未认领（没挂上评论）的由作答/终态路径回收。
    attachment_ids = models.JSONField(default=list, blank=True)
    # in-turn 求助（11-25 终态设计）：agent 执行期间经 request_human_input
    # 工具发起、turn 仍阻塞中——答复只回投工具结果（ask-mcp 轮询取走），
    # 不触发 waiting_human 恢复与节点重跑（语义见 agent-execution-protocol-endgame §二）
    in_turn = models.BooleanField(default=False)
    candidate_history = models.JSONField(default=list, blank=True)


class BusinessApprovalCandidate(OrchestrationBaseModel):
    """一张审批单的候选人；首个有效作答生效，不为每候选人复制审批单。"""

    approval = models.ForeignKey(BusinessApproval, on_delete=models.CASCADE, related_name="candidates")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="business_approval_candidacies")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["approval", "user"], name="uniq_approval_candidate"),
        ]
        indexes = [models.Index(fields=["user", "approval"])]


class PlatformToolGrant(OrchestrationBaseModel):
    """平台工具票据（11-25 终态设计 §三）：worker 每次节点执行签发一张，
    绑定 execution+node+时效——MCP 工具服务凭票据反查执行（网关 MCP 转发
    不传调用方上下文，代码实证），替代长 URL 手抄（32 位 ID+签名抄错实测）。
    一张票据同时供 request_human_input / read_supplements 等平台工具使用。
    """

    ticket = models.CharField(max_length=16, unique=True)
    execution = models.ForeignKey(WorkItemExecution, on_delete=models.CASCADE, related_name="tool_grants")
    node_key = models.CharField(max_length=200)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["execution", "node_key"], name="uniq_grant_per_node_execution"),
        ]


class AgentPermissionRequest(OrchestrationBaseModel):
    """Agent 工具权限/问答请求（§5.3 类型二；gateway 请求 id 幂等锚）。"""

    execution = models.ForeignKey(WorkItemExecution, on_delete=models.CASCADE, related_name="permission_requests")
    gateway_request_id = models.CharField(max_length=200, unique=True)
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="agent_permission_requests")
    payload_ref = models.JSONField(default=dict, blank=True)
    answer = models.JSONField(default=dict, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)


# ---------------------------------------------------------------- 连接域


class ExternalConnection(OrchestrationBaseModel):
    """外部系统连接（连接管理设计 §2）：工作区级凭据实体。

    config 为 Fernet 加密 JSON，API 永不回明文；删除即凭据置空（软删仅留元数据）。
    被流程 AI 节点按名称引用；运行时工具服务经内部 resolve 回调取凭据。
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        UNREACHABLE = "unreachable", "Unreachable"
        UNTESTED = "untested", "Untested"

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name="external_connections")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                   related_name="created_connections")
    name = models.CharField(max_length=100)
    type = models.CharField(max_length=30)
    config = models.TextField(blank=True, default="")  # Fernet 加密 JSON
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.UNTESTED)
    status_note = models.CharField(max_length=200, blank=True, default="")  # 面向用户的失败原因
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "name"],
                condition=models.Q(deleted_at__isnull=True),
                name="uniq_connection_name_per_workspace_when_not_deleted"),
        ]
        indexes = [models.Index(fields=["workspace", "type"])]
        db_table = "orchestration_connections"


# ---------------------------------------------------------------- 成果域


class WorkItemArtifact(OrchestrationBaseModel):
    """不可变成果事实记录（↔ 旧 artifacts；非可编辑附件）。"""

    execution = models.ForeignKey(WorkItemExecution, on_delete=models.CASCADE, related_name="artifacts")
    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="artifacts")
    content_hash = models.CharField(max_length=128)
    version = models.PositiveIntegerField(default=1)
    storage_ref = models.CharField(max_length=500)
    source_run_ref = models.CharField(max_length=200, blank=True, default="")
    produced_by = models.ForeignKey(AgentTeamMember, on_delete=models.SET_NULL, null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["execution", "content_hash", "version"], name="uniq_artifact_version"),
        ]


# ---------------------------------------------------------------- 会话域（P2 agent chat，2026-11-17）


class AgentConversation(OrchestrationBaseModel):
    """数字员工会话（设计 v2/team-assistant-chat-design.md §3.1）。

    对话主体=具体团队成员（agent 名册成员）；一期私有（成员=发起人）。
    持久化在 Plane 侧（agwmngr 边界禁存聊天）。

    多会话模型（2026-12-13，agent-teams-ui-redesign §7.2）：同一（团队,成员,
    发起人）可有多个活跃会话——三竖栏「员工 → 多个会话」与「新会话」的前提
    （ChatGPT/Claude 同构，随时可开新话题、旧上下文互不污染）。原单会话
    唯一约束（11-17）随之撤销。
    """

    team = models.ForeignKey("AgentTeam", on_delete=models.CASCADE, related_name="conversations")
    agent_member = models.ForeignKey("AgentTeamMember", on_delete=models.CASCADE, related_name="conversations")
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="agent_conversations")
    title = models.CharField(max_length=200, blank=True, default="")
    # 滚动摘要（§3.2：超 8000 字符阈值时更早历史压成摘要；空=未压缩过）
    summary = models.TextField(blank=True, default="")
    summary_through = models.CharField(max_length=64, blank=True, default="",
                                       help_text="摘要覆盖到的最后一条消息 id")
    last_message_at = models.DateTimeField(null=True, blank=True)
    # 已读游标（一期通知=未读会话数，与审批待办同构的前端轮询形态）
    last_read_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["workspace", "created_by", "deleted_at"])]


class AgentMessage(OrchestrationBaseModel):
    """会话消息。审计口径（拍板记录 §6.4）：不可编辑不可删，仅整会话可删。"""

    class Role(models.TextChoices):
        USER = "user", "User"
        AGENT = "agent", "Agent"
        SYSTEM = "system", "System"

    class Kind(models.TextChoices):
        TEXT = "text", "Text"
        TASK = "task", "Task"                  # T1 任务：进度+终产出
        CONFIRM_CARD = "confirm_card", "Confirm Card"  # L1 建卡预览（确认/取消）
        FLOW_CARD = "flow_card", "Flow Card"   # 已触发的建卡引用

    conversation = models.ForeignKey(AgentConversation, on_delete=models.CASCADE, related_name="messages")
    role = models.CharField(max_length=8, choices=Role.choices)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.TEXT)
    # content：{text, task{status,progress,output}, card{issue_id,title,status}, confirm{...}}
    content = models.JSONField(default=dict)
    streaming_offset = models.PositiveIntegerField(default=0, help_text="流式游标：断线重连续传位置")
    attachments = models.JSONField(default=list, help_text="FileAsset id 列表")
    # 客户端幂等键（2026-12-01）：发送方生成 UUID；done 与历史列表回传，
    # 前端据此把乐观条目精确替换为服务端条目（身份对账，替代时间戳启发式）
    client_message_id = models.CharField(
        max_length=64, blank=True, default="", db_index=True,
        help_text="客户端幂等键：跨 done/历史精确对账乐观条目")
    # ── turn 与连接解耦（2026-12-02，Claude/ChatGPT 模式）──
    # 生成在 worker 持久执行，SSE 视图只是实时投递；断线不杀生成。
    finalized = models.BooleanField(
        default=False, db_index=True,
        help_text="终态标记：worker 完成定稿（done/error/stopped 三态之一）")
    stop_requested = models.BooleanField(
        default=False,
        help_text="用户请求停止：worker 在 delta 间隙轮询，收到即收敛 partial")
    source_user_message = models.CharField(
        max_length=64, blank=True, default="",
        help_text="本回复对应的用户消息 id：done 快照回传，供前端换乐观占位")

    class Meta:
        indexes = [models.Index(fields=["conversation", "created_at"])]
        ordering = ["created_at"]


# ---------------------------------------------------------------- 可靠性基础设施


class OrchestrationOutbox(OrchestrationBaseModel):
    """业务记录与待发命令同事务提交（§7；幂等键冲突拒绝）。"""

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        CONFIRMED = "confirmed", "Confirmed"
        FAILED = "failed", "Failed"

    idempotency_key = models.CharField(max_length=200, unique=True)
    command_type = models.CharField(max_length=100)
    payload = models.JSONField(default=dict)
    payload_hash = models.CharField(max_length=128)
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    attempts = models.PositiveIntegerField(default=0)


class OrchestrationInbox(OrchestrationBaseModel):
    """引擎 worker 回写事件入口（external_event_id 幂等去重）。"""

    external_event_id = models.CharField(max_length=250, unique=True)
    event_type = models.CharField(max_length=100)
    payload = models.JSONField(default=dict)
    processed_at = models.DateTimeField(null=True, blank=True)


# ---------------------------------------------------------------- 工作卡状态审计


class IssueStatusChange(OrchestrationBaseModel):
    """工作卡状态变化审计（issue-workflow-status-design §11）。

    只增不改。卡片当前状态的唯一事实源仍是 Issue.state；这里回答「这次变化由哪条
    规则、基于哪个执行/节点/事件产生」，供排查与对账重建使用。状态与流程版本存
    ID 而非外键：状态日后被归档或物理删除，历史记录必须原样保留。
    """

    class Rule(models.TextChoices):
        DEFAULT = "default", "Default projection"
        MAPPED = "mapped", "Node mapping"
        MIGRATION = "migration", "State migration"

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="orchestration_status_changes")
    execution = models.ForeignKey(
        "WorkItemExecution", on_delete=models.CASCADE, null=True, blank=True, related_name="status_changes")
    rule = models.CharField(max_length=16, choices=Rule.choices)
    from_state_id = models.CharField(max_length=64, blank=True, default="")
    to_state_id = models.CharField(max_length=64)
    workflow_version_id = models.CharField(max_length=64, blank=True, default="")
    node_key = models.CharField(max_length=200, blank=True, default="")
    # 控制状态（running/waiting_human/…）或节点状态，说明规则为何命中
    cause = models.CharField(max_length=32, blank=True, default="")
    event_id = models.CharField(max_length=64, blank=True, default="")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["issue", "-created_at"]),
            models.Index(fields=["execution"]),
        ]


# ---------------------------------------------------------------- 执行绑定子卡


class ExecutionIssueLink(OrchestrationBaseModel):
    """执行绑定子卡与「哪次执行的哪个节点」的对应关系（issue-workflow-status-design §8.2）。

    一张子卡管一条分支上的几个步骤（node_key 是起点步骤），状态跟当前步骤。
    链接存续且名下步骤未全部收口期间，
    子卡的状态、父项和所属项目由流程托管；执行终态后链接保留作历史，子卡恢复为普通卡片。
    """

    execution = models.ForeignKey(
        "WorkItemExecution", on_delete=models.CASCADE, related_name="issue_links")
    node_key = models.CharField(max_length=200)
    issue = models.OneToOneField(Issue, on_delete=models.CASCADE, related_name="execution_link")
    # 发起执行的人；真实创建者是团队助手系统账号（见 bot_provisioning）。
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    # 这张子卡管几个步骤（分支上的起点和它往下的步骤）。步骤记录按需创建，
    # 记录数追上它、且都在完成状态，子卡才算完成。
    step_count = models.PositiveIntegerField(default=0)
    # 流程给这张子卡指派的负责人；只清理这些，不接管用户手工指派的人。
    projected_assignee_ids = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["execution", "node_key"], name="uniq_execution_node_child"),
        ]
        indexes = [models.Index(fields=["execution"]), models.Index(fields=["issue"])]

    @property
    def is_managed(self) -> bool:
        """流程仍托管这张子卡：执行未到终态，且它名下的步骤还没全部收口。"""
        from .child_issues import child_steps_active
        from .state_machine import TERMINAL_STATUSES
        if self.execution.business_status in TERMINAL_STATUSES:
            return False
        return child_steps_active(self.execution, self.node_key)


# ---------------------------------------------------------------- 历史桥


class LegacyRuntimeRef(OrchestrationBaseModel):
    """旧系统 ID → 新对象映射（迁移脚本填充，历史查询跳转）。"""

    legacy_type = models.CharField(max_length=64)
    legacy_id = models.CharField(max_length=128)
    target_id = models.CharField(max_length=128)
    note = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["legacy_type", "legacy_id"], name="uniq_legacy_ref"),
        ]


from .node_runtime import NodeRuntimeRecord  # noqa: E402,F401
