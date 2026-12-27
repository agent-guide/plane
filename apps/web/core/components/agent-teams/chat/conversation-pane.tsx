/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file in the repository root for more details.
 *
 * 会话面板（单会话实例）：消息流 + 流式气泡 + 输入区 + 贴回卡片弹层。
 * 所有会话内状态（messages/streaming/sending/确认卡/预填/分享）内聚于本组件，
 * 页面以 key={会话id} 挂载——切换会话即销毁重建实例，状态隔离是结构保证
 * （不靠手动清理；曾因页面级单例 streaming state 泄漏到其他会话，2026-11-19 重构）。
 * 在途流随实例卸载 abort；partial 由后端 GeneratorExit 落库，重新进入拉历史可见。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { CircleOff, Loader2, PenLine } from "lucide-react";
import { Button } from "@makeplane/propel/components/button";
import { useTranslation } from "@plane/i18n";
import { TOAST_TYPE, setToast } from "@/plane-compat/toast";

import { ChatComposer, type PendingAttachment } from "./chat-composer";
import { ChatEmptyState } from "./empty-state";
import { MessageBubble, StreamingBubble } from "./message-bubble";
import { ShareModal } from "./modals";
import { mergeHistory } from "./merge-history";
import type { ChatMessage, StreamingAssistant } from "./types";
import chatService from "@/services/agent-teams/chat.service";
import type { AgentConversation } from "@/services/agent-teams/agent-chat.service";
import { shareMessageToCard } from "@/services/agent-teams/agent-chat.service";

export function ConversationPane({
  workspaceSlug,
  session,
  disabled = false,
  onSessionsRefresh,
  onOpenCard,
}: {
  workspaceSlug: string;
  session: AgentConversation;
  /** 员工已停用：后端拒绝发消息，输入区整体置灰而不是发了才失败 */
  disabled?: boolean;
  /** 会话侧变化（未读清除/预览刷新）通知页面层重拉会话列表 */
  onSessionsRefresh: () => void;
  onOpenCard: (projectId: string, issueId: string) => void;
}) {
  const { t } = useTranslation();
  const conversationId = session.id;

  // ── 实例内会话状态 ───────────────────────────────────────────
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [historyError, setHistoryError] = useState(false);
  const [historyNonce, setHistoryNonce] = useState(0);
  const [streaming, setStreaming] = useState<StreamingAssistant | null>(null);
  const [sending, setSending] = useState(false);
  const [confirmBusy, setConfirmBusy] = useState("");
  const [summaryHintGone, setSummaryHintGone] = useState(false);
  const [prefill, setPrefill] = useState<{ text: string; nonce: number }>();
  const [shareMessage, setShareMessage] = useState<ChatMessage | null>(null);
  const [shareBusy, setShareBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  /* 当前在途回复的服务端 id（2026-12-02 连接解耦）：停止端点与本地定稿
   * 都用它——与 worker 落库行同 id，重进/对账天然去重。 */
  const activeReplyIdRef = useRef<string | null>(null);
  const streamRef = useRef<HTMLDivElement>(null);
  // 渲染节流（协议 v2 §六）：delta 高频，按动画帧合并后一次 setState，
  // 避免每 token 全文 markdown 重渲染
  const tokenBufRef = useRef("");
  const rafRef = useRef<number | null>(null);

  // 挂载：拉历史 + 在场即读（列表未读由回调清除）；摘要提示 8 秒后淡出
  useEffect(() => {
    let cancelled = false;
    setHistoryLoading(true);
    setHistoryError(false);
    void chatService
      .listMessages(workspaceSlug, conversationId)
      .then((list) => {
        /* 历史不能整表覆盖（2026-12-01 竞态修复）：响应可能晚于用户的第一条
         * 发送，旧快照整表覆盖会抹掉乐观消息/刚定稿的回复。合并规则收敛为
         * 纯函数 mergeHistory（身份替换 > 已知跳过 > 前插 > 追加），单测覆盖。 */
        if (!cancelled) setMessages((prev) => mergeHistory(prev, list));
        return null;
      })
      .catch(() => {
        if (!cancelled) setHistoryError(true);
      })
      .finally(() => {
        if (!cancelled) setHistoryLoading(false);
      });
    // 在场即读：已读请求失败不阻塞列表刷新（未读标记由下一次刷新收敛）
    void chatService
      .markRead(workspaceSlug, conversationId)
      .catch(() => undefined)
      .then(() => onSessionsRefresh());
    const timer = setTimeout(() => setSummaryHintGone(true), 8000);
    return () => {
      cancelled = true;
      clearTimeout(timer);
      abortRef.current?.abort(); // 卸载即中止在途流（实例销毁，状态随之清空）
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaceSlug, conversationId, historyNonce]);

  // 流式输出时钉在最新内容
  useEffect(() => {
    streamRef.current?.scrollTo({ top: streamRef.current.scrollHeight });
  }, [messages, streaming]);

  // ── 发送（乐观插入 + 流式 + done 快照定稿，零回拉——协议 v2） ──
  const handleSend = useCallback(
    async (text: string, attachments: PendingAttachment[], webSearch: boolean) => {
      if (sending) return;
      const attachmentIds = attachments.map((f) => f.id);
      /* 幂等键（2026-12-01）：乐观条目与服务端条目靠 clientMessageId 精确
       * 身份对账（取代时间戳启发式）；服务端同键重复上行返回 409，防双发。
       * randomUUID 在非安全上下文（http 内网）可能缺失——Math.random 兜底。 */
      const clientMessageId =
        typeof crypto !== "undefined" && "randomUUID" in crypto
          ? crypto.randomUUID()
          : `c-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
      const userLocalId = `local_${Date.now()}_u`;
      const assistantLocalId = `local_${Date.now()}_a`;
      const now = new Date().toISOString();
      setSending(true);
      setMessages((prev) => [
        ...prev,
        {
          id: userLocalId,
          role: "user",
          kind: "text",
          content: { text },
          attachments: attachments.map((f) => ({
            id: f.id,
            name: f.name,
            downloadUrl: `/api/assets/v2/workspaces/${workspaceSlug}/download/${f.id}/`,
          })),
          streamingOffset: 0,
          createdAt: now,
          clientMessageId,
        },
      ]);
      /* 占位 id 先用本地 id：首个事件到达即换成服务端 replyId（onToken/
       * onStage 都带 messageId 语义缺失——统一在 onToken 前经 streamTurn 的
       * ack 换 id 见 chat.service；此处以首事件换，事件里 delta 带 messageId）。
       * 简化实现：chat.service 在 ack 后注入一帧内部事件见 onReplyId。 */
      setStreaming({ id: assistantLocalId, text: "", sourceCount: 0 });
      const controller = new AbortController();
      abortRef.current = controller;
      try {
        await chatService.streamTurn(
          workspaceSlug,
          conversationId,
          text,
          {
            signal: controller.signal,
            webSearchEnabled: webSearch,
            clientMessageId,
            onReplyId: (replyId) => {
              activeReplyIdRef.current = replyId;
              setStreaming((prev) => (prev ? { ...prev, id: replyId } : prev));
            },
            onToken: (token) => {
              // 动画帧批处理：帧内多个 delta 合并成一次 setState（协议 v2 §六）
              tokenBufRef.current += token;
              if (rafRef.current == null) {
                rafRef.current = requestAnimationFrame(() => {
                  const batch = tokenBufRef.current;
                  tokenBufRef.current = "";
                  rafRef.current = null;
                  setStreaming((prev) => (prev ? { ...prev, text: prev.text + batch } : prev));
                });
              }
            },
            onStage: (stage) => setStreaming((prev) => (prev ? { ...prev, stage } : prev)),
            onDone: (done) => {
              // 清残留节流（未 flush 的 delta 丢弃，定稿以 done.content 为准）
              if (rafRef.current != null) {
                cancelAnimationFrame(rafRef.current);
                rafRef.current = null;
                tokenBufRef.current = "";
              }
              // 协议 v2：done 快照定稿——user 乐观条目换真实 id；assistant 定稿
              // 消息以快照构造后**追加**（此前误写「替换 assistantLocalId」——
              // assistant 占位只存在于 streaming state、从未插入 messages，替换
              // 永不命中 → 气泡消失无定稿、刷新才见，11-19 实证修复）
              setMessages((prev) => {
                const next = prev.map((m) => (m.id === userLocalId ? { ...m, id: done.userMessageId ?? m.id } : m));
                if (!next.some((m) => m.id === done.messageId)) {
                  next.push({
                    id: done.messageId,
                    role: "agent",
                    kind: done.kind,
                    content: done.content,
                    attachments: [],
                    streamingOffset: 0,
                    createdAt: new Date().toISOString(),
                  });
                }
                return next;
              });
              setStreaming(null);
            },
            onError: (normalized) => setStreaming((prev) => (prev ? { ...prev, error: normalized } : prev)),
          },
          attachmentIds
        );
        // done 已定稿；此处仅在场即读 + 列表预览刷新（活跃会话未读恒清）
        await chatService.markRead(workspaceSlug, conversationId).catch(() => undefined);
        onSessionsRefresh();
      } catch (err) {
        if ((err as Error).name === "AbortError") {
          // 停止（2026-12-02 语义变更）：服务端 worker 收敛 partial 并落
          // interrupted 终态；本地流式气泡转定稿（id 已是服务端 replyId，
          // 与落库行同 id——重进/对账天然一致，不再本地另造条目）。
          let partial = "";
          let stoppedId = assistantLocalId;
          setStreaming((current) => {
            partial = current?.text ?? "";
            stoppedId = current?.id ?? stoppedId;
            return null;
          });
          setMessages((prev) => {
            if (prev.some((m) => m.id === stoppedId)) return prev;
            return [
              ...prev,
              {
                id: stoppedId,
                role: "agent",
                kind: "text",
                content: { text: partial, interrupted: true },
                attachments: [],
                streamingOffset: 0,
                createdAt: new Date().toISOString(),
              },
            ];
          });
        } else {
          // 失败收敛：partial + 错误折成一条历史消息（不留悬挂空气泡）
          setStreaming((current) => {
            if (current) {
              setMessages((prev) => [
                ...prev,
                {
                  id: current.id,
                  role: "agent",
                  kind: "text",
                  content: {
                    text: current.text,
                    error: { code: "network", detail: t("agent_teams_chat_send_failed") },
                  },
                  attachments: [],
                  streamingOffset: 0,
                  createdAt: new Date().toISOString(),
                },
              ]);
            }
            return null;
          });
        }
      } finally {
        setSending(false);
        abortRef.current = null;
        activeReplyIdRef.current = null;
      }
    },
    [conversationId, sending, workspaceSlug, t, onSessionsRefresh]
  );

  // 停止 = 服务端终止（2026-12-02）：断开视图只是不看，worker 会继续生成；
  // 这里先请求停止再断跟随，终态（interrupted 快照）经视图最后一帧到达。
  const handleStop = useCallback(() => {
    const replyId = activeReplyIdRef.current;
    if (replyId) void chatService.stopMessage(workspaceSlug, conversationId, replyId).catch(() => {});
    abortRef.current?.abort();
  }, [workspaceSlug, conversationId]);

  // ── 确认卡（L1：确认创建走闸门链 / 取消） ────────────────────
  const handleConfirmCard = useCallback(
    async (
      messageId: string,
      action: "confirm" | "cancel",
      overrides?: { projectId?: string; workflowVersionId?: string }
    ) => {
      setConfirmBusy(messageId);
      try {
        const res = await chatService.confirmCard(
          workspaceSlug,
          conversationId,
          messageId,
          action,
          overrides?.projectId,
          overrides?.workflowVersionId
        );
        // 协议 v2 §五：操作响应定点更新——确认卡就地改 state，确认时追加新流程卡
        setMessages((prev) => {
          let next = res.confirmedCard
            ? prev.map((m) =>
                m.id === messageId ? { ...m, content: res.confirmedCard!.content, kind: res.confirmedCard!.kind } : m
              )
            : prev;
          if (res.flowCard) next = [...next, res.flowCard];
          return next;
        });
      } catch (err) {
        const msg = (err as Error).message || "";
        const detail = msg.includes("PROJECT_NOT_BOUND")
          ? t("agent_teams_chat_confirm_not_bound")
          : msg.includes("PROJECT_AMBIGUOUS")
            ? t("agent_teams_chat_confirm_ambiguous")
            : msg.includes("CONFIRM_SETTLED")
              ? t("agent_teams_chat_confirm_settled")
              : t("agent_teams_chat_error");
        setToast({ type: TOAST_TYPE.ERROR, title: t("common.error.label"), message: detail });
      } finally {
        setConfirmBusy("");
      }
    },
    [workspaceSlug, conversationId, t]
  );

  // ── 预算检查点三选（继续/转流程卡 → 预填输入；停止 → 保留 partial） ──
  const handleCheckpoint = useCallback(
    (option: "continue" | "convert" | "stop") => {
      if (option === "stop") return;
      setPrefill({
        text: option === "continue" ? `${t("agent_teams_chat_continue")}——` : t("agent_teams_chat_convert_prompt"),
        nonce: Date.now(),
      });
    },
    [t]
  );

  // ── 贴回卡片（弹层自持卡列表加载与后端检索；此处仅记录待分享消息） ──
  const handleShare = useCallback(
    async (issueId: string, issueName: string) => {
      if (!shareMessage) return;
      setShareBusy(true);
      try {
        const res = await shareMessageToCard(workspaceSlug, conversationId, shareMessage.id, issueId);
        setToast({
          type: TOAST_TYPE.SUCCESS,
          title: t("common.success"),
          message: t("agent_teams_chat_shared", { name: issueName }),
        });
        setShareMessage(null);
        // 协议 v2 §五：操作响应定点更新——原消息 content 已带 sharedTo 回执
        if (res.sharedMessage) {
          setMessages((prev) =>
            prev.map((m) => (m.id === shareMessage.id ? { ...m, content: res.sharedMessage!.content } : m))
          );
        }
      } catch {
        setToast({ type: TOAST_TYPE.ERROR, title: t("common.error.label"), message: t("agent_teams_chat_error") });
      } finally {
        setShareBusy(false);
      }
    },
    [workspaceSlug, conversationId, shareMessage, t]
  );

  return (
    <>
      <div className="flex min-h-0 min-w-0 flex-grow flex-col">
        <div ref={streamRef} className="flex min-h-0 flex-grow flex-col gap-5 overflow-y-auto p-5">
          {historyLoading ? (
            <div
              className="flex flex-1 items-center justify-center gap-2 text-body-sm-regular text-tertiary"
              role="status"
              aria-live="polite"
            >
              <Loader2 className="size-4 animate-spin" aria-hidden />
              {t("agent_teams_inbox_loading")}
            </div>
          ) : null}
          {historyError && messages.length === 0 ? (
            <ChatEmptyState
              icon={<CircleOff className="size-[22px]" aria-hidden />}
              title={t("agent_teams_chat_load_failed_title")}
              action={
                <Button
                  stretch="auto"
                  variant="secondary"
                  size="sm"
                  onClick={() => setHistoryNonce((value) => value + 1)}
                  label={t("agent_teams_project_retry")}
                />
              }
            />
          ) : null}
          {/* 空会话（统一空态形态）：正常员工给「发第一条消息」的引导；
              已停用的员工发不了消息——此时再说「发第一条消息」是误导，
              改说现状，且不摆放点不动的按钮 */}
          {messages.length === 0 &&
            !historyLoading &&
            !historyError &&
            !streaming &&
            (disabled ? (
              <ChatEmptyState
                icon={<CircleOff className="size-[22px]" aria-hidden />}
                title={t("agent_teams_chat_member_disabled")}
              />
            ) : (
              <ChatEmptyState
                icon={<PenLine className="size-[22px]" aria-hidden />}
                title={t("agent_teams_chat_empty")}
                description={t("agent_teams_chat_send_first")}
              />
            ))}
          {messages.map((message) => (
            <MessageBubble
              key={message.id}
              message={message}
              busy={confirmBusy === message.id}
              onConfirmCard={handleConfirmCard}
              onCheckpoint={handleCheckpoint}
              onShare={setShareMessage}
              onOpenCard={onOpenCard}
            />
          ))}
          {streaming && <StreamingBubble streaming={streaming} onCheckpoint={handleCheckpoint} />}
        </div>
        <ChatComposer
          workspaceSlug={workspaceSlug}
          disabled={disabled}
          sending={sending}
          showSummaryHint={Boolean(session.summaryCompacted) && !summaryHintGone}
          onStop={handleStop}
          onSend={handleSend}
          prefill={prefill}
        />
      </div>

      <ShareModal
        open={Boolean(shareMessage)}
        workspaceSlug={workspaceSlug}
        teamId={session.teamId}
        busy={shareBusy}
        onClose={() => setShareMessage(null)}
        onShare={(issueId, name) => void handleShare(issueId, name)}
      />
    </>
  );
}
