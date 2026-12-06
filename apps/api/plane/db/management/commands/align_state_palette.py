# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""存量项目状态色对齐（2026-12-06：DEFAULT_STATES 换 2026-11-30 新色板）。

为什么是管理命令而不是数据迁移：只应动「仍是旧默认色」的行——精确匹配
(group, color) 识别，用户在「项目设置→状态」改过颜色的行不碰；迁移无条件
跑会覆盖自定义。升级 runbook 显式执行，幂等（旧色不存在即无操作）、
支持 --dry-run 预检。

用法：
  python manage.py align_state_palette --dry-run   # 只看会改哪些行
  python manage.py align_state_palette             # 执行对齐
"""
from django.core.management.base import BaseCommand
from django.db.models import Q

from plane.db.models import State
from plane.db.models.state import LEGACY_DEFAULT_STATE_COLORS


class Command(BaseCommand):
    help = ("存量状态色对齐 2026-11-30 新色板：仅改「(group, color) 仍等于旧"
            "默认值」的状态行，用户自定义色不动。幂等；--dry-run 仅预检。")

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", dest="dry_run",
                            help="只列出将更新的状态行，不落库")

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        match_q = Q()
        updates = {}  # id -> 新色（报告用）
        for (group, old_color), new_color in LEGACY_DEFAULT_STATE_COLORS.items():
            match_q |= Q(group=group, color__iexact=old_color)
        rows = list(State.objects.filter(match_q))
        # (group, color) 对号入座（iexact 匹配后以字典精确键回查）。
        # 同组同色的歧义对（cancelled+#AB4F48 = Failed 与 Cancelled）按名称
        # 区分：Failed 保持红，Cancelled 降为锌灰。
        to_update = []
        for state in rows:
            key = next((k for k in LEGACY_DEFAULT_STATE_COLORS
                        if k[0] == state.group and k[1].lower() == state.color.lower()), None)
            if key is None:
                continue
            new_color = LEGACY_DEFAULT_STATE_COLORS[key]
            if state.group == "cancelled" and state.color.lower() == "#ab4f48":
                if state.name == "Failed":
                    continue  # Failed 保持红（已是定稿色，无需动）
                new_color = "#6F6F76"
            to_update.append((state, new_color))
            updates[state.id] = new_color

        if not to_update:
            self.stdout.write("无旧默认色状态行，已是新色板（幂等通过）。")
            return
        for state, new_color in to_update:
            self.stdout.write(
                f"{'[dry-run] ' if dry_run else ''}{state.workspace_id} / "
                f"项目 {state.project_id} · {state.name}（{state.group}）"
                f" {state.color} → {new_color}")
        if dry_run:
            self.stdout.write(f"预检：{len(to_update)} 行待更新（--dry-run 未落库）。")
            return
        for state, new_color in to_update:
            state.color = new_color
        State.objects.bulk_update([state for state, _ in to_update], ["color"])
        self.stdout.write(self.style.SUCCESS(f"已对齐 {len(to_update)} 行。"))
