/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE.txt file in the repository root for details.
 *
 * Orchestration service（阶段 2′ 前端数据源切换）：调 Plane 自身编排域 API
 * （/api/workspaces/<slug>/orchestration/**），会话认证同源——不再走
 * runtime-token 换票（experts-auth）。方法签名对齐 runtime.service 的
 * 消费面，页面按域逐步切换 import。
 */

const WS = (workspaceSlug: string) => `/api/workspaces/${workspaceSlug}`;
const PJ = (workspaceSlug: string, projectId: string) => `${WS(workspaceSlug)}/projects/${projectId}`;

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
    credentials: "same-origin",
  });
  if (!response.ok) {
    let detail: string = response.statusText;
    let code: string | undefined;
    let userAction: string | undefined;
    let retryable: boolean | undefined;
    let errorId: string | undefined;
    let candidates: Array<{ key: string; name: string }> | undefined;
    let targets: RedoTarget[] | undefined;
    try {
      const body = await response.json();
      detail = body?.error ?? body?.detail ?? detail;
      code = body?.code;
      userAction = body?.userAction;
      retryable = body?.retryable;
      errorId = body?.errorId;
      candidates = body?.candidates;
      targets = body?.targets;
    } catch {
      /* keep statusText */
    }
    // 错误面契约（error-surfacing-design §3.3）：code 作为结构化属性附带，
    // 不再拼进 message 文本——消费者按 code 匹配，禁止正则解析消息字符串。
    throw Object.assign(new Error(detail), {
      status: response.status,
      code,
      userAction,
      retryable,
      errorId,
      candidates,
      targets,
    });
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function csrfHeaders(): Record<string, string> {
  // Django CSRF：cookie/header 同名对（写请求需要）
  const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
  return match ? { "X-CSRFToken": decodeURIComponent(match[1]) } : {};
}

// ---------------------------------------------------------------- 团队域

export interface OrchestrationTeam {
  id: string;
  name: string;
  objective: string;
  status: "draft" | "active" | "archived";
  createdBy?: string | null;
  createdAt: string;
  updatedAt: string;
  // 列表端点 annotate 的信号行计数（详情响应不含）
  memberCount?: number;
  activeTaskCount?: number;
  runningRunCount?: number;
  // 管理动作可见性（详情/列表端点按请求者填充；前端只做展示）
  viewerCanManage?: boolean;
  viewerIsAdmin?: boolean;
  members?: OrchestrationTeamMember[];
}

/** 团队详情页「关联项目」（绑定全量返回，测试环境量级个位数）。 */
export interface OrchestrationTeamProject {
  projectId: string;
  externalProjectId: string;
  projectName: string;
  workflowName: string | null;
  workflowVersion: number | null;
  status: string;
}

/** 团队详情页「进行中工作项」——字段对齐旧 AgentTeamActiveTask 消费面。 */
export interface OrchestrationTeamMemberWorkload {
  memberId: string;
  kind: string; // human | agent
  name: string | null;
  inProgress: number;
  completed: number;
  lastActiveAt: string | null;
}

export interface OrchestrationActiveTask {
  taskBindingId: string;
  issueId: string;
  externalProjectId: string;
  externalItemId: string;
  taskName: string;
  controlStatus: string;
  /** 工作项状态（与工作项列表显示同源）。 */
  stateName?: string | null;
  stateColor?: string | null;
  stateGroup?: string | null;
  projectName: string;
  activeMemberNames: string[];
  updatedAt: string;
}

export interface OrchestrationTeamMember {
  id: string;
  kind: "human" | "agent";
  userId: string | null;
  agentDefinitionId: string;
  // 显示名：人类=Plane 显示名；数字员工=agwmngr 目录读时聚合（不可达为 null）
  displayName: string | null;
  role: string;
  capabilities: string[];
  sequence: number;
  enabled: boolean;
  updatedAt: string;
}

/** 成员简介（12-12 §7.3）：成员基础信息 + 所属团队；数字员工附 agwmngr
 * 聚合（当前状态/工具清单摘要），聚合不可达时 agent 为 undefined。 */
export interface OrchestrationMemberProfile extends OrchestrationTeamMember {
  teams: Array<{ id: string; name: string; status: string }>;
  user?: { email: string; displayName: string | null; joinedAt: string };
  agent?: {
    name: string;
    description: string;
    status: string;
    tools: string[];
    model: string | null;
    runtimeType: string | null;
    version: number | null;
    releases: Array<{ number: number; createdAt: string }>;
    deployment: {
      state: string;
      operationState: string | null;
      appliedReleaseNumber: number | null;
      updatedAt: string;
    } | null;
    createdAt: string | null;
    updatedAt: string | null;
  };
}

/** 加成员候选：租户 agent 目录（draft.name，缺名回退 slug）。 */
export interface OrchestrationAgentCatalogEntry {
  id: string;
  name: string;
  description: string;
}

export async function listAgentCatalog(workspace: string): Promise<OrchestrationAgentCatalogEntry[]> {
  return request(`${WS(workspace)}/agent-teams/agent-catalog/`);
}

export async function listTeams(workspace: string): Promise<OrchestrationTeam[]> {
  return request(`${WS(workspace)}/agent-teams/`);
}

export async function getTeam(workspace: string, teamId: string): Promise<OrchestrationTeam> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/`);
}

export async function createTeam(
  workspace: string,
  data: { name: string; objective?: string }
): Promise<OrchestrationTeam> {
  return request(`${WS(workspace)}/agent-teams/`, {
    method: "POST",
    body: JSON.stringify(data),
    headers: csrfHeaders(),
  });
}

export async function updateTeam(
  workspace: string,
  teamId: string,
  data: { name?: string; objective?: string }
): Promise<OrchestrationTeam> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/`, {
    method: "PATCH",
    body: JSON.stringify(data),
    headers: csrfHeaders(),
  });
}

export async function activateTeam(workspace: string, teamId: string): Promise<OrchestrationTeam> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/activate/`, { method: "POST", headers: csrfHeaders() });
}

export async function archiveTeam(workspace: string, teamId: string): Promise<OrchestrationTeam> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/archive/`, { method: "POST", headers: csrfHeaders() });
}

export interface OrchestrationTeamQuota {
  applies: boolean;
  quota: number;
  owned: number;
  remaining: number | null;
}

/** 配额提示（新建弹层预取，设计 §1.2 钩子②）：管理员 bypass，返回 applies=false。 */
export async function getTeamQuota(workspace: string): Promise<OrchestrationTeamQuota> {
  return request(`${WS(workspace)}/agent-teams/quota/`);
}

export async function listTeamProjects(workspace: string, teamId: string): Promise<OrchestrationTeamProject[]> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/projects/`);
}

export interface ShareableIssue {
  issueId: string;
  taskName: string;
  sequenceId: number;
  projectIdentifier: string;
  externalProjectId: string;
  externalItemId: string;
  stateName: string | null;
  stateColor: string | null;
  stateGroup: string | null;
  projectName: string;
  activeMemberNames: string[];
  controlStatus: string | null;
}

export interface ShareableIssuesPage {
  items: ShareableIssue[];
  nextCursor: string;
  hasMore: boolean;
}

/** 团队可分享卡列表（贴回卡片：全量含终态，?q= 后端检索，keyset 游标分页）。 */
export async function listTeamShareableIssues(
  workspace: string,
  teamId: string,
  q?: string,
  cursor?: string
): Promise<ShareableIssuesPage> {
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (cursor) params.set("cursor", cursor);
  const qs = params.toString() ? `?${params.toString()}` : "";
  return request(`${WS(workspace)}/agent-teams/${teamId}/shareable-issues/${qs}`);
}

export async function listTeamActiveTasks(workspace: string, teamId: string): Promise<OrchestrationActiveTask[]> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/active-tasks/`);
}

// ---------------------------------------------------------------- 成员域

export async function getTeamMemberWorkload(
  workspace: string,
  teamId: string
): Promise<OrchestrationTeamMemberWorkload[]> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/member-workload/`);
}

export async function listMembers(workspace: string, teamId: string): Promise<OrchestrationTeamMember[]> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/members/`);
}

export async function getMemberProfile(
  workspace: string,
  teamId: string,
  memberId: string
): Promise<OrchestrationMemberProfile> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/members/${memberId}/`);
}

export async function addMember(
  workspace: string,
  teamId: string,
  data: {
    kind: "human" | "agent";
    userId?: string;
    agentDefinitionId?: string;
    role: string;
    capabilities?: string[];
    sequence?: number;
  }
): Promise<OrchestrationTeamMember> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/members/`, {
    method: "POST",
    body: JSON.stringify(data),
    headers: csrfHeaders(),
  });
}

export async function updateMember(
  workspace: string,
  teamId: string,
  memberId: string,
  data: { role?: string; capabilities?: string[]; sequence?: number; enabled?: boolean }
): Promise<OrchestrationTeamMember> {
  return request(`${WS(workspace)}/agent-teams/${teamId}/members/${memberId}/`, {
    method: "PATCH",
    body: JSON.stringify(data),
    headers: csrfHeaders(),
  });
}

export async function removeMember(workspace: string, teamId: string, memberId: string): Promise<void> {
  await request(`${WS(workspace)}/agent-teams/${teamId}/members/${memberId}/`, {
    method: "DELETE",
    headers: csrfHeaders(),
  });
}

// ---------------------------------------------------------------- 流程域

export interface OrchestrationWorkflow {
  id: string;
  name: string;
  description: string;
  engineKind: string;
  draft: Record<string, unknown>;
  // 列表端点摘要（with_summary）
  status?: string;
  currentVersion?: number | null;
  versions?: OrchestrationWorkflowVersion[];
  createdAt: string;
  updatedAt: string;
}

export interface OrchestrationWorkflowVersion {
  id: string;
  version: number;
  status: "draft" | "publishing" | "published" | "failed";
  contentHash: string;
  publishedAt: string | null;
}

export async function listWorkflows(workspace: string, projectId: string): Promise<OrchestrationWorkflow[]> {
  return request(`${PJ(workspace, projectId)}/workflows/`);
}

export async function getWorkflow(
  workspace: string,
  projectId: string,
  workflowId: string
): Promise<OrchestrationWorkflow> {
  return request(`${PJ(workspace, projectId)}/workflows/${workflowId}/`);
}

export async function createWorkflow(
  workspace: string,
  projectId: string,
  data: { name: string; description?: string }
): Promise<OrchestrationWorkflow> {
  return request(`${PJ(workspace, projectId)}/workflows/`, {
    method: "POST",
    body: JSON.stringify(data),
    headers: csrfHeaders(),
  });
}

export async function saveDraft(
  workspace: string,
  projectId: string,
  workflowId: string,
  draft: Record<string, unknown>
): Promise<OrchestrationWorkflow> {
  return request(`${PJ(workspace, projectId)}/workflows/${workflowId}/`, {
    method: "PATCH",
    body: JSON.stringify({ draft }),
    headers: csrfHeaders(),
  });
}

/** 元数据编辑（名称/描述）。 */
export async function updateWorkflowInfo(
  workspace: string,
  projectId: string,
  workflowId: string,
  data: { name?: string; description?: string }
): Promise<OrchestrationWorkflow> {
  return request(`${PJ(workspace, projectId)}/workflows/${workflowId}/`, {
    method: "PATCH",
    body: JSON.stringify(data),
    headers: csrfHeaders(),
  });
}

/** 删除流程（仍有活跃绑定引用时后端 409 WORKFLOW_IN_USE）。 */
export async function deleteWorkflow(workspace: string, projectId: string, workflowId: string): Promise<void> {
  await request(`${PJ(workspace, projectId)}/workflows/${workflowId}/`, {
    method: "DELETE",
    headers: csrfHeaders(),
  });
}

export async function saveDraftVersion(
  workspace: string,
  projectId: string,
  workflowId: string
): Promise<OrchestrationWorkflowVersion> {
  return request(`${PJ(workspace, projectId)}/workflows/${workflowId}/versions/`, {
    method: "POST",
    headers: csrfHeaders(),
  });
}

export async function publishVersion(
  workspace: string,
  projectId: string,
  workflowId: string,
  versionId: string
): Promise<OrchestrationWorkflowVersion> {
  return request(`${PJ(workspace, projectId)}/workflows/${workflowId}/versions/${versionId}/publish/`, {
    method: "POST",
    headers: csrfHeaders(),
  });
}

// ---------------------------------------------------------------- 绑定域

export interface OrchestrationBinding {
  id: string;
  projectId: string;
  teamId: string;
  /** 两步绑定（成员收敛 §3.1）：null/undefined = 已绑团队、未挂流程版本 */
  workflowVersionId: string | null;
  status: "active" | "retired";
  updatedAt: string;
}

export async function listBindings(workspace: string, projectId: string): Promise<OrchestrationBinding[]> {
  return request(`${PJ(workspace, projectId)}/team-bindings/`);
}

export async function bindProject(
  workspace: string,
  projectId: string,
  data: { teamId: string; workflowVersionId?: string }
): Promise<OrchestrationBinding> {
  return request(`${PJ(workspace, projectId)}/team-bindings/`, {
    method: "POST",
    body: JSON.stringify(data),
    headers: csrfHeaders(),
  });
}

export async function upgradeBinding(
  workspace: string,
  projectId: string,
  workflowVersionId: string
): Promise<OrchestrationBinding> {
  return request(`${PJ(workspace, projectId)}/team-bindings/`, {
    method: "PATCH",
    body: JSON.stringify({ workflowVersionId }),
    headers: csrfHeaders(),
  });
}

// ---------------------------------------------------------------- 执行与审批

/** 项目卡团队徽章（§12.2）：未绑定为 null。 */
export interface OrchestrationTeamPanel {
  projectId: string;
  teamId: string;
  teamName: string;
  activeAgentCount: number;
  waitingDecisionCount: number;
}

export async function getProjectTeamPanel(
  workspace: string,
  projectId: string
): Promise<OrchestrationTeamPanel | null> {
  // 未绑定为 204 空体 → null
  return (await request<OrchestrationTeamPanel | undefined>(`${PJ(workspace, projectId)}/team-panel/`)) ?? null;
}

export interface OrchestrationExecution {
  id: string;
  issueId: string;
  bindingId: string;
  businessStatus: string;
  activeMembers: Array<{ id: string; name: string; kind: string }>;
  engineRunRef: string;
  version: number;
  completedAt: string | null;
  updatedAt: string;
}

export async function listExecutions(workspace: string, projectId: string): Promise<OrchestrationExecution[]> {
  return request(`${PJ(workspace, projectId)}/executions/`);
}

// ------------------------------------------------- 工作项运行时面板（§12.3）

/** 项目概览运行时区块：绑定 + 计数 + 最近运行动态。 */
export interface OrchestrationRuntimeBinding {
  id: string;
  teamId: string;
  teamName: string;
  workflowName: string | null;
  workflowId: string | null;
  workflowVersion: number | null;
  workflowVersionId: string | null;
  updatedAt: string;
}

export interface OrchestrationRecentRun {
  runId: string;
  taskId: string;
  taskTitle: string;
  status: string;
  startedAt: string;
  finishedAt: string | null;
}

export interface OrchestrationProjectRuntimeOverview {
  binding: OrchestrationRuntimeBinding | null;
  counts: { activeTasks: number; waitingHuman: number; runningAgents: number };
  /** 最近工作项的运行时标记（进行中执行）。 */
  tasks: Array<{ issueId: string; externalItemId: string; controlStatus: string }>;
  recentRuns: OrchestrationRecentRun[];
}

export async function getProjectRuntimeOverview(
  workspace: string,
  projectId: string
): Promise<OrchestrationProjectRuntimeOverview> {
  return request(`${PJ(workspace, projectId)}/runtime-overview/`);
}

export interface OrchestrationRuntimeArtifact {
  id: string;
  /** 所属节点 key（叙事流把产出挂到对应步骤下，#3） */
  nodeKey?: string;
  name: string;
  version: number;
  sizeBytes: number | null;
  contentUrl: string;
  /** 节点输出正文（逻辑引用编排域工件的页内预览内容）。 */
  content?: string;
}

/** 结构化时间线事件——文案归前端 i18n（修复旧链服务端中文硬编码）。 */
export type AgentErrorCode =
  | "rate_limit"
  | "timeout"
  | "empty_reply"
  | "not_deployed"
  | "configuration_error"
  | "agent_error"
  | "branch_unmatched"
  | "engine_unconfigured"
  | "connection_unconfigured"
  | "direct_binding_missing"
  | "direct_binding_unauthorized"
  | "deployment_not_ready"
  | "gateway_credential_unavailable"
  | "gateway_credential_expired"
  | "gateway_credential_unclaimed"
  | "gateway_route_forbidden"
  | "gateway_unreachable"
  | "connection_contract_mismatch"
  | "gateway_rejected"
  | "connection_verification_failed"
  | "gateway_credential_pending"
  | "gateway_server_error";

/** 稳定错误码 → 人话文案 key（会话气泡 + 运行时面板共用，D1 口径）。
 * 码的唯一事实源是后端 plane/errors/registry.py（RUNTIME_ERROR_CODES）；
 * 新增运行时码须同批：注册表 + 此处类型/映射 + 全部语言包 i18n 键
 * （契约测试 test_error_registry.py 机器化把关）。 */
export const AGENT_ERROR_MESSAGE_KEYS: Record<AgentErrorCode, string> = {
  rate_limit: "agent_teams_error_rate_limit",
  timeout: "agent_teams_error_timeout",
  empty_reply: "agent_teams_error_empty_reply",
  not_deployed: "agent_teams_error_not_deployed",
  configuration_error: "agent_teams_error_configuration_error",
  agent_error: "agent_teams_error_agent_error",
  branch_unmatched: "agent_teams_error_branch_unmatched",
  engine_unconfigured: "agent_teams_error_engine_unconfigured",
  connection_unconfigured: "agent_teams_error_connection_unconfigured",
  // 直调网关（设计 gateway-direct-call-design-v2 §六；文案纪律：机制词不上界面）
  direct_binding_missing: "agent_teams_error_direct_binding_missing",
  direct_binding_unauthorized: "agent_teams_error_direct_binding_unauthorized",
  deployment_not_ready: "agent_teams_error_deployment_not_ready",
  gateway_credential_unavailable: "agent_teams_error_gateway_credential_unavailable",
  gateway_credential_expired: "agent_teams_error_gateway_credential_expired",
  gateway_credential_unclaimed: "agent_teams_error_gateway_credential_unclaimed",
  gateway_route_forbidden: "agent_teams_error_gateway_route_forbidden",
  gateway_unreachable: "agent_teams_error_gateway_unreachable",
  connection_contract_mismatch: "agent_teams_error_connection_contract_mismatch",
  gateway_rejected: "agent_teams_error_gateway_rejected",
  connection_verification_failed: "agent_teams_error_connection_verification_failed",
  gateway_credential_pending: "agent_teams_error_gateway_credential_pending",
  gateway_server_error: "agent_teams_error_gateway_server_error",
};

/** rate_limit / agent_error 的 detail 由后端提取成具体人话（如「限额…重置」、
 * 「工具 url_reader 请求失败（8s 超时…）」），可优先展示；其余 code 的 detail
 * 是排障文本，返回空由调用方回退 code 映射文案。会话气泡与运行时面板共用。 */
export function displayErrorDetail(code: AgentErrorCode, detail?: string | null): string {
  if (!detail) return "";
  if (code === "agent_error") {
    // agent_error 的 detail 只有一种人话形态：后端 _extract_node_error 产出的
    // 「工具「名」…」。其余来源（未归类异常的原始文本）是排障串——
    // `module 'x' has no attribute …`、`<urlopen error …>` 这类，不是产品文案。
    return detail.startsWith("工具「") ? detail : "";
  }
  if (code !== "rate_limit") return "";
  // rate_limit 的 detail 是后端从上游信封里剥出的人话；旧数据/漏网时仍是
  // 技术串（URL、NodeRunError、JSON、Python 异常），按特征兜底过滤。
  if (/(https?:\/\/|NodeRunError|Traceback|\{|module '|<urlopen |Errno \d)/.test(detail)) return "";
  return detail;
}

export interface OrchestrationTimelineEvent {
  id: string;
  kind: "execution" | "node" | "approval";
  status: string;
  nodeKey: string | null;
  /** 节点名（definition 快照）——时间线呈现用它，机器 key 不面向用户。 */
  nodeName?: string | null;
  memberName: string | null;
  createdAt: string;
  /** 节点输出正文（叙事流每步结论行；成功节点/非错误节点才有）。 */
  output?: string | null;
  /** 失败节点的稳定错误码；前端按 code 出产品文案，不展示工程日志。 */
  errorCode?: AgentErrorCode | null;
  /** 错误排障详情，仅作为次要技术信息展示。 */
  errorDetail?: string | null;
  /** 工作过程留痕（11-24）：agent turn 内工具调用/生成段起止与耗时；空=无留痕。 */
  trace?: OrchestrationTraceEntry[] | null;
  /** 当前轮序号（12-07 消息流）：attempt=总运行序号，含失败重试。 */
  attempt?: number;
  /** 有序轮次（12-07 消息流）：主行 + attempts 重建，每轮独立 trace/output
   * 与 reason/trigger，供消息流逐轮铺气泡。单轮节点=长度 1。 */
  rounds?: OrchestrationRound[];
  /** 审批事件是否 in-turn 求助（request_human_input，§4.2/§4.3 两类区分）。 */
  inTurn?: boolean;
  /** agent 发起求助的审批（AI/条件节点上创建，§4.2）——展示层判
   * 「答复了 XX」vs「已确认/已驳回」用它（审批创建未标 in_turn）。 */
  agentAsk?: boolean;
  /** 实际作答人 id/显示名（12-08 answered_by：决策气泡显成员名、判「我 vs 他人」）。 */
  answeredById?: string | null;
  answeredByName?: string | null;
  /** 审批事件：这个人在确认单上选的下一步（分支名称）。 */
  chosenBranches?: string[] | null;
  /** 按方向分组的补充说明与附件；不与公共说明拼成普通文本。 */
  branchSupplements?: BranchSupplement[];
  /** 审批事件：这个人在画布自定义表态选项里点到的哪一项。 */
  chosenOption?: { value: string; label: string } | null;
  /** 驳回退回：工作退给了哪一步（key/name）、要它做什么（redo / redispatch）。 */
  returnTarget?: { key: string; name: string; action: "redo" | "redispatch" } | null;
  /** 流程定义里的先后：进度导航按它排（重跑过的步骤不该跳到最前）。 */
  nodeOrder?: number | null;
  /** 节点类型（definition 快照：ai / human_approval / condition…）。
   * 消息流只对 ai 节点铺 agent 气泡；人工节点由审批卡+决策承载。 */
  nodeType?: string | null;
  /** 已作答答复附件（12-08 单一真值：不再投影成评论，随审批事件出）。 */
  attachments?: Array<{ id: string; name: string }>;
}

/** 一轮节点执行（12-07 消息流）：agent turn 的一次运行，含本轮完整过程留痕。 */
export interface OrchestrationRound {
  attempt: number;
  /** 本轮因何开始：initial | ask_answer | redo_reject | failure_retry | manual_retry。 */
  reason: string;
  /** 触发本轮的内容（答复原文/驳回意见），initial 为 null。 */
  trigger: string | null;
  status: string;
  output: string;
  trace: OrchestrationTraceEntry[];
  /** 本轮开始时刻（12-08 因果排序：写侧落库，非 trace 推导）；缺省退 finishedAt。 */
  startedAt?: string | null;
  /** 本轮结束时刻（历史轮有；当前轮进行中为 null）。 */
  finishedAt: string | null;
  /** 本轮失败错误码；手动重试前的历史轮也保留。 */
  errorCode?: AgentErrorCode | null;
  /** 本轮失败详情；由后端按错误面契约提供。 */
  errorDetail?: string | null;
  /** 执行者显示名（§11.2 I 名字冻结：历史回放用当时名）。 */
  memberName?: string | null;
  /** 负责决定下一步的步骤：这一轮第一次判断选中的分支（分派成功才有）。 */
  chosenBranches?: string[] | null;
  /** 同一轮里被要求重新判断后，每次重新判断选中的分支，按先后。 */
  redecidedBranches?: string[][];
  artifacts?: Array<{
    file_id: string;
    name: string;
    size?: number | null;
    url: string;
    complete?: boolean;
    attempt?: number;
    created_at?: string | null;
  }>;
}

/** 一次执行（12-08 执行历史：取消→重跑产生多条执行，每条一段时间线）。 */
export interface OrchestrationExecutionSegment {
  id: string;
  /** 1 起的执行序号（时间升序），用于「第 N 次执行」分段标记。 */
  index: number;
  businessStatus: string;
  startedAt: string;
  completedAt: string | null;
  timeline: OrchestrationTimelineEvent[];
}

/** 工作过程留痕条目：t=epoch ms；k=tool|gen；s=start|touch|end；ms=该段
 * 耗时（end 带或 null）；text=gen 段文字（start 就地更新/touch 合并）；
 * out=工具 end 帧的结果摘录。 */
export interface OrchestrationTraceEntry {
  t: number;
  k: "tool" | "gen" | "think";
  s: "start" | "touch" | "end";
  name?: string;
  ms?: number | null;
  text?: string;
  out?: string;
  input?: string;
  status?: string;
  /** 工具段未成功时的原因（执行器给的错误原文摘录，≤500 字符）。
   * 仅 status=failed 且取得到错误时存在；历史记录可能没有。 */
  error?: string;
}

export interface OrchestrationWorkItemRuntime {
  executionId: string;
  businessStatus: string;
  issueState?: { name: string; color: string; group: string } | null;
  teamId: string;
  teamName: string;
  activeMembers: Array<{ id: string; name: string; kind: string }>;
  workflowStep: string | null;
  activeSteps: Array<{
    key: string;
    name: string;
    status: string;
    startedAt: string | null;
    queueSeconds?: number | null;
    queueWarning?: boolean;
  }>;
  durationSeconds: number | null;
  engineRunRef: string;
  retryable: boolean;
  artifacts: OrchestrationRuntimeArtifact[];
  pendingApprovals: OrchestrationApproval[];
  canManageApprovals?: boolean;
  /** 全历史执行段（12-08 执行历史：多条执行按时间升序；末段=当前执行）。 */
  executions: OrchestrationExecutionSegment[];
  /** 叙事流「排队中」的未来步骤名（剪枝感知，#3） */
  upcomingSteps?: string[];
}

/** 工作项运行时面板数据；未绑定（无执行记录）返回 null。 */
export async function getWorkItemRuntime(
  workspace: string,
  projectId: string,
  issueId: string
): Promise<OrchestrationWorkItemRuntime | null> {
  return (
    (await request<OrchestrationWorkItemRuntime | undefined>(
      `${PJ(workspace, projectId)}/work-items/${issueId}/runtime/`
    )) ?? null
  );
}

export type OrchestrationIssueStatusAction = {
  id: string;
  kind: "start_execution" | "approval" | "handoff";
  label: string;
  targetNodeKey?: string;
  /** 节点名称，供界面说明「将启动哪一步」；界面不解析 label。 */
  stepName?: string;
  targetStateId?: string | null;
  agentDefinitionId?: string;
  agentName?: string;
  /** 启动会沿用上次失败执行已完成的步骤（断点续跑）。 */
  resumesIncompleteRun?: boolean;
  /** 只有项目管理员可以启动这个动作。 */
  requiresAdmin?: boolean;
  approvalId?: string;
};

export async function getWorkItemStatusActions(workspace: string, projectId: string, issueId: string) {
  return request<{
    actions: OrchestrationIssueStatusAction[];
    executionId: string | null;
    /** 流程托管的子卡：它那一步的待确认，可在子卡上直接答复。 */
    pendingApproval?: (OrchestrationApproval & { canAnswer: boolean }) | null;
  }>(`${PJ(workspace, projectId)}/work-items/${issueId}/status-actions/`);
}

export async function executeWorkItemStatusAction(
  workspace: string,
  projectId: string,
  issueId: string,
  actionId: string,
  /** 幂等键：同一次确认重复提交只启动一次。 */
  requestKey: string,
  /** 预期版本：用户确认时卡片所在的状态；卡片已被别人移动则拒绝。 */
  expectedVersion?: string,
  /** 跳过前面步骤的原因：记在每个被跳过的步骤上。 */
  reason?: string
) {
  return request<{ executionId: string }>(`${PJ(workspace, projectId)}/work-items/${issueId}/status-actions/`, {
    method: "POST",
    headers: csrfHeaders(),
    body: JSON.stringify({ actionId, requestKey, expectedVersion, reason }),
  });
}

/** 状态修复（项目管理员）：按冻结流程和节点事实重算卡片状态。 */
export async function repairWorkItemStatus(
  workspace: string,
  projectId: string,
  issueId: string,
  expectedStateId?: string
) {
  return request<{ stateId: string; changed: boolean }>(
    `${PJ(workspace, projectId)}/work-items/${issueId}/status-repair/`,
    { method: "POST", headers: csrfHeaders(), body: JSON.stringify({ expectedStateId }) }
  );
}

/** 收件箱确认人取消当前执行：权限与该确认单的作答身份一致。 */
export async function cancelApprovalExecution(workspace: string, approvalId: string): Promise<void> {
  await request(`${WS(workspace)}/agent-teams/approvals/${approvalId}/`, {
    method: "POST",
    headers: csrfHeaders(),
    body: JSON.stringify({ cancelExecution: true }),
  });
}

/** 取消当前执行（非终态；终态 409）。 */
export async function cancelWorkItemExecution(workspace: string, projectId: string, issueId: string): Promise<void> {
  await request(`${PJ(workspace, projectId)}/work-items/${issueId}/runtime/`, {
    method: "POST",
    headers: csrfHeaders(),
  });
}

export async function startExecution(
  workspace: string,
  projectId: string,
  issueId: string,
  /** 重试模式（12-02 断点续跑定案）：resume=从失败处继续（默认，沿用已完成步骤）；
   * restart=从头执行全部步骤。缺省由后端按 resume 处理。 */
  mode: "resume" | "restart" = "resume"
): Promise<OrchestrationExecution> {
  return request(`${PJ(workspace, projectId)}/executions/start/`, {
    method: "POST",
    body: JSON.stringify({ issueId, mode }),
    headers: csrfHeaders(),
  });
}

/** 在当前执行里重试失败节点；与整卡 startExecution 是两条独立动作。 */
export async function retryFailedNode(
  workspace: string,
  projectId: string,
  issueId: string,
  nodeKey: string
): Promise<OrchestrationExecution> {
  return request(`${PJ(workspace, projectId)}/work-items/${issueId}/nodes/${encodeURIComponent(nodeKey)}/retry/`, {
    method: "POST",
    headers: csrfHeaders(),
  });
}

/** 审批选项（definition 快照）：label 展示 / value 机器值 / terminal 终止分支。 */
export interface ToolCatalogEntry {
  tool_name: string;
  description: string;
  requires_connection?: boolean;
  connection_type?: string;
  params?: Array<{ name: string; required?: boolean; description?: string }>;
}

export async function listToolCatalog(workspace: string): Promise<ToolCatalogEntry[]> {
  return request(`${WS(workspace)}/agent-teams/tool-catalog/`);
}

export interface OrchestrationApprovalOption {
  label: string;
  value: string;
  terminal?: boolean;
}

export type ApprovalDecision = "approved" | "rejected";

export type BranchSupplement = {
  branch: string;
  reason: string;
  attachmentIds: string[];
  /** 已挂载附件的展示信息，供确认单刷新后恢复摘要。 */
  attachments?: { id: string; name: string }[];
};

/** 一次作答：决定固定，其余按确认单的形态带上的内容。 */
export interface ApprovalAnswer {
  decision: ApprovalDecision;
  reason?: string;
  attachmentIds?: string[];
  /** 驳回时退回哪一步：上游可退回的步骤之一，不传由服务端退给最近的一步。 */
  targetNodeRef?: string;
  /** 驳回时要对方做什么：重做这一步（默认），或工作结果保留、重新判断下一步。 */
  redoAction?: RedoAction;
  /** 所选下一步（由审批人选下一步、系统判断失败后兜底）。 */
  selectedBranches?: string[];
  /** 当前仍选中的方向所对应的选填说明与附件。 */
  branchSupplements?: BranchSupplement[];
  /** 兜底选路单上要求系统重新判断。 */
  retryRouting?: boolean;
  /** 画布自定义表态选项里点到的那一项。 */
  optionValue?: string;
  /** 点了哪个选项按钮（数字员工求助的选项没有取值，按选项文字作答）。 */
  optionLabel?: string;
}

export type RedoAction = "redo_content" | "redispatch";

/** 驳回时可以退回的上游步骤，由近到远。 */
export type RedoTarget = {
  key: string;
  name: string;
  nodeType?: string;
  /** 离被驳回节点的步数。 */
  distance: number;
  /** 这一步负责决定下一步时才能重派。 */
  canRedispatch: boolean;
  /** 选它之后要重做的步骤数。 */
  rerunCount: number;
  /** 这一步是谁做的：数字员工的显示名、工具，或人工步骤的审批人。 */
  ownerName?: string | null;
};

export interface ApprovalReturnNote {
  /** return=工作被退回到这一步；upstream=上游被退回，这一步要在它完成后重新确认。 */
  kind: "return" | "upstream";
  action: "redo" | "redispatch";
  by: string;
  fromName: string;
  targetName?: string;
  reason: string;
  at: string;
}

export interface OrchestrationApproval {
  id: string;
  executionId: string;
  nodeRef: string;
  /** 这张确认单属于哪一步（步骤名）。 */
  nodeName?: string | null;
  kind?: "human" | "branch_selection";
  selectionMode?: "single" | "multiple";
  /** 兜底选路单所挂的分派节点由审批人选：从不调模型，没有「让系统重新判断」。 */
  humanDecided?: boolean;
  /** 人工确认节点配置了分支走向：处理人通过前必须选一项。 */
  nextSteps?: { options: OrchestrationApprovalOption[]; selectionMode: "single" | "multiple" } | null;
  branchSupplements?: BranchSupplement[];
  question: string;
  options: OrchestrationApprovalOption[];
  freeText: boolean;
  /** 人工确认节点勾选了「通过前需要确认人补充内容」。 */
  contentRequired?: boolean;
  result: "pending" | "approved" | "rejected" | "expired" | "cancelled" | "superseded";
  candidates?: Array<{ id: string; name: string }>;
  canAnswer?: boolean;
  candidateHistory?: Array<{ at: string; by: string; previous: string[]; current: string[] }>;
  answeredBy?: { id: string; name: string } | null;
  reason: string;
  answeredAt: string | null;
  createdAt: string;
  /** 已挂载答复附件（C7）：刷新后面板按此恢复附件列表。 */
  attachments?: { id: string; name: string }[];
  /** 当前确认单直接上游答复的附件：在确认依据处直接下载，不暴露 file_id。 */
  contextAttachments?: { id: string; name: string }[];
  /** 人工审批节点（通过/驳回）：默认形态驳回=把工作退回上游某一步，可附理由/附件。 */
  humanNode?: boolean;
  /** 这张确认单为什么重新出现：工作被退回到这一步，或上游被退回、这一步要在它完成后重新确认。 */
  returnNote?: ApprovalReturnNote | null;
  /** 画布自定义选项的人工节点：驳回维持「终止」语义。 */
  customOptions?: boolean;
  // 消费面上下文（卡片列表/详情头）
  teamId: string;
  teamName: string;
  projectId: string;
  issueId: string;
  taskTitle: string;
  /** 审批依据：执行已产出工件（引用式上下文；点开预览弹层看全文）。 */
  contextArtifacts?: OrchestrationRuntimeArtifact[];
}

export async function listMyApprovals(workspace: string): Promise<OrchestrationApproval[]> {
  return request(`${WS(workspace)}/agent-teams/approvals/`);
}

export async function updateApprovalCandidates(
  workspace: string,
  approvalId: string,
  candidateUserIds: string[]
): Promise<OrchestrationApproval> {
  return request(`${WS(workspace)}/agent-teams/approvals/${approvalId}/`, {
    method: "PATCH",
    body: JSON.stringify({ candidateUserIds }),
    headers: csrfHeaders(),
  });
}

export type TAnswerAttachmentResult = {
  id: string;
  name: string;
  status: "ok" | "not_uploaded" | "read_failed" | "parse_failed" | "scan_or_empty";
};

/** 审批附件挂载：上传完成不等于可作答，挂载成功才允许附件进入 done。 */
export async function registerApprovalAttachment(
  workspace: string,
  approvalId: string,
  assetId: string,
  branch?: string
): Promise<void> {
  await request(`${WS(workspace)}/agent-teams/approvals/${approvalId}/attachments/`, {
    method: "POST",
    body: JSON.stringify({ asset_id: assetId, branch }),
    headers: csrfHeaders(),
  });
}

export async function unregisterApprovalAttachment(
  workspace: string,
  approvalId: string,
  assetId: string,
  branch?: string
): Promise<boolean> {
  try {
    const branchQuery = branch ? `&branch=${encodeURIComponent(branch)}` : "";
    const result = await request<{ deleteAllowed?: boolean }>(
      `${WS(workspace)}/agent-teams/approvals/${approvalId}/attachments/?asset_id=${assetId}${branchQuery}`,
      {
        method: "DELETE",
        headers: csrfHeaders(),
      }
    );
    return result.deleteAllowed === true;
  } catch {
    // 登记结果未知时保留底层文件，宁可稍后回收，也不能误删仍在引用的附件。
    return false;
  }
}

export async function saveApprovalBranchSupplement(
  workspace: string,
  approvalId: string,
  branch: string,
  reason: string
): Promise<void> {
  await request(`${WS(workspace)}/agent-teams/approvals/${approvalId}/attachments/`, {
    method: "PATCH",
    body: JSON.stringify({ branch, reason }),
    headers: csrfHeaders(),
  });
}

/** 上游没有可退回的步骤：驳回即终止。 */
export type RedoPreviewUnavailable = { noTarget: true; terminal: "cancelled" };

/** 退给某一步之后会发生什么。 */
export type RedoPreviewScope = {
  target: { key: string; name: string };
  /** 全部可退回的上游步骤，由近到远。 */
  targets?: RedoTarget[];
  affectedSteps: Array<{ key: string; name: string; nodeType?: string }>;
  preservedSteps: Array<{ key: string; name: string; nodeType?: string }>;
};

export type RedoPreview = RedoPreviewUnavailable | RedoPreviewScope;

export type DispatchPreviewResult = {
  mode: "single" | "multiple";
  branches: Array<{ label: string; description: string; target: string }>;
  legalOutput: { allowedLabels: string[]; emptyAllowed: boolean; cardinality: "exactly_one" | "one_or_more" };
  task: { title: string; description: string };
  files: Array<{ file_id?: string; name?: string; size?: number }>;
  missing: string[];
  prompt: string;
  usesRealExecution: boolean;
};

export async function previewWorkflowDispatch(
  workspace: string,
  projectId: string,
  workflowId: string,
  input: { nodeId: string; sample?: string; executionId?: string }
): Promise<DispatchPreviewResult> {
  return request(`${WS(workspace)}/projects/${projectId}/workflows/${workflowId}/`, {
    method: "POST",
    body: JSON.stringify(input),
    headers: csrfHeaders(),
  });
}

/** 驳回预览（只读，不改任何状态）：退给谁、要对方做什么之后会发生什么。 */
export async function previewApprovalRedo(
  workspace: string,
  approvalId: string,
  options: { reason?: string; targetNodeRef?: string; redoAction?: RedoAction } = {}
): Promise<RedoPreview> {
  return request(`${WS(workspace)}/agent-teams/approvals/${approvalId}/`, {
    method: "POST",
    body: JSON.stringify({ decision: "rejected", previewRedo: true, ...options }),
    headers: csrfHeaders(),
  });
}

export async function answerApproval(
  workspace: string,
  approvalId: string,
  answer: ApprovalAnswer
): Promise<{ id: string; result: string; attachmentResults?: TAnswerAttachmentResult[]; rerunCount?: number }> {
  const {
    decision,
    reason,
    attachmentIds,
    targetNodeRef,
    redoAction,
    selectedBranches,
    branchSupplements,
    retryRouting,
    optionValue,
    optionLabel,
  } = answer;
  return request(`${WS(workspace)}/agent-teams/approvals/${approvalId}/`, {
    method: "POST",
    body: JSON.stringify({
      decision,
      reason,
      attachment_ids: attachmentIds,
      targetNodeRef,
      redoAction,
      selectedBranches,
      branchSupplements,
      retryRouting,
      optionValue,
      optionLabel,
    }),
    headers: csrfHeaders(),
  });
}

/** 单例便捷封装（workspaceSlug 由调用方从路由 params 传入）。 */
export const orchestrationService = {
  listTeams,
  getTeam,
  createTeam,
  updateTeam,
  activateTeam,
  archiveTeam,
  getTeamQuota,
  listTeamProjects,
  listTeamActiveTasks,
  getTeamMemberWorkload,
  listMembers,
  getMemberProfile,
  listAgentCatalog,
  addMember,
  updateMember,
  removeMember,
  listWorkflows,
  getWorkflow,
  createWorkflow,
  saveDraft,
  updateWorkflowInfo,
  deleteWorkflow,
  saveDraftVersion,
  publishVersion,
  listBindings,
  bindProject,
  upgradeBinding,
  listExecutions,
  startExecution,
  retryFailedNode,
  getProjectTeamPanel,
  getProjectRuntimeOverview,
  getWorkItemRuntime,
  getWorkItemStatusActions,
  executeWorkItemStatusAction,
  repairWorkItemStatus,
  cancelWorkItemExecution,
  cancelApprovalExecution,
  listMyApprovals,
  previewWorkflowDispatch,
  previewApprovalRedo,
  answerApproval,
  updateApprovalCandidates,
  listToolCatalog,
  registerApprovalAttachment,
  unregisterApprovalAttachment,
};
