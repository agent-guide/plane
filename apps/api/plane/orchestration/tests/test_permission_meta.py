# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""授权元测试（default-deny 纪律守卫，2026-12-03 批 1）。

遍历编排域全部路由，断言：
1. internal/** 路由的视图不继承 OrchestrationBaseView（它们走独立 token/签名鉴权）；
2. 其余用户态路由的视图必须继承 OrchestrationBaseView（default-deny 基类）——
   新端点忘了声明权限 → 本测试红，而不是裸奔上线。
"""

from django.test import SimpleTestCase

from plane.orchestration import urls as orch_urls
from plane.orchestration.permissions import OrchestrationBaseView


class PermissionMetaTest(SimpleTestCase):
    def test_every_user_facing_endpoint_uses_default_deny_base(self):
        routes = orch_urls.urlpatterns + getattr(orch_urls, "extra_urlpatterns", [])
        missing, internal_wrong = [], []
        for pattern in routes:
            name = getattr(pattern, "name", "") or ""
            route = str(pattern.pattern)
            view_cls = getattr(getattr(pattern, "callback", None), "view_class", None)
            if view_cls is None:
                continue
            if route.startswith("internal/"):
                # internal 端点：独立鉴权，不应误用用户态基类
                if issubclass(view_cls, OrchestrationBaseView):
                    internal_wrong.append(name)
                continue
            if not issubclass(view_cls, OrchestrationBaseView):
                missing.append(f"{name} ({route}) -> {view_cls.__name__}")
        self.assertEqual(internal_wrong, [], "internal 端点误用用户态基类")
        self.assertEqual(
            missing, [],
            "用户态端点未接入 default-deny 基类（必须继承 OrchestrationBaseView 并声明作用域）",
        )
