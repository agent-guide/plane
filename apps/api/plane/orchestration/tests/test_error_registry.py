# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""错误面契约测试（错误面设计 §3.2，CI 守门）：

1. 注册表良构：码唯一、字段合法、user_action 枚举内；
2. i18n 契约：每个用户可见码在**全部**语言包目录有键（i18n 全量纪律的机器化）；
3. 信封契约：error_payload 形状（code/error/userAction/retryable/errorId）；
4. 抛码契约：TeamDomainError 拒绝注册表外的码（fail-loud）；
5. 残留契约：编排域与本项目改造过的 core 文件内无 SCREAMING 形态的注册码
   （防回潮——新代码又写大写码）。
"""

import json
import re
from pathlib import Path
from django.test import TestCase

from plane.errors import REGISTRY, RUNTIME_ERROR_CODES, error_payload
from plane.orchestration.services import TeamDomainError
from plane.orchestration.tests.test_worker_endpoints import StartExecutionTestBase

API_ROOT = Path(__file__).resolve().parents[3]          # .../apps/api
LOCALES_DIR = API_ROOT.parents[1] / "packages/i18n/src/locales"

_ACTIONS = {"self", "admin", "retry", "none"}


class RegistryShapeTests(TestCase):
    def test_registry_wellformed(self):
        self.assertGreater(len(REGISTRY), 50)
        for name, s in REGISTRY.items():
            self.assertRegex(name, r"^[a-z][a-z0-9_]*$", name)      # 命名规范
            self.assertNotIn(name.upper(), name)                     # 无 SCREAMING
            self.assertEqual(s.name, name)
            self.assertIn(s.user_action, _ACTIONS, name)
            self.assertIsInstance(s.retryable, bool)
            self.assertTrue(s.detail, name)
            self.assertIn(s.category, {"team", "binding", "workflow", "execution",
                                       "connection", "runtime"})

    def test_runtime_codes_category(self):
        for code in ("rate_limit", "timeout", "empty_reply", "not_deployed",
                     "configuration_error", "agent_error", "branch_unmatched"):
            self.assertIn(code, RUNTIME_ERROR_CODES)

    def test_i18n_key_naming(self):
        from plane.errors import i18n_key
        self.assertEqual(i18n_key("not_deployed"), "agent_teams_error_not_deployed")


class I18nContractTests(TestCase):
    """用户可见码 × 全部语言包必须有键——19/21/22 包纪律的机器化（缺键即红）。"""

    def test_every_user_visible_code_has_key_in_every_locale(self):
        self.assertTrue(LOCALES_DIR.is_dir(), f"locales dir missing: {LOCALES_DIR}")
        locales = [d.name for d in LOCALES_DIR.iterdir() if d.is_dir()]
        self.assertGreaterEqual(len(locales), 20)
        from plane.errors import i18n_key, user_visible_codes
        missing = []
        for loc in locales:
            f = LOCALES_DIR / loc / "agent-teams.json"
            self.assertTrue(f.is_file(), f"{loc} lacks agent-teams.json")
            data = json.loads(f.read_text())
            for code in user_visible_codes():
                key = i18n_key(code)
                if not str(data.get(key) or "").strip():
                    missing.append(f"{loc}:{key}")
        self.assertEqual(missing, [], f"缺 {len(missing)} 个语言键: {missing[:10]}...")


class EnvelopeContractTests(TestCase):
    def test_team_domain_error_rejects_unregistered_code(self):
        with self.assertRaises(KeyError):
            TeamDomainError("no_such_code_ever")

    def test_team_domain_error_pulls_status_from_registry(self):
        exc = TeamDomainError("agent_team_not_found")
        self.assertEqual(exc.status, 404)
        self.assertEqual(exc.user_action, "none")
        exc2 = TeamDomainError("rate_limit"[:0] + "agent_team_quota_exceeded")
        self.assertEqual(exc2.status, 409)
        self.assertEqual(exc2.user_action, "admin")

    def test_error_payload_shape(self):
        p = error_payload("workflow_version_not_published")
        self.assertEqual(set(p), {"code", "error", "userAction", "retryable", "errorId"})
        self.assertEqual(p["code"], "workflow_version_not_published")
        self.assertRegex(p["errorId"], r"^[0-9a-f]{12}$")
        self.assertEqual(p["userAction"], "admin")
        self.assertFalse(p["retryable"])

    def test_error_payload_rejects_unregistered_code(self):
        with self.assertRaises(KeyError):
            error_payload("no_such_code_ever")


class FrontendContractTests(TestCase):
    """前端 AgentErrorCode 联合类型与「注册表运行时码中的用户可见集」逐码一致
    （代码生成的轻量等价物——单仓内直接对源码断言，漂移即红；
    运维码如 gateway_rejected/internal_call_failed 不进前端类型）。"""

    def test_ts_agent_error_code_union_matches_registry(self):
        from plane.errors import REGISTRY
        expected = {n for n, s in REGISTRY.items()
                    if s.category == "runtime" and s.user_visible}
        web_root = API_ROOT.parents[1] / "apps/web"
        svc = web_root / "core/services/agent-teams/orchestration.service.ts"
        self.assertTrue(svc.is_file(), f"missing {svc}")
        text = svc.read_text()
        m = re.search(r"export type AgentErrorCode\s*=\s*\n((?:\s*\|[^\n]+)+);", text)
        self.assertIsNotNone(m, "AgentErrorCode union not found")
        ts_codes = set(re.findall(r'"([a-z_]+)"', m.group(1)))
        self.assertEqual(ts_codes, expected,
                         f"TS/注册表漂移: TS-only={ts_codes - expected}, "
                         f"registry-only={expected - ts_codes}")


class EnvelopeIntegrationTests(TestCase):
    """API 级信封契约（真实 HTTP 出口，非 error_payload 单元）：前端消费的
    形状必须在端点上验证——code/userAction/retryable/errorId 齐全、errorId
    每次响应唯一。"""

    def _setup_conflict(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        from plane.db.models.workspace import Workspace, WorkspaceMember
        import uuid as _uuid
        tag = _uuid.uuid4().hex[:8]
        User = get_user_model()
        client = Client()
        owner = User.objects.create_user(email=f"env-{tag}@test.io", username=f"env-{tag}")
        ws = Workspace.objects.create(name="envws", slug=f"env-{tag}", owner=owner)
        WorkspaceMember.objects.create(workspace=ws, member=owner, role=20)
        client.force_login(owner)
        # 同名团队冲突（agent_team_name_conflict）作被测端点。
        # savepoint 包裹：TestCase 单事务下 IntegrityError 若逃逸会毒化事务
        #（PG aborted），每请求一个保存点可回滚恢复（生产 autocommit 无此问题）
        from django.db import transaction
        r = None
        for _ in range(2):
            with transaction.atomic():
                r = client.post(f"/api/workspaces/{ws.slug}/agent-teams/",
                                {"name": "同名团队"}, content_type="application/json")
        return r

    def test_http_endpoint_returns_full_envelope(self):
        r = self._setup_conflict()
        self.assertEqual(r.status_code, 409, r.content)
        body = r.json()
        self.assertEqual(body["code"], "agent_team_name_conflict")
        self.assertEqual(body["userAction"], "self")
        self.assertIs(body["retryable"], False)
        self.assertRegex(body["errorId"], r"^[0-9a-f]{12}$")
        self.assertTrue(body["error"])

    def test_error_id_unique_per_response(self):
        ids = set()
        for _ in range(3):
            body = self._setup_conflict().json()
            ids.add(body["errorId"])
        self.assertEqual(len(ids), 3)


class ReconcileFallbackTests(StartExecutionTestBase):
    """对账 frozen 版本回退分支：快照指向已删除版本 → 回退 binding 当前版本
    （不能因快照悬空而 KeyError/查不到 DAG）。"""

    def test_frozen_version_deleted_falls_back_to_binding(self):
        from unittest import mock

        from plane.orchestration.execution import start_execution
        from plane.orchestration.models import WorkItemExecution
        from plane.orchestration import worker, dag_publication

        started = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        WorkItemExecution.objects.filter(id=started.id).update(
            frozen_context=dict(started.frozen_context, workflowVersionId="00000000-dead-0000-0000-000000000000"),
            engine_run_ref=started.id, business_status="running")

        binding_dag = dag_publication.dag_id(
            self.version.workflow_id, self.version.version)
        fake_client = mock.Mock()
        fake_client._request.return_value = {"state": "running"}
        with mock.patch.object(worker, "airflow_client_from_env", return_value=fake_client), \
             mock.patch.object(worker, "_post_internal_event") as post_event:
            worker.reconcile_runs_once()
        # 回退到 binding 当前版本的 dag（不抛、不 404 静默漏结算）
        path = fake_client._request.call_args[0][1]
        self.assertIn(binding_dag, path)
        post_event.assert_not_called()  # run 仍 running → 不投终态


class ScreamingResidueTests(TestCase):
    """改造面（编排域 + 本批 core 文件）内不得再出现注册码的 SCREAMING 形态。"""

    def test_no_screaming_registered_codes_in_sources(self):
        legal_upper = {s.name.upper() for s in REGISTRY.values()}
        pattern = re.compile(r'"([A-Z][A-Z0-9_]{4,})"')
        targets = list((API_ROOT / "plane/orchestration").rglob("*.py")) + [
            API_ROOT / "plane/app/views/issue/base.py",
            API_ROOT / "plane/app/views/workspace/draft.py",
            API_ROOT / "plane/api/views/issue.py",
        ]
        residue = []
        for f in targets:
            for i, line in enumerate(f.read_text().splitlines(), 1):
                for m in pattern.finditer(line):
                    if m.group(1) in legal_upper:
                        residue.append(f"{f.name}:{i}:{m.group(1)}")
        self.assertEqual(residue, [], f"SCREAMING 残留（应使用注册表小写码）: {residue[:10]}")
