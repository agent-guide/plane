# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""阶段 1 数据层（12-07 执行看板消息流）：attempts 每轮快照 + 评论已读。

- snapshot_attempt：重跑前快照当前轮（output/trace/status + reason + trigger），
  reset 主行 trace/result/status 开始新轮
- 三触发点（驳回重做 / 求助答复 / 失败重试）各自 reason 正确、attempt+1
- supplement_entries 标记被读评论的 agent_read_at（插话回执）
"""

import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone as dj_tz

from plane.db.models.workspace import Workspace
from plane.db.models.project import Project
from plane.db.models.issue import Issue, IssueComment
from plane.orchestration.node_runtime import (
    AttemptReason, NodeRuntimeRecord, snapshot_attempt)

User = get_user_model()


class SnapshotAttemptTests(TestCase):
    def _record(self, **kw):
        return NodeRuntimeRecord(
            execution_id=kw.get("execution_id"),
            node_key="n_1",
            attempt=kw.get("attempt", 1),
            status=kw.get("status", NodeRuntimeRecord.Status.SUCCESS),
            result=kw.get("result", {"output": "旧产出"}),
            trace=kw.get("trace", [{"k": "tool", "name": "t1"}]),
        )

    def test_snapshot_captures_current_round_and_resets(self):
        rec = self._record()
        new_attempt = snapshot_attempt(rec, reason=AttemptReason.REDO_REJECT, trigger="驳回意见")
        self.assertEqual(new_attempt, 2)
        self.assertEqual(rec.attempt, 2)
        self.assertEqual(rec.status, NodeRuntimeRecord.Status.RUNNING)
        self.assertEqual(rec.trace, [])          # reset
        self.assertEqual(rec.result, {})          # reset
        snaps = rec.attempts
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]["attempt"], 1)
        self.assertEqual(snaps[0]["output"], "旧产出")
        self.assertEqual(snaps[0]["trace"], [{"k": "tool", "name": "t1"}])
        self.assertEqual(snaps[0]["reason"], AttemptReason.REDO_REJECT)
        self.assertEqual(snaps[0]["trigger"], "驳回意见")
        self.assertIn("finished_at", snaps[0])

    def test_trigger_truncated_to_2000(self):
        rec = self._record()
        snapshot_attempt(rec, reason=AttemptReason.ASK_ANSWER, trigger="x" * 3000)
        self.assertEqual(len(rec.attempts[0]["trigger"]), 2000)

    def test_multi_round_accumulates_in_order(self):
        rec = self._record(attempt=1)
        snapshot_attempt(rec, reason=AttemptReason.ASK_ANSWER, trigger="r1")
        rec.result = {"output": "第二轮产出"}
        snapshot_attempt(rec, reason=AttemptReason.REDO_REJECT, trigger="r2")
        self.assertEqual([s["attempt"] for s in rec.attempts], [1, 2])
        self.assertEqual([s["reason"] for s in rec.attempts],
                         [AttemptReason.ASK_ANSWER, AttemptReason.REDO_REJECT])
        self.assertEqual(rec.attempt, 3)


class CommentReadMarkTests(TestCase):
    """插话回执：supplement_entries 返回评论时标记 agent_read_at。"""

    def setUp(self):
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "steer-token"
        self.owner = User.objects.create_user(email="rd@test.io", username="rd")
        self.ws = Workspace.objects.create(name="rd", slug="read-orch", owner=self.owner)
        self.project = Project.objects.create(name="rdp", identifier="READ1", workspace=self.ws, created_by=self.owner)
        self.issue = Issue.objects.create(workspace=self.ws, project=self.project, name="rd card", created_by=self.owner)

    def _comment(self, text):
        return IssueComment.objects.create(
            workspace=self.ws, project=self.project, issue=self.issue,
            actor=self.owner, created_by=self.owner, comment_html=f"<p>{text}</p>")

    def test_read_marks_agent_read_at(self):
        from plane.orchestration.supplement_access import supplement_entries
        c = self._comment("补充的毛重 480")
        entries = supplement_entries(self.issue)
        self.assertEqual(len(entries), 1)
        c.refresh_from_db()
        self.assertIsNotNone(c.agent_read_at)

    def test_read_is_idempotent_first_read_kept(self):
        from plane.orchestration.supplement_access import supplement_entries
        c = self._comment("第一次读到")
        first = dj_tz.now()
        IssueComment.objects.filter(id=c.id).update(agent_read_at=first)
        supplement_entries(self.issue)
        c.refresh_from_db()
        self.assertEqual(c.agent_read_at, first)  # 已读过，不覆盖首次时间

    def test_bot_comment_not_marked(self):
        from plane.orchestration.supplement_access import supplement_entries
        bot = User.objects.create_user(email="bot@test.io", username="bot", is_bot=True)
        c = IssueComment.objects.create(
            workspace=self.ws, project=self.project, issue=self.issue,
            actor=bot, created_by=bot, comment_html="<p>bot 回执</p>")
        supplement_entries(self.issue)
        c.refresh_from_db()
        self.assertIsNone(c.agent_read_at)  # bot 评论不进补料，不标已读
