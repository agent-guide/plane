# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行平台连接注册表 + 工作区绑定测试（2026-12-02 多平台定案）。

关键语义：绑定=员工住址（终身不可改）；清单 env 维护不入库；
未配置清单时沿用 AGWMNGR_* 单连接（部署零改动）。
"""
import json

from django.test import TestCase, override_settings

from plane.orchestration import platform_connections as pc
from plane.orchestration.models import WorkspaceOrchestrationBinding


def _reset(monkeypatch_env):
    pc.reset_cache()


class RegistryTests(TestCase):
    def test_legacy_env_synthesizes_single_default(self):
        """未配清单：AGWMNGR_* 三件套合成 default（历史行为不变）。"""
        import os
        import unittest.mock as mock
        env = {"AGWMNGR_BASE_URL": "http://x:3300", "AGWMNGR_TENANT_ID": "t1",
               "AGWMNGR_TENANT_TOKEN": "k1", "ORCHESTRATION_CONNECTIONS": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            pc.reset_cache()
            conns = pc.list_connections()
        self.assertEqual(len(conns), 1)
        self.assertEqual(conns[0].key, "default")
        self.assertTrue(conns[0].is_default)
        self.assertEqual(conns[0].tenant_id, "t1")

    def test_manifest_parses_and_first_is_default(self):
        import os
        import unittest.mock as mock
        manifest = json.dumps([
            {"key": "a", "label": "A", "baseUrl": "http://a:3300", "tenantId": "ta", "token": "ka"},
            {"key": "b", "label": "B", "baseUrl": "http://b:3300", "tenantId": "tb", "token": "kb", "isDefault": True},
            {"key": "bad"},  # 残条跳过
        ])
        with mock.patch.dict(os.environ, {"ORCHESTRATION_CONNECTIONS": manifest}, clear=False):
            pc.reset_cache()
            conns = pc.list_connections()
        self.assertEqual([c.key for c in conns], ["a", "b"])
        self.assertFalse(conns[0].is_default)
        self.assertTrue(conns[1].is_default)  # 显式 default 优先于首条

    def test_manifest_without_default_marks_first(self):
        import os
        import unittest.mock as mock
        manifest = json.dumps([
            {"key": "only", "baseUrl": "http://o:3300", "tenantId": "to", "token": "ko"},
        ])
        with mock.patch.dict(os.environ, {"ORCHESTRATION_CONNECTIONS": manifest}, clear=False):
            pc.reset_cache()
            self.assertTrue(pc.default_connection().is_default)

    def test_public_list_hides_secrets(self):
        import os
        import unittest.mock as mock
        manifest = json.dumps([{"key": "x", "baseUrl": "http://x:1", "tenantId": "t", "token": "SECRET"}])
        with mock.patch.dict(os.environ, {"ORCHESTRATION_CONNECTIONS": manifest}, clear=False):
            pc.reset_cache()
            dumped = json.dumps(pc.public_connections())
        self.assertNotIn("SECRET", dumped)


class ResolutionTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from plane.db.models.workspace import Workspace
        pc.reset_cache()
        self.user = get_user_model().objects.create_user(email="pc@test.io", username="pc")
        self.ws = Workspace.objects.create(name="pcws", slug="pcws-orch", owner=self.user)
        import os
        import unittest.mock as mock
        manifest = json.dumps([
            {"key": "default", "baseUrl": "http://d:3300", "tenantId": "td", "token": "kd", "isDefault": True},
            {"key": "alt", "baseUrl": "http://a:3300", "tenantId": "ta", "token": "ka"},
        ])
        self._patch = mock.patch.dict(os.environ, {"ORCHESTRATION_CONNECTIONS": manifest}, clear=False)
        self._patch.start()
        pc.reset_cache()

    def tearDown(self):
        self._patch.stop()
        pc.reset_cache()

    def test_unbound_workspace_resolves_default(self):
        conn = pc.resolve_connection(str(self.ws.id))
        self.assertEqual(conn.key, "default")

    def test_bound_workspace_resolves_its_key(self):
        WorkspaceOrchestrationBinding.objects.create(
            workspace=self.ws, connection_key="alt", created_by=self.user)
        conn = pc.resolve_connection(str(self.ws.id))
        self.assertEqual(conn.key, "alt")

    def test_removed_key_raises_instead_of_silent_default(self):
        """绑定的连接被运维从清单移除：显式报错——静默落默认=静默换租户。"""
        WorkspaceOrchestrationBinding.objects.create(
            workspace=self.ws, connection_key="gone", created_by=self.user)
        with self.assertRaises(RuntimeError):
            pc.resolve_connection(str(self.ws.id))


class BindingEndpointTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from plane.db.models.workspace import Workspace
        pc.reset_cache()
        import os
        import unittest.mock as mock
        manifest = json.dumps([
            {"key": "default", "baseUrl": "http://d:3300", "tenantId": "td", "token": "kd", "isDefault": True},
            {"key": "alt", "baseUrl": "http://a:3300", "tenantId": "ta", "token": "ka"},
        ])
        self._patch = mock.patch.dict(os.environ, {"ORCHESTRATION_CONNECTIONS": manifest}, clear=False)
        self._patch.start()
        pc.reset_cache()
        self.user = get_user_model().objects.create_user(email="be@test.io", username="be")
        self.ws = Workspace.objects.create(name="bews", slug="bews-orch", owner=self.user)

    def tearDown(self):
        self._patch.stop()
        pc.reset_cache()

    def _put(self, key):
        from django.test import Client
        client = Client()
        client.force_login(self.user)
        return client.put(f"/api/workspaces/bews-orch/orchestration/binding/",
                          {"key": key}, content_type="application/json")

    def test_bind_then_immutable(self):
        self.assertEqual(self._put("alt").status_code, 201)
        # 第二次绑定 → 409 IMMUTABLE（终身一次）
        r2 = self._put("default")
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(r2.json()["code"], "binding_immutable")

    def test_unknown_key_rejected(self):
        self.assertEqual(self._put("nope").status_code, 400)

    def test_teams_lock_binding(self):
        from plane.orchestration import services
        from plane.orchestration.models import AgentTeam
        AgentTeam.objects.create(workspace=self.ws, name="t", created_by=self.user)
        r = self._put("alt")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["code"], "binding_locked_by_teams")
