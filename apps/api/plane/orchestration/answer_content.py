# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""人工确认与兜底选路共用的作答内容组装、附件处理和节点产出保存。"""

import logging
from collections.abc import Callable

from django.db import transaction

from .services import TeamDomainError

logger = logging.getLogger(__name__)


def valid_answer_attachment_ids(approval, requested: list[str], *, include_all_mounted=True) -> list[str]:
    """认可已挂载或真实属于当前工作区的附件，保持顺序并去重。"""
    mounted = list(dict.fromkeys(str(v) for v in (approval.attachment_ids or [])))
    requested = list(dict.fromkeys(requested))
    known = set(mounted)
    unmounted = [value for value in requested if value not in known]
    valid_unmounted: set[str] = set()
    if unmounted:
        from django.core.exceptions import ValidationError
        from plane.db.models import FileAsset
        try:
            valid_unmounted = {str(value) for value in FileAsset.objects.filter(
                id__in=unmounted, workspace_id=approval.execution.binding.project.workspace_id,
                is_uploaded=True,
            ).values_list("id", flat=True)}
        except (ValidationError, ValueError):
            logger.debug("人工作答附件 ID 非法 approval=%s", approval.id, exc_info=True)
    valid_requested = [value for value in requested if value in known or value in valid_unmounted]
    return list(dict.fromkeys((mounted if include_all_mounted else []) + valid_requested))


def choice_target(definition: dict, node_ref: str) -> dict | None:
    """新定义的分派源节点本身；旧冻结快照仍返回原内部选路节点。"""
    source = next((node for node in (definition.get("nodes") or [])
                   if node.get("key") == node_ref and node.get("dispatch")), None)
    if source is not None:
        return source
    from .graph_utils import manual_dispatch_source
    target = manual_dispatch_source(definition, node_ref)
    if target is not None:
        return target
    return next((node for node in (definition.get("nodes") or [])
                 if node.get("key") == node_ref and node.get("type") == "condition"), None)


def branch_supplement_input(data: dict, approval, *, definition: dict) -> list[dict]:
    """读取当前所选方向的选填补充；拒绝未选方向、重复方向与无效附件。"""
    raw = data.get("branchSupplements") or []
    if not isinstance(raw, list):
        raise TeamDomainError("next_step_required", "Branch supplements must be an array")
    if not raw:
        return []
    # 延迟导入避免与 routing_fallback 的恢复函数形成模块循环。
    from .routing_fallback import normalize_selection
    target = choice_target(definition, approval.node_ref)
    if target is None:
        raise TeamDomainError("next_step_required", "Choose a branch before adding branch supplements")
    selected = normalize_selection(
        definition=definition, node_key=target["key"], selected=data.get("selectedBranches") or [])
    by_branch = {}
    for item in raw:
        if not isinstance(item, dict):
            raise TeamDomainError("next_step_required", "Invalid branch supplement")
        branch = str(item.get("branch") or "")
        if branch not in selected or branch in by_branch:
            raise TeamDomainError("next_step_required", "Branch supplement must belong to a selected branch")
        raw_ids = item.get("attachmentIds") or []
        if not isinstance(raw_ids, list):
            raise TeamDomainError("next_step_required", "Branch attachment IDs must be an array")
        ids = list(dict.fromkeys(str(v) for v in raw_ids))
        valid_ids = valid_answer_attachment_ids(approval, ids, include_all_mounted=False)
        if len(valid_ids) != len(ids):
            raise TeamDomainError("approval_content_required", "Branch supplements require valid attachments")
        by_branch[branch] = {
            "branch": branch,
            "reason": str(item.get("reason") or "").strip(),
            "attachmentIds": valid_ids,
        }
    return [by_branch[branch] for branch in selected if branch in by_branch
            and (by_branch[branch]["reason"] or by_branch[branch]["attachmentIds"])]


def assemble_answer_content(*, approval, data: dict, definition: dict) -> dict:
    """公共说明/附件与方向补充的唯一组装入口，两个人工场景共用。"""
    from .execution_context import answer_attachment_results
    original_supplements = approval.branch_supplements or []
    mounted_branch_asset_ids = [
        str(asset_id) for item in original_supplements
        for asset_id in (item.get("attachmentIds") or [])]
    common_ids = list(dict.fromkeys(
        [str(value) for value in (data.get("attachment_ids") or [])]
        + [str(value) for value in (approval.attachment_ids or [])]))
    workspace_id = approval.execution.binding.project.workspace_id
    blocks, results = answer_attachment_results(common_ids, workspace_id=workspace_id)
    supplements = branch_supplement_input(data, approval, definition=definition)
    branch_outputs = []
    branch_merged = []
    for supplement in supplements:
        branch_blocks, branch_results = answer_attachment_results(
            supplement["attachmentIds"], workspace_id=workspace_id)
        results.extend(branch_results)
        branch_merged.extend(supplement["attachmentIds"])
        branch_outputs.append({
            **supplement,
            "output": "\n".join(part for part in (
                supplement["reason"], "\n".join(branch_blocks) if branch_blocks else "") if part),
        })
    output = "\n".join(part for part in (
        str(approval.reason or "").strip(), "\n".join(blocks) if blocks else "") if part)
    return {
        "output": output,
        "branchSupplements": supplements,
        "branchOutputs": branch_outputs,
        "attachmentResults": results,
        "mergedAssetIds": common_ids + branch_merged,
        "mountedBranchAssetIds": mounted_branch_asset_ids,
        "originalBranchSupplements": original_supplements,
    }


def persist_answer_content(*, approval, content: dict, result_extra: dict | None = None,
                           apply_selection: Callable[[], None] | None = None) -> None:
    """同一事务保存作答事实与节点产出，再执行调用方各自的选路收尾。"""
    from .node_runtime import NodeRuntimeRecord
    with transaction.atomic():
        approval.branch_supplements = content["branchSupplements"]
        approval.save(update_fields=["branch_supplements", "selected_branches", "updated_at"])
        record = NodeRuntimeRecord.objects.select_for_update().filter(
            execution=approval.execution, node_key=approval.node_ref,
        ).first()
        if record is not None:
            record.result = {
                **(record.result or {}),
                # Agent 分派兜底的说明不能覆盖已完成业务产出。
                "output": ((record.result or {}).get("output") or "")
                if (record.result or {}).get("businessCompletedAt") else content["output"],
                "branchSupplements": content["branchOutputs"],
                **(result_extra or {}),
            }
            record.save(update_fields=["result", "updated_at"])
        if apply_selection is not None:
            apply_selection()
