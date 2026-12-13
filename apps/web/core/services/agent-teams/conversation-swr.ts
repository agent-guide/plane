/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 数字员工会话列表的 SWR 绑定（三竖栏：第一竖栏通讯录、第二竖栏会话列表、
 * 选中态推导共用）。主侧栏与会话页分属两棵 React 树（无共同祖先），同一
 * key 即同一份缓存——一次请求两处同步，任一处 mutate() 两处同时更新，
 * 不需要跨树的 window 事件或各自拉取再对账。
 *
 * 轮询口径（与 runtime-swr 同一原则）：会话页在场时 30s 慢轮询——长任务
 * 的回复与未读要自己浮现；后台标签页不轮询（全局 refreshWhenHidden=false），
 * 回到前台按全局配置重验证。
 */
import useSWR from "swr";
import { listConversations } from "./agent-chat.service";

const CONVERSATIONS_POLL_MS = 30000;

const conversationsKey = (workspaceSlug: string) => ["agent-teams", "conversations", workspaceSlug] as const;

export function useChatConversations(workspaceSlug: string) {
  const { data, error, isLoading, mutate } = useSWR(
    conversationsKey(workspaceSlug),
    () => listConversations(workspaceSlug),
    {
      keepPreviousData: true,
      refreshInterval: CONVERSATIONS_POLL_MS,
      shouldRetryOnError: false,
    }
  );

  return {
    /** 首次加载完成前为空数组（调用方以 isLoading 区分「空」与「还没到」） */
    conversations: data ?? [],
    error,
    isLoading,
    mutate,
  };
}
