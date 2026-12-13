# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""团队概览「成员工作量」端点测试（agent-teams-ui-redesign 12-12 §7.3）。

归因口径（数据实态）：执行完成时 current_member 被摘牌置空——
- agent 成员：按流程定义的节点归属统计节点 success/进行中；
- 人类成员：按 BusinessApproval.answered_by 统计审批处理数；
- 列表覆盖团队全员（含零工作量成员）；非定义归属的节点不计入。

测试注意：force_login 必须在每个测试内调用——TestCase 事务回滚会把
setUp 里创建的会话行一并回滚，后续测试全 401（实证）。
"""

from django.contrib.auth import get_user_model
from django.test import override_settings

from plane.db.models.issue import Issue
from plane.orchestration.models import (
    AgentTeamMember,
    BusinessApproval,
    NodeRuntimeRecord,
)

from .test_agent_ask import AgentAskTestBase

User = get_user_model()


@override_settings()
class MemberWorkloadTests(AgentAskTestBase):
    def setUp(self):
        self.ex = self._running_execution()  # binding + issue + agent 成员在牌
        self.member_agent = AgentTeamMember.objects.filter(team=self.team, kind="agent").first()
        self.member_human = AgentTeamMember.objects.filter(team=self.team, kind="human").first()

    def _login(self):
        self.client.force_login(self.owner)

    def _url(self):
        return (f"/api/workspaces/{self.ws.slug}"
                f"/agent-teams/{self.team.id}/member-workload/")

    def _get_items(self):
        r = self.client.get(self._url())
        if r.status_code != 200:
            self.fail(f"HTTP {r.status_code}: {r.content[:200]}")
        return r.json()

    def _node(self, execution, node_key="n_doc_0", status="success"):
        return NodeRuntimeRecord.objects.create(
            execution=execution, node_key=node_key, status=status)

    def test_agent_member_success_counted(self):
        """agent 成员工作量按节点定义归属：节点 success → 完成计数。"""
        self._login()
        self._node(self.ex, "analyze_0", status="success")
        items = {i["memberId"]: i for i in self._get_items()}
        self.assertEqual(len(items), 2)  # 团队全员（human + agent）
        agent_entry = items[str(self.member_agent.id)]
        self.assertEqual(agent_entry["kind"], "agent")
        self.assertEqual(agent_entry["completed"], 1)
        self.assertEqual(agent_entry["inProgress"], 0)

    def test_agent_name_fallback_chain(self):
        """目录无该 agent 注册时 name 走兜底链：definition_id 尾段 → role，绝不返回空。"""
        self._login()
        items = {i["memberId"]: i for i in self._get_items()}
        agent_entry = items[str(self.member_agent.id)]
        self.assertTrue(agent_entry["name"], "agent name 兜底链不允许返回空/None")

    def test_agent_member_running_counted(self):
        """节点 running → 进行中计数（节点记录 (execution, node_key) 唯一，
        不能与 success 同 key 共存——分用例验证）。"""
        self._login()
        self._node(self.ex, "analyze_0", status="running")
        items = {i["memberId"]: i for i in self._get_items()}
        agent_entry = items[str(self.member_agent.id)]
        self.assertEqual(agent_entry["inProgress"], 1)
        self.assertEqual(agent_entry["completed"], 0)

    def test_human_member_approval_attribution(self):
        """人类成员工作量按审批处理数统计（answered_by 归因）。"""
        self._login()
        BusinessApproval.objects.create(
            execution=self.ex, node_ref="analyze_0", question="确认？",
            result=BusinessApproval.Result.APPROVED, answered_by=self.owner,
        )
        items = {i["memberId"]: i for i in self._get_items()}
        human_entry = items[str(self.member_human.id)]
        self.assertEqual(human_entry["completed"], 1)

    def test_roster_includes_zero_workload_members(self):
        """零工作量成员也在列表（完整「每人干了多少工作」视图）。"""
        self._login()
        items = {i["memberId"]: i for i in self._get_items()}
        zero = [i for i in items.values()
                if i["inProgress"] == 0 and i["completed"] == 0]
        self.assertGreaterEqual(len(zero), 1)

    def test_non_definition_nodes_not_counted(self):
        """非定义归属的节点记录不计入（节点→成员映射缺失即跳过）。"""
        self._login()
        self._node(self.ex, "n_unknown_0", status="success")  # 定义里无此节点
        items = {i["memberId"]: i for i in self._get_items()}
        agent_entry = items[str(self.member_agent.id)]
        self.assertEqual(agent_entry["completed"], 0)

    def test_requires_workspace_membership(self):
        """非工作区成员 403/404（授权）。"""
        outsider = User.objects.create_user(email="out2@test.io", username="out2")
        client = self.client_class()
        client.force_login(outsider)
        r = client.get(self._url())
        self.assertIn(r.status_code, (403, 404))
