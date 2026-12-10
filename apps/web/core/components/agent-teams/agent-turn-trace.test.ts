/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 执行留痕纯规则层单测（agent-turn-trace）——对应设计
 * docs/v2/tool-call-failure-presentation-design.md：
 * - 配对成段与平台前缀剥离（§4.5 第一步）；
 * - 「过程叙述 + 结论」拆分，不丢字（§4.2）；
 * - 未成功工具行的轻重判定（§4.1）。
 * 用例数据取自 2026-12-10 真机执行记录（WORD-6 / WORD-7）的形态。
 */
import { describe, expect, it } from "vitest";

import {
  failureIsWeak,
  narrationPlan,
  pairTraceSegments,
  roundConclusionBody,
  type TraceSeg,
} from "./agent-turn-trace";
import type { OrchestrationTraceEntry } from "@/services/agent-teams/orchestration.service";

/** 构造一段叙述（gen）：start 条目 + end 条目（text 为该段最终文本）。 */
const gen = (text: string, clock: { t: number }): OrchestrationTraceEntry[] => [
  { t: ++clock.t, k: "gen", s: "start", text: "" },
  { t: ++clock.t, k: "gen", s: "end", text },
];

/** 构造一次工具调用；failed 时带（或不带）执行器给的错误原文。 */
const tool = (
  name: string,
  clock: { t: number },
  outcome: "ok" | "failed" = "ok",
  error?: string
): OrchestrationTraceEntry[] => [
  { t: ++clock.t, k: "tool", s: "start", name, input: "{}" },
  outcome === "ok"
    ? { t: ++clock.t, k: "tool", s: "end", name, out: '{"ok":true}' }
    : { t: ++clock.t, k: "tool", s: "end", name, status: "failed", ...(error ? { error } : {}) },
];

const clock = () => ({ t: 1000 });

/** 第一个未成功的同名工具段下标。 */
const failedIndexOf = (segments: TraceSeg[], name: string) =>
  segments.findIndex((sg) => sg.kind === "tool" && sg.failed && sg.startName === name);

describe("pairTraceSegments", () => {
  it("工具名剥掉两种平台服务前缀，无前缀的原样保留", () => {
    const c = clock();
    const segments = pairTraceSegments([
      ...tool("agwmngr_package37_add_bizdata", c),
      ...tool("agwmngr_service3_customs_dict", c),
      ...tool("request_supplements", c),
    ]);
    expect(segments.map((sg) => sg.startName)).toEqual(["add_bizdata", "customs_dict", "request_supplements"]);
  });

  it("失败段标记失败并保留错误原文；成功段无错误", () => {
    const c = clock();
    const [failedSeg, okSeg] = pairTraceSegments([
      ...tool("create_work_order", c, "failed", "服务内容名称未匹配"),
      ...tool("create_work_order", c),
    ]);
    expect(failedSeg.failed).toBe(true);
    expect(failedSeg.error).toBe("服务内容名称未匹配");
    expect(failedSeg.out).toBeNull();
    expect(okSeg.failed).toBe(false);
    expect(okSeg.error).toBeNull();
    expect(okSeg.out).toBe('{"ok":true}');
  });

  it("touch 条目跳过、同名连发 start 去重（既有配对行为不回归）", () => {
    const c = clock();
    const segments = pairTraceSegments([
      { t: ++c.t, k: "gen", s: "start", text: "" },
      { t: ++c.t, k: "gen", s: "touch", text: "进行中的文字" },
      { t: ++c.t, k: "tool", s: "start", name: "read" },
      { t: ++c.t, k: "tool", s: "start", name: "read" },
      { t: ++c.t, k: "gen", s: "end", text: "完成" },
      // ACP 结束帧的 title 常是结果摘要（start=read、end=文件路径）：精确未命中按 FIFO 配对
      { t: ++c.t, k: "tool", s: "end", name: "a.txt", out: "a.txt" },
    ]);
    expect(segments.map((sg) => sg.kind)).toEqual(["gen", "tool"]);
    expect(segments[0].text).toBe("完成");
    expect(segments[1].ended).toBe(true);
    expect(segments[1].out).toBe("a.txt");
  });

  it("不同名的两个工具各成一段，不互相合并", () => {
    const c = clock();
    const segments = pairTraceSegments([...tool("add_bizdata", c, "failed"), ...tool("list_bizdata", c)]);
    expect(segments.map((sg) => sg.startName)).toEqual(["add_bizdata", "list_bizdata"]);
    expect(segments.map((sg) => sg.ended)).toEqual([true, true]);
  });
});

describe("narrationPlan / roundConclusionBody", () => {
  // WORD-6 第 1 次执行形态：6 段叙述，最后一段是结论；正文 = 各段按序拼接
  const NARRATION = [
    "我先创建任务单，再查业务协同链条，然后按页签补录数据。",
    "任务单已创建，接下来查询业务协同链条。",
    "业务协同链条已经查到，现在补录操作页签，也就是货代部。",
    "字段名对不上，我先查看操作页签有哪些可填字段。",
    "补录成功，现在读回核验操作页签数据。",
  ];
  const CONCLUSION = "【业务协同链条（按顺序）】\n1. 客服部\n2. 货代部";

  const finishedRound = () => {
    const c = clock();
    const trace = [
      ...gen(NARRATION[0], c),
      ...tool("create_work_order", c),
      ...gen(NARRATION[1], c),
      ...tool("query_biz_chain", c),
      ...gen(NARRATION[2], c),
      ...tool("add_bizdata", c, "failed"),
      ...gen(NARRATION[3], c),
      ...tool("list_bizdata", c),
      ...gen(NARRATION[4], c),
      ...gen(CONCLUSION, c),
    ];
    return { trace, output: [...NARRATION, CONCLUSION].join("") };
  };

  it("已结束轮：前面的叙述显示在动作旁，底部正文只剩结论，不丢字", () => {
    const { trace, output } = finishedRound();
    const plan = narrationPlan(pairTraceSegments(trace), false, output);
    const genSegments = pairTraceSegments(trace).filter((sg) => sg.kind === "gen");
    expect(genSegments.filter((sg) => plan.narratedKeys.has(sg.key)).map((sg) => sg.text)).toEqual(NARRATION);
    expect(plan.conclusion).toBe(CONCLUSION);
    expect(roundConclusionBody(trace, output, false)).toBe(CONCLUSION);
    // 不丢字：动作旁的叙述 + 底部结论 = 原正文
    expect(NARRATION.join("") + plan.conclusion).toBe(output);
  });

  it("等待确认的轮（正文为空）：叙述全部显示在动作旁", () => {
    const { trace } = finishedRound();
    const plan = narrationPlan(pairTraceSegments(trace), false, "");
    expect(plan.narratedKeys.size).toBe(6);
    expect(plan.conclusion).toBe("");
    expect(roundConclusionBody(trace, "", false)).toBe("");
  });

  it("进行中的轮：叙述全部显示在动作旁，正文原样", () => {
    const { trace, output } = finishedRound();
    const plan = narrationPlan(pairTraceSegments(trace), true, output);
    expect(plan.narratedKeys.size).toBe(6);
    expect(plan.conclusion).toBe(output);
  });

  it("正文与叙述段拼接对不上：一段都不拆，全文留在底部正文", () => {
    const { trace } = finishedRound();
    const edited = "被人改过的正文";
    const plan = narrationPlan(pairTraceSegments(trace), false, edited);
    expect(plan.narratedKeys.size).toBe(0);
    expect(plan.conclusion).toBe(edited);
  });

  it("只有一段叙述且就是正文：它是结论，不显示在动作旁", () => {
    const c = clock();
    const trace = gen("仅一句结论", c);
    const plan = narrationPlan(pairTraceSegments(trace), false, "仅一句结论");
    expect(plan.narratedKeys.size).toBe(0);
    expect(plan.conclusion).toBe("仅一句结论");
  });

  it("空留痕：正文原样返回", () => {
    expect(roundConclusionBody([], "正文", false)).toBe("正文");
    expect(roundConclusionBody(undefined, undefined, false)).toBe("");
  });
});

describe("failureIsWeak", () => {
  it("同一工具之后成功过 → 弱（WORD-7：创建任务单未成功后去掉句号重做成功）", () => {
    const c = clock();
    const segments = pairTraceSegments([
      ...tool("create_work_order", c, "failed", "服务内容名称未匹配"),
      ...tool("create_work_order", c),
    ]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "create_work_order"), "waiting_human", false)).toBe(true);
    expect(failureIsWeak(segments, failedIndexOf(segments, "create_work_order"), "success", false)).toBe(true);
  });

  it("失败后再没有成功 → 醒目，即使本轮最终成功（查询补料地址配错被跳过）", () => {
    const c = clock();
    const segments = pairTraceSegments([
      ...tool("create_work_order", c),
      ...tool("request_supplements", c, "failed", "fetch failed"),
    ]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "request_supplements"), "success", false)).toBe(false);
  });

  it("同名工具之前成功过、失败后没再成功 → 醒目（这一步后来没成）", () => {
    const c = clock();
    const segments = pairTraceSegments([...tool("add_bizdata", c), ...tool("add_bizdata", c, "failed")]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "add_bizdata"), "success", false)).toBe(false);
  });

  it("只认同名工具的成功：别的工具成功不算", () => {
    const c = clock();
    const segments = pairTraceSegments([...tool("add_bizdata", c, "failed"), ...tool("list_bizdata", c)]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "add_bizdata"), "success", false)).toBe(false);
  });

  it("本轮终态失败 → 一律醒目，即使之后同名成功过", () => {
    const c = clock();
    const segments = pairTraceSegments([...tool("add_bizdata", c, "failed"), ...tool("add_bizdata", c)]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "add_bizdata"), "failed", false)).toBe(false);
  });

  it("进行中尚未定 → 弱（running / retrying / 未提供状态且正在展示进行态）", () => {
    const c = clock();
    const segments = pairTraceSegments([...tool("add_bizdata", c, "failed")]);
    const i = failedIndexOf(segments, "add_bizdata");
    expect(failureIsWeak(segments, i, "running", true)).toBe(true);
    expect(failureIsWeak(segments, i, "retrying", true)).toBe(true);
    expect(failureIsWeak(segments, i, undefined, true)).toBe(true);
  });

  it("未提供轮次状态且非进行中 → 保守醒目（任何失败必须被看见）", () => {
    const c = clock();
    const segments = pairTraceSegments([...tool("add_bizdata", c, "failed"), ...tool("add_bizdata", c)]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "add_bizdata"), undefined, false)).toBe(true);
  });

  it("同名比较用剥前缀后的名字（历史记录）", () => {
    const c = clock();
    const segments = pairTraceSegments([
      ...tool("agwmngr_package37_create_work_order", c, "failed"),
      ...tool("create_work_order", c),
    ]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "create_work_order"), "success", false)).toBe(true);
  });
});
