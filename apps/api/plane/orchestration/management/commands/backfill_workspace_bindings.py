# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""历史工作区租户绑定回填（2026-12-04：租户绑定功能上线对齐步骤）。

为什么是管理命令而不是 Django 数据迁移：回填数据来源是 env
（AGWMNGR_TENANT_ID/TOKEN）——migration 在什么环境执行就读到什么 env，
产物不确定（CI/测试环境会物化空绑定）。升级 runbook 显式执行本命令，
幂等（已有绑定的工作区跳过）、支持 --dry-run 预检。

用法：
  python manage.py backfill_workspace_bindings --dry-run   # 只看会写什么
  python manage.py backfill_workspace_bindings             # 执行回填
"""
from django.core.management.base import BaseCommand

from plane.orchestration.models import WorkspaceOrchestrationBinding
from plane.orchestration.platform_connections import invalidate_cache, write_binding_token


class Command(BaseCommand):
    help = ("为所有无绑定的历史工作区，以 env 当前值（AGWMNGR_TENANT_ID/TOKEN）"
            "物化执行平台租户绑定。幂等；--dry-run 仅预检。")

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", dest="dry_run",
                            help="只列出将写入的绑定，不落库")

    def handle(self, *args, **options):
        import os
        dry_run = options["dry_run"]
        tenant = os.environ.get("AGWMNGR_TENANT_ID", "").strip()
        token = os.environ.get("AGWMNGR_TENANT_TOKEN", "").strip()
        application_id = os.environ.get("AGWMNGR_APPLICATION_ID", "").strip()
        if not tenant or not token:
            self.stderr.write("env 缺 AGWMNGR_TENANT_ID/AGWMNGR_TENANT_TOKEN——无法回填")
            raise SystemExit(1)

        # 所有还没有绑定的工作区（含已有团队的历史工作区——对齐正是为它们）
        from plane.db.models.workspace import Workspace
        targets = Workspace.objects.exclude(orchestration_binding__isnull=False)
        created = 0
        existing_before = WorkspaceOrchestrationBinding.objects.count()
        for ws in targets.iterator():
            if dry_run:
                self.stdout.write(f"[dry-run] 将为 {ws.slug} 绑定租户 {tenant}")
                created += 1
                continue
            binding = WorkspaceOrchestrationBinding(
                workspace=ws, tenant_id=tenant, application_id=application_id, created_by=None)
            write_binding_token(binding, token)
            binding.save()
            self.stdout.write(f"已为 {ws.slug} 绑定租户 {tenant}")
            created += 1

        # 12-08 凭据自助：已有绑定但 application_id 空的，回填 application_id
        # （新增字段的历史补齐；幂等——非空跳过）
        backfilled = 0
        if application_id:
            for b in WorkspaceOrchestrationBinding.objects.filter(application_id="").iterator():
                if dry_run:
                    self.stdout.write(f"[dry-run] 将回填 {b.workspace.slug} 的 application_id")
                else:
                    b.application_id = application_id
                    b.save(update_fields=["application_id", "updated_at"])
                backfilled += 1

        invalidate_cache()
        # dry-run 只计数不落库——跳过数以执行前的既有绑定数为准（曾按
        # 「库内总数−新建数」倒算，dry-run 时得出负数）
        self.stdout.write(self.style.SUCCESS(
            f"完成：新建绑定 {created}、回填 application_id {backfilled}"
            f"{'（dry-run 未落库）' if dry_run else ''}，已有绑定跳过 {existing_before}"))
