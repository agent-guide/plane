# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from django.core.management.base import BaseCommand, CommandError

from plane.orchestration.models import WorkspaceOrchestrationBinding, WorkflowVersion
from plane.orchestration.router_provisioning import RouterProvisioningError, WorkflowRouterProvisioner


class Command(BaseCommand):
    help = "Publish and activate existing tenant workflow-router definitions with Plane application credentials"

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--workspace", action="append", help="Workspace slug; repeat for multiple workspaces")
        target.add_argument("--all-bound", action="store_true", help="Process every bound tenant")
        parser.add_argument("--gateway", help="Gateway ID; required when a tenant has multiple Gateway grants")
        parser.add_argument("--timeout", type=int, default=120)

    def handle(self, *args, **options):
        bindings = WorkspaceOrchestrationBinding.objects.select_related("workspace").order_by("tenant_id")
        if options["workspace"]:
            bindings = bindings.filter(workspace__slug__in=options["workspace"])
            found = {binding.workspace.slug for binding in bindings}
            missing = sorted(set(options["workspace"]) - found)
            if missing:
                raise CommandError(f"Workspace platform binding not found: {', '.join(missing)}")

        # One router serves every workspace bound to the tenant. Provision each
        # tenant once, using its first workspace solely to resolve the app token.
        by_tenant = {}
        for binding in bindings:
            by_tenant.setdefault(binding.tenant_id, binding.workspace)
        if not by_tenant:
            raise CommandError("No workspace platform bindings selected")

        for tenant, workspace in by_tenant.items():
            provisioner = WorkflowRouterProvisioner(workspace.id, timeout=options["timeout"])
            try:
                if not provisioner.definition_exists():
                    uses_router = any(
                        (version.definition or {}).get("nodes")
                        and any(node.get("internalRouter") for node in (version.definition or {}).get("nodes") or [])
                        for version in WorkflowVersion.objects.filter(
                            workflow__project__workspace__orchestration_binding__tenant_id=tenant
                        ).only("definition")
                    )
                    if uses_router:
                        raise RouterProvisioningError(
                            f"{provisioner.router} is required by a workflow but does not exist; "
                            "a human Tenant member must create it first"
                        )
                    self.stdout.write(f"{tenant}: router not defined and unused; skipped")
                    continue
                result = provisioner.ensure(gateway_id=options["gateway"])
            except RouterProvisioningError as exc:
                raise CommandError(f"{tenant}: {exc}") from exc
            self.stdout.write(self.style.SUCCESS(
                f"{tenant}: workflow-router release {result['release']} active/stable "
                f"({result['deployment_id']})"
            ))
