# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""节点大产出的统一 FileAsset 交接（全文可回读，不进入 prompt 全文）。"""
from __future__ import annotations

import hashlib
import os
import re

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

DEFAULT_OUTPUT_FILE_THRESHOLD_CHARS = 4000


def _threshold() -> int:
    try:
        return int(os.environ.get("ORCHESTRATION_OUTPUT_FILE_THRESHOLD_CHARS",
                                  DEFAULT_OUTPUT_FILE_THRESHOLD_CHARS))
    except (TypeError, ValueError):
        return DEFAULT_OUTPUT_FILE_THRESHOLD_CHARS


def persist_large_text_output(*, execution, node_key: str, text: str, attempt: int,
                              producer_id: str | None = None) -> list[dict]:
    """超过阈值时保存完整文本为 FileAsset，返回 artifacts 元数据。"""
    if len(text or "") <= _threshold():
        return []
    from plane.db.models import FileAsset
    content = text.encode("utf-8")
    digest = hashlib.sha256(content).hexdigest()
    existing = FileAsset.objects.filter(
        issue=execution.issue, attributes__agent_generated=True,
        attributes__execution_id=str(execution.id),
        attributes__node_key=node_key,
        attributes__content_hash=digest,
    ).first()
    if existing is not None:
        return [_metadata(existing)]
    safe_key = re.sub(r"[^a-zA-Z0-9_-]+", "_", node_key).strip("_") or "node"
    filename = f"attempt-{attempt}-{safe_key}.txt"
    base_dir = f"agent-output/{execution.id}/{node_key}"
    stored_name = f"{base_dir}/{filename}"
    suffix = 2
    while default_storage.exists(stored_name):
        stored_name = f"{base_dir}/attempt-{attempt}-{safe_key}-{suffix}.txt"
        suffix += 1
    saved = default_storage.save(stored_name, ContentFile(content))
    from .execution_context import frozen_definition
    node = next((n for n in (frozen_definition(execution).get("nodes") or [])
                 if n.get("key") == node_key), {})
    node_name = str(node.get("name") or "")
    display_name = f"{node_name or '节点'}-完整产出.txt"
    producer_type = ("platform_router" if node.get("internalRouter") else "agent") if node.get("type") == "condition" else {
        "ai": "agent", "tool": "tool",
    }.get(node.get("type"), "human")
    resolved_producer = producer_id or node.get("expertId") or node.get("toolName") or str(execution.issue.project.created_by_id)
    asset = FileAsset.objects.create(
        workspace_id=execution.issue.project.workspace_id,
        project_id=execution.issue.project_id,
        issue=execution.issue,
        entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
        attributes={
            "agent_generated": True,
            "execution_id": str(execution.id),
            "node_key": node_key,
            "node_name": node_name,
            "name": display_name,
            "size": len(content),
            "mime_type": "text/plain",
            "producer_type": producer_type,
            "producer_id": str(resolved_producer),
            "attempt": int(attempt),
            "content_hash": digest,
            "complete": True,
        },
        asset=saved,
        size=len(content),
        is_uploaded=True,
        created_by_id=execution.issue.project.created_by_id,
    )
    return [_metadata(asset)]


def _metadata(asset) -> dict:
    attributes = asset.attributes or {}
    return {
        "file_id": str(asset.id),
        "name": attributes.get("name") or asset.asset.name.rsplit("/", 1)[-1],
        "size": asset.size,
        "attempt": attributes.get("attempt"),
        "content_hash": attributes.get("content_hash"),
        "execution_id": attributes.get("execution_id"),
        "node_key": attributes.get("node_key"),
        "node_name": attributes.get("node_name"),
        "mime_type": attributes.get("mime_type") or "text/plain",
        "created_at": asset.created_at.isoformat() if asset.created_at else None,
        "producer_type": attributes.get("producer_type"),
        "producer_id": attributes.get("producer_id"),
        "complete": attributes.get("complete") is True,
    }
