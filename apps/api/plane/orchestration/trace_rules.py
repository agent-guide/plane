# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行留痕（trace）的纯规则层——前端 agent-turn-trace.ts 的 Python 对应版。

两侧行为必须一致（前端回放、后端结论提取），规则变更须两侧同步：
- 配对 start/end 成段（gen/think/tool），touch 由 sink 原地并入不出现；
- 「过程叙述 + 结论」拆分（narrationPlan）：只做确定性的字符串比对——
  已结束轮正文恰为各叙述段按序拼接时，前面的叙述段显示/摘除，剩下的
  是结论；对不上则不拆、全文返回，不丢字。

供 worker 节点收口写 result.conclusion 用（node-output-passing-design §4.1）。
平台服务前缀（agwmngr_package43_ 等）与前端同规则剥离。
"""
import re

_PLATFORM_TOOL_PREFIX = re.compile(r"^agwmngr_(?:service|package)\d*_")


def _strip_prefix(name: str) -> str:
    return _PLATFORM_TOOL_PREFIX.sub("", name, count=1) if name else name


def pair_trace_segments(trace_events: list) -> list[dict]:
    """配对 start/end 成段（与前端 pairTraceSegments 同规则）。

    返回段列表：{kind, name, text, out}——结论提取只需要 kind/gen 文本，
    tool 字段一并保留便于复用与调试。touch/retouch 已由 sink 原地并入。
    """
    open_segs: dict[str, dict] = {}
    segments: list[dict] = []
    for e in trace_events or []:
        if not isinstance(e, dict):
            continue
        kind = e.get("k")
        sub = e.get("s")
        name = _strip_prefix(e.get("name") or "")
        if sub == "start":
            key = f"{kind}:{name}"
            if key in open_segs:
                continue  # 同名连发去重（ACP 连发多帧）
            seg = {"kind": kind, "name": name,
                   "text": e.get("text") if kind in ("gen", "think") else None,
                   "out": None}
            open_segs[key] = seg
            segments.append(seg)
        elif sub == "touch":
            continue
        elif sub == "retouch":
            for seg in open_segs.values():
                if seg["kind"] == "tool" and seg["name"] == e.get("old"):
                    seg["name"] = _strip_prefix(e.get("new") or "")
                    break
            continue
        else:  # end（含 failed）
            key = f"{kind}:{name}"
            seg = open_segs.pop(key, None)
            if seg is None:
                # 精确未命中按 FIFO 兜底（ACP end 帧 title 常是结果摘要）
                for k in list(open_segs):
                    if k.startswith(f"{kind}:"):
                        seg = open_segs.pop(k)
                        break
            if seg is None:
                continue
            if kind == "tool":
                seg["out"] = e.get("out")
            else:
                seg["text"] = e.get("text") if e.get("text") is not None else seg["text"]
    return segments


def narration_conclusion(trace_events: list, output: str | None) -> str:
    """本轮正文分回「过程叙述 + 结论」，返回结论（node-output-passing §4.1）。

    与前端 narrationPlan 同规则：
    - 正文为空 / 与叙述段拼接对不上 → 全文返回（不丢字，一段都不拆）；
    - 正文非空且恰为「前 n-1 段叙述拼接 + 结论」→ 返回去掉叙述后的结论；
    - 只有一段叙述且就是正文 → 它是结论，全文返回。
    """
    output_text = output or ""
    if not output_text.strip():
        return output_text
    narrations = [s["text"] or "" for s in pair_trace_segments(trace_events)
                  if s["kind"] == "gen"]
    if not narrations:
        return output_text
    leading = "".join(narrations[:-1])
    if leading and output_text.startswith(leading):
        return output_text[len(leading):]
    return output_text
