# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""数字员工会话 API（P2 一期，设计 v2/team-assistant-chat-design.md §2/§3）。

端点（挂 /api/workspaces/<slug>/agent-teams/ 域）：
- GET/POST   conversations/                    会话列表 / 创建（team+member）
- PATCH/DELETE conversations/{id}/             标记已读·恢复 / 软删（整会话）
- GET        conversations/{id}/messages/      历史（before 游标分页）
- POST       conversations/{id}/messages/      发消息（落库 + ack，turn 交 worker）
- GET        conversations/{id}/stream/        回复实时投递（?message= 回复消息 id）

会话模型：多会话（2026-12-13，agent-teams-ui-redesign §7.2）——同一（团队,
成员,发起人）可并存多个活跃会话；会话标题取自首条用户消息（此前为空，
ChatGPT/Claude 同构），首条消息之前列表回员工名兜底。

权限（一期私有）：workspace 成员 + 会话发起人；成员简介页「发起对话」入口
对团队成员开放创建。
"""

from __future__ import annotations

import datetime as dt
import json

from django.db.models import DateTimeField, Exists, F, OuterRef, Value
from django.db.models.functions import Coalesce
from django.utils import timezone as dj_tz
from rest_framework.response import Response

from plane.errors import error_payload
from .permissions import OrchestrationBaseView, WS_MEMBER

from .models import AgentConversation, AgentMessage, AgentTeam

# 会话标题取自首条用户消息的截断长度（列表栏宽约 18 个汉字，超出截断）
CONVERSATION_TITLE_MAX_LEN = 40


def _unread_flag(c: AgentConversation) -> bool:
    """未读=存在员工（agent）消息晚于已读游标——微信模型：对方消息才算
    未读，用户自己发的不算。调用方可传 annotate 结果避免 N+1。"""
    unread = getattr(c, "unread_annotated", None)
    if unread is not None:
        return bool(unread)
    # 未读过（last_read_at 为空）→ 从头算；gt NULL 在 SQL 恒假，须兜底
    since = c.last_read_at or dj_tz.make_aware(dt.datetime(1970, 1, 1))
    # 排除空占位行（text 型且文本为空——流式回复的占位）；确认卡/流程卡值得看
    return (c.messages.filter(role=AgentMessage.Role.AGENT, created_at__gt=since)
            .exclude(kind=AgentMessage.Kind.TEXT, content__text="").exists())


def _conversation_title(c: AgentConversation) -> str:
    """会话标题 = 首条用户消息（压平换行、截断）。落库值优先；存量未回填
    （迁移 0025 之前建的会话）读时按同一规则推导，没有用户消息则为空。"""
    if c.title:
        return c.title
    first = c.messages.filter(role=AgentMessage.Role.USER).order_by("created_at").first()
    return " ".join(str((first.content or {}).get("text") or "").split())[:CONVERSATION_TITLE_MAX_LEN] if first else ""


def _conversation_json(c: AgentConversation, last_message: str = "",
                       last_error: dict | None = None,
                       names: dict[str, str] | None = None) -> dict:
    """会话列表项。names 为预解析的「定义 id → 显示名」映射（列表端点按
    定义去重批量解析后传入）；缺省时单条解析（创建/已读响应）。"""
    definition_id = c.agent_member.agent_definition_id
    if names is None:
        from .agent_directory import resolve_agent_names
        names = resolve_agent_names([definition_id], str(c.workspace_id))
    agent_name = names.get(definition_id) or c.agent_member.role
    return {
        "id": c.id,
        "teamId": str(c.team_id),
        "teamName": c.team.name,
        "agentMemberId": str(c.agent_member_id),
        "agentDefinitionId": definition_id,
        "agentName": agent_name,
        "agentRole": c.agent_member.role,
        # 标题=首条用户消息；空=尚无用户消息。不回退员工名——员工名由界面
        # 的员工头部承载，会话行再显示一遍等于每一行都是同一个名字
        "title": _conversation_title(c),
        "summaryCompacted": bool(c.summary),
        "createdAt": c.created_at.isoformat(),
        "lastMessageAt": c.last_message_at.isoformat() if c.last_message_at else None,
        "lastMessagePreview": last_message[:80],
        # 最后一条消息的错误结构（text 为空的错误轮次，预览文案由前端
        # displayErrorDetail 与会话页同源渲染；detail 归一化时已是人话）
        "lastMessageError": last_error,
        "unread": _unread_flag(c),
        # 成员摘要（前端复用 MemberAvatar 头像渲染）
        "member": {"kind": c.agent_member.kind, "role": c.agent_member.role,
                   "displayName": agent_name, "enabled": c.agent_member.enabled},
    }


def _attachment_objects(ids: list, name_map: dict | None = None,
                        workspace_slug: str = "") -> list[dict]:
    """附件 id 列表 → [{id, name, downloadUrl}]。name_map 缺省时查 FileAsset（单条消息场景）。

    downloadUrl 是下载端点相对路径（前端点击时走该端点拿 presigned URL，
    302 重定向下载）——下发端点路径而非 presigned URL，避免每条消息生成
    短期签名且过期即失效（11-19 补齐会话附件下载缺口）。
    """
    if not ids:
        return []
    if name_map is None:
        from plane.db.models import FileAsset
        assets = FileAsset.objects.filter(id__in=ids)
        name_map = {str(a.id): (a.attributes or {}).get("name") or str(a.id) for a in assets}
    return [{
        "id": str(aid),
        "name": name_map.get(str(aid), str(aid)),
        "downloadUrl": f"/api/assets/v2/workspaces/{workspace_slug}/download/{aid}/",
    } for aid in ids]


def _message_json(m: AgentMessage, name_map: dict | None = None,
                  workspace_slug: str = "") -> dict:
    return {
        "id": m.id,
        "role": m.role,
        "kind": m.kind,
        "content": m.content,
        "attachments": _attachment_objects(m.attachments or [], name_map, workspace_slug),
        "streamingOffset": m.streaming_offset,
        "createdAt": m.created_at.isoformat(),
        # 幂等键回传（2026-12-01）：前端据此把乐观条目精确替换为服务端条目
        "clientMessageId": m.client_message_id or "",
    }


def _load_conversation(request, slug, conversation_id: str) -> AgentConversation | None:
    """加载会话并鉴权（workspace 匹配 + 发起人本人；一期私有口径）。"""
    conv = AgentConversation.objects.select_related(
        "team", "agent_member", "workspace").filter(
        workspace__slug=slug, id=conversation_id, deleted_at__isnull=True).first()
    if conv is None or conv.created_by_id != request.user.id:
        return None  # 一期私有：非发起人视同不存在（404 语义）
    return conv


class ConversationsEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """会话列表 / 创建。"""

    # 列表上限：会话页三竖栏一次取全（前端不再分页；超出部分经归档收敛）
    LIST_LIMIT = 100

    def get(self, request, slug):
        """会话列表，最近活跃在前（尚无消息的新会话排最前）；?archived=1 查软删会话。"""
        archived = request.GET.get("archived") == "1"
        epoch = dj_tz.make_aware(dt.datetime(1970, 1, 1))
        agent_unread = AgentMessage.objects.filter(
            conversation=OuterRef("pk"), role=AgentMessage.Role.AGENT,
            created_at__gt=Coalesce(OuterRef("last_read_at"), Value(epoch, output_field=DateTimeField())),
        ).exclude(kind=AgentMessage.Kind.TEXT, content__text="")
        # nulls_first 显式声明：Postgres 的 DESC 默认 NULLS FIRST、SQLite 相反——
        # 不写死会因数据库而异（本地 SQLite 与生产 PG 排序不一致）
        convs = list(AgentConversation.objects.filter(
            workspace__slug=slug, created_by=request.user,
            deleted_at__isnull=not archived)
            .annotate(unread_annotated=Exists(agent_unread))
            .select_related("team", "agent_member")
            .order_by(F("last_message_at").desc(nulls_first=True), "-created_at")[:self.LIST_LIMIT])
        if not convs:
            return Response([])
        # 显示名是定义元数据：按定义 id 去重后一次解析——解析走管理面 HTTP，
        # 逐会话调用会把一次列表拖成 N 次外呼（同一员工多会话尤其）。
        from .agent_directory import resolve_agent_names
        names = resolve_agent_names(
            {c.agent_member.agent_definition_id for c in convs}, str(convs[0].workspace_id))
        result = []
        for c in convs:
            last = c.messages.exclude(role="system").order_by("-created_at").first()
            content = (last.content or {}) if last else {}
            # 预览只回原始结构（text/error），显示文案由前端与会话页共用同一套
            # 逻辑渲染（displayErrorDetail）——后端不另造第二套摘要规则（单一来源）
            result.append(_conversation_json(
                c,
                last_message=str(content.get("text") or ""),
                last_error=(content.get("error") if isinstance(content.get("error"), dict) else None),
                names=names,
            ))
        return Response(result)

    def post(self, request, slug):
        """新建会话（多会话模型）：每次调用新建一条，不与既有会话合并；
        标题留空，由首条用户消息推导（见 messages POST）。"""
        team = AgentTeam.objects.filter(
            workspace__slug=slug, id=request.data.get("teamId")).first()
        if team is None:
            return Response(error_payload("team_not_found", "team not found"), status=404)
        member = team.members.filter(
            id=request.data.get("agentMemberId"), kind="agent", enabled=True).first()
        if member is None:
            return Response(error_payload("member_not_found", "agent member not found or not enabled"), status=404)
        conv = AgentConversation.objects.create(
            team=team, agent_member=member,
            workspace=team.workspace, created_by=request.user)
        return Response(_conversation_json(conv), status=201)


class ConversationDetailEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 成员可及；所有权隐私（非发起人 404）由视图层承担
    """标记已读 / 恢复归档（PATCH）、软删（DELETE）。"""

    def patch(self, request, slug, conversation_id):
        """标记已读 / 恢复归档。标题由首条用户消息自动推导（多会话模型），
        不接受客户端改名（备注名属成员级偏好，留二期评估）。"""
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        if request.data.get("restore"):
            conv.deleted_at = None
            conv.save(update_fields=["deleted_at", "updated_at"])
        if request.data.get("markRead"):
            conv.last_read_at = dj_tz.now()
            conv.save(update_fields=["last_read_at", "updated_at"])
        return Response(_conversation_json(conv))

    def delete(self, request, slug, conversation_id):
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        conv.deleted_at = dj_tz.now()
        conv.save(update_fields=["deleted_at", "updated_at"])
        return Response({"id": conv.id, "deleted": True})


class ConversationMessagesEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """历史（GET，before 游标分页）/ 发消息（POST，SSE 流式响应）。"""

    def get(self, request, slug, conversation_id):
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        qs = conv.messages.all().order_by("-created_at")
        before = request.GET.get("before")
        if before:
            anchor = conv.messages.filter(id=before).first()
            if anchor:
                qs = qs.filter(created_at__lt=anchor.created_at)
        messages = list(qs[:50])
        # 批量查附件名，避免逐条 N+1（历史消息 attachments 只存 id）
        name_map = None
        all_ids = [aid for m in messages for aid in (m.attachments or [])]
        if all_ids:
            from plane.db.models import FileAsset
            assets = FileAsset.objects.filter(id__in=all_ids)
            name_map = {str(a.id): (a.attributes or {}).get("name") or str(a.id) for a in assets}
        return Response([_message_json(m, name_map, slug) for m in messages][::-1])

    def post(self, request, slug, conversation_id):
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        text = str(request.data.get("text") or "").strip()
        attachment_ids = [str(a) for a in (request.data.get("attachment_ids") or [])]
        if not text and not attachment_ids:
            return Response({"error": "empty message"}, status=400)
        client_message_id = str(request.data.get("client_message_id") or "")[:64]
        # 用户消息落库（先于 turn——对话历史与全量重传语义的锚点）。
        # 幂等键落库（2026-12-01）：网络层重试同一键不重复落库——直接以既有
        # 消息为准重新拉起 turn 属重放语义（需要 checkpoint/replay 设计），
        # 一期显式拒绝，避免同文双发。
        if client_message_id:
            existing = conv.messages.filter(client_message_id=client_message_id).first()
            if existing:
                return Response(error_payload("client_duplicate"), status=409)
        is_first_user_message = not conv.messages.filter(role=AgentMessage.Role.USER).exists()
        user_msg = AgentMessage.objects.create(
            conversation=conv, role=AgentMessage.Role.USER, kind=AgentMessage.Kind.TEXT,
            content={"text": text}, attachments=attachment_ids,
            client_message_id=client_message_id)
        reply = AgentMessage.objects.create(
            conversation=conv, role=AgentMessage.Role.AGENT, kind=AgentMessage.Kind.TEXT,
            content={"text": ""}, source_user_message=str(user_msg.id))
        conv.last_message_at = dj_tz.now()
        update_fields = ["last_message_at", "updated_at"]
        # 会话标题 = 首条用户消息（ChatGPT/Claude 同构）：多会话靠它区分。
        # 压平换行后截断；仅首条消息且尚无标题时写入，之后不再改动
        # （纯附件消息 text 为空 → 标题保持空，列表回员工名）。
        if is_first_user_message and not conv.title and text:
            conv.title = " ".join(text.split())[:CONVERSATION_TITLE_MAX_LEN]
            update_fields.append("title")
        conv.save(update_fields=update_fields)
        # 连接解耦（2026-12-02，Claude/ChatGPT 模式）：turn 交给 Procrastinate
        # worker 持久执行，POST 立即返回 ack；实时投递由 stream 视图端点承担，
        # 客户端断线重连后从落库增量重取——生成不再随连接生死。
        from .tasks import defer_chat_turn
        defer_chat_turn(conversation_id=str(conv.id), reply_id=str(reply.id),
                        user_message_id=str(user_msg.id),
                        web_search=bool(request.data.get("web_search")))
        return Response({"userMessageId": str(user_msg.id), "messageId": str(reply.id)})


def _parse_confirm_card(text: str) -> dict | None:
    """识别回复中的建卡确认卡 JSON（```json {"type":"create_card",...}```）。"""
    import re
    m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(1))
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if isinstance(obj, dict) and obj.get("type") == "create_card" and obj.get("title"):
        return {"title": str(obj["title"])[:200],
                "description": str(obj.get("description") or "")[:10000],
                "workflowHint": str(obj.get("workflow_hint") or "")[:200],
                "projectHint": str(obj.get("project_hint") or "")[:200]}
    return None


def _time_mono() -> float:
    import time as _time
    return _time.monotonic()


def _sse_frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class ConversationStreamEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """回复实时投递视图（连接解耦后 turn 的唯一消费端）。

    GET ?message=<replyId>&from=<chars>——SSE 流：
    - delta：content.text 自 from 起的增量（重连传 from=已收长度，精确接续）；
    - stage：进行中阶段（落库暂存，重连后下一个变化起可续见）；
    - done：终态快照（kind/content/stopReason；finalized 即必定可回放——
      重连/晚到客户端拿到的不是残流而是完整定稿）；
    - error：终态为错误时的归一化错误（随后仍跟一帧 done 收流）。

    视图轮询落库增量（300ms）而非订阅 worker：投递只是展示层，持久状态在
    DB——视图挂了/断了不影响生成，重开即续。ping 帧防代理掐空闲连接。
    """

    POLL_INTERVAL = 0.3
    PING_EVERY = 15.0

    def get(self, request, slug, conversation_id):
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        reply = conv.messages.filter(id=request.GET.get("message"),
                                     role=AgentMessage.Role.AGENT).first()
        if reply is None:
            return Response({"error": "message not found"}, status=404)
        try:
            sent = max(0, int(request.GET.get("from", 0)))
        except (TypeError, ValueError):
            sent = 0
        # 视图最长跟随秒数（0=不限，生产默认）。测试 seam：TestCase 内无法
        # 模拟客户端断开，用显式超时收流；对客户端重连无影响（终态可回放）。
        try:
            deadline = max(0.0, float(request.GET.get("timeout", 0)))
        except (TypeError, ValueError):
            deadline = 0.0
        started = _time_mono()
        reply_id = reply.id

        def view():
            import time as _time
            nonlocal sent
            last_stage = None
            last_ping = _time.monotonic()
            while True:
                m = AgentMessage.objects.filter(id=reply_id).first()
                if m is None:
                    return
                content = m.content or {}
                text = content.get("text") or ""
                if len(text) > sent:
                    yield _sse_frame("delta", {"v": 2, "text": text[sent:], "messageId": m.id})
                    sent = len(text)
                stage = content.get("_stage")
                if stage and stage != last_stage:
                    yield _sse_frame("stage", {"v": 2, **stage})
                    last_stage = stage
                if m.finalized:
                    # 终态定稿快照（剥除 _stage 暂存；错误以独立 error 帧先出）
                    snapshot = {k: v for k, v in content.items() if k != "_stage"}
                    if snapshot.get("error"):
                        yield _sse_frame("error", {"v": 2, **snapshot["error"]})
                    yield _sse_frame("done", {
                        "v": 2, "messageId": m.id,
                        "userMessageId": m.source_user_message or "",
                        "kind": m.kind, "content": snapshot,
                        "stopReason": "stopped" if snapshot.get("interrupted") else ""})
                    return
                if _time.monotonic() - last_ping > self.PING_EVERY:
                    yield ": ping\n\n"
                    last_ping = _time.monotonic()
                if deadline and _time.monotonic() - started > deadline:
                    return
                _time.sleep(self.POLL_INTERVAL)

        from django.http import StreamingHttpResponse
        response = StreamingHttpResponse(view(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response


class ConversationStopEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """停止生成（用户「停止」）：置 stop_requested，worker 在 delta 间隙收敛
    partial 落终态。与断开 SSE 视图不同——视图断开只是不看了，生成继续。"""

    def post(self, request, slug, conversation_id, message_id):
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        updated = AgentMessage.objects.filter(
            id=message_id, conversation=conv, role=AgentMessage.Role.AGENT,
            finalized=False).update(stop_requested=True)
        if not updated:
            return Response({"error": "message not found or finalized"}, status=404)
        return Response({"ok": True}, status=200)


def _inject_confirm_options(confirm: dict, team) -> dict:
    """确认卡创建时注入项目/流程全集（11-23 确认卡升级）：前端下拉数据源。

    数据与 prompt 注入的 _binding_context_block 同源同查询——所见即可选。
    单项目单流程时前端可以不渲染下拉（只读展示）。
    """
    from .models import ProjectTeamBinding, WorkflowVersion
    bindings = ProjectTeamBinding.objects.filter(
        team=team, status=ProjectTeamBinding.Status.ACTIVE,
        workflow_version__isnull=False,
    ).select_related("project", "workflow_version", "workflow_version__workflow")
    if not bindings:
        return confirm
    projects, workflows = [], {}
    for b in bindings[:10]:
        project = b.project
        published = WorkflowVersion.objects.filter(
            workflow__project=project, status=WorkflowVersion.Status.PUBLISHED,
        ).select_related("workflow").order_by("workflow__name", "-version")
        # 同流程多版本全列出（覆盖选择需要按版本挑；新版在前）
        wf_list = [
            {"id": str(v.id), "name": v.workflow.name, "version": v.version}
            for v in published
        ]
        projects.append({
            "id": str(project.id), "name": project.name,
            "boundWorkflowVersionId": str(b.workflow_version.id),
            "boundWorkflowName": b.workflow_version.workflow.name,
        })
        workflows[str(project.id)] = wf_list
    confirm["options"] = {"projects": projects, "workflows": workflows}
    return confirm


class ConversationConfirmEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """确认卡执行（L1 闭环，设计 §2.2.1/§3.4）。

    POST ?action=confirm：走既有建卡闸门（绑定+版本 fail-closed）→ 建卡 →
    signal 自动执行 → 流程卡消息回贴会话；partial（确认卡 description）随卡
    转移——接手员工不从零开始。
    POST ?action=cancel：确认卡作废。
    幂等：已决状态重复提交 → 409。
    """

    def post(self, request, slug, conversation_id, message_id):
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        m = conv.messages.filter(id=message_id, role=AgentMessage.Role.AGENT,
                                 kind=AgentMessage.Kind.CONFIRM_CARD).first()
        if m is None:
            return Response({"error": "confirm card not found"}, status=404)
        state = (m.content.get("confirm") or {}).get("state")
        if state in ("confirmed", "cancelled"):
            return Response(error_payload("confirm_settled", f"already {state}"), status=409)
        action = request.data.get("action")
        if action == "cancel":
            from django.db import transaction
            with transaction.atomic():
                m = conv.messages.select_for_update().get(id=m.id)
                state = (m.content.get("confirm") or {}).get("state")
                if state in ("confirmed", "cancelled"):
                    return Response(error_payload("confirm_settled", f"already {state}"), status=409)
                m.content = {**m.content, "confirm": {**m.content["confirm"], "state": "cancelled"}}
                m.save(update_fields=["content", "updated_at"])
            # 协议 v2 §五：操作响应定点返回更新后的单条消息，前端定点更新不回拉
            return Response({"confirmedCard": _message_json(m, workspace_slug=slug), "state": "cancelled"})

        if action != "confirm":
            return Response({"error": "action must be confirm or cancel"}, status=400)

        # 建卡闸门（11-23 确认卡升级：预设+用户可改+单卡流程覆盖）。
        # 选路顺序：用户显式选择 > agent hint 匹配 > 单项目自动。
        from .models import ProjectTeamBinding, WorkflowVersion
        from plane.db.models.project import Project
        from plane.db.models.issue import Issue
        bound = Project.objects.filter(
            workspace__slug=slug, team_bindings__team=conv.team,
            team_bindings__status=ProjectTeamBinding.Status.ACTIVE,
            team_bindings__workflow_version__isnull=False).distinct()
        card = m.content["confirm"]

        # ① 用户显式选的 projectId（确认卡下拉传来的——最高优先级）
        requested = request.data.get("projectId")
        # ② agent 的 projectHint（按名称模糊匹配绑定项目列表）
        if not requested:
            hint_name = str(card.get("projectHint") or "").strip()
            if hint_name:
                matched = [p for p in bound if hint_name in p.name or p.name in hint_name]
                if len(matched) == 1:
                    requested = str(matched[0].id)
        # ③ 用户选了 / hint 命中了 → 校验在绑定范围内
        if requested:
            project = bound.filter(id=requested).first()
        else:
            project = bound.first() if bound.count() == 1 else None
        if project is None and bound.count() > 1:
            return Response(error_payload("project_ambiguous", "团队绑定多个项目，请指定 projectId"), status=409)
        if project is None:
            return Response(error_payload("project_not_bound", "项目未绑定本团队或未配置流程"), status=409)

        # 流程版本选择（11-23 单卡覆盖）：用户选的 workflowVersionId > agent
        # workflowHint 匹配该项目的已发布流程 > 绑定的默认版本
        wf_override = ""
        requested_wf = request.data.get("workflowVersionId")
        if requested_wf:
            wf_override = str(requested_wf)
        else:
            hint_wf = str(card.get("workflowHint") or "").strip()
            if hint_wf:
                versions = WorkflowVersion.objects.filter(
                    workflow__project=project, status=WorkflowVersion.Status.PUBLISHED,
                ).select_related("workflow").order_by("-version")
                seen, matched_v = set(), None
                for v in versions:
                    if v.workflow.name not in seen:
                        seen.add(v.workflow.name)
                        if hint_wf in v.workflow.name or v.workflow.name in hint_wf:
                            matched_v = v
                            break
                if matched_v and str(matched_v.id) != str(
                        project.team_bindings.filter(
                            status=ProjectTeamBinding.Status.ACTIVE).first().workflow_version_id):
                    wf_override = str(matched_v.id)
        # 建卡、启动执行、确认卡终态和流程卡在同一事务；消息行锁把并发确认
        # 串行化，第二请求必须在任何业务写入前看到已决状态。
        from django.db import transaction
        from .signals import suppress_auto_start
        with transaction.atomic():
            m = conv.messages.select_for_update().get(id=m.id)
            card = m.content["confirm"]
            state = card.get("state")
            if state in ("confirmed", "cancelled"):
                return Response(error_payload("confirm_settled", f"already {state}"), status=409)
            if wf_override:
                binding = ProjectTeamBinding.objects.filter(
                    project=project, status=ProjectTeamBinding.Status.ACTIVE,
                    workflow_version__isnull=False).first()
                if binding is None:
                    return Response(error_payload("project_not_bound", "项目无活跃绑定"), status=409)
                from . import execution as execution_svc
                try:
                    with suppress_auto_start(), transaction.atomic():
                        issue = Issue.objects.create(
                            project=project,
                            name=card["title"][:255],
                            description_html=f"<p>{card['description']}</p>"[:20000],
                            created_by=request.user,
                        )
                        execution_svc.start_execution(
                            issue=issue, binding=binding, user_id=request.user.id,
                            workflow_version_id=wf_override)
                except Exception as exc:
                    from .worker import _normalize_agent_error
                    normalized = getattr(exc, "detail", None) or getattr(exc, "default_detail", None) \
                        or _normalize_agent_error(exc)
                    if isinstance(normalized, dict):
                        code, detail = normalized.get("code"), normalized.get("detail")
                    else:
                        code, detail = getattr(exc, "code", None), str(normalized)
                    # 动态码也必须落在注册表内（错误面契约）；未知码回退 workflow_version_invalid
                    from plane.errors import REGISTRY
                    if code not in REGISTRY:
                        code = "workflow_version_invalid"
                    return Response(error_payload(code, f"按指定流程启动失败：{detail or exc}"),
                                    status=getattr(exc, "status_code", None) or 400)
            else:
                issue = Issue.objects.create(
                    project=project,
                    name=card["title"][:255],
                    description_html=f"<p>{card['description']}</p>"[:20000],
                    created_by=request.user,
                )
            m.content = {**m.content, "confirm": {**card, "state": "confirmed",
                                                  "issueId": str(issue.id)}}
            m.save(update_fields=["content", "updated_at"])
            flow_msg = AgentMessage.objects.create(
                conversation=conv, role=AgentMessage.Role.AGENT,
                kind=AgentMessage.Kind.FLOW_CARD,
                content={"text": "", "card": {"issueId": str(issue.id), "projectId": str(project.id),
                                              "title": issue.name, "status": "已自动开始执行"}})
            conv.last_message_at = dj_tz.now()
            conv.save(update_fields=["last_message_at", "updated_at"])
        # 协议 v2 §五：操作响应定点返回受影响消息快照（确认卡 + 新流程卡），
        # 前端定点更新不回拉
        return Response({
            "confirmedCard": _message_json(m, workspace_slug=slug),
            "flowCard": _message_json(flow_msg, workspace_slug=slug),
            "state": "confirmed",
            "issueId": str(issue.id),
        })


class ConversationShareEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """贴回卡片（§1 #10 产物管理）：会话产出以发起人身份落目标卡评论。

    - 内容 = 来源行（来自与「员工名」的对话）+ markdown→HTML（tables 扩展，
      员工产出的报关草稿等表格保真渲染）
    - 贴到执行中的卡时获 C8-B 增益：agent 阶段间隙自取该卡新评论并采纳
    - actor/created_by = 发起人（用户分享，非 bot 代发）
    """

    def post(self, request, slug, conversation_id, message_id):
        conv = _load_conversation(request, slug, conversation_id)
        if conv is None:
            return Response({"error": "conversation not found"}, status=404)
        m = conv.messages.filter(id=message_id, role=AgentMessage.Role.AGENT).first()
        if m is None or not (m.content or {}).get("text"):
            return Response({"error": "message has no content to share"}, status=404)
        from plane.db.models.issue import Issue, IssueComment
        issue = Issue.objects.filter(
            workspace__slug=slug, id=request.data.get("issueId")).first()
        if issue is None:
            return Response({"error": "issue not found"}, status=404)
        import markdown as _md
        from django.utils.html import escape
        html_body = _md.markdown(m.content["text"], extensions=["tables", "fenced_code", "nl2br"])
        from .agent_directory import resolve_agent_names
        names = resolve_agent_names([conv.agent_member.agent_definition_id], str(conv.workspace_id))
        agent_name = names.get(conv.agent_member.agent_definition_id) or conv.agent_member.role
        comment = IssueComment.objects.create(
            workspace_id=issue.workspace_id, project_id=issue.project_id,
            issue=issue, actor=request.user, created_by=request.user,
            comment_html=(f'<p>📌 来自与「{escape(agent_name)}」的对话</p>{html_body}'))
        # 回执挂载到原消息（Slack forwarded-to 模式，11-18 定案）：content.shared_to
        # 记录目标卡——原消息气泡底部渲染「已分享到《卡名》」标记，上下文清晰、
        # 不产生打断对话流的独立消息；同一条消息多次分享自然叠加
        from django.utils import timezone as _tz
        shared_to = list(m.content.get("sharedTo") or [])
        shared_to.append({"issueId": str(issue.id), "projectId": str(issue.project_id),
                          "title": issue.name, "at": _tz.now().isoformat()})
        m.content = {**m.content, "sharedTo": shared_to}
        m.save(update_fields=["content", "updated_at"])
        # 协议 v2 §五：操作响应定点返回更新后的原消息（含 sharedTo 回执），前端定点更新
        return Response({"commentId": str(comment.id), "issueId": str(issue.id),
                         "issueName": issue.name, "sharedMessage": _message_json(m, workspace_slug=slug)})
