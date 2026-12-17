# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""分派配置/样例预览：真实组装输入与缺失项，不调用模型。"""
from .execution_context import build_condition_prompt
from .graph_compiler import compile_graph
from .graph_utils import ancestors
from .services import TeamDomainError


def build_dispatch_preview(*, workflow, node_id: str, sample: str = "", execution=None) -> dict:
    if execution is not None:
        from .execution_context import frozen_definition
        definition = frozen_definition(execution)
        issue = execution.issue
    else:
        definition = compile_graph(workflow.draft or {})
        issue = type("PreviewIssue", (), {"name": "", "description_html": "", "pk": None})()
    prefix = f"dispatch_{node_id}_"
    route = next((n for n in definition.get("nodes", []) if n.get("type") == "condition"
                  and str(n.get("key", "")).startswith(prefix)), None)
    if route is None:
        raise TeamDomainError("workflow_node_invalid", "The selected node has no dispatch configuration")
    route_key = route["key"]
    branches = [{"label": e.get("label"), "description": e.get("description") or "", "target": e.get("target")}
                for e in definition.get("edges", []) if e.get("source") == route_key]
    labels = [b["label"] for b in branches]
    missing = []
    if not getattr(issue, "name", ""):
        missing.append("task_title")
    if not getattr(issue, "description_html", ""):
        missing.append("task_description")
    prior_outputs = []
    if execution is not None:
        from .node_runtime import NodeRuntimeRecord
        records = NodeRuntimeRecord.objects.filter(
            execution=execution, node_key__in=ancestors(definition, route_key), status="success")
        order = {n.get("key"): n.get("order", 0) for n in definition.get("nodes", [])}
        for record in sorted(records, key=lambda r: order.get(r.node_key, 0)):
            result = record.result or {}
            prior_outputs.append({"node_key": record.node_key, "output": result.get("output", ""),
                                  "conclusion": result.get("conclusion", ""), "artifacts": result.get("artifacts", [])})
    elif sample.strip():
        prior_outputs = [{"node_key": "sample", "output": sample.strip(), "conclusion": "", "artifacts": []}]
    else:
        missing.append("upstream_output")
    prompt = build_condition_prompt(node=route, issue=issue, labels=labels, prior_outputs=prior_outputs,
                                    branches=[e for e in definition.get("edges", []) if e.get("source") == route_key])
    files = [artifact for prior in prior_outputs for artifact in prior.get("artifacts", [])]
    return {
        "mode": route.get("selectionMode", "single"),
        "branches": branches,
        "legalOutput": {"allowedLabels": labels, "emptyAllowed": False,
                        "cardinality": "one_or_more" if route.get("selectionMode") == "multiple" else "exactly_one"},
        "task": {"title": getattr(issue, "name", ""), "description": getattr(issue, "description_html", "")},
        "files": files,
        "missing": missing,
        "prompt": prompt,
        "usesRealExecution": execution is not None,
    }
