# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""会话 turn 执行（worker 侧，2026-12-02 连接解耦）。

成熟系统模式（Claude.ai / ChatGPT 同构）：**生成在服务端持久执行到完成，
与客户端连接无关**；SSE 端点退化为「实时投递视图」——断线随便断，客户端
重连后从落库增量重取状态。此前生成跑在 HTTP 响应的 generator 里，
GeneratorExit 即杀死 turn，断线=回复残废，只能靠用户刷新。

执行入口 run_chat_turn 由 Procrastinate 任务 orchestration.chat_turn 驱动
（tasks.py 注册，POST 落库后 defer）。落库口径不变：增量节流写
content/streaming_offset（_persist_reply），终态三选：
- done：确认卡识别 → kind/content 定稿，maybe_compact_history
- error：D1 归一化（超时 checkpoint 语义保留）
- stopped：用户 stop_requested → partial + interrupted 标记
终态一律置 finalized=True——视图端据此收流，重连客户端据此拿到 done 快照。
"""
import django.utils.timezone as dj_tz

from .models import AgentConversation, AgentMessage

_REPLY_PERSIST_EVERY = 8  # 增量落库节流（每 N 个 delta 刷一次游标）
_STAGE_KEY = "_stage"     # 进行中阶段暂存于 content（终态定稿时剥除）


def _persist(reply: AgentMessage, chunks: list[str], stage: dict | None) -> None:
    """流式增量落库（视图轮询的数据源）。节流写库，避免每 delta 一次 DB。"""
    if len(chunks) % _REPLY_PERSIST_EVERY:
        return
    content = {"text": "".join(chunks)}
    if stage:
        content[_STAGE_KEY] = stage
    reply.content = content
    reply.streaming_offset = len(chunks)
    reply.save(update_fields=["content", "streaming_offset", "updated_at"])


def _finalize(reply: AgentMessage, *, kind: str, content: dict, offset: int,
              source_user_message_id: str = "") -> None:
    reply.kind = kind
    reply.content = content
    reply.streaming_offset = offset
    reply.finalized = True
    if source_user_message_id:
        reply.source_user_message = source_user_message_id
    reply.save(update_fields=["kind", "content", "streaming_offset", "finalized",
                              "source_user_message", "updated_at"])


def run_chat_turn(conversation_id: str, reply_id: str,
                  user_message_id: str = "", web_search: bool = False) -> None:
    """执行一个会话 turn（worker 进程内；幂等——已终态直接返回）。"""
    conv = (AgentConversation.objects
            .select_related("team", "agent_member", "workspace")
            .filter(id=conversation_id, deleted_at__isnull=True).first())
    reply = AgentMessage.objects.filter(id=reply_id, role=AgentMessage.Role.AGENT).first()
    if conv is None or reply is None or reply.finalized:
        return

    from .chat import build_chat_prompt, maybe_compact_history, stream_agent_turn
    from .chat_views import _inject_confirm_options, _parse_confirm_card
    from .execution_context import answer_attachment_results
    from .worker import AgentTurnError, _normalize_agent_error

    user_msg = conv.messages.filter(id=user_message_id).first() if user_message_id else None
    attachment_ids = (user_msg.attachments or []) if user_msg else []
    blocks, _results = (answer_attachment_results(attachment_ids, workspace_id=conv.workspace_id)
                        if attachment_ids else ([], []))
    prompt = build_chat_prompt(conversation=conv, user_text=(user_msg.content or {}).get("text", ""),
                               attachment_blocks=blocks, web_search=web_search)

    chunks: list[str] = []
    stage: dict | None = None
    stopped = False
    try:
        stream = stream_agent_turn(
            agent_definition_id=conv.agent_member.agent_definition_id,
            prompt=prompt, session_hint=f"chat:{conv.id}",
            workspace_id=str(conv.workspace_id))
        for event in stream:
            if event["type"] == "delta":
                chunks.append(event["text"])
                _persist(reply, chunks, stage)
                # 停止请求轮询（每 delta 一次主键 SELECT，量级可忽略）
                reply.refresh_from_db(fields=["stop_requested"])
                if reply.stop_requested:
                    stopped = True
                    break
            elif event["type"] == "stage":
                stage = {"phase": event.get("phase", "tool"), "label": event.get("label", "")}
                if event.get("out"):
                    stage["out"] = event["out"]
                # 阶段变化即落（视图的阶段行数据源；低频事件，不节流）
                reply.content = {"text": "".join(chunks), _STAGE_KEY: stage}
                reply.save(update_fields=["content", "updated_at"])
            elif event["type"] == "done":
                final_text = "".join(chunks)
                # 确认卡识别（L1：建卡预览 JSON 独占回复）
                card = _parse_confirm_card(final_text)
                if card:
                    card = _inject_confirm_options(card, conv.team)
                    _finalize(reply, kind=AgentMessage.Kind.CONFIRM_CARD,
                              content={"text": "", "confirm": card}, offset=len(chunks),
                              source_user_message_id=user_message_id)
                else:
                    _finalize(reply, kind=AgentMessage.Kind.TEXT,
                              content={"text": final_text}, offset=len(chunks),
                              source_user_message_id=user_message_id)
                maybe_compact_history(conv)
                return
    except AgentTurnError as exc:
        normalized = _normalize_agent_error(exc)
        content = {"text": "".join(chunks), "error": normalized}
        # T1 预算检查点（设计 §3.3 拍板 2）：超时不判死——partial 保留三选
        if normalized.get("code") == "timeout" and chunks:
            content["checkpoint"] = True
            normalized = {**normalized, "checkpoint": True,
                          "options": ["continue", "convert", "stop"]}
            content["error"] = normalized
        _finalize(reply, kind=AgentMessage.Kind.TEXT, content=content, offset=len(chunks),
                  source_user_message_id=user_message_id)
        return
    except Exception as exc:  # noqa: BLE001 —— 兜底：非预期异常不冒泡、不留空消息
        normalized = _normalize_agent_error(exc)
        _finalize(reply, kind=AgentMessage.Kind.TEXT,
                  content={"text": "".join(chunks), "error": normalized}, offset=len(chunks),
                  source_user_message_id=user_message_id)
        return
    finally:
        conv.last_message_at = dj_tz.now()
        conv.save(update_fields=["last_message_at", "updated_at"])

    if stopped:
        # 用户停止：partial 收敛落库（interrupted 标记，重新进入可见）
        _finalize(reply, kind=AgentMessage.Kind.TEXT,
                  content={"text": "".join(chunks), "interrupted": True}, offset=len(chunks),
                  source_user_message_id=user_message_id)
