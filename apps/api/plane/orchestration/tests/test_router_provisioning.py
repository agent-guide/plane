# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
import io
import json
import urllib.error
from unittest import mock

from django.test import SimpleTestCase

from plane.orchestration.router_provisioning import RouterProvisioningError, WorkflowRouterProvisioner


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return json.dumps(self.payload).encode()


class _Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request.get_method(), request.full_url,
                           json.loads(request.data) if request.data else None))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return _Response(response)


def _provisioner(responses):
    opener = _Opener(responses)
    with mock.patch("plane.orchestration.router_provisioning._config",
                    return_value=("http://manager", "app-token", "tenant-a")):
        provisioner = WorkflowRouterProvisioner("workspace-id", opener=opener, timeout=0, poll_interval=0)
    return provisioner, opener


class WorkflowRouterProvisioningTests(SimpleTestCase):
    def test_publishes_current_draft_infers_gateway_and_activates_release(self):
        provisioner, opener = _provisioner([
            {"revision": 2}, {"items": []}, {"number": 2}, {"items": []},
            {"gatewayGrants": [{"tenantId": "tenant-a", "gatewayId": "default"}]},
            {"id": "deployment-2"}, {}, {},
            {"lifecycleState": "active", "operationState": "stable", "appliedReleaseNumber": 2},
        ])
        result = provisioner.ensure()
        self.assertEqual(result, {"tenant": "tenant-a", "release": 2, "deployment_id": "deployment-2"})
        create = next(call for call in opener.calls if call[0] == "POST" and call[1].endswith("/deployments"))
        self.assertEqual(create[2]["gateway_id"], "default")
        self.assertEqual(create[2]["release_number"], 2)
        self.assertEqual(create[2]["request_key"], "plane-router-default-release-2")

    def test_existing_active_release_is_reused_without_mutations(self):
        provisioner, opener = _provisioner([
            {"revision": 2}, {"items": [{"number": 2, "draftRevision": 2}]},
            {"items": [{"id": "deployment-2", "lifecycleState": "active", "appliedReleaseNumber": 2}]},
            {"lifecycleState": "active", "operationState": "stable", "appliedReleaseNumber": 2},
        ])
        self.assertEqual(provisioner.ensure()["deployment_id"], "deployment-2")
        self.assertFalse(any(call[0] == "POST" for call in opener.calls))

    def test_multiple_gateways_require_explicit_choice(self):
        provisioner, _ = _provisioner([
            {"revision": 2}, {"items": [{"number": 2, "draftRevision": 2}]}, {"items": []},
            {"gatewayGrants": [
                {"tenantId": "tenant-a", "gatewayId": "one"},
                {"tenantId": "tenant-a", "gatewayId": "two"},
            ]},
        ])
        with self.assertRaisesRegex(RouterProvisioningError, "pass --gateway explicitly"):
            provisioner.ensure()

    def test_permission_failure_is_not_reported_as_success(self):
        error = urllib.error.HTTPError("http://manager", 403, "forbidden", None,
                                       io.BytesIO(b'{"error":"application operation grant required"}'))
        provisioner, _ = _provisioner([error])
        with self.assertRaisesRegex(RouterProvisioningError, "HTTP 403"):
            provisioner.ensure()
