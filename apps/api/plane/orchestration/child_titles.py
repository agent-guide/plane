# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行子卡标题：确定性兜底 + 首次创建时一次 AI 优化。"""
from __future__ import annotations

import json
import logging
import re

from django.db import transaction
from django.utils.html import strip_tags

from .execution_context import frozen_definition
from .models import ExecutionIssueLink
from .node_runtime import NodeRuntimeRecord

logger = logging.getLogger("plane.orchestration.child_titles")


def clean_generated_title(raw: str, *, fallback: str) -> str:
    """只接受单行、短、可展示的任务名称；无有效内容时不改名。"""
    title = str(raw or "").strip().splitlines()[0].strip() if str(raw or "").strip() else ""
    title = title.strip("\"'“”‘’`「」 ")
    title = re.sub(r"^(?:标题|任务标题|子任务|分支任务)\s*[:：]\s*", "", title)
    title = title.strip("\"'“”‘’`「」 ")
    title = title[:80].strip()
    return "" if not title or title == fallback else title


def handle_child_title(*, link_id: str, execution_id: str, expected_title: str) -> None:
    """后台优化失败不影响业务；任务上浮失败，原确定性标题始终可用。"""
    link = ExecutionIssueLink.objects.select_related(
        "issue", "execution__issue", "execution__binding__team").filter(id=link_id).first()
    if (link is None or str(link.execution_id) != execution_id or link.issue.name != expected_title
            or link.execution.business_status in ("completed", "failed", "cancelled")):
        return
    execution = link.execution
    definition = frozen_definition(execution)
    node = next((item for item in definition.get("nodes", []) if item.get("key") == link.node_key), {})
    agent_id = str(node.get("expertId") or "") if node.get("type") == "ai" else ""
    if not agent_id:
        member = execution.binding.team.members.filter(kind="agent", enabled=True).order_by("sequence", "created_at").first()
        agent_id = str(member.agent_definition_id or "") if member else ""
    if not agent_id:
        return
    from .graph_utils import ancestors
    ancestor_keys = ancestors(definition, link.node_key)
    upstream = [record for record in execution.node_records.filter(
        node_key__in=ancestor_keys, status=NodeRuntimeRecord.Status.SUCCESS).order_by("created_at")]
    upstream_output = "\n".join(str((record.result or {}).get("output") or "") for record in upstream)[-4000:]
    branch = next((edge for edge in definition.get("edges", []) if edge.get("target") == link.node_key), {})
    context = {
        "主工作项": execution.issue.name,
        "主工作项说明": strip_tags(execution.issue.description_html or "")[:2000],
        "分支名称": expected_title,
        "分支说明": str(branch.get("description") or "")[:1000],
        "首个步骤": str(node.get("name") or link.node_key),
        "首步工作": str(node.get("message") or node.get("prompt") or "")[:2000],
        "上游产出": upstream_output,
    }
    prompt = (
        "请为一条并行工作分支创建具体、清晰的工作项标题。标题必须表达要完成的事情，"
        "沿用输入语言，不要解释，不要引号，不要 Markdown，只输出一行，最多 40 个字符。"
        "不要写“子任务”“分支”“Agent”等流程术语，不要虚构输入中没有的编号或事实。\n"
        + json.dumps(context, ensure_ascii=False))
    from .worker import invoke_agent_node
    try:
        reply = invoke_agent_node(
            agent_definition_id=agent_id, prompt=prompt,
            session_hint=f"child-title:{link.id}", idle_timeout=60.0, total_timeout=120.0,
            workspace_id=str(execution.issue.workspace_id), run_id=f"child-title:{link.id}")
    except Exception:
        logger.exception("子卡 AI 标题生成失败，保留确定性标题 link=%s", link.id)
        raise
    title = clean_generated_title(reply, fallback=expected_title)
    if not title:
        if clean_generated_title(reply, fallback="") == expected_title:
            return  # 模型确认原标题已经合适，是有效完成而非空响应。
        from .agent_turn import AgentTurnError
        logger.error("子卡 AI 标题响应为空或不可用 link=%s", link.id)
        raise AgentTurnError("empty_reply", "Child title generation returned no usable title")
    with transaction.atomic():
        current = ExecutionIssueLink.objects.select_for_update().select_related("issue").get(id=link.id)
        if str(current.execution_id) != execution_id or current.issue.name != expected_title:
            logger.info("子卡已被重做或用户改名，放弃 AI 标题覆盖 link=%s", link.id)
            return
        from plane.db.models import Issue
        updated = Issue.objects.filter(id=current.issue_id, name=expected_title).update(name=title)
        if not updated:
            logger.info("子卡标题并发变化，放弃 AI 标题覆盖 link=%s", link.id)
