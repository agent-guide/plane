# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""状态默认色板守护（2026-12-06：新旧项目状态色不一致事故的防漂移契约）。

事实源双轨是产品结构（行级可编辑 + 组级回退），但**默认值必须同一套**：
- 后端 DEFAULT_STATES（新项目种子，看板列头读 DB 行级色）
- 前端 packages/constants STATE_GROUPS（组级回退图标色）

任一侧单独改色板 → 新项目与组级回退视觉不一致（12-06 实证：11-30 只改
constants，新项目回退旧色）。本测试把两处锁死：改色板必须两处同步。
"""

import re
from pathlib import Path
from unittest import TestCase as PlainTestCase

from django.test import TestCase as DjangoTestCase

from plane.db.models.state import (
    DEFAULT_STATES, LEGACY_DEFAULT_STATE_COLORS, StateGroup)

# 组级基色（constants STATE_GROUPS 的 2026-11-30 新色板，防回退锚点）
EXPECTED_GROUP_COLORS = {
    StateGroup.BACKLOG.value: "#6f6f76",
    StateGroup.UNSTARTED.value: "#636b9e",
    StateGroup.STARTED.value: "#a3803a",
    StateGroup.COMPLETED.value: "#4c8a63",
    StateGroup.CANCELLED.value: "#ab4f48",
    StateGroup.TRIAGE.value: "#3f3f46",
}

# 状态级精确锚点（12-06 定稿 =「物流通关演示」走查手调版：子状态独立色相
# ——等待确认青蓝 / 受阻紫 / 取消锌灰降权，与主状态色系拉开）
EXPECTED_STATE_COLORS = {
    "Backlog": "#6F6F76",
    "Todo": "#636B9E",
    "In Progress": "#A3803A",
    "Waiting Confirmation": "#3D7E8E",
    "Blocked": "#9D6390",
    "Done": "#4C8A63",
    "Failed": "#AB4F48",
    "Cancelled": "#6F6F76",
    "Triage": "#3F3F46",
}

CONSTANTS_STATE_TS = (
    Path(__file__).resolve().parents[5] / "packages/constants/src/state.ts")


class DefaultStatePaletteTests(PlainTestCase):
    def test_template_colors_match_constants_palette(self):
        """DEFAULT_STATES 与状态级锚点逐一相等（12-06 定稿：子状态独立色相）。"""
        for state in DEFAULT_STATES:
            expected = EXPECTED_STATE_COLORS.get(state["name"])
            self.assertIsNotNone(expected, f"模板状态 {state['name']} 不在锚点表")
            self.assertEqual(state["color"].lower(), expected.lower(),
                             f"{state['name']} 色 {state['color']} ≠ 定稿 {expected}")

    def test_constants_ts_palette_unchanged(self):
        """constants STATE_GROUPS 组级色与锚点一致（前端单独改色也拦）。
        triage 不在 constants 组表里（仅模板种子），跳过。"""
        self.assertTrue(CONSTANTS_STATE_TS.is_file(), f"缺 {CONSTANTS_STATE_TS}")
        src = CONSTANTS_STATE_TS.read_text(encoding="utf-8")
        for group, expected in EXPECTED_GROUP_COLORS.items():
            if group == StateGroup.TRIAGE.value:
                continue
            pattern = rf'key: "{group}".*?color: "{expected}"'
            self.assertRegex(
                src, re.compile(pattern, re.DOTALL),
                f"constants {group} 组级色不再是 {expected}——若刻意换色板，"
                "须同步 DEFAULT_STATES 与本测试锚点（三处一批）")

    def test_icon_fallback_palettes_aligned(self):
        """图标默认色板（blocks + plane-compat 两份 STATE_GROUP_COLORS）与
        锚点一致——组头图标不传 color 时走这层默认（12-06 状态列表旧色
        的第二漏点）。"""
        web_root = Path(__file__).resolve().parents[5]
        for rel in ("packages/blocks/src/icons/state/helper.tsx",
                    "apps/web/core/plane-compat/propel-icons/state/helper.tsx"):
            f = web_root / rel
            self.assertTrue(f.is_file(), f"缺 {f}")
            src = f.read_text(encoding="utf-8")
            for group, expected in EXPECTED_GROUP_COLORS.items():
                pattern = rf'{group}: "#{expected[1:].upper()}"|{group}: "#{expected[1:].lower()}"'
                self.assertRegex(
                    src, pattern,
                    f"{rel} 的 {group} 默认色偏离 {expected}——色板必须全部源同步")


    def test_legacy_map_covers_all_template_groups(self):
        """legacy 映射覆盖每个模板 group（回填命令的识别面完整）。"""
        for state in DEFAULT_STATES:
            group = state["group"]
            self.assertTrue(any(k[0] == group for k in LEGACY_DEFAULT_STATE_COLORS),
                            f"{group} 无 legacy 旧色映射")


class AlignPaletteCommandTests(DjangoTestCase):
    def test_align_palette_command_only_touches_legacy_defaults(self):
        """回填命令：旧默认色行更新、自定义色不动、幂等。"""
        from django.contrib.auth import get_user_model
        from plane.db.models import Project, State, Workspace
        from plane.db.models.state import EXTERNAL_STATE_SOURCE
        from django.core.management import call_command
        from io import StringIO

        user = get_user_model().objects.create_user(email="pal@test.io", username="pal")
        ws = Workspace.objects.create(name="pal", slug="pal-ws", owner=user)
        project = Project.objects.create(
            name="palp", identifier="PALX", workspace=ws, created_by=user)
        legacy = State.objects.create(
            workspace=ws, project=project, name="In Progress", color="#F59E0B",
            group=StateGroup.STARTED.value,
            external_source=EXTERNAL_STATE_SOURCE, external_id="running")
        custom = State.objects.create(
            workspace=ws, project=project, name="客户自配色", color="#BADA55",
            group=StateGroup.STARTED.value)

        out = StringIO()
        call_command("align_state_palette", "--dry-run", stdout=out)
        self.assertIn("1 行待更新", out.getvalue())

        call_command("align_state_palette", stdout=out)
        legacy.refresh_from_db(); custom.refresh_from_db()
        self.assertEqual(legacy.color, "#A3803A")
        self.assertEqual(custom.color, "#BADA55")  # 自定义色不碰

        # 幂等：再跑无待更新
        out2 = StringIO()
        call_command("align_state_palette", stdout=out2)
        self.assertIn("已是新色板", out2.getvalue())
