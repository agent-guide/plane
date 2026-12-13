/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 会话错误文案的唯一出口：气泡里的失败正文与两处列表副行都从这里取——
 * 后端只回稳定错误码（事实源），同一轮失败在气泡和列表里必须是同一句话。
 */
import {
  AGENT_ERROR_MESSAGE_KEYS,
  displayErrorDetail,
  type AgentErrorCode,
} from "@/services/agent-teams/orchestration.service";

type Translate = (key: string) => string;

/** rate_limit / agent_error 优先用后端提取的人话 detail；其余按错误码出
 * 产品文案。未知码回通用失败文案。 */
export function chatErrorText(code: string, detail: string | null | undefined, t: Translate): string {
  const messageKey = (AGENT_ERROR_MESSAGE_KEYS as Record<string, string>)[code] ?? "agent_teams_chat_error";
  return displayErrorDetail(code as AgentErrorCode, detail) || t(messageKey);
}
