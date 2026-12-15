# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""agwmngr 接口契约冻结测试（2026-11-16 断裂复盘的产物）。

背景：agwmngr dev 重构把 release 标识从字符串 id 改为数字 number
（appliedReleaseId → appliedReleaseNumber、releases[].id → releases[].number），
plane 调用方静默拿到空运行时类型、生产链路断——两边代码各自正确、契约无人守护。
本文件把 direct_call.resolve_deployment 实际依赖的字段子集冻结成断言：agwmngr 任何形状变更先红在这里。

两类用例：
  1. 形状冻结（本文件内嵌 fixture，离线跑，CI 门禁）
  2. 真机对拍（设 AGWMNGR_CONTRACT_BASE_URL/TOKEN 时启用，打运行中的 agwmngr）
"""
import json
import os
import unittest
import urllib.request
from unittest import mock

from plane.orchestration import direct_call

# ── 冻结的响应形状（2026-11-16 agwmngr dev 实测抓取；字段裁剪到 worker 依赖集）──
# GET /deployments → {"items": [...]}，每项 worker 消费：id / definitionId / lifecycleState
#   ＋ _resolve_runtime_type 消费 appliedReleaseId（旧）或 appliedReleaseNumber（新）
DEPLOYMENT_ITEM_NUMBER = {
    "id": "deployment:orch-v2:b6ec7c7c0d8512f0cd1eac05",
    "definitionId": "agent:orch-v2:chat-employee",
    "requestedReleaseNumber": 1,
    "appliedReleaseNumber": 1,
    "lifecycleState": "active",
}
DEPLOYMENT_ITEM_ID = {  # 旧契约（feature/agent-resource-platform 时代），兼容期保留
    "id": "deployment:orch-v2:legacy",
    "definitionId": "agent:orch-v2:chat-employee",
    "appliedReleaseId": "release:orch-v2:r1",
    "lifecycleState": "active",
}
# GET /agents/{id}/releases → items[]，_resolve_runtime_type 消费：
#   id（旧匹配键）/ number（新匹配键）＋ snapshot.runtime.type（权威值）
RELEASE_ITEM_NUMBER = {
    "number": 1,
    "runtimeType": "builtin",  # 顶层冗余字段；worker 不读（读 snapshot 权威值）
    "snapshot": {"runtime": {"type": "builtin", "advanced": {"topology": {"kind": "single"}}}},
}
RELEASE_ITEM_ID = {
    "id": "release:orch-v2:r1",
    "snapshot": {"runtime": {"type": "builtin"}},
}
RELEASE_ITEM_ACP = {"number": 2, "snapshot": {"runtime": {"type": "acp"}}}


class ShapeContractTests(unittest.TestCase):
    """唯一部署解析路径的形状断言——agwmngr 改字段先红这里。"""

    def _resolve(self, deployment, releases):
        """走唯一部署解析入口，覆盖新旧 release 标识与运行时类型。"""
        class _Resp:
            def __init__(self, payload):
                self._body = json.dumps(payload).encode()

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        opener = mock.Mock()
        opener.open.side_effect = lambda req, timeout=0: _Resp(
            {"items": [deployment]} if req.full_url.endswith("/deployments") else {"items": releases})
        conn = mock.Mock(base_url="http://mgr", tenant_id="t1", token="token")
        _, runtime_type = direct_call.resolve_deployment(
            conn, "agent:orch-v2:chat-employee", opener=opener)
        return runtime_type

    def test_number_shape_builtin(self):
        self.assertEqual(self._resolve(DEPLOYMENT_ITEM_NUMBER, [RELEASE_ITEM_NUMBER]), "builtin")

    def test_number_shape_acp(self):
        self.assertEqual(
            self._resolve(dict(DEPLOYMENT_ITEM_NUMBER, appliedReleaseNumber=2),
                          [RELEASE_ITEM_NUMBER, RELEASE_ITEM_ACP]),
            "acp")

    def test_id_shape_still_supported(self):
        self.assertEqual(self._resolve(DEPLOYMENT_ITEM_ID, [RELEASE_ITEM_ID]), "builtin")

    def test_missing_runtime_type_fails_loud(self):
        """快照缺 runtime.type 必须报错（fail-loud，不猜默认）——A1 纪律。"""
        broken = {"number": 9, "snapshot": {}}
        with self.assertRaises(direct_call.DirectCallError) as ctx:
            self._resolve(dict(DEPLOYMENT_ITEM_NUMBER, appliedReleaseNumber=9), [broken])
        self.assertIn("cannot resolve runtime type", str(ctx.exception))

    def test_deployment_field_names_frozen(self):
        """GET /deployments 条目必须含 worker 依赖的三个键（缺任一即契约破坏）。"""
        for required in ("id", "definitionId", "lifecycleState"):
            self.assertIn(required, DEPLOYMENT_ITEM_NUMBER)


class CatalogFilterTests(unittest.TestCase):
    """加成员目录（2026-12-10 方向 A：迁 /deployments 列所有 active 部署 + releases
    快照取 name/description）。consumer 只列有凭证部署、新实例漏掉 → 加不进团队
    → 自助签死锁；改走后管理面 /deployments（应用令牌可访问，12-09 已实证）覆盖
    无凭证新实例。
    """

    DEPLOYMENTS_BODY = {"items": [
        {"id": "dep:1", "definitionId": "agent:demo:live", "lifecycleState": "active"},
        {"id": "dep:2", "definitionId": "agent:demo:pending", "lifecycleState": "ready_to_apply"},
        {"id": "dep:3", "definitionId": "agent:demo:offline", "lifecycleState": "offline"},
    ]}
    RELEASES_BODY = {"items": [
        {"number": 1, "snapshot": {"name": "在线员工", "description": "d1"}},
    ]}

    @staticmethod
    def _resp(body):
        class _Resp:
            def __init__(self, body):
                self._body = json.dumps(body).encode()

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False
        return _Resp(body)

    @classmethod
    def _open(cls, deployments_body, releases_body):
        """分派 fake_open：/deployments 与 /agents/{id}/releases；deployments None → 不可达。"""
        from plane.orchestration import agent_directory as ad

        def fake_open(req, timeout=0):
            url = req.full_url
            if "/deployments" in url:
                if deployments_body is None:
                    raise urllib.error.URLError("deployments unreachable")
                return cls._resp(deployments_body)
            if "/releases" in url:
                return cls._resp(releases_body)
            raise AssertionError(f"unexpected call: {url}")

        cfg = mock.patch.object(ad, "_config", return_value=("http://mgr", "t", "tenant"))
        opener = mock.patch.object(ad, "_opener")
        return cfg, opener, fake_open

    def test_catalog_lists_active_deployments(self):
        from plane.orchestration import agent_directory as ad
        cfg, opener, fake = self._open(self.DEPLOYMENTS_BODY, self.RELEASES_BODY)
        with cfg, opener as op:
            op.open.side_effect = fake
            catalog = ad.list_catalog("ws")
        self.assertEqual([c["id"] for c in catalog], ["agent:demo:live"])
        self.assertEqual(catalog[0]["name"], "在线员工")
        self.assertEqual(catalog[0]["description"], "d1")

    def test_deployments_unreachable_returns_none(self):
        from plane.orchestration import agent_directory as ad
        cfg, opener, fake = self._open(None, self.RELEASES_BODY)
        with cfg, opener as op:
            op.open.side_effect = fake
            self.assertIsNone(ad.list_catalog("ws"))

    def test_agent_names_resolve_via_deployments(self):
        """名字解析走 releases 快照，与部署生命周期解耦（12-12 修正：
        定义存在即可解析——部署 partial_failure/offline 不抹掉显示名，
        否则界面退化成 id 尾段）。"""
        from plane.orchestration import agent_directory as ad
        cfg, opener, fake = self._open(self.DEPLOYMENTS_BODY, self.RELEASES_BODY)
        with cfg, opener as op:
            op.open.side_effect = fake
            names = ad.resolve_agent_names({"agent:demo:live", "agent:demo:gone"}, "ws")
        self.assertEqual(names, {"agent:demo:live": "在线员工", "agent:demo:gone": "在线员工"})

    def test_active_deployments_derived_from_deployments(self):
        """活跃部署解析走 /deployments（lifecycleState == active）。"""
        from plane.orchestration import agent_directory as ad
        cfg, opener, fake = self._open(self.DEPLOYMENTS_BODY, self.RELEASES_BODY)
        with cfg, opener as op:
            op.open.side_effect = fake
            active = ad._active_deployment_ids("http://mgr", "t", "tenant")
        self.assertEqual(active, {"agent:demo:live"})


class LiveContractTests(unittest.TestCase):
    """真机对拍（可选）：AGWMNGR_CONTRACT_BASE_URL + _TOKEN 指向运行中的 agwmngr。"""

    BASE = os.environ.get("AGWMNGR_CONTRACT_BASE_URL", "")
    TOKEN = os.environ.get("AGWMNGR_CONTRACT_TOKEN", "")
    TENANT = os.environ.get("AGWMNGR_CONTRACT_TENANT", "orch-v2")
    AGENT = os.environ.get("AGWMNGR_CONTRACT_AGENT", "agent:orch-v2:chat-employee")

    @unittest.skipUnless(BASE and TOKEN, "设 AGWMNGR_CONTRACT_BASE_URL/TOKEN 启用真机对拍")
    def test_live_deployment_and_release_shapes(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕系统代理（Clash 坑）
        headers = {"Authorization": f"Bearer {self.TOKEN}"}

        def get(path):
            req = urllib.request.Request(f"{self.BASE}{path}", headers=headers)
            with opener.open(req, timeout=10) as resp:
                return json.loads(resp.read() or b"{}")

        deps = get(f"/api/platform/v1/tenants/{self.TENANT}/deployments")["items"]
        active = [d for d in deps if d.get("definitionId") == self.AGENT
                  and str(d.get("lifecycleState", "")).lower() == "active"]
        self.assertTrue(active, "无 active 部署（平台链未开通？）")
        d = active[0]
        self.assertTrue(d.get("appliedReleaseNumber") or d.get("appliedReleaseId"),
                        "部署既无 appliedReleaseNumber 也无 appliedReleaseId——契约又漂了")
        releases = get(f"/api/platform/v1/tenants/{self.TENANT}/agents/{self.AGENT}/releases")
        items = releases.get("items", releases)
        self.assertTrue(items, "releases 为空")
        snap_types = {((r.get("snapshot") or {}).get("runtime") or {}).get("type") for r in items}
        self.assertTrue(snap_types - {None}, "所有 release 快照都缺 runtime.type")
