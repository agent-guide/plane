# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""节点间数据传递测试（node-output-passing §三/§4.3）：
- 下游注入优先 conclusion（无则回退 output）；
- agent 产物进「前置节点产物清单」（file_id + 节点归属）；
- 卡片资料段排除 agent 产物（不与产物清单重复注入）。
"""

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import override_settings

import uuid

from .test_agent_ask import AgentAskTestBase


@override_settings()
class NodePassingTests(AgentAskTestBase):
    def _agent_asset(self, name="数据.xlsx", node_name="报关单生成"):
        from plane.db.models import FileAsset
        stored = default_storage.save(f"agent-output/{uuid.uuid4()}/{name}", ContentFile(b"x"))
        return FileAsset.objects.create(
            workspace_id=self.ex.issue.project.workspace_id,
            project_id=self.ex.issue.project_id,
            issue=self.ex.issue,
            entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
            attributes={"name": name, "agent_generated": True, "node_name": node_name},
            asset=stored, size=1, is_uploaded=True,
        )

    def setUp(self):
        self.ex = self._running_execution()

    def test_prompt_prefers_conclusion(self):
        from plane.orchestration.models import NodeRuntimeRecord
        from plane.orchestration.execution_context import build_node_prompt
        NodeRuntimeRecord.objects.create(
            execution=self.ex, node_key="prev_0",
            status=NodeRuntimeRecord.Status.SUCCESS,
            result={"output": "过程叙述……【最终结论】毛重 480 KGM",
                    "conclusion": "【最终结论】毛重 480 KGM"})
        node = {"key": "analyze_0", "name": "审核", "prompt": "审核"}
        prompt = build_node_prompt(node=node, issue=self.ex.issue, prior_outputs=[
            {"node_key": "prev_0", "output": "过程叙述……【最终结论】毛重 480 KGM",
             "conclusion": "【最终结论】毛重 480 KGM"}])
        self.assertIn("前置节点 prev_0 输出：【最终结论】毛重 480 KGM", prompt)
        self.assertNotIn("过程叙述……", prompt)

    def test_prompt_falls_back_to_output(self):
        from plane.orchestration.execution_context import build_node_prompt
        node = {"key": "analyze_0", "name": "审核", "prompt": "审核"}
        prompt = build_node_prompt(node=node, issue=self.ex.issue, prior_outputs=[
            {"node_key": "prev_0", "output": "全文产出", "conclusion": ""}])
        self.assertIn("前置节点 prev_0 输出：全文产出", prompt)

    def test_agent_artifacts_listed_with_owner(self):
        from plane.orchestration.execution_context import build_node_prompt
        asset = self._agent_asset()
        node = {"key": "analyze_0", "name": "审核", "prompt": "审核"}
        prompt = build_node_prompt(node=node, issue=self.ex.issue, prior_outputs=[])
        self.assertIn("前置节点产物清单", prompt)
        self.assertIn(f"file_id={asset.id}", prompt)
        self.assertIn("报关单生成产出", prompt)
        self.assertIn("read_attachment", prompt)
        self.assertIn("不要从上游叙述中抄数字", prompt)

    def test_prior_output_budget_keeps_nearest_and_marks_omissions(self):
        from plane.orchestration.execution_context import build_node_prompt
        prompt = build_node_prompt(
            node={"key": "join", "name": "join"}, issue=self.ex.issue,
            prior_outputs=[{"node_key": "old", "output": "O" * 20000},
                           {"node_key": "middle", "output": "M" * 15000},
                           {"node_key": "near", "output": "N" * 10000}],
        )
        self.assertNotIn("O" * 100, prompt)
        self.assertIn("N" * 10000, prompt)
        self.assertIn("该上游内联正文已按预算截断", prompt)
        self.assertIn("省略最早祖先 1 个", prompt)
        self.assertIn("上游内联正文预算为 24000 字符", prompt)

    def test_budget_prioritizes_direct_parent_over_distant_ancestors(self):
        from plane.orchestration.execution_context import build_node_prompt
        prompt = build_node_prompt(
            node={"key": "join", "name": "join"}, issue=self.ex.issue,
            prior_outputs=[{"node_key": "a", "output": "A" * 100, "upstream_distance": 3},
                           {"node_key": "b", "output": "DIRECT_PARENT", "upstream_distance": 1},
                           {"node_key": "c", "output": "C" * 12000, "upstream_distance": 2},
                           {"node_key": "d", "output": "D" * 12000, "upstream_distance": 3}],
        )
        self.assertIn("DIRECT_PARENT", prompt)
        self.assertIn("前置节点 b 输出", prompt)

    def test_condition_prompt_lists_only_supplied_upstream_artifacts(self):
        from plane.orchestration.execution_context import build_condition_prompt
        prompt = build_condition_prompt(
            node={"key": "route_1", "name": "选择处理方式"}, issue=self.ex.issue,
            labels=["普通", "加急"], prior_outputs=[{
                "node_key": "work_0", "conclusion": "摘要不足",
                "artifacts": [{"file_id": "file-upstream", "name": "完整单据.txt", "size": 9000, "complete": True}],
            }],
        )
        self.assertIn("file_id=file-upstream", prompt)
        self.assertIn("完整单据.txt", prompt)
        self.assertIn("摘要不足", prompt)
        self.assertIn("不要根据摘要不完整地猜测分支", prompt)

    def test_issue_materials_excludes_agent_generated(self):
        from plane.orchestration.execution_context import _issue_materials
        self._agent_asset(name="prod.xlsx")
        # 用户手传附件（无 agent_generated）仍在资料段
        # （文件名用 ASCII：本地测试库 SQL_ASCII，JSONField 非 ASCII 会翻译失败）
        from plane.db.models import FileAsset
        stored = default_storage.save(f"uploads/{uuid.uuid4()}/manual.xlsx", ContentFile(b"x"))
        FileAsset.objects.create(
            workspace_id=self.ex.issue.project.workspace_id,
            project_id=self.ex.issue.project_id, issue=self.ex.issue,
            entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
            attributes={"name": "manual.xlsx"},
            asset=stored, size=1, is_uploaded=True,
        )
        materials = _issue_materials(self.ex.issue)
        self.assertIn("manual.xlsx", materials)
        self.assertIn("file_id=", materials)
        self.assertNotIn("prod.xlsx", materials)
