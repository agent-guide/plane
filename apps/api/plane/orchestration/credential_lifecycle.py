# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""应用数据凭证签发客户端（2026-12-08 凭据自助，仅签发）。

改版本模型定案：不再「切换版本」，改「部署新实例」——新实例 = 新 deploymentId，
凭证由 plane 侧**自助签发** + 领取。旧实例由管理端处理，plane 侧不撤销/删除
（撤销/删除/轮换等生命周期操作不需要）。

前置（agwmngr 管理端，真人勾一次）：应用被授予 `credential:issue` 操作。
身份：`conn.token` = 应用 service 令牌（agwmngr_svc_*）；`application_id`
来自 connection 响应（DirectConnection.application_id）。
"""
import json
import urllib.request

from .direct_call import (
    DirectCallError,
    _HTTP_TIMEOUT,
    _OPENER,
    _parse_json_response,
)

# 签发 scopes：契约 applicationScopes 白名单内，只取调用所需两项（catalog:read
# + deployment:invoke；observation:read 当前编排链不用）
ISSUE_SCOPES = ["catalog:read", "deployment:invoke"]


def _manager_url(conn, application_id: str) -> str:
    return (f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}"
            f"/members/applications/{application_id}/external-access")


def _map_manager_error(exc: urllib.error.HTTPError, phase: str) -> DirectCallError:
    """管理面 4xx/5xx → 错误码。401/403 = credential:issue 授权缺失（应用自助被拒）。"""
    try:
        detail = exc.read().decode(errors="replace")[:300]
    except OSError:
        detail = ""
    if exc.code in (401, 403):
        return DirectCallError("direct_binding_unauthorized",
                               f"manager {phase} rejected (HTTP {exc.code})——"
                               f"应用 credential:issue 授权缺失或 token 无效: {detail}")
    if exc.code == 404:
        return DirectCallError("direct_binding_missing",
                               f"manager {phase} not found (HTTP 404): {detail}")
    if exc.code >= 500:
        return DirectCallError("gateway_server_error",
                               f"manager {phase} server error HTTP {exc.code}: {detail}", retryable=True)
    return DirectCallError("gateway_rejected", f"manager {phase} HTTP {exc.code}: {detail}")


def issue_credential(conn, application_id: str, deployment_id: str, expires_at: str,
                     request_key: str) -> dict:
    """签发数据凭证（POST external-access）。返回 binding（含 id = binding_id）。"""
    body = {
        "deployment_id": deployment_id,
        "scopes": ISSUE_SCOPES,
        "expires_at": expires_at,
        "request_key": request_key,
    }
    url = _manager_url(conn, application_id)
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, method="POST", data=data,
                                 headers={"Authorization": f"Bearer {conn.token}",
                                          "Content-Type": "application/json"})
    try:
        with _OPENER.open(req, timeout=_HTTP_TIMEOUT) as response:
            return _parse_json_response(response.read())
    except urllib.error.HTTPError as exc:
        raise _map_manager_error(exc, "issue") from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"manager credential issue unreachable: {exc}") from exc
