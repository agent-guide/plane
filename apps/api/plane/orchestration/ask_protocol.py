# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""求助协议唯一权威文案（2026-12-10 defer 正式化）。

历史上工具纪律段（worker._platform_tools_discipline）/ 答复重跑注入
（worker._agent_invoke_inner）/ 基础任务说明（execution_context）三处
各自手写求助文案，defer 化时漏改——重跑注入仍教「必须再次以 NEED_INPUT
提问」，把模型从工具路径带偏（HDS56201-17 第 3 轮实证：无工具报错却走
了文本兜底）。收敛为本模块单一事实源：改求助语义只动这里，三处引用方
不各自维护文案。

规则本体：工具优先（defer 语义），NEED_INPUT 文本仅作「工具调用报错」
的降级通道（解析器 _parse_need_input 与该通道保持可用）。
"""

TOOL_FIRST_RULE = (
    "遇到「缺少必要数据」或「必须用户拍板的矛盾」（不确认就会做错）时，不要擅自假设："
    "调用 request_human_input 工具提问（ticket 见任务指令）。调用后立即返回并结束本轮，"
    "不要再调用其他工具、不要输出最终结果；用户答复后平台会带着答复和你此前的进度"
    "重跑任务，已完成的工作不会丢，届时从断点继续、不要重做。"
)

FALLBACK_RULE = (
    "**仅当 request_human_input 工具调用报错时**，才允许在回复末尾独占一行写 NEED_INPUT 兜底，"
    "格式三种——`{\"type\":\"confirm\",\"question\":\"你的问题\"}`（通过/驳回）；"
    "`{\"type\":\"choice\",\"question\":\"选哪个？\",\"options\":[\"A\",\"B\"]}`（选项按钮）；"
    "或纯文本 `NEED_INPUT: 你的问题`（自由文本补充）。"
)

# 答复重跑注入用：补充资料仍不足时的再求证指引（替代旧「必须再次以
# NEED_INPUT 提问」——该句曾把模型带离工具路径）
RERUN_VERIFY_RULE = (
    "需要再次向用户求证时，按求助协议调用 request_human_input 工具提问"
    "（ticket 见任务指令），仅当该工具调用报错才用 NEED_INPUT 文本兜底。"
)


def tool_first_rule(ticket: str | None = None) -> str:
    """带具体票据的工具优先规则（工具纪律段用；无票据版本走 TOOL_FIRST_RULE）。"""
    ticket_part = (
        f"参数 question=要问什么（业务语言）、ticket={ticket}。"
        if ticket
        else "（ticket 见任务指令）。"
    )
    base = TOOL_FIRST_RULE.replace(
        "调用 request_human_input 工具提问（ticket 见任务指令）。",
        f"**必须调用 request_human_input 工具**{ticket_part}",
    )
    return base
