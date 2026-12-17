# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""DAG 模板升级后重发布全部已发布流程；--dry-run 只渲染校验。"""
import os
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from plane.orchestration.dag_publication import republish_published_definitions


class Command(BaseCommand):
    help = "Render and atomically republish every published orchestration DAG"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        root = os.environ.get("ORCHESTRATION_DAG_ROOT", "")
        if not root:
            raise CommandError("ORCHESTRATION_DAG_ROOT is not configured")
        count = republish_published_definitions(Path(root), dry_run=bool(options["dry_run"]))
        mode = "validated" if options["dry_run"] else "republished"
        self.stdout.write(self.style.SUCCESS(f"{mode} {count} published DAG definitions"))
