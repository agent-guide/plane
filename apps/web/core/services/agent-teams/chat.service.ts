/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 数字员工会话服务——会话面板（ConversationPane）的消息面端口：历史、
 * 发送并跟随流式回复、停止、已读、确认卡。传输与协议解析在
 * agent-chat.service.ts（单一出口）；本文件只把帧事件适配成面板消费的
 * 回调形态。会话列表/新建不在此处——见 agent-chat.service 与
 * conversation-swr.ts（三竖栏两处列表栏共用同一份 SWR 缓存）。
 */
import {
  confirmCard as confirmCardApi,
  stopMessage as stopMessageApi,
  listMessages,
  markConversationRead,
  sendMessage,
  type AgentMessage,
  type AgentMessageKind,
  type ChatStreamEvent,
} from "./agent-chat.service";

export type { AgentMessage };

/** 面板内消息形态（= 编排域消息；别名保留给面板组件群的历史命名）。 */
export type ChatMessage = AgentMessage;

export type StreamTurnOptions = {
  signal?: AbortSignal;
  webSearchEnabled?: boolean;
  /** 客户端幂等键：随消息上行，服务端落库（done/历史回传供对账） */
  clientMessageId?: string;
  /** POST ack 到达即回调（服务端 replyId——连接解耦后立即可知） */
  onReplyId?: (replyId: string) => void;
  onToken: (token: string) => void;
  /** 协议 v2 进度透传：当前阶段（单行「正在…」） */
  onStage?: (stage: { phase: "tool" | "plan"; label: string }) => void;
  /** 协议 v2：定稿快照 */
  onDone?: (done: {
    messageId: string;
    userMessageId?: string;
    kind: AgentMessageKind;
    content: AgentMessage["content"];
  }) => void;
  onError?: (normalized: { code: string; detail?: string; checkpoint?: boolean; options?: string[] }) => void;
};

export const chatService = {
  async listMessages(workspaceSlug: string, sessionId: string): Promise<ChatMessage[]> {
    return listMessages(workspaceSlug, sessionId);
  },

  /** 发消息并消费流（v2 帧协议 → 面板回调）。 */
  async streamTurn(
    workspaceSlug: string,
    sessionId: string,
    content: string,
    opts: StreamTurnOptions,
    attachmentIds: string[] = []
  ): Promise<void> {
    await sendMessage(
      workspaceSlug,
      sessionId,
      content,
      attachmentIds,
      (event: ChatStreamEvent) => {
        if (event.type === "delta") opts.onToken(event.text);
        else if (event.type === "stage") opts.onStage?.({ phase: event.phase, label: event.label });
        else if (event.type === "done")
          opts.onDone?.({
            messageId: event.messageId,
            userMessageId: event.userMessageId,
            kind: event.kind,
            content: event.content,
          });
        else if (event.type === "error") opts.onError?.(event);
      },
      opts.signal,
      Boolean(opts.webSearchEnabled),
      opts.clientMessageId ?? "",
      opts.onReplyId
    );
  },

  /** 停止生成（2026-12-02 连接解耦）：真正终止服务端 turn；断开视图不算停止。 */
  async stopMessage(workspaceSlug: string, sessionId: string, messageId: string): Promise<void> {
    await stopMessageApi(workspaceSlug, sessionId, messageId);
  },

  /** 在场即读（清除列表未读）。 */
  async markRead(workspaceSlug: string, sessionId: string): Promise<void> {
    await markConversationRead(workspaceSlug, sessionId);
  },

  async confirmCard(
    workspaceSlug: string,
    sessionId: string,
    messageId: string,
    action: "confirm" | "cancel",
    projectId?: string,
    workflowVersionId?: string
  ): Promise<{ state: string; issueId?: string; confirmedCard?: AgentMessage; flowCard?: AgentMessage }> {
    return confirmCardApi(workspaceSlug, sessionId, messageId, action, projectId ?? "", workflowVersionId ?? "");
  },
};

export default chatService;
