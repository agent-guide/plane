# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""工作项状态修复（issue-workflow-status-design §11）。

按冻结的流程定义和节点事实重算卡片状态，只处理仍在执行的主卡和流程托管的子卡。
已到终态的卡片一律跳过——终态之后用户手工改过的状态是后续事实，修复不得覆盖。

用法：
  python manage.py repair_issue_status --issue <issue_id>            # 修一张卡
  python manage.py repair_issue_status --execution <execution_id>    # 修一次执行的主卡与子卡
  python manage.py repair_issue_status --all-active --dry-run         # 预检全部活动执行
"""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "按冻结流程与节点事实重算工作项状态（仅活动执行；终态卡片不改写）。"

    def add_arguments(self, parser):
        parser.add_argument("--issue", dest="issue", help="工作项 ID")
        parser.add_argument("--execution", dest="execution", help="执行 ID（修它的主卡与子卡）")
        parser.add_argument("--all-active", action="store_true", dest="all_active", help="全部活动执行")
        parser.add_argument("--dry-run", action="store_true", dest="dry_run", help="只报告将修复的卡片")

    def handle(self, *args, **options):
        from plane.db.models import Issue
        from plane.orchestration.models import WorkItemExecution
        from plane.orchestration.state_machine import TERMINAL_STATUSES
        from plane.orchestration.issue_status_actions import repair_issue_status
        from plane.orchestration.child_issues import sync_child_issues

        executions = WorkItemExecution.objects.exclude(business_status__in=list(TERMINAL_STATUSES))
        if options.get("execution"):
            executions = executions.filter(id=options["execution"])
        elif options.get("issue"):
            executions = executions.filter(issue_id=options["issue"])
        elif not options.get("all_active"):
            raise CommandError("指定 --issue、--execution 或 --all-active 之一")
        dry_run = options.get("dry_run")
        repaired = skipped = 0
        for execution in executions.select_related("issue").order_by("created_at"):
            issue = execution.issue
            before = issue.state_id
            if Issue.objects.filter(id=issue.id, archived_at__isnull=False).exists():
                skipped += 1
                continue
            if dry_run:
                self.stdout.write(f"would repair {issue.id} (execution {execution.id}, {execution.business_status})")
                continue
            issue = repair_issue_status(issue)
            sync_child_issues(execution, event_id="repair-command")
            repaired += 1
            self.stdout.write(f"{'changed' if issue.state_id != before else 'unchanged'} {issue.id}")
        self.stdout.write(self.style.SUCCESS(f"repaired={repaired} skipped={skipped} dry_run={bool(dry_run)}"))
