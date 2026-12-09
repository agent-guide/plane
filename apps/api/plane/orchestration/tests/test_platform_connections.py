# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""工作区租户绑定与凭据解析测试（2026-12-04 定案：创建时填写租户ID+应用凭据）。

关键语义：运行时只看绑定（无 fallback，缺绑定 fail-loud 指引回填命令）；
tenant_id 终身不可改；凭据加密落库、可轮换（同租户豁免）。
"""
import os
import unittest.mock as mock

from django.test import TestCase

from plane.orchestration import platform_connections as pc
from plane.orchestration.models import WorkspaceOrchestrationBinding


class ResolutionTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from plane.db.models.workspace import Workspace
        self.user = get_user_model().objects.create_user(email="pc@test.io", username="pc")
        self.ws = Workspace.objects.create(name="pcws", slug="pcws-orch", owner=self.user)

    def tearDown(self):
        pc.invalidate_cache()

    def _bind(self, tenant="orch-x", token="tok-1"):
        binding = WorkspaceOrchestrationBinding(workspace=self.ws, tenant_id=tenant,
                                                created_by=self.user)
        pc.write_binding_token(binding, token)
        binding.save()
        pc.invalidate_cache()
        return binding

    def test_missing_binding_fails_loud_with_backfill_hint(self):
        """缺绑定：显式报错并指引回填命令（不静默走 env）。"""
        with mock.patch.dict(os.environ, {"AGWMNGR_BASE_URL": "http://x:3300"}, clear=False):
            with self.assertRaises(RuntimeError) as ctx:
                pc.resolve_connection(str(self.ws.id))
        self.assertIn("backfill_workspace_bindings", str(ctx.exception))

    def test_bound_workspace_resolves_tenant_and_token(self):
        self._bind(tenant="orch-prod", token="secret-token")
        with mock.patch.dict(os.environ, {"AGWMNGR_BASE_URL": "http://x:3300"}, clear=False):
            conn = pc.resolve_connection(str(self.ws.id))
        self.assertEqual(conn.tenant_id, "orch-prod")
        self.assertEqual(conn.token, "secret-token")
        self.assertEqual(conn.base_url, "http://x:3300")

    def test_token_not_stored_in_plaintext(self):
        binding = self._bind(token="secret-token")
        self.assertNotIn("secret-token", binding.token_encrypted)

    def test_bound_workspace_resolves_application_id(self):
        """12-08 凭据自助：application_id 随绑定落库、resolve_connection 透出。"""
        binding = self._bind(tenant="orch-prod", token="secret-token")
        binding.application_id = "app-123"
        binding.save()
        pc.invalidate_cache()
        with mock.patch.dict(os.environ, {"AGWMNGR_BASE_URL": "http://x:3300"}, clear=False):
            conn = pc.resolve_connection(str(self.ws.id))
        self.assertEqual(conn.application_id, "app-123")

    def test_cache_invalidated_on_rotation(self):
        self._bind(token="old")
        with mock.patch.dict(os.environ, {"AGWMNGR_BASE_URL": "http://x:3300"}, clear=False):
            self.assertEqual(pc.resolve_connection(str(self.ws.id)).token, "old")
            binding = WorkspaceOrchestrationBinding.objects.get(workspace=self.ws)
            pc.write_binding_token(binding, "new")
            binding.save()
            pc.invalidate_cache(str(self.ws.id))
            self.assertEqual(pc.resolve_connection(str(self.ws.id)).token, "new")


class BindingEndpointTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from plane.db.models.workspace import Workspace
        self.user = get_user_model().objects.create_user(email="be@test.io", username="be")
        self.ws = Workspace.objects.create(name="bews", slug="bews-orch", owner=self.user)

    def tearDown(self):
        pc.invalidate_cache()

    def _put(self, payload, probe=None):
        """PUT + 探针 mock（探真打真网关，测试一律替换；probe=None 放行）。"""
        from django.test import Client
        from plane.orchestration.views import WorkspaceOrchestrationBindingEndpoint
        patcher = mock.patch.object(WorkspaceOrchestrationBindingEndpoint, "_probe_tenant",
                                    side_effect=probe, return_value=None)
        with patcher:
            client = Client()
            client.force_login(self.user)
            return client.put("/api/workspaces/bews-orch/orchestration/binding/",
                              payload, content_type="application/json")

    def test_create_then_rotate_same_tenant(self):
        r1 = self._put({"tenantId": "orch-a", "token": "t1", "applicationId": "app-1"})
        self.assertEqual(r1.status_code, 201)
        r2 = self._put({"tenantId": "orch-a", "token": "t2", "applicationId": "app-1"})
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json().get("rotated"))
        with mock.patch.dict(os.environ, {"AGWMNGR_BASE_URL": "http://x:3300"}, clear=False):
            conn = pc.resolve_connection(str(self.ws.id))
        self.assertEqual(conn.token, "t2")

    def test_create_and_rotate_stores_application_id(self):
        """12-08 凭据自助：绑定创建/轮换都收 applicationId 落库。"""
        r1 = self._put({"tenantId": "orch-a", "token": "t1", "applicationId": "app-1"})
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(WorkspaceOrchestrationBinding.objects.get(workspace=self.ws).application_id, "app-1")
        # 轮换时更新 application_id
        r2 = self._put({"tenantId": "orch-a", "token": "t2", "applicationId": "app-2"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(WorkspaceOrchestrationBinding.objects.get(workspace=self.ws).application_id, "app-2")

    def test_rebind_different_tenant_allowed_without_teams(self):
        """改绑逃生口（12-06）：无团队时可换租户——绑错租户的工作区可自救。"""
        self._put({"tenantId": "orch-a", "token": "t1", "applicationId": "app-1"})
        r = self._put({"tenantId": "orch-b", "token": "t2", "applicationId": "app-2"})
        self.assertEqual(r.status_code, 200, r.content)
        from plane.orchestration.models import WorkspaceOrchestrationBinding
        binding = WorkspaceOrchestrationBinding.objects.get(workspace=self.ws)
        self.assertEqual(binding.tenant_id, "orch-b")

    def test_rebind_different_tenant_blocked_with_teams(self):
        """有团队 = 改绑锁定（409 binding_immutable）。"""
        from plane.orchestration.models import AgentTeam
        self._put({"tenantId": "orch-a", "token": "t1", "applicationId": "app-1"})
        AgentTeam.objects.create(workspace=self.ws, name="t", created_by=self.user)
        r = self._put({"tenantId": "orch-b", "token": "t2", "applicationId": "app-2"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json().get("code"), "binding_immutable")

    def test_probe_rejects_bad_credentials(self):
        """探真（12-06）：网关拒凭据 → 400 当场拒，不落库。"""
        from plane.orchestration.services import TeamDomainError
        from plane.orchestration.views import WorkspaceOrchestrationBindingEndpoint, _error_response
        from django.test import Client
        with mock.patch.object(
                WorkspaceOrchestrationBindingEndpoint, "_probe_tenant",
                return_value=_error_response(TeamDomainError("binding_credentials_rejected"))):
            client = Client()
            client.force_login(self.user)
            r = client.put("/api/workspaces/bews-orch/orchestration/binding/",
                           {"tenantId": "orch-a", "token": "bad", "applicationId": "app-1"}, content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json().get("code"), "binding_credentials_rejected")
        from plane.orchestration.models import WorkspaceOrchestrationBinding
        self.assertFalse(WorkspaceOrchestrationBinding.objects.filter(workspace=self.ws).exists())

    def test_teams_lock_initial_binding(self):
        from plane.orchestration.models import AgentTeam
        AgentTeam.objects.create(workspace=self.ws, name="t", created_by=self.user)
        r = self._put({"tenantId": "orch-a", "token": "t1", "applicationId": "app-1"})
        self.assertEqual(r.status_code, 409)

    def test_missing_fields_rejected(self):
        self.assertEqual(self._put({"tenantId": "", "token": ""}).status_code, 400)
        self.assertEqual(self._put({"tenantId": "x"}).status_code, 400)
        # applicationId 必填（12-08）：缺了同样 400（自助签发靠它，不能静默缺）
        self.assertEqual(self._put({"tenantId": "orch-a", "token": "t1"}).status_code, 400)

    def test_get_never_returns_token(self):
        self._put({"tenantId": "orch-a", "token": "secret-token", "applicationId": "app-1"})
        from django.test import Client
        client = Client()
        client.force_login(self.user)
        body = client.get("/api/workspaces/bews-orch/orchestration/binding/").json()
        self.assertEqual(body.get("tenantId"), "orch-a")
        self.assertNotIn("token", body)
        self.assertNotIn("secret-token", str(body))

    def test_get_returns_application_id(self):
        """12-08：GET 回显 applicationId（编辑工作区表单回填用）。"""
        self._put({"tenantId": "orch-a", "token": "t1", "applicationId": "app-9"})
        from django.test import Client
        client = Client()
        client.force_login(self.user)
        body = client.get("/api/workspaces/bews-orch/orchestration/binding/").json()
        self.assertEqual(body.get("applicationId"), "app-9")

    def test_update_application_id_without_token(self):
        """12-08：已有绑定、同租户时可不传 token 仅改 applicationId（复用既有凭据、
        不重探）——编辑工作区只改应用 ID 无需重输凭据。"""
        self._put({"tenantId": "orch-a", "token": "t1", "applicationId": "app-1"})
        r = self._put({"tenantId": "orch-a", "applicationId": "app-2"})
        self.assertEqual(r.status_code, 200, r.content)
        binding = WorkspaceOrchestrationBinding.objects.get(workspace=self.ws)
        self.assertEqual(binding.application_id, "app-2")
        # 凭据未轮换：仍解析出旧 token t1（复用既有，未被清空）
        with mock.patch.dict(os.environ, {"AGWMNGR_BASE_URL": "http://x:3300"}, clear=False):
            self.assertEqual(pc.resolve_connection(str(self.ws.id)).token, "t1")


class BackfillCommandTests(TestCase):
    def test_backfill_materializes_env_for_unbound(self):
        from django.contrib.auth import get_user_model
        from django.core.management import call_command
        from django.db.models import Q
        from plane.db.models.workspace import Workspace
        user = get_user_model().objects.create_user(email="bf@test.io", username="bf")
        ws = Workspace.objects.create(name="bfws", slug="bfws-orch", owner=user)
        env = {"AGWMNGR_TENANT_ID": "orch-legacy", "AGWMNGR_TENANT_TOKEN": "legacy-token",
               "AGWMNGR_BASE_URL": "http://x:3300"}
        with mock.patch.dict(os.environ, env, clear=False):
            call_command("backfill_workspace_bindings", "--dry-run")
            self.assertFalse(WorkspaceOrchestrationBinding.objects.filter(workspace=ws).exists())
            before = WorkspaceOrchestrationBinding.objects.count()
            call_command("backfill_workspace_bindings")
            self.assertEqual(WorkspaceOrchestrationBinding.objects.count(), before + 1)
            call_command("backfill_workspace_bindings")  # 幂等
            self.assertEqual(WorkspaceOrchestrationBinding.objects.count(), before + 1)
        binding = WorkspaceOrchestrationBinding.objects.get(workspace=ws)
        self.assertEqual(binding.tenant_id, "orch-legacy")
        with mock.patch.dict(os.environ, {"AGWMNGR_BASE_URL": "http://x:3300"}, clear=False):
            self.assertEqual(pc.resolve_connection(str(ws.id)).token, "legacy-token")
