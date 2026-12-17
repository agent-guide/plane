# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""画布工具节点的确定性工具注册表。

工具不经过 LLM 或 Agent Gateway。注册函数只接收服务端解析的连接配置与节点参数；
新增工具同时注册执行函数与目录元数据，画布和运行时共用同一事实源。
"""
from __future__ import annotations

import html
import json
import re
from typing import Any, Callable

import httpx

_SCREENSHOT_SRC = re.compile(r'src="([^"]*file-read-[^"]*)"')
_HTML_TAG = re.compile(r"<[^>]+>")
ToolCallable = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


def _fetch(path: str, config: dict[str, Any]) -> dict:
    base = str(config.get("url", "")).rstrip("/")
    zentaosid = str(config.get("zentaosid", ""))
    tid = str(config.get("tid", ""))
    if not base or not zentaosid:
        raise ValueError("ZenTao connection is missing url or zentaosid")
    with httpx.Client(trust_env=False, timeout=15, follow_redirects=False) as client:
        response = client.get(
            f"{base}/zentao/{path}", params={"tid": tid},
            headers={"Cookie": f"zentaosid={zentaosid}",
                     "X-Requested-With": "XMLHttpRequest", "User-Agent": "Mozilla/5.0"},
        )
    if response.status_code in (301, 302):
        raise ValueError("ZenTao session expired; refresh zentaosid in the connection config")
    payload = json.JSONDecoder().raw_decode(response.text)[0]
    data = payload.get("data")
    if isinstance(data, str):
        data = json.loads(data)
    if payload.get("result") is False:
        raise ValueError(f"ZenTao request failed: {payload.get('message', 'unknown error')}")
    return data if isinstance(data, dict) else {}


def zentao_list_bugs(config: dict[str, Any], params: dict[str, Any]) -> dict:
    data = _fetch("my-work-bug.json", config)
    bugs = data.get("bugs", [])
    status = str(params.get("status") or "").strip()
    if status:
        bugs = [bug for bug in bugs if str(bug.get("status")) == status]
    limit = int(params.get("limit") or 20)
    summarized = [{
        "id": bug.get("id"), "title": bug.get("title"), "severity": bug.get("severity"),
        "pri": bug.get("pri"), "status": bug.get("status"), "deadline": bug.get("deadline"),
        "steps": (str(bug.get("steps") or "")[:400] or None),
        "openedBy": _actor(bug.get("openedBy")),
    } for bug in bugs[:limit]]
    return {"count": len(summarized), "bugs": summarized}


def zentao_get_bug_detail(config: dict[str, Any], params: dict[str, Any]) -> dict:
    bug_id = str(params.get("bug_id") or "").strip()
    if not bug_id:
        raise ValueError("bug_id is required")
    data = _fetch(f"bug-view-{bug_id}.json", config)
    bug = data.get("bug") or {}
    if not bug:
        raise ValueError(f"Bug {bug_id} does not exist or is not visible to this account")
    history = []
    for action in (data.get("actions") or {}).values():
        if not isinstance(action, dict):
            continue
        comment = html.unescape(_HTML_TAG.sub(" ", str(action.get("comment") or ""))).strip()
        if comment:
            history.append({"action": action.get("action"), "actor": action.get("actor"),
                            "date": action.get("date"), "comment": comment[:300]})
    base_url = str(config.get("url", "")).rstrip("/")
    images = [f"{base_url}{src}" for src in _SCREENSHOT_SRC.findall(str(bug.get("steps") or ""))]
    return {
        "history": history[-10:] or None, "images": images or None,
        "id": bug.get("id"), "title": bug.get("title"), "severity": bug.get("severity"),
        "pri": bug.get("pri"), "status": bug.get("status"),
        "product": _named(bug.get("product")) or bug.get("productName"),
        "module": _named(bug.get("module")), "steps": bug.get("steps"),
        "openedBy": _actor(bug.get("openedBy")), "openedDate": bug.get("openedDate"),
        "activatedCount": bug.get("activatedCount"), "deadline": bug.get("deadline"),
    }


def zentao_session_check(config: dict[str, Any], params: dict[str, Any]) -> dict:
    data = _fetch("my.json", config)
    user = data.get("user") or {}
    return {"ok": True, "account": user.get("account"), "realname": user.get("realname")}


def _actor(value: Any) -> Any:
    return value.get("realname", value) if isinstance(value, dict) else value


def _named(value: Any) -> Any:
    return value.get("name") if isinstance(value, dict) else value


TOOL_REGISTRY: dict[str, ToolCallable] = {
    "zentao.list_bugs": zentao_list_bugs,
    "zentao.get_bug_detail": zentao_get_bug_detail,
    "zentao.session_check": zentao_session_check,
}


def list_tool_catalog() -> list[dict[str, Any]]:
    return [
        {"tool_name": "zentao.list_bugs", "description": "List ZenTao bugs assigned to the connected account",
         "requires_connection": True, "connection_type": "zentao",
         "params": [{"name": "status", "required": False}, {"name": "limit", "required": False}]},
        {"tool_name": "zentao.get_bug_detail", "description": "Fetch one ZenTao bug with repro steps and history",
         "requires_connection": True, "connection_type": "zentao",
         "params": [{"name": "bug_id", "required": True}]},
        {"tool_name": "zentao.session_check", "description": "Verify the ZenTao session is still valid",
         "requires_connection": True, "connection_type": "zentao", "params": []},
    ]


def run_tool(tool_name: str, config: dict[str, Any], params: dict[str, Any]) -> str:
    tool = TOOL_REGISTRY.get(tool_name)
    if tool is None:
        raise ValueError(f"Unknown tool '{tool_name}'")
    return json.dumps(tool(config, params), ensure_ascii=False, indent=2)
