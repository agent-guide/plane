# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""并发竞态测试（批 2，2026-12-04）：取消 vs 引擎终态的丢更新防护。

模拟真实竞态：两个调用方各自读到同一版本的执行（一个取消、一个完成），
后写者必须被 409 拒绝——而不是静默覆盖先写者的终态。
"""

from django.test import TestCase

from django.contrib.auth import get_user_model
from plane.db.models.workspace import Workspace
from plane.db.models.project import Project
from plane.db.models.issue import Issue, IssueSequence
from plane.orchestration import services
from plane.orchestration.models import (
    WorkflowDefinition, WorkflowVersion, ProjectTeamBinding, WorkItemExecution,
)
from plane.orchestration.execution import transition_execution, cancel_execution
from plane.orchestration.services import TeamDomainError

User = get_user_model()


def _mk_execution() -> WorkItemExecution:
    owner = User.objects.create_user(email="cc@t.io", username="cc")
    ws = Workspace.objects.create(name="ccws", slug="ccws-orch", owner=owner)
    team = services.create_team(workspace_id=ws.id, user_id=owner.id, is_admin=True, name="并发团队")
    services.add_member(team=team, user_id=owner.id, is_admin=True, kind="human", role="dev", user_ref=owner.id)
    services.activate_team(team=team, user_id=owner.id, is_admin=True)
    project = Project.objects.create(name="ccp", identifier="CCP", workspace=ws)
    wf = WorkflowDefinition.objects.create(name="wf", project=project)
    wv = WorkflowVersion.objects.create(workflow=wf, version=1, definition={"nodes": [], "edges": []})
    ProjectTeamBinding.objects.create(team=team, project=project, workflow_version=wv,
                                      status=ProjectTeamBinding.Status.ACTIVE)
    issue = Issue.objects.create(name="并发卡", project=project, workspace=ws)
    IssueSequence.objects.create(project=project, issue=issue, sequence=1)
    return WorkItemExecution.objects.create(
        issue=issue, binding=ProjectTeamBinding.objects.get(project=project),
        business_status="running",
    )


class ConcurrencyRaceTest(TestCase):
    def test_cancel_vs_engine_complete_no_lost_update(self):
        """取消与引擎完成并发：后写者 409，先写者的终态不被覆盖。"""
        ex = _mk_execution()
        # 两个调用方各自读到同一版本（并发窗口的实态）
        cancel_view = WorkItemExecution.objects.get(id=ex.id)
        engine_side = WorkItemExecution.objects.get(id=ex.id)

        # 引擎先完成（CAS 成功）
        done = transition_execution(execution=engine_side, target="completed", event_id="evt-race")
        self.assertEqual(done.business_status, "completed")

        # 取消方此刻才写——持有的还是旧版本，必须 409 而非覆盖
        with self.assertRaises(TeamDomainError) as ctx:
            cancel_execution(execution=cancel_view)
        self.assertEqual(ctx.exception.status, 409)

        # 库里终态仍是 completed（没被覆盖成 cancelled）
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "completed", "引擎终态被取消盲覆盖 = 丢更新")

    def test_transition_vs_transition_no_lost_update(self):
        """主转移自身 CAS 的回归验证：两个转移并发，后者 409。"""
        ex = _mk_execution()
        a = WorkItemExecution.objects.get(id=ex.id)
        b = WorkItemExecution.objects.get(id=ex.id)
        first = transition_execution(execution=a, target="waiting_human", event_id="e1")
        self.assertEqual(first.business_status, "waiting_human")
        with self.assertRaises(TeamDomainError):
            transition_execution(execution=b, target="cancelled", event_id="e2")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "waiting_human")
