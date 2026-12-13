/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 数字员工会话面板——共享类型。仅类型，无运行时代码。
 * 会话列表的规则（按员工聚合、发起对话落点）在 session-groups.ts。
 */
import type { AgentMessage } from "@/services/agent-teams/agent-chat.service";
import type { ChatMessage } from "@/services/agent-teams/chat.service";

export type { AgentMessage, ChatMessage };

/** 流式中的员工回复（首字前的等待态 / 增量 / 阶段进度 / 错误）。 */
export type StreamingAssistant = {
  id: string;
  text: string;
  sourceCount: number;
  /** 协议 v2 进度透传：当前阶段（单行「正在…」），done 后清空 */
  stage?: { phase: "tool" | "plan"; label: string; out?: string } | null;
  error?: StreamError;
};

/** D1 归一化错误（checkpoint=T1 预算检查点三选）。 */
export type StreamError = {
  code: string;
  detail?: string;
  checkpoint?: boolean;
  options?: string[];
};
