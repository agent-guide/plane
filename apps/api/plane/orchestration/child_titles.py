# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行子卡标题的第三段：父任务｜分支节点 之外，由 AI 补一句关键信息（可空）。

12-29 定案：标题骨架（父任务标题｜分支节点）在建卡时一次成型、永远稳定；
AI 只生成第三段（业务单号、客户、核心事项），不合法或没有值得补的信息就只留
两段。失败不影响业务，两段标题始终可用、风格一致。
"""
from __future__ import annotations

import json
import logging
import re

from django.db import transaction
from django.utils.html import strip_tags

from .child_issues import compose_child_title, is_redundant_extra
from .execution_context import frozen_definition
from .models import ExecutionIssueLink
from .node_runtime import NodeRuntimeRecord

logger = logging.getLogger("plane.orchestration.child_titles")

EXTRA_MAX = 20


def clean_generated_extra(raw: str, *, parent: str, branch: str) -> str:
    """只接受单行、不超过 20 字、不与父标题/分支名重复的补充信息；否则放弃第三段。"""
    text = str(raw or "").strip()
    line = text.splitlines()[0].strip() if text else ""
    line = line.strip("\"'“”‘’`「」 ")
    line = re.sub(r"^(?:标题|任务标题|子任务|分支任务|补充信息|补充)\s*[:：]\s*", "", line)
    line = " ".join(line.replace("｜", " ").split()).strip("\"'“”‘’`「」 ")
    if not line:
        return ""
    if is_redundant_extra(line, parent=parent, branch=branch):
        return ""
    # 超长不整段丢弃：按上限截断（带省略号），仍保留业务信息；复读才拒收。
    return line if len(line) <= EXTRA_MAX else line[:EXTRA_MAX - 1] + "…"


def handle_child_title(*, link_id: str, execution_id: str, expected_title: str) -> None:
    """后台生成第三段；失败保留两段标题。用户已改名或执行已终态就不再动。"""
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
    branch_edge = next((edge for edge in (definition.get("edges") or [])
                        if edge.get("target") == link.node_key), {})
    branch_label = str(branch_edge.get("label") or "").strip()
    node_name = str(node.get("name") or link.node_key)
    parent = str(execution.issue.name or "")
    branch = branch_label or node_name
    from .graph_utils import ancestors
    ancestor_keys = ancestors(definition, link.node_key)
    upstream = [record for record in execution.node_records.filter(
        node_key__in=ancestor_keys, status=NodeRuntimeRecord.Status.SUCCESS).order_by("created_at")]
    upstream_output = "\n".join(str((record.result or {}).get("output") or "") for record in upstream)[-4000:]
    context = {
        "父任务标题": parent,
        "父任务说明": strip_tags(execution.issue.description_html or "")[:2000],
        "分支名称": branch,
        "分支说明": str(branch_edge.get("description") or "")[:1000],
        "首个步骤": node_name,
        "首步工作": str(node.get("message") or node.get("prompt") or "")[:2000],
        "上游产出": upstream_output,
    }
    prompt = (
        f"请为这条并行工作分支的标题生成第三段：一句不超过 {EXTRA_MAX} 字的关键信息归纳。"
        "这是纯文字任务：只输出一行纯文本，**不要调用任何工具**（输入里已经给你需要的全部信息），"
        "不要解释，不要引号，不要 Markdown，不要写“子任务”“分支”“Agent”等流程术语。"
        "优先业务单号、客户名、核心事项，必须给出一句，不允许输出空。"
        "标题前两段（父任务标题、分支名称）已经确定，不要重复或复述它们。"
        "正例：「SEAF-20261229-0002」「先导微电子进口清关」「核对并补录报关要素」。"
        "反例（不得这样输出）：把分支名称换个说法再写一遍、把整段任务说明抄进来、输出多句话。"
        "不要虚构输入中没有的编号或事实。\n"
        + json.dumps(context, ensure_ascii=False))
    from .worker import invoke_agent_node
    try:
        reply = invoke_agent_node(
            agent_definition_id=agent_id, prompt=prompt,
            session_hint=f"child-title:{link.id}", idle_timeout=60.0, total_timeout=120.0,
            workspace_id=str(execution.issue.workspace_id), run_id=f"child-title:{link.id}")
    except Exception:
        logger.exception("子卡标题第三段生成失败，保留确定性归纳 link=%s", link.id)
        raise
    extra = clean_generated_extra(reply, parent=parent, branch=branch)
    if not extra:
        if not str(reply or "").strip():
            from .agent_turn import AgentTurnError
            logger.error("子卡标题第三段响应为空 link=%s", link.id)
            raise AgentTurnError("empty_reply", "Child title extra generation returned an empty reply")
        # 被拒的原话留痕（截断）：调提示词要看真实输出，不靠猜。保留确定性归纳，不改标题。
        logger.warning("子卡标题第三段被拒，保留确定性归纳 link=%s 原话：%s", link.id, str(reply).strip()[:120])
        return
    title = compose_child_title(
        parent_title=parent, branch_label=branch_label, node_name=node_name, custom=extra)
    if title == expected_title:
        return
    with transaction.atomic():
        current = ExecutionIssueLink.objects.select_for_update().select_related("issue").get(id=link.id)
        if str(current.execution_id) != execution_id or current.issue.name != expected_title:
            logger.info("子卡已被重做或用户改名，放弃第三段覆盖 link=%s", link.id)
            return
        from plane.db.models import Issue
        updated = Issue.objects.filter(id=current.issue_id, name=expected_title).update(name=title)
        if not updated:
            logger.info("子卡标题并发变化，放弃第三段覆盖 link=%s", link.id)
