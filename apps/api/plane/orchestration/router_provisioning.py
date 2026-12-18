# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""Idempotent release/deployment provisioning for the tenant internal router.

A human Tenant member creates the definition once. Plane's application account
publishes the current draft and ensures its active deployment. Runtime discovery
then selects the highest active applied release through the existing contract.
"""

import json
import time
import urllib.error
import urllib.request

from .agent_directory import _config


class RouterProvisioningError(RuntimeError):
    pass


class WorkflowRouterProvisioner:
    def __init__(self, workspace_id, *, opener=None, timeout=120, poll_interval=3):
        config = _config(str(workspace_id))
        if not config:
            raise RouterProvisioningError("Workspace platform connection is not configured")
        self.base, self.token, self.tenant = config
        self.router = f"agent:{self.tenant}:workflow-router"
        self.prefix = f"/api/platform/v1/tenants/{self.tenant}"
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.timeout = timeout
        self.poll_interval = poll_interval

    def _call(self, method, path, payload=None):
        request = urllib.request.Request(
            f"{self.base}{path}", method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            data=json.dumps(payload).encode() if payload is not None else None,
        )
        try:
            with self.opener.open(request, timeout=15) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read() or b"{}")
            except (ValueError, TypeError):
                detail = {}
            message = detail.get("error") or detail.get("message") or "request failed"
            raise RouterProvisioningError(f"{method} {path}: HTTP {exc.code}: {message}") from exc
        except (OSError, ValueError) as exc:
            raise RouterProvisioningError(f"{method} {path}: {exc}") from exc

    def definition_exists(self):
        agents = self._call("GET", f"{self.prefix}/agents").get("items") or []
        return any(item.get("id") == self.router for item in agents)

    def _gateway(self, explicit=None):
        if explicit:
            return explicit
        access = self._call("GET", "/api/platform/v1/access")
        gateways = {
            item.get("gatewayId") for item in access.get("gatewayGrants") or []
            if item.get("tenantId") == self.tenant and item.get("gatewayId")
        }
        if len(gateways) != 1:
            raise RouterProvisioningError(
                f"Expected exactly one Gateway grant for tenant {self.tenant}; "
                "pass --gateway explicitly when multiple Gateways are available"
            )
        return gateways.pop()

    def ensure(self, *, gateway_id=None):
        detail = self._call("GET", f"{self.prefix}/agents/{self.router}")
        releases = self._call("GET", f"{self.prefix}/agents/{self.router}/releases").get("items") or []
        release = next((item for item in releases if item.get("draftRevision") == detail["revision"]), None)
        if release is None:
            release = self._call("POST", f"{self.prefix}/agents/{self.router}/releases", {
                "expected_revision": detail["revision"],
            })
        number = release["number"]
        deployments = self._call(
            "GET", f"{self.prefix}/deployments?definition_id={self.router}"
        ).get("items") or []
        deployment = next((item for item in deployments
                           if item.get("lifecycleState") == "active"
                           and item.get("appliedReleaseNumber") == number), None)
        if deployment is None:
            gateway = self._gateway(gateway_id)
            key = f"plane-router-{gateway}-release-{number}"
            deployment = next((item for item in deployments
                               if item.get("requestedReleaseNumber") == number
                               and (item.get("target") or {}).get("gatewayId") == gateway), None)
            if deployment is None:
                deployment = self._call("POST", f"{self.prefix}/deployments", {
                    "definition_id": self.router, "release_number": number,
                    "expected_draft_revision": detail["revision"],
                    "gateway_id": gateway, "request_key": key,
                })
            deployment_id = deployment["id"]
            self._call("POST", f"{self.prefix}/deployments/{deployment_id}/key-binding", {})
            self._call("POST", f"{self.prefix}/deployments/{deployment_id}/apply", {
                "request_key": f"{key}-apply",
            })
        deployment_id = deployment["id"]
        deadline = time.monotonic() + self.timeout
        while True:
            current = self._call("GET", f"{self.prefix}/deployments/{deployment_id}")
            if current.get("lifecycleState") == "active" and current.get("operationState") == "stable":
                if current.get("appliedReleaseNumber") != number:
                    raise RouterProvisioningError(
                        f"Active router applied release {current.get('appliedReleaseNumber')} instead of {number}"
                    )
                return {"tenant": self.tenant, "release": number, "deployment_id": deployment_id}
            if time.monotonic() >= deadline:
                raise RouterProvisioningError(
                    "Router deployment did not become active/stable: "
                    f"lifecycle={current.get('lifecycleState')} operation={current.get('operationState')} "
                    f"failure={current.get('failureCode')}"
                )
            time.sleep(self.poll_interval)
