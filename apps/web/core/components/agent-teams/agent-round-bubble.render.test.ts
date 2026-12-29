/** 真实渲染冒烟：无结论的轮默认收起、收起行带动作归纳、过程被收进去。 */
import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { AgentRoundBubble } from "./agent-round-bubble";
import type { OrchestrationRound } from "@/services/agent-teams/orchestration.service";

const T0 = 1798530000000;
const askRound = (): OrchestrationRound =>
  ({
    attempt: 1,
    reason: "ask_answer",
    trigger: "",
    status: "waiting_human",
    output: "",
    artifacts: [],
    startedAt: new Date(T0).toISOString(),
    finishedAt: new Date(T0 + 46000).toISOString(),
    trace: [
      { t: T0, k: "gen", s: "start", text: "" },
      { t: T0 + 100, k: "gen", s: "end", ms: 100, text: "我先查看规范和草稿。" },
      { t: T0 + 200, k: "tool", s: "start", name: "read_supplements" },
      { t: T0 + 300, k: "tool", s: "end", name: "read_supplements", ms: 100, out: "{}" },
      { t: T0 + 400, k: "tool", s: "start", name: "list_drafts" },
      { t: T0 + 500, k: "tool", s: "end", name: "list_drafts", ms: 100, out: "{}" },
      { t: T0 + 600, k: "tool", s: "start", name: "stage_draft" },
      { t: T0 + 700, k: "tool", s: "end", name: "stage_draft", ms: 100, out: "{}" },
      { t: T0 + 800, k: "tool", s: "start", name: "request_human_input" },
      { t: T0 + 900, k: "tool", s: "end", name: "request_human_input", ms: 100, out: "[ASK_REGISTERED:x]" },
    ],
  }) as OrchestrationRound;

const props = (round: OrchestrationRound) => ({
  nodeKey: "n1",
  nodeName: "自动创建报关数据",
  memberName: "关务部助手",
  round,
  isCurrentRound: false,
  isLatestRound: true,
  at: new Date(T0 + 46000).toISOString(),
  teamId: "team1",
  nowTick: 0,
});

describe("AgentRoundBubble 收起渲染", () => {
  it("无结论的轮：默认收起，耗时 + 动作归纳，过程不出现", () => {
    const html = renderToStaticMarkup(createElement(AgentRoundBubble, props(askRound())));
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain("list_drafts");
    expect(html).toContain("调用 list_drafts");
    expect(html).toContain("调用 stage_draft");
    expect(html).toContain("向你提问");
    expect(html).toContain("stage_draft");
    // 过程原文（工具详情区）不收在明面上：结论正文为空、过程未展开
    expect(html).not.toContain("我先查看规范和草稿。");
  });
  it("有结论的轮：收起行 + 结论文本始终可见", () => {
    const round = { ...askRound(), status: "success", output: "报关页签写入成功。" } as OrchestrationRound;
    const html = renderToStaticMarkup(createElement(AgentRoundBubble, props(round)));
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain("报关页签写入成功。");
  });
});
