#!/usr/bin/env python3
"""Publish/deploy an existing internal router with Plane's application account.

Initial definition creation is a one-time human Tenant setup step. This script
never uses a personnel/admin token and never creates Agent definitions.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "plane.settings.local")
import django
django.setup()

from plane.db.models import Workspace
from plane.orchestration.agent_directory import _config

workspace = Workspace.objects.get(slug=os.environ.get("PLANE_WORKSPACE_SLUG", "orch-v2-local"))
config = _config(str(workspace.id))
if not config:
    raise SystemExit("Workspace platform connection is not configured")
base, token, tenant = config
router = f"agent:{tenant}:workflow-router"
gateway = os.environ.get("GW_ID", "agw-local")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method, path, payload=None):
    req = urllib.request.Request(
        f"{base}{path}", method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    try:
        with opener.open(req, timeout=15) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = json.loads(exc.read() or b"{}")
        raise RuntimeError(f"{method} {path}: HTTP {exc.code} {json.dumps(detail, ensure_ascii=False)}") from exc


agents = call("GET", f"/api/platform/v1/tenants/{tenant}/agents").get("items", [])
if not any(a.get("id") == router for a in agents):
    raise SystemExit(f"{router} does not exist; a human Tenant member must create the definition first")
detail = call("GET", f"/api/platform/v1/tenants/{tenant}/agents/{router}")
releases = call("GET", f"/api/platform/v1/tenants/{tenant}/agents/{router}/releases").get("items", [])
matching_release = next((r for r in releases if r.get("draftRevision") == detail["revision"]), None)
if matching_release:
    release = matching_release["number"]
else:
    release = call("POST", f"/api/platform/v1/tenants/{tenant}/agents/{router}/releases", {
        "expected_revision": detail["revision"],
    })["number"]
deployments = call("GET", f"/api/platform/v1/tenants/{tenant}/deployments").get("items", [])
deployment = next((d for d in deployments if d.get("definitionId") == router
                   and d.get("lifecycleState") == "active"
                   and d.get("appliedReleaseNumber") == release), None)
if not deployment:
    deployment = call("POST", f"/api/platform/v1/tenants/{tenant}/deployments", {
        "definition_id": router, "release_number": release, "gateway_id": gateway,
        "request_key": f"local-router-release-{release}",
    })
    did = deployment["id"]
    call("POST", f"/api/platform/v1/tenants/{tenant}/deployments/{did}/key-binding", {})
    call("POST", f"/api/platform/v1/tenants/{tenant}/deployments/{did}/apply", {
        "request_key": f"local-router-release-{release}-apply",
    })
did = deployment["id"]
for _ in range(40):
    current = call("GET", f"/api/platform/v1/tenants/{tenant}/deployments/{did}")
    if current.get("lifecycleState") == "active" and current.get("operationState") == "stable":
        print("Platform router is active/stable")
        break
    time.sleep(3)
else:
    print("Platform router did not converge", current.get("lifecycleState"), current.get("operationState"))
    sys.exit(1)
