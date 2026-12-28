# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""直调模块回归（gateway-direct-call-design-v2 §五 Phase 1）。

覆盖：模式开关 / 连接情报（缓存+契约漂移 fail-loud）/ VK 领取（持久化优先、
持久化失败照用内存）/ 错误映射 §六 全表 / turn 组装（会话字段分野）/ 注入式
「无 unknown error」断言。
"""
import json
import time
import urllib.error
from unittest import mock

from django.test import TestCase

from plane.orchestration import direct_call
from plane.orchestration.direct_call import (
    DirectCallError,
    build_turn_payload,
    claim_credential,
    connection_info,
    map_gateway_http_error,
)
from plane.orchestration.platform_connections import TenantConnection

CONN = TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token")
INFO = direct_call.DirectConnection(base_url="http://gw", route_path="/agents/a1",
                                    binding_id="b1", application_id="app1", expires_at=0.0)

# 走真实领取的测试类会用到领取互斥锁的专用连接。Django 测试框架默认只允许访问
# default 库（防测试悄悄连到真实库）——此处显式声明；该别名在 settings 里
# TEST.MIRROR=default，测试时镜像 default 的测试库。
DATABASES_WITH_LOCK = {"default", "orchestration_lock"}


def _http_error(code: int, body: dict | str = ""):
    data = json.dumps(body).encode() if isinstance(body, dict) else body.encode()
    return urllib.error.HTTPError("url", code, "msg", {}, mock.mock_open(read_data=data)())


class ModeSwitchTests(TestCase):
    def test_default_agwmngr_and_gateway_optin(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("ORCHESTRATION_AGENT_CALL_MODE", None)
            self.assertEqual(direct_call.call_mode(), "agwmngr")
        with mock.patch.dict("os.environ", {"ORCHESTRATION_AGENT_CALL_MODE": "gateway"}):
            self.assertEqual(direct_call.call_mode(), "gateway")


class ConnectionInfoTests(TestCase):
    def setUp(self):
        direct_call.invalidate_connection_cache()

    def _ok_response(self, payload: dict):
        m = mock.mock_open(read_data=json.dumps(payload).encode())
        resp = m()
        resp.status = 200
        return resp

    def test_fetch_and_cache(self):
        payload = {"baseUrl": "http://gw", "routePath": "/agents/a1", "bindingId": "b1"}
        with mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._ok_response(payload)):
            info1 = connection_info(CONN, "d1", workspace_key="w1")
        self.assertEqual((info1.base_url, info1.route_path, info1.binding_id),
                         ("http://gw", "/agents/a1", "b1"))
        # 第二次命中缓存（不再发请求——urlopen 只被调一次）
        with mock.patch("plane.orchestration.direct_call._OPENER.open") as up:
            info2 = connection_info(CONN, "d1", workspace_key="w1")
            up.assert_not_called()
        self.assertEqual(info1, info2)

    def test_contract_mismatch_fail_loud(self):
        payload = {"baseUrl": "http://gw"}  # 缺 routePath/bindingId
        with mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._ok_response(payload)):
            with self.assertRaises(DirectCallError) as ctx:
                connection_info(CONN, "d1", workspace_key="w1")
        self.assertEqual(ctx.exception.code, "connection_contract_mismatch")

    def test_unauthorized_reason_mapping(self):
        exc = _http_error(403, {"reasons": ["not_authorized"]})
        with mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=exc):
            with self.assertRaises(DirectCallError) as ctx:
                connection_info(CONN, "d1", workspace_key="w1")
        self.assertEqual(ctx.exception.code, "direct_binding_unauthorized")

    def test_connection_conflict_is_a_verification_failure(self):
        exc = _http_error(409, {"error": "external connection could not be verified"})
        mapped = direct_call._map_consumer_error(exc, "connection")
        self.assertEqual(mapped.code, "connection_verification_failed")
        self.assertFalse(mapped.retryable)

    def test_credential_pending_maps_specific(self):
        exc = _http_error(409, {"error": "verified external credential required"})
        mapped = _map_consumer(exc)
        self.assertEqual(mapped.code, "gateway_credential_pending")
        self.assertFalse(mapped.retryable)

    def test_5xx_maps_server_error(self):
        exc = _http_error(503, {})
        mapped = _map_consumer(exc)
        self.assertEqual(mapped.code, "gateway_server_error")
        self.assertTrue(mapped.retryable)

    def test_not_found_is_binding_missing(self):
        exc = _http_error(404, {})
        with mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=exc):
            with self.assertRaises(DirectCallError) as ctx:
                connection_info(CONN, "d1", workspace_key="w1")
        self.assertEqual(ctx.exception.code, "direct_binding_missing")


class ClaimCredentialTests(TestCase):
    databases = DATABASES_WITH_LOCK

    def setUp(self):
        from plane.db.models.user import User
        from plane.db.models.workspace import Workspace, WorkspaceMember
        owner = User.objects.create_user(email="dc@test.io", username="dc-o")
        self.workspace = Workspace.objects.create(name="直调测试", slug="direct-call-test", owner=owner)
        WorkspaceMember.objects.create(workspace=self.workspace, member=owner, role=20)

    def _row(self, application_id: str, deployment_id: str):
        from plane.orchestration.models import DirectCallCredential
        return DirectCallCredential.objects.get(
            application_id=application_id, tenant_id="t1", deployment_id=deployment_id)

    def _second_workspace(self):
        """另一个工作区（同一租户、同一应用）——复用 setUp 里的 owner。"""
        from plane.db.models.workspace import Workspace, WorkspaceMember
        owner = self.workspace.owner
        ws = Workspace.objects.create(name="直调测试·二", slug="direct-call-test-2", owner=owner)
        WorkspaceMember.objects.create(workspace=ws, member=owner, role=20)
        return ws

    def _claim_response(self, expires_epoch=None):
        from datetime import datetime, timedelta, timezone
        exp = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = {"bearer": "vk-1", "credential": {"id": "c1", "expiresAt": exp}}
        m = mock.mock_open(read_data=json.dumps(body).encode())
        return m()

    def test_claim_persists_then_reuses(self):
        with mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._claim_response()):
            bearer1 = claim_credential(CONN, str(self.workspace.id), "d1", "b1")
        self.assertEqual(bearer1, "vk-1")
        row = self._row(f"workspace:{self.workspace.id}", "d1")  # 未知应用 ID 时按工作区隔离
        self.assertEqual(row.binding_id, "b1")
        self.assertEqual(str(row.workspace_id), str(self.workspace.id))  # 首次领取方（审计）
        # 有效期内再次领取：直接解密返回，不重新请求
        with mock.patch("plane.orchestration.direct_call._OPENER.open") as up:
            bearer2 = claim_credential(CONN, str(self.workspace.id), "d1", "b1")
            up.assert_not_called()
        self.assertEqual(bearer2, "vk-1")

    def test_persist_failure_still_returns_bearer(self):
        """持久化失败照用内存值（宁可轮换不可丢钥，设计 §三）。"""
        from django.db import DatabaseError
        from plane.orchestration.models import DirectCallCredential
        with mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._claim_response()), \
             mock.patch.object(DirectCallCredential.objects, "update_or_create",
                               side_effect=DatabaseError("db down")):
            bearer = claim_credential(CONN, str(self.workspace.id), "d2", "b1")
        self.assertEqual(bearer, "vk-1")
        # 持久化失败不留半行（update_or_create 抛错即无落库）
        self.assertFalse(DirectCallCredential.objects.filter(deployment_id="d2").exists())

    def test_programming_error_in_persist_is_not_swallowed(self):
        """落库处的 except 只吞数据库故障：编程错误必须抛出。否则「钥匙领到了却
        没存下来」会被伪装成一次成功调用，下一轮必撞 already delivered
        （12-15 实证：Django 5 移除 timezone.utc 时此处把它吞了）。"""
        from plane.orchestration.models import DirectCallCredential
        with mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._claim_response()), \
             mock.patch.object(DirectCallCredential.objects, "update_or_create",
                               side_effect=AttributeError("boom: not a db error")):
            with self.assertRaises(AttributeError):
                claim_credential(CONN, str(self.workspace.id), "d3", "b1")

    def test_first_claim_by_deployment_when_no_binding(self):
        """首跑死锁修复（12-06 实测）：无 bindingId 时按部署领取（v30 端点）。"""
        calls = []

        def fake_open(req, timeout=0):
            calls.append(req.full_url)
            return self._claim_response()

        with mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=fake_open):
            bearer = claim_credential(CONN, str(self.workspace.id), "d9")
        self.assertEqual(bearer, "vk-1")
        self.assertTrue(any("/consumer/deployments/d9/credentials" in u for u in calls), calls)
        row = self._row(f"workspace:{self.workspace.id}", "d9")
        self.assertEqual(row.binding_id, "")  # 按部署领取不产生 bindingId

    def test_first_claim_old_gateway_reports_pending(self):
        """旧网关（无按部署领取路由）首次使用：报 gateway_credential_pending
        并带升级指引，不静默重试。"""
        import urllib.error

        from plane.orchestration.direct_call import DirectCallError
        err = urllib.error.HTTPError("u", 404, "nf", None, None)
        with mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=err), \
             mock.patch.object(err, "read", return_value=b'{"error":"API route not found","code":"not_found"}'):
            with self.assertRaises(DirectCallError) as ctx:
                claim_credential(CONN, str(self.workspace.id), "d10")
        self.assertEqual(ctx.exception.code, "gateway_credential_pending")
        self.assertIn("v30", ctx.exception.message)

    def test_self_issue_for_new_deployment(self):
        """12-08 凭据自助（12-09 顺序修正）：新实例无凭证，按部署领取先报
        direct_binding_missing → 自助签发（issue_credential）→ 绑定领取，
        签发返回的 binding id 用于 claim。"""
        conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token",
                                application_id="app1")
        with mock.patch("plane.orchestration.direct_call._claim_by_deployment_via_api",
                        side_effect=DirectCallError("direct_binding_missing", "no credential")), \
             mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._claim_response()), \
             mock.patch("plane.orchestration.credential_lifecycle.issue_credential",
                        return_value={"id": "new-binding-1"}) as mock_issue:
            bearer = claim_credential(conn, str(self.workspace.id), "d20")
        self.assertEqual(bearer, "vk-1")
        # 自助签发被调用：conn + application_id + deployment_id + 幂等 request_key
        mock_issue.assert_called_once()
        args = mock_issue.call_args.args
        self.assertEqual(args[0], conn)
        self.assertEqual(args[1], "app1")
        self.assertEqual(args[2], "d20")
        self.assertEqual(args[4], "issue:d20")  # deterministic request_key（幂等）
        # 领取后落库 binding_id = 签发返回的 binding id
        row = self._row("app1", "d20")
        self.assertEqual(row.binding_id, "new-binding-1")

    def test_no_self_issue_without_application_id(self):
        """application_id 缺失时不自助签发，走原按部署领取路径（向后兼容）。"""
        with mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._claim_response()), \
             mock.patch("plane.orchestration.credential_lifecycle.issue_credential") as mock_issue:
            bearer = claim_credential(CONN, str(self.workspace.id), "d21")  # CONN.application_id == ""
        self.assertEqual(bearer, "vk-1")
        mock_issue.assert_not_called()  # 空 application_id → 不签发
        row = self._row(f"workspace:{self.workspace.id}", "d21")
        self.assertEqual(row.tenant_id, "t1")

    def test_claim_by_deployment_preferred_over_self_issue(self):
        """12-09 顺序修正：凭证已存在（手动签发）时，按部署领取直接领到、
        不自助签——旧逻辑先自助签会撞「部署已占用」而领不到。"""
        conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token",
                                application_id="app1")
        with mock.patch("plane.orchestration.direct_call._OPENER.open", return_value=self._claim_response()), \
             mock.patch("plane.orchestration.credential_lifecycle.issue_credential") as mock_issue:
            bearer = claim_credential(conn, str(self.workspace.id), "d22")
        self.assertEqual(bearer, "vk-1")
        mock_issue.assert_not_called()  # 凭证已存在 → 不自助签
        # 按部署领取不产生 bindingId
        row = self._row("app1", "d22")
        self.assertEqual(row.binding_id, "")

    def test_claim_already_delivered_maps_unclaimed(self):
        """凭证已交付但本系统未留存（409 already delivered）→ gateway_credential_unclaimed。

        此前映射成 gateway_credential_expired（「连接已过期」），管理员照提示去轮换，
        实际是在作废别处正在用的钥匙——语义是「钥匙丢了」不是「钥匙过期」
        （2026-12-15）。同时不得退化为 body 读两次导致的 gateway_rejected。"""
        conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token",
                                application_id="app1")
        err = _http_error(409, {"error": "credential already delivered or unavailable; rotate to obtain another",
                                "code": "conflict"})
        with mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=err):
            with self.assertRaises(DirectCallError) as ctx:
                claim_credential(conn, str(self.workspace.id), "d30")
        self.assertEqual(ctx.exception.code, "gateway_credential_unclaimed")
        self.assertFalse(ctx.exception.retryable)


class SharedCredentialAcrossWorkspacesTests(TestCase):
    databases = DATABASES_WITH_LOCK

    """凭据按「应用 × 租户 × 部署」共享（2026-12-15，12-14 生产事故的回归锁）。

    上游一张数据凭证只交付一次、不含工作区。绑定同一租户与应用的多个工作区是
    同一个调用方，必须共用同一把钥匙——此前各工作区各领各的，先到的工作区领走
    后，其余工作区再领必撞 already delivered，被误报成「连接已过期」。
    """

    def setUp(self):
        from plane.db.models.user import User
        from plane.db.models.workspace import Workspace, WorkspaceMember
        owner = User.objects.create_user(email="shared@test.io", username="shared-o")
        self.ws_a = Workspace.objects.create(name="工作区A", slug="shared-a", owner=owner)
        WorkspaceMember.objects.create(workspace=self.ws_a, member=owner, role=20)
        self.ws_b = Workspace.objects.create(name="工作区B", slug="shared-b", owner=owner)
        WorkspaceMember.objects.create(workspace=self.ws_b, member=owner, role=20)
        # 同一租户、同一应用（与生产 review / test 的情形一致）
        self.conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token",
                                     application_id="app-shared")

    def _claim_response(self, bearer: str = "vk-only-one"):
        from datetime import datetime, timedelta, timezone
        exp = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return mock.mock_open(read_data=json.dumps(
            {"bearer": bearer, "credential": {"id": "c-shared", "expiresAt": exp}}).encode())()

    def test_second_workspace_reuses_key_claimed_by_first(self):
        """核心不变量：A 领过之后，B 直接复用同一把钥匙，不再去上游领。"""
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response()) as upstream:
            bearer_a = claim_credential(self.conn, str(self.ws_a.id), "dep-1")
            # 上游是一次性交付：B 再领会被拒（already delivered）——所以 B 绝不能再发请求
            bearer_b = claim_credential(self.conn, str(self.ws_b.id), "dep-1")
        self.assertEqual(upstream.call_count, 1, "第二个工作区不得再去上游领取")
        self.assertEqual(bearer_a, "vk-only-one")
        self.assertEqual(bearer_b, "vk-only-one")

    def test_exactly_one_row_per_application_deployment(self):
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response()):
            claim_credential(self.conn, str(self.ws_a.id), "dep-1")
            claim_credential(self.conn, str(self.ws_b.id), "dep-1")
        from plane.orchestration.models import DirectCallCredential
        self.assertEqual(DirectCallCredential.objects.filter(deployment_id="dep-1").count(), 1)

    def test_row_records_first_claiming_workspace(self):
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response()):
            claim_credential(self.conn, str(self.ws_a.id), "dep-1")
            claim_credential(self.conn, str(self.ws_b.id), "dep-1")
        row = self._row("dep-1")
        self.assertEqual(str(row.workspace_id), str(self.ws_a.id))  # 审计：首次领取方，不被 B 覆盖

    def test_already_delivered_does_not_trigger_self_issue(self):
        """already delivered = 绑定与凭证都在 → 不得自助签发（上游必拒「部署已占用」），
        且报 unclaimed 而非 expired。"""
        err = _http_error(409, {"error": "credential already delivered or unavailable; rotate to obtain another",
                                "code": "conflict"})
        with mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=err), \
             mock.patch("plane.orchestration.credential_lifecycle.issue_credential") as issue:
            with self.assertRaises(DirectCallError) as ctx:
                claim_credential(self.conn, str(self.ws_b.id), "dep-1")
        issue.assert_not_called()
        self.assertEqual(ctx.exception.code, "gateway_credential_unclaimed")

    def test_missing_binding_still_allows_self_issue(self):
        """反向保证：真没绑定时自助签发照常（共享逻辑不误伤新实例首跑）。"""
        with mock.patch("plane.orchestration.direct_call._claim_by_deployment_via_api",
                        side_effect=DirectCallError("direct_binding_missing", "no credential")), \
             mock.patch("plane.orchestration.direct_call._claim_via_api",
                        return_value=("vk-issued", "c-new", time.time() + 86400)), \
             mock.patch("plane.orchestration.credential_lifecycle.issue_credential",
                        return_value={"id": "binding-new"}) as issue:
            bearer = claim_credential(self.conn, str(self.ws_a.id), "dep-2")
        self.assertEqual(bearer, "vk-issued")
        issue.assert_called_once()

    def test_401_refresh_by_one_workspace_is_seen_by_the_other(self):
        """管理员轮换后：A 触发 401 重领换到新钥匙，B 随后拿到的也是新钥匙
        （共享一行，所有工作区同时生效）。"""
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response("vk-old")):
            claim_credential(self.conn, str(self.ws_a.id), "dep-1")
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response("vk-new")):
            claim_credential(self.conn, str(self.ws_a.id), "dep-1", binding_id="b1", force_refresh=True)
            bearer_b = claim_credential(self.conn, str(self.ws_b.id), "dep-1")
        self.assertEqual(bearer_b, "vk-new")

    def test_key_survives_workspace_deletion(self):
        """钥匙归属不随工作区走：删工作区不能丢钥匙（一次性交付，丢了须管理员轮换）。"""
        from plane.db.models.workspace import Workspace
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response()):
            claim_credential(self.conn, str(self.ws_a.id), "dep-1")
        Workspace.objects.get(id=self.ws_a.id).delete()
        with mock.patch("plane.orchestration.direct_call._OPENER.open") as upstream:
            bearer = claim_credential(self.conn, str(self.ws_b.id), "dep-1")
        self.assertEqual(bearer, "vk-only-one")
        upstream.assert_not_called()

    def test_unclaimed_code_is_registered_and_user_visible(self):
        from plane.errors import REGISTRY, i18n_key
        spec = REGISTRY["gateway_credential_unclaimed"]
        self.assertEqual((spec.http_status, spec.user_action, spec.retryable, spec.user_visible),
                         (409, "admin", False, True))
        self.assertEqual(i18n_key("gateway_credential_unclaimed"),
                         "agent_teams_error_gateway_credential_unclaimed")

    def test_unknown_application_id_does_not_share_across_workspaces(self):
        """历史绑定缺 application_id：不同工作区先隔离，不能把空值当成同一应用。"""
        legacy_conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="legacy-token")
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response()):
            self.assertEqual(claim_credential(legacy_conn, str(self.ws_a.id), "dep-legacy"), "vk-only-one")
        # B 的应用身份未明确，不能复用 A 的隔离钥匙；若上游拒领，要如实报未留存。
        err = _http_error(409, {"error": "credential already delivered or unavailable; rotate to obtain another",
                                "code": "conflict"})
        with mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=err):
            with self.assertRaises(DirectCallError) as ctx:
                claim_credential(legacy_conn, str(self.ws_b.id), "dep-legacy")
        self.assertEqual(ctx.exception.code, "gateway_credential_unclaimed")
        from plane.orchestration.models import DirectCallCredential
        row = DirectCallCredential.objects.get(deployment_id="dep-legacy")
        self.assertEqual(row.application_id, f"workspace:{self.ws_a.id}")

    def test_backfilling_application_id_adopts_isolated_key_for_sharing(self):
        """补录真实应用 ID 后收编隔离钥匙，同应用的其他工作区直接复用。"""
        legacy_conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="legacy-token")
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=self._claim_response()) as upstream:
            claim_credential(legacy_conn, str(self.ws_a.id), "dep-adopt")
            bearer_a = claim_credential(self.conn, str(self.ws_a.id), "dep-adopt")
            bearer_b = claim_credential(self.conn, str(self.ws_b.id), "dep-adopt")
        self.assertEqual((bearer_a, bearer_b), ("vk-only-one", "vk-only-one"))
        self.assertEqual(upstream.call_count, 1, "补录应用 ID 后不得再次领取同一把钥匙")
        row = self._row("dep-adopt")
        self.assertEqual(row.application_id, "app-shared")
        from plane.orchestration.models import DirectCallCredential
        self.assertFalse(DirectCallCredential.objects.filter(
            application_id=f"workspace:{self.ws_a.id}", deployment_id="dep-adopt").exists())

    def _row(self, deployment_id: str):
        from plane.orchestration.models import DirectCallCredential
        return DirectCallCredential.objects.get(
            application_id="app-shared", tenant_id="t1", deployment_id=deployment_id)


class BindingErrorMappingTests(TestCase):
    """错误处理评审（12-05）补测：缺绑定/解密失败、响应非 JSON 均须映射专属码，
    不穿透成通用 agent_error。"""

    def test_resolve_missing_binding_maps_to_direct_binding_missing(self):
        with mock.patch("plane.orchestration.platform_connections.resolve_connection",
                        side_effect=RuntimeError("工作区缺少执行平台租户绑定")):
            with self.assertRaises(DirectCallError) as ctx:
                direct_call.resolve_connection_safe("no-such-ws")
        self.assertEqual(ctx.exception.code, "direct_binding_missing")

    def test_connection_malformed_json_maps_contract_mismatch(self):
        m = mock.mock_open(read_data=b"not-json")
        with mock.patch("plane.orchestration.direct_call._OPENER.open",
                        return_value=m()):
            with self.assertRaises(DirectCallError) as ctx:
                connection_info(CONN, "d1", workspace_key="w1")
        self.assertEqual(ctx.exception.code, "connection_contract_mismatch")


class ErrorMappingTests(TestCase):
    """§六 映射表全量断言——注入式回归：每类故障必须有专属码（无 unknown）。"""

    def test_gateway_error_table(self):
        cases = [
            (401, {}, "gateway_credential_expired", False),
            (403, {}, "gateway_route_forbidden", False),
            (429, {}, "rate_limit", True),
            (500, {}, "gateway_server_error", True),
        ]
        for code, body, expected, retryable in cases:
            detail = body.get("detail", "") if body else ""
            with self.subTest(status=code):
                mapped = map_gateway_http_error(_http_error(code, body or detail))
                self.assertEqual(mapped.code, expected)
                self.assertEqual(mapped.retryable, retryable)

    def test_all_design_codes_are_known(self):
        """设计 §六 的全部码在本模块可产生（防注册遗漏/拼写漂移）。"""
        design_codes = {
            "direct_binding_missing", "direct_binding_unauthorized",
            "deployment_not_ready", "gateway_credential_unavailable",
            "gateway_credential_expired", "gateway_route_forbidden",
            "rate_limit", "gateway_rejected",
            "gateway_unreachable", "connection_contract_mismatch",
            "gateway_credential_pending", "gateway_server_error",
        }
        produced = set()
        for code in (401, 403, 404, 429, 500):
            produced.add(map_gateway_http_error(_http_error(code)).code)
        produced.add(_map_consumer(_http_error(404)).code)
        produced.add(_map_consumer(_http_error(503, {"reasons": ["key_unavailable"]})).code)
        produced.add(_map_consumer(_http_error(409, {"reasons": ["deployment_not_ready"]})).code)
        produced.add(_map_consumer(_http_error(403, {"reasons": ["not_authorized"]})).code)
        # 剩余由专项用例覆盖（missing/unreachable/contract_mismatch），
        # 此处断言已覆盖集合无未知码
        self.assertTrue(produced.issubset(design_codes))


def _map_consumer(exc):
    return direct_call._map_consumer_error(exc, "test")


class TurnPayloadTests(TestCase):
    """Phase 0 ②实证的组装分野：builtin=顶层 session_id / ACP=options.runtime。"""

    def test_builtin_top_level_session(self):
        p = build_turn_payload(prompt="hi", session_hint="s1", runtime_type="builtin")
        self.assertEqual(p["session_id"], "s1")
        self.assertNotIn("options", p)
        # 白名单实证：顶层禁 run_id（网关自生成，传即拒——12-05 实测）
        self.assertNotIn("run_id", p)

    def test_acp_options_runtime_thread(self):
        p = build_turn_payload(prompt="hi", session_hint="t1", runtime_type="acp")
        self.assertNotIn("session_id", p)
        self.assertNotIn("run_id", p)
        self.assertEqual(p["options"]["version"], "v1")
        self.assertEqual(p["options"]["runtime"]["thread_id"], "t1")


class ResolveDeploymentTests(TestCase):
    """12-09：resolve 走 /deployments（列所有部署，含无凭证新实例）+ /agents/{id}/releases
    取 runtimeType，取代 consumer/agents（只列有凭证的部署，自助签死循环）。"""

    def _mock_open(self, deployments, releases):
        def fake_open(req, timeout=0):
            url = req.full_url
            if "/deployments" in url:
                body = {"items": deployments}
            elif "/releases" in url:
                body = {"items": releases}
            else:
                raise AssertionError(f"unexpected call: {url}")
            return mock.mock_open(read_data=json.dumps(body).encode())()

        return mock.patch("plane.orchestration.direct_call._OPENER.open", side_effect=fake_open)

    def test_resolve_picks_latest_active_and_runtime_type(self):
        conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token")
        deployments = [
            {"id": "deployment:t1:old", "definitionId": "agent:t1:x", "appliedReleaseNumber": 1, "lifecycleState": "active"},
            {"id": "deployment:t1:new", "definitionId": "agent:t1:x", "appliedReleaseNumber": 2, "lifecycleState": "active"},
            {"id": "deployment:t1:offline", "definitionId": "agent:t1:x", "appliedReleaseNumber": 3, "lifecycleState": "offline"},
        ]
        releases = [
            {"number": 1, "snapshot": {"runtime": {"type": "builtin"}}},
            {"number": 2, "snapshot": {"runtime": {"type": "acp"}}},
        ]
        with self._mock_open(deployments, releases):
            dep_id, runtime_type = direct_call.resolve_deployment(conn, "agent:t1:x")
        self.assertEqual(dep_id, "deployment:t1:new")  # 最新 active（release 2，排除 offline 3）
        self.assertEqual(runtime_type, "acp")  # release 2 的 runtime.type

    def test_resolve_no_active_raises_not_deployed(self):
        conn = TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token")
        with self._mock_open([{"id": "dep", "definitionId": "agent:t1:x", "lifecycleState": "offline"}], []):
            with self.assertRaises(DirectCallError) as ctx:
                direct_call.resolve_deployment(conn, "agent:t1:x")
        self.assertEqual(ctx.exception.code, "not_deployed")


class ClaimLockTests(TestCase):
    databases = DATABASES_WITH_LOCK

    """领取互斥锁的边界行为（2026-12-15）。

    锁必须满足四条，缺一不可：
      ① 互斥——持锁期间别的连接拿不到同一归属键的锁；
      ② 与调用方事务解耦——**即使调用方处于外层事务中**，with 退出即释放
         （事务级咨询锁做不到：内层 atomic 只是保存点，锁会被拖到整个事务结束，
         即整个 turn 的时长，把同一员工的并发调用串行卡死且不报错）；
      ③ 异常路径释放；
      ④ 不污染业务连接的事务状态。
    不同归属键互不阻塞。仅 PostgreSQL 有咨询锁，其它后端退化为无锁。
    """

    def setUp(self):
        from django.db import connection
        if connection.vendor != "postgresql":
            self.skipTest("咨询锁仅 PostgreSQL")

    def _other_can_lock(self, scope) -> bool:
        """从一条全新连接尝试拿同一把锁（短超时）。

        这条连接**完全独立于 Django 的连接管理**（自建自关）：它不在测试事务里，
        所以能真实地与被测代码持有的锁互斥——用 Django 管理的别名连接探测是
        测不出来的（同一进程里同一条连接对同一把会话锁可重入）。参数整份拷贝
        运行时的 settings_dict（测试时 NAME 已是测试库名，与被测代码同库）。
        """
        import hashlib
        from django.db import connections
        from django.db.backends.postgresql import base as pg
        # 整份拷贝：Django 的 PostgreSQL 后端要求 OPTIONS 等键齐全，手工挑键会漏
        tmp = pg.DatabaseWrapper(dict(connections["orchestration_lock"].settings_dict),
                                 alias="claim_lock_probe")
        lock_id = int.from_bytes(hashlib.sha1("|".join(scope).encode("utf-8")).digest()[:8],
                                 "big", signed=True)
        try:
            with tmp.cursor() as cursor:
                cursor.execute("SELECT set_config('lock_timeout', '800ms', false)")
                cursor.execute("SELECT pg_try_advisory_lock(%s)", [lock_id])
                got = cursor.fetchone()[0]
                if got:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [lock_id])
            return bool(got)
        finally:
            tmp.close()

    def test_mutually_exclusive_and_released_on_exit(self):
        scope = ("app-lock", "t1", "dep-1")
        self.assertTrue(self._other_can_lock(scope))
        with direct_call._claim_lock(scope):
            self.assertFalse(self._other_can_lock(scope), "持锁期间别的连接不得拿到同一归属键的锁")
        self.assertTrue(self._other_can_lock(scope), "with 退出后必须释放")

    def test_released_on_exit_even_inside_outer_transaction(self):
        """核心回归锁：调用方处于外层事务中时，锁仍随 with 退出而释放。"""
        from django.db import transaction
        scope = ("app-lock", "t1", "dep-2")
        with transaction.atomic():
            with direct_call._claim_lock(scope):
                self.assertFalse(self._other_can_lock(scope))
            # 外层事务此刻仍未结束——锁必须已经释放
            self.assertTrue(self._other_can_lock(scope),
                            "锁被外层事务拖住了：会把同一员工的并发调用串行卡死")

    def test_released_when_body_raises(self):
        scope = ("app-lock", "t1", "dep-3")
        with self.assertRaises(RuntimeError):
            with direct_call._claim_lock(scope):
                raise RuntimeError("boom")
        self.assertTrue(self._other_can_lock(scope), "异常路径必须释放锁")

    def test_does_not_disturb_caller_transaction(self):
        from django.db import connections, transaction
        scope = ("app-lock", "t1", "dep-4")
        with transaction.atomic():
            with direct_call._claim_lock(scope):
                pass
            self.assertTrue(connections["default"].in_atomic_block, "锁不得把调用方的事务提交/回滚掉")

    def test_different_scopes_do_not_block_each_other(self):
        scope_a, scope_b = ("app-lock", "t1", "dep-a"), ("app-lock", "t1", "dep-b")
        with direct_call._claim_lock(scope_a):
            self.assertTrue(self._other_can_lock(scope_b), "不同归属键互不阻塞")
            self.assertFalse(self._other_can_lock(scope_a))

    def test_lock_uses_separate_connection_not_business_one(self):
        """锁不得占用业务连接（否则业务事务期间无法拿锁，且会与业务查询互相干扰）。"""
        from django.db import connections
        scope = ("app-lock", "t1", "dep-5")
        self.assertEqual(direct_call._LOCK_ALIAS, "orchestration_lock")
        self.assertNotEqual(direct_call._LOCK_ALIAS, "default")
        with direct_call._claim_lock(scope):
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid()"
                               " AND locktype = 'advisory' AND granted")
                self.assertEqual(cursor.fetchone()[0], 0, "业务连接上不应持有领取锁")
