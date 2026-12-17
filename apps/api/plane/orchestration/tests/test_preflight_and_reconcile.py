# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""P1 回归（错误面设计 §4.2 预检 + §5 对账版本号）：

- 启动预检：名册 agent 无 active 部署 → 当场 409 not_deployed（不再 33 秒
  静默失败，12-03 阿里云事故入口）；网关不可达（None）→ 降级放行。
- 对账版本：断点续跑钉版/单卡覆盖执行按 frozen_context 解析 DAG，
  不再查错版本导致终态永不收口。
"""

from unittest import mock

from plane.orchestration.models import WorkItemExecution
from plane.orchestration.services import TeamDomainError
from plane.orchestration.execution import start_execution
from plane.orchestration.tests.test_worker_endpoints import StartExecutionTestBase

AGENT = "agent:t1:analyst"


class PreflightDeploymentTests(StartExecutionTestBase):
    def test_missing_deployment_rejected_at_start(self):
        with mock.patch(
            "plane.orchestration.agent_directory.missing_deployments",
            return_value={AGENT},
        ), mock.patch(
            "plane.orchestration.agent_directory.resolve_agent_names",
            return_value={AGENT: "报关员"},
        ):
            with self.assertRaises(TeamDomainError) as ctx:
                start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(ctx.exception.code, "not_deployed")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.user_action, "admin")
        self.assertIn("报关员", ctx.exception.message)
        # 未创建执行行（fail-fast：无残留半启动状态）
        self.assertFalse(WorkItemExecution.objects.filter(issue=self.issue).exists())

    def test_gateway_unreachable_degrades_to_pass(self):
        with mock.patch(
            "plane.orchestration.agent_directory.missing_deployments",
            return_value=None,
        ):
            ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(ex.business_status, "queued")

    def test_internal_router_never_degrades_availability_check(self):
        self.version.definition["nodes"].append({
            "key": "route_9", "type": "condition", "internalRouter": True,
            "expertId": "agent:t1:workflow-router",
        })
        self.version.save(update_fields=["definition"])
        with mock.patch("plane.orchestration.agent_directory.missing_deployments", return_value=None):
            with self.assertRaises(TeamDomainError) as ctx:
                start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(ctx.exception.code, "not_deployed")
        self.assertIn("availability could not be verified", ctx.exception.message)
        self.assertFalse(WorkItemExecution.objects.filter(issue=self.issue).exists())

    def test_all_deployed_proceeds(self):
        with mock.patch(
            "plane.orchestration.agent_directory.missing_deployments",
            return_value=set(),
        ):
            ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(ex.business_status, "queued")

    def test_preflight_scoped_to_workflow_agents_only(self):
        """预检只校验流程引用的 agent（12-06 修复）：团队里另有未部署的 agent
        不应阻断本流程（每卡流程可不同）。"""
        from plane.orchestration import services as _svc
        # 团队加一个流程未引用的 agent（无部署）
        _svc.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                        kind="agent", role="analyst", agent_definition_id="agent:t1:unused")
        captured = {}

        def capture(ids, ws_id):
            captured["ids"] = list(ids)
            return set()

        with mock.patch(
            "plane.orchestration.agent_directory.missing_deployments", side_effect=capture
        ):
            ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(ex.business_status, "queued")
        # 只含流程引用的 agent，不含团队里的 unused
        self.assertEqual(captured["ids"], [AGENT])


class ReconcileFrozenVersionTests(StartExecutionTestBase):
    """对账按 frozen 版本拼 dag_id（不查 binding 当前版本）。"""

    def _execution_with_frozen_version(self, frozen_vid) -> WorkItemExecution:
        started = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        WorkItemExecution.objects.filter(id=started.id).update(
            frozen_context=dict(started.frozen_context, workflowVersionId=str(frozen_vid)),
            engine_run_ref=started.id, business_status="running")
        return WorkItemExecution.objects.get(id=started.id)

    def test_reconcile_resolves_dag_from_frozen_context(self):
        # frozen 版本 ≠ 绑定当前版本（workflow_id/version 不同 → dag_id 不同）
        from plane.orchestration.models import WorkflowDefinition
        from plane.orchestration import workflows as wf_svc
        from .canvas import CANVAS_SINGLE
        wf2 = WorkflowDefinition.objects.create(
            project=self.project, name="钉版流程", created_by=self.owner)
        wf_svc.update_draft(workflow=wf2, user_id=self.owner.id, draft=CANVAS_SINGLE)
        wf_svc.save_draft_version(workflow=wf2, user_id=self.owner.id)
        v2 = wf_svc.finish_publish(
            version=wf_svc.start_publish(workflow=wf2, user_id=self.owner.id),
            engine_deploy_ref={"dag": "y"})
        self.assertNotEqual((v2.workflow_id, v2.version), (self.version.workflow_id, self.version.version))
        ex = self._execution_with_frozen_version(v2.id)

        from plane.orchestration import dag_publication
        expected_dag = dag_publication.dag_id(v2.workflow_id, v2.version)
        wrong_dag = dag_publication.dag_id(self.version.workflow_id, self.version.version)
        self.assertNotEqual(expected_dag, wrong_dag)

        from plane.orchestration import worker
        fake_client = mock.Mock()
        fake_client._request.return_value = {"state": "success"}
        with mock.patch.object(worker, "airflow_client_from_env", return_value=fake_client), \
             mock.patch.object(worker, "_post_internal_event") as post_event:
            worker.reconcile_runs_once()
        path = fake_client._request.call_args[0][1]
        self.assertIn(expected_dag, path)
        self.assertNotIn(wrong_dag, path)
        post_event.assert_called_once()
