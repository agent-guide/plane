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
  actionSummaryItems,
  failureIsWeak,
  groupTraceItems,
  narrationPlan,
  pairTraceSegments,
  readAttachmentFileName,
  roundDurationMs,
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
      ...tool("read_supplements", c),
    ]);
    expect(segments.map((sg) => sg.startName)).toEqual(["add_bizdata", "customs_dict", "read_supplements"]);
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
      ...tool("read_supplements", c, "failed", "fetch failed"),
    ]);
    expect(failureIsWeak(segments, failedIndexOf(segments, "read_supplements"), "success", false)).toBe(false);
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

/** 一次 read_attachment 调用（参数没有记进留痕，input 为空——与真机记录一致）。 */
const readAttachment = (ticks: { t: number }, outcome: { out: string } | { error?: string }): TraceSeg[] => {
  const entries: OrchestrationTraceEntry[] = [{ t: ++ticks.t, k: "tool", s: "start", name: "read_attachment" }];
  if ("out" in outcome) {
    entries.push({ t: ++ticks.t, k: "tool", s: "end", name: "read_attachment", out: outcome.out });
  } else {
    entries.push({
      t: ++ticks.t,
      k: "tool",
      s: "end",
      name: "read_attachment",
      status: "failed",
      ...(outcome.error ? { error: outcome.error } : {}),
    });
  }
  return pairTraceSegments(entries);
};

/** read_attachment 成功结果的原样形态：MCP 信封里是「《文件名》+ 正文 + 结尾标记」。 */
const readAttachmentOut = (filename: string, body: string) =>
  JSON.stringify({ content: [{ type: "text", text: `《${filename}》\n${body}\n\n[文本已完整]` }] });

describe("readAttachmentFileName", () => {
  it("成功：取结果开头的《文件名》（2026-12-28 真机：派车信息-陆运部.docx）", () => {
    const c = clock();
    const [seg] = readAttachment(c, {
      out: readAttachmentOut("派车信息-陆运部.docx", "姓名: 洪克元\n车牌号: 苏CN781"),
    });
    expect(readAttachmentFileName(seg!)).toBe("派车信息-陆运部.docx");
  });

  it("成功但结果被留痕长度上限截断（长附件：JSON 信封不完整）→ 仍能取到文件名", () => {
    const c = clock();
    const full = readAttachmentOut("EBOI2025000023-客服部.xlsx", "行".repeat(5000));
    const [seg] = readAttachment(c, { out: full.slice(0, 2000) });
    expect(() => JSON.parse(seg!.out!)).toThrow();
    expect(readAttachmentFileName(seg!)).toBe("EBOI2025000023-客服部.xlsx");
  });

  it("正文里后面出现的《》不干扰：只认第一个，且文件名不跨《》", () => {
    const c = clock();
    const [seg] = readAttachment(c, { out: readAttachmentOut("说明.md", "参见《合同.pdf》第二条") });
    expect(readAttachmentFileName(seg!)).toBe("说明.md");
  });

  it("失败·存储读不到 / 格式解析不了：错误原文是「文件《文件名》…」", () => {
    const c = clock();
    const [storage] = readAttachment(c, {
      error: "文件《EBOI2025000023-客服部.xls》读取失败（存储异常）。可向用户求助或标注缺件继续，不要凭空补数据。",
    });
    expect(readAttachmentFileName(storage!)).toBe("EBOI2025000023-客服部.xls");
    const [format] = readAttachment(c, {
      error: "文件《EBOI2025000023-客服部.xls》是暂不支持解析的格式，无法提供正文",
    });
    expect(readAttachmentFileName(format!)).toBe("EBOI2025000023-客服部.xls");
  });

  it("失败·无从得知文件名 → null（文件编号不存在 / 认证失败 / 修复前的历史行）", () => {
    const c = clock();
    const [missing] = readAttachment(c, { error: "文件编号不存在或文件不可用。请从附件清单原样复制 file_id 后重试" });
    expect(readAttachmentFileName(missing!)).toBeNull();
    const [legacy] = readAttachment(c, {
      error: "附件读取失败（500，存储异常）。可向用户求助或标注缺件继续，不要凭空补数据。",
    });
    expect(readAttachmentFileName(legacy!)).toBeNull();
    const [noError] = readAttachment(c, {});
    expect(readAttachmentFileName(noError!)).toBeNull();
  });

  it("进行中（只有 start，没有结果）→ null", () => {
    const c = clock();
    const [seg] = pairTraceSegments([{ t: ++c.t, k: "tool", s: "start", name: "read_attachment" }]);
    expect(readAttachmentFileName(seg!)).toBeNull();
  });

  it("失败时不用结果里的《》（失败段不读 out）；非 read_attachment 工具一律 null", () => {
    const c = clock();
    const [seg] = pairTraceSegments([
      { t: ++c.t, k: "tool", s: "start", name: "read_attachment" },
      { t: ++c.t, k: "tool", s: "end", name: "read_attachment", status: "failed", out: "《不该取》" },
    ]);
    expect(readAttachmentFileName(seg!)).toBeNull();

    const c2 = clock();
    const [other] = pairTraceSegments([
      { t: ++c2.t, k: "tool", s: "start", name: "read_url" },
      { t: ++c2.t, k: "tool", s: "end", name: "read_url", out: readAttachmentOut("a.pdf", "x") },
    ]);
    expect(readAttachmentFileName(other!)).toBeNull();
  });
});

const makeToolTrace = (t: number, name: string, ms: number | null): OrchestrationTraceEntry[] => [
  { t, k: "tool", s: "start", name },
  ...(ms === null ? [] : [{ t: t + ms, k: "tool" as const, s: "end" as const, name, ms }]),
];

describe("roundDurationMs", () => {
  it("已结束的轮：最后一段结束减第一段开始", () => {
    const trace = [
      ...makeToolTrace(1000, "read_supplements", 30),
      { t: 1030, k: "gen" as const, s: "start" as const, text: "先看" },
      { t: 5000, k: "gen" as const, s: "end" as const, text: "先看", ms: 3970 },
    ];
    expect(roundDurationMs(trace)).toBe(4000);
  });
  it("进行中的轮算到当前时刻", () => {
    expect(roundDurationMs(makeToolTrace(1000, "read_supplements", null), 13000)).toBe(12000);
  });
  it("没有留痕或只有起点时返回 null", () => {
    expect(roundDurationMs([])).toBeNull();
    expect(roundDurationMs([{ t: 1000, k: "gen", s: "start", text: "" }])).toBeNull();
  });
});

const makeToolSeg = (name: string, t: number): TraceSeg => ({
  key: `tool:${name}:${t}`,
  kind: "tool",
  startName: name,
  endName: name,
  text: null,
  out: null,
  input: null,
  error: null,
  failed: false,
  ended: true,
  startMs: t,
  ms: 10,
});
const makeGenSeg = (t: number): TraceSeg => ({
  ...makeToolSeg("gen", t),
  key: `gen::${t}`,
  kind: "gen" as const,
  startName: "",
  endName: null,
  text: "话",
});

describe("groupTraceItems", () => {
  it("相邻同名调用归并，不同名断开", () => {
    const items = groupTraceItems([makeToolSeg("read", 1), makeToolSeg("read", 2), makeToolSeg("edit", 3)]);
    expect(items.map((i) => i.type)).toEqual(["group", "single"]);
    expect(items[0].type === "group" && items[0].segs.length).toBe(2);
  });
  it("隔着叙述的同名调用不归并", () => {
    const items = groupTraceItems([makeToolSeg("read", 1), makeGenSeg(2), makeToolSeg("read", 3)]);
    expect(items.map((i) => i.type)).toEqual(["single", "single", "single"]);
  });
  it("单次调用不显示成组", () => {
    const items = groupTraceItems([makeToolSeg("read", 1)]);
    expect(items).toEqual([{ type: "single", seg: makeToolSeg("read", 1) }]);
  });
});

// 生产留痕的真实形态（2026-12-29 红豆杉）：起草步骤并行读 5 个附件，网关只记一条
// start，随后每个调用各记一条 end；最后两条是解析不了的两份装箱单。
const parallelReads = (): OrchestrationTraceEntry[] => [
  { t: 2850, k: "tool", s: "start", name: "read_attachment" },
  { t: 2891, k: "tool", s: "end", name: "read_attachment", ms: 40, out: "《合同-1201.xls》……" },
  { t: 2903, k: "tool", s: "end", name: "read_attachment", out: "《发票-1201.xlsx》……" },
  { t: 2906, k: "tool", s: "end", name: "read_attachment", out: "《合同-1201.xls》……" },
  {
    t: 3172,
    k: "tool",
    s: "end",
    name: "read_attachment",
    error: "文件《装箱单-1201.pdf》是暂不支持解析的格式",
    status: "failed",
  },
  {
    t: 3174,
    k: "tool",
    s: "end",
    name: "read_attachment",
    error: "文件《装箱单-1201.pdf》是暂不支持解析的格式",
    status: "failed",
  },
];

describe("parallel tool calls share one start", () => {
  it("每条 end 都是一个调用，失败的也在", () => {
    const segs = pairTraceSegments(parallelReads());
    expect(segs).toHaveLength(5);
    expect(segs.every((sg) => sg.ended && sg.startMs === 2850)).toBe(true);
    expect(segs.filter((sg) => sg.failed).map((sg) => sg.error)).toEqual([
      "文件《装箱单-1201.pdf》是暂不支持解析的格式",
      "文件《装箱单-1201.pdf》是暂不支持解析的格式",
    ]);
    expect(readAttachmentFileName(segs[0])).toBe("合同-1201.xls");
    expect(new Set(segs.map((sg) => sg.key)).size).toBe(5);
  });
  it("并行的同类调用归并成一组，失败的调用按规则醒目", () => {
    const segs = pairTraceSegments(parallelReads());
    const items = groupTraceItems(segs);
    expect(items).toHaveLength(1);
    expect(items[0].type === "group" && items[0].segs.length).toBe(5);
    // 已结束的轮里失败之后没有再成功：醒目，不弱化
    expect(failureIsWeak(segs, 3, "success")).toBe(false);
  });
  it("没有 start 的 end 仍然丢弃；不同工具各配各的", () => {
    expect(pairTraceSegments([{ t: 1, k: "tool", s: "end", name: "read" }])).toEqual([]);
    const segs = pairTraceSegments([
      { t: 1, k: "tool", s: "start", name: "read" },
      { t: 1, k: "tool", s: "start", name: "grep" },
      { t: 5, k: "tool", s: "end", name: "grep", ms: 4 },
      { t: 6, k: "tool", s: "end", name: "read", ms: 5 },
    ]);
    expect(segs.map((sg) => `${sg.startName}:${sg.ms}`)).toEqual(["read:5", "grep:4"]);
  });
});

describe("actionSummaryItems", () => {
  const summaryTool = (name: string, extra: Partial<TraceSeg> = {}) => ({
    ...makeToolSeg(name, 1),
    startName: name,
    ended: true,
    ...extra,
  });
  it("同类读取合并计数，查看补充资料是噪音", () => {
    const segs = [summaryTool("read_supplements"), ...pairTraceSegments(parallelReads())];
    const items = actionSummaryItems(segs);
    expect(items).toEqual([{ kind: "read_files", count: 5, name: "合同-1201.xls" }]);
  });
  it("提问是一个动作；业务工具按名字归并", () => {
    const items = actionSummaryItems([
      summaryTool("read_supplements"),
      summaryTool("list_drafts"),
      summaryTool("list_drafts"),
      summaryTool("stage_draft"),
      summaryTool("request_human_input"),
    ]);
    expect(items.map((i) => `${i.kind}:${i.count}:${i.name}`)).toEqual([
      "tool:2:list_drafts",
      "tool:1:stage_draft",
      "ask:1:null",
    ]);
  });
  it("查看补充资料是唯一动作时也归纳", () => {
    expect(actionSummaryItems([summaryTool("read_supplements"), summaryTool("read_supplements")])).toEqual([
      { kind: "read_supplements", count: 2, name: null },
    ]);
  });
  it("超过三组时前两条加等 N 个动作", () => {
    const items = actionSummaryItems([
      summaryTool("read_attachment"),
      summaryTool("list_drafts"),
      summaryTool("stage_draft"),
      summaryTool("bash"),
      summaryTool("request_human_input"),
    ]);
    expect(items.at(-1)).toEqual({ kind: "more", count: 5, name: null });
    expect(items).toHaveLength(3);
  });
  it("没有工具动作返回空", () => {
    expect(actionSummaryItems([])).toEqual([]);
  });
});
