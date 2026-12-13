/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 数字员工会话服务（P2 agent chat，设计 v2/team-assistant-chat-design.md）。
 * 走编排域同源 API；发消息返回 SSE 流（fetch streaming 手工解析——POST
 * 即流式响应，与编排域其余 service 的 request 形态同源）。
 */

export interface AgentConversation {
  id: string;
  teamId: string;
  teamName: string;
  /** 名册成员 id（团队内）；同一员工在多个团队 = 多个成员 id */
  agentMemberId: string;
  /** agent 定义 id：同一员工跨团队实例的归并键（通讯录按「人」聚合） */
  agentDefinitionId: string;
  agentName: string;
  agentRole: string;
  /** 会话标题：首条用户消息的截断；空 = 尚无用户消息（界面显示「新会话」） */
  title: string;
  /** 尚无消息的新会话 lastMessageAt 为空——排序回退用它 */
  createdAt: string;
  summaryCompacted: boolean;
  lastMessageAt: string | null;
  lastMessagePreview: string;
  /** 最后一条消息的错误结构（预览与会话页共用 displayErrorDetail 渲染） */
  lastMessageError?: { code: string; detail?: string } | null;
  unread: boolean;
  member?: { kind: string; role: string; displayName: string; enabled: boolean };
}

export type AgentMessageKind = "text" | "task" | "confirm_card" | "flow_card";

/** 确认卡可选的项目与流程（后端在卡创建时注入，前端渲染联动下拉） */
export interface ConversationConfirmOptions {
  projects: Array<{
    id: string;
    name: string;
    /** 绑定的默认流程版本 id */
    boundWorkflowVersionId?: string;
    boundWorkflowName?: string;
  }>;
  workflows: Record<string, Array<{ id: string; name: string; version: number }>>;
}

export interface AgentMessage {
  id: string;
  role: "user" | "agent" | "system";
  kind: AgentMessageKind;
  content: {
    text?: string;
    error?: { code: string; detail?: string; checkpoint?: boolean; options?: string[] };
    checkpoint?: boolean;
    interrupted?: boolean;
    /** 分享回执（Slack forwarded-to 模式）：本条消息分享到了哪些卡 */
    sharedTo?: { issueId: string; projectId: string; title: string; at: string }[];
    confirm?: {
      title: string;
      description: string;
      workflowHint?: string;
      projectHint?: string;
      state?: string;
      issueId?: string;
      /** 可选项目与流程全集（11-23 确认卡升级：预设+用户可改） */
      options?: ConversationConfirmOptions;
    };
    card?: { issueId: string; projectId?: string; title: string; status: string };
  };
  attachments: { id: string; name: string; downloadUrl: string }[];
  streamingOffset: number;
  createdAt: string;
  /** 客户端幂等键（2026-12-01）：乐观条目携带，服务端落库回传——身份对账 */
  clientMessageId?: string;
}

export type ChatStreamEvent =
  | { type: "delta"; text: string; messageId: string }
  | { type: "stage"; phase: "tool" | "plan"; label: string; out?: string }
  | {
      type: "done";
      messageId: string;
      userMessageId?: string;
      kind: AgentMessageKind;
      content: AgentMessage["content"];
      stopReason?: string;
    }
  | { type: "error"; code: string; detail?: string; checkpoint?: boolean; options?: string[] };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) {
    let code = "";
    try {
      code = (await response.json())?.code ?? "";
    } catch {
      /* ignore parse errors */
    }
    throw new Error(`${response.status}${code ? ` ${code}` : ""}`);
  }
  return response.json();
}

/** 会话列表：最近活跃在前（尚无消息的新会话排最前），上限 100 条。 */
export async function listConversations(workspaceSlug: string): Promise<AgentConversation[]> {
  return request(`/api/workspaces/${workspaceSlug}/agent-teams/conversations/`);
}

/** 新建会话（多会话模型）：每次调用新建一条；标题由首条用户消息推导。 */
export async function createConversation(
  workspaceSlug: string,
  teamId: string,
  agentMemberId: string
): Promise<AgentConversation> {
  return request(`/api/workspaces/${workspaceSlug}/agent-teams/conversations/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ teamId, agentMemberId }),
  });
}

export async function markConversationRead(workspaceSlug: string, conversationId: string): Promise<void> {
  await request(`/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ markRead: true }),
  });
}

export async function deleteConversation(workspaceSlug: string, conversationId: string): Promise<void> {
  await request(`/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/`, {
    method: "DELETE",
  });
}

export async function listMessages(
  workspaceSlug: string,
  conversationId: string,
  before?: string
): Promise<AgentMessage[]> {
  const q = before ? `?before=${encodeURIComponent(before)}` : "";
  return request(`/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/messages/${q}`);
}

export async function confirmCard(
  workspaceSlug: string,
  conversationId: string,
  messageId: string,
  action: "confirm" | "cancel",
  projectId: string,
  workflowVersionId: string = ""
): Promise<{ state: string; issueId?: string; confirmedCard?: AgentMessage; flowCard?: AgentMessage }> {
  return request<{ state: string; issueId?: string; confirmedCard?: AgentMessage; flowCard?: AgentMessage }>(
    `/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/messages/${messageId}/confirm/`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, projectId, workflowVersionId }),
    }
  ).catch(async (err) => {
    // 透传错误码（409 三种：已决/多项目/未绑定），供前端出准确文案
    if (err instanceof Error) {
      try {
        const resp = await (err as unknown as { response?: Response }).response?.json?.();
        if (resp?.code) throw new Error(`${err.message} ${resp.code}`);
      } catch {
        /* 保持原样 */
      }
    }
    throw err;
  });
}

/**
 * SSE 帧解析（视图流共用）：event:/data: 两行成帧；流结束冲刷无终止空行的
 * 最后一帧；兼容 CRLF；`: ping` 心跳行忽略。
 *
 * 解析器为每次 consume 新建（闭包持 buffer），无跨连接残留。
 */
function createSseParser(onEvent: (event: ChatStreamEvent) => void) {
  let buffer = "";
  const handleFrame = (frame: string) => {
    let type = "";
    let data = "";
    for (const rawLine of frame.split("\n")) {
      const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
      if (line.startsWith("event: ")) type = line.slice(7).trim();
      else if (line.startsWith("data: ")) data += line.slice(6);
    }
    if (!type || !data || type === "ping") return;
    try {
      const obj = JSON.parse(data);
      if (type === "delta") onEvent({ type: "delta", text: obj.text ?? "", messageId: obj.messageId });
      else if (type === "stage")
        onEvent({ type: "stage", phase: obj.phase ?? "tool", label: obj.label ?? "", out: obj.out });
      else if (type === "done")
        onEvent({
          type: "done",
          messageId: obj.messageId,
          userMessageId: obj.userMessageId,
          kind: obj.kind,
          content: obj.content ?? {},
          stopReason: obj.stopReason,
        });
      else if (type === "error")
        onEvent({
          type: "error",
          code: obj.code ?? "agent_error",
          detail: obj.detail,
          checkpoint: obj.checkpoint,
          options: obj.options,
        });
    } catch {
      /* 忽略残帧 */
    }
  };
  return (chunk: string, flush = false) => {
    buffer += chunk;
    let sep: number;
    while ((sep = buffer.search(/\r?\n\r?\n/)) >= 0) {
      const sepLen = buffer.slice(sep).match(/^\r?\n\r?\n/)?.[0].length ?? 2;
      handleFrame(buffer.slice(0, sep));
      buffer = buffer.slice(sep + sepLen);
    }
    if (flush && buffer.trim()) handleFrame(buffer);
  };
}

/**
 * 发消息并跟随回复（2026-12-02 连接解耦，Claude/ChatGPT 模式）：
 * 1) POST 落库即返回 ack（userMessageId + replyId）——turn 由服务端 worker
 *    持久执行，与本次连接无关；
 * 2) 订阅 stream 视图端点消费实时增量（from 游标）；
 * 3) 视图断开 ≠ 生成停止：自动退避重连（1s/3s）从已收长度接续；服务端
 *    finalized 即可回放——重连拿到的要么是继续的增量、要么是终态 done。
 * AbortSignal 只停止「跟随」，不停止生成（停止走 stopMessage）。
 */
export async function sendMessage(
  workspaceSlug: string,
  conversationId: string,
  text: string,
  attachmentIds: string[],
  onEvent: (event: ChatStreamEvent) => void,
  signal?: AbortSignal,
  webSearch = false,
  clientMessageId = "",
  onReplyId?: (replyId: string) => void
): Promise<void> {
  const post = await fetch(`/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/messages/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      text,
      attachment_ids: attachmentIds,
      web_search: webSearch,
      client_message_id: clientMessageId,
    }),
    signal,
  });
  if (!post.ok) throw new Error(`${post.status}`);
  const ack = (await post.json()) as { userMessageId: string; messageId: string };
  onReplyId?.(ack.messageId);

  let received = 0; // 已收正文字符数（重连 from 游标）
  const consume = async (): Promise<"done" | "dropped"> => {
    const view = await fetch(
      `/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/stream/?message=${ack.messageId}&from=${received}`,
      { signal }
    );
    if (!view.ok || !view.body) throw new Error(`${view.status}`);
    let settled = false;
    const parse = createSseParser((ev) => {
      if (ev.type === "delta") received += ev.text.length;
      if (ev.type === "done" || ev.type === "error") settled = true;
      onEvent(ev);
    });
    const reader = view.body.getReader();
    const decoder = new TextDecoder();
    // SSE 流读取是顺序语义（逐帧消费），await 在循环内是必须而非可并行化——
    // no-await-in-loop 误报，豁免。
    /* eslint-disable no-await-in-loop */
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parse(decoder.decode(value, { stream: true }));
    }
    parse(decoder.decode(), true);
    return settled ? "done" : "dropped";
  };

  // 视图跟随 + 断线退避重连（1s → 3s → 放弃上抛 VIEW_LOST，由调用方收敛）
  const BACKOFFS = [1000, 3000];
  /* eslint-disable no-await-in-loop */
  for (let attempt = 0; ; attempt++) {
    const result = await consume();
    if (result === "done") return;
    if (attempt >= BACKOFFS.length) throw new Error("VIEW_LOST");
    await new Promise((r) => setTimeout(r, BACKOFFS[attempt]));
  }
}

/** 停止生成：与断开视图（只是不看了）不同——这会真正终止服务端 turn。 */
export async function stopMessage(workspaceSlug: string, conversationId: string, messageId: string): Promise<void> {
  const response = await fetch(
    `/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/messages/${messageId}/stop/`,
    { method: "POST", headers: { "Content-Type": "application/json" } }
  );
  if (!response.ok) throw new Error(`${response.status}`);
}

export async function shareMessageToCard(
  workspaceSlug: string,
  conversationId: string,
  messageId: string,
  issueId: string
): Promise<{ commentId: string; issueId: string; issueName: string; sharedMessage?: AgentMessage }> {
  const response = await fetch(
    `/api/workspaces/${workspaceSlug}/agent-teams/conversations/${conversationId}/messages/${messageId}/share/`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ issueId }),
    }
  );
  if (!response.ok) throw new Error(`${response.status}`);
  return response.json();
}
