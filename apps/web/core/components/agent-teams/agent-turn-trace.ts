/**
 * Copyright © 2026 agent-guide contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * 执行留痕（trace）的纯规则层，无 React / i18n 依赖，供过程流组件与单测共用
 * （仓库约定：规则代码单独成文件做 vitest 单测，见 vitest.config.ts）：
 * - 配对 start/end 成段，工具名剥平台服务前缀；
 * - 本轮正文分回「过程叙述（动作旁）+ 结论（气泡底部）」；
 * - 未成功工具行的轻重判定。
 * 设计：docs/v2/tool-call-failure-presentation-design.md §4.1 / §4.2 / §4.5。
 */
import type { OrchestrationTraceEntry } from "@/services/agent-teams/orchestration.service";

/** 平台给部署注入的 MCP 服务标识前缀（`agwmngr_package37_` / `agwmngr_service3_`）。
    后端解析时已剥（新记录）；历史记录在此剥离，保证回放一致——前缀是技术标识，
    不出现在展示层。 */
const PLATFORM_TOOL_PREFIX = /^agwmngr_(?:service|package)\d*_/;

/** 留痕配对后的一个段（工具调用 / 叙述 / 思考）。 */
export interface TraceSeg {
  key: string;
  kind: "tool" | "gen" | "think";
  startName: string;
  endName: string | null;
  text: string | null;
  out: string | null;
  input: string | null;
  /** 未成功时的原因（执行器给的错误原文）；无则 null。 */
  error: string | null;
  failed: boolean;
  /** 是否已收到结束条目（未闭合 = 仍在进行）。 */
  ended: boolean;
  startMs: number;
  ms: number | null;
}

/** 配对 start/end 成段：精确名匹配 → FIFO 兜底（ACP end 帧 title 常是
    结果摘要）；连发 start 去重。工具名剥平台服务前缀。 */
export function pairTraceSegments(trace: OrchestrationTraceEntry[]): TraceSeg[] {
  const open = new Map<string, { seg: TraceSeg }>();
  // 最近一次开始的时刻（段已闭合也留着）：并行调用共用同一次「开始」。
  const startedAt = new Map<string, number>();
  let siblings = 0;
  const segments: TraceSeg[] = [];
  for (const e of trace) {
    const rawName = e.name ?? "";
    const eName = rawName ? rawName.replace(PLATFORM_TOOL_PREFIX, "") : rawName;
    const id = `${e.k}:${eName}`;
    if (e.s === "start") {
      if (open.has(id)) continue;
      const seg: TraceSeg = {
        key: `${id}:${e.t}`,
        kind: e.k,
        startName: eName,
        endName: null,
        text: e.k === "gen" || e.k === "think" ? (e.text ?? null) : null,
        out: null,
        input: e.input || null,
        error: null,
        failed: false,
        ended: false,
        startMs: e.t,
        ms: null,
      };
      open.set(id, { seg });
      startedAt.set(id, e.t);
      siblings = 0;
      segments.push(seg);
    } else if (e.s === "touch") {
      continue; // 已由后端原地并入 start 条目
    } else {
      const exact = open.get(id);
      if (!exact) {
        // 并行调用：数字员工同时发起多次同名工具调用时，网关只记一条 start，
        // 随后每个调用各记一条 end。多出来的 end 是同一次发起的又一个调用——
        // 此前直接丢弃，读取失败的附件在过程里完全看不到（生产实证：读 6 次
        // 只显示 2 行，两份解析不了的文件不可见）。
        const base = startedAt.get(id);
        if (base !== undefined) {
          siblings += 1;
          segments.push({
            key: `${id}:${base}#${siblings}`,
            kind: e.k,
            startName: eName,
            endName: e.k === "tool" ? eName || null : null,
            text: e.k === "tool" ? null : (e.text ?? null),
            out: e.k === "tool" ? e.out || null : null,
            input: null,
            error: e.k === "tool" ? e.error || null : null,
            failed: e.k === "tool" && e.status === "failed",
            ended: true,
            startMs: base,
            ms: e.ms ?? null,
          });
          continue;
        }
      }
      const hit =
        exact ??
        (() => {
          for (const [k, v] of open) {
            if (k.startsWith(`${e.k}:`)) return (open.delete(k), v);
          }
          return undefined;
        })();
      if (!hit) continue;
      open.delete(id);
      hit.seg.ended = true;
      hit.seg.ms = e.ms ?? null;
      if (e.k === "tool") {
        hit.seg.endName = eName || null;
        hit.seg.out = e.out || null;
        hit.seg.failed = e.status === "failed";
        hit.seg.error = e.error || null;
      } else {
        hit.seg.text = e.text ?? hit.seg.text;
      }
    }
  }
  return segments;
}

/** 把本轮正文分回「过程叙述（显示在动作旁）+ 结论（气泡底部正文）」。
    只做确定性的字符串比对，不猜：
    - 进行中、或正文为空：叙述段全部显示在动作旁（流式态 / 求助等空产出轮），
      底部正文原样；
    - 正文非空：正文恰为各叙述段按序拼接（已结束轮实证：worker 把全部回复
      文本同时写进 gen 段与 output），前面的叙述段显示在动作旁，去掉它们之后
      剩下的就是结论；
    - 正文与叙述段拼接对不上（历史数据或异常）：一段都不拆，全文留在底部正文，
      不丢字。 */
export function narrationPlan(segments: TraceSeg[], isCurrent: boolean, output?: string | null) {
  const outputText = output ?? "";
  const narrationSegments = segments.filter((sg) => sg.kind === "gen");
  let narrated = narrationSegments;
  let conclusion = outputText;
  if (!isCurrent && outputText.trim()) {
    const leadingNarration = narrationSegments
      .slice(0, -1)
      .map((sg) => sg.text ?? "")
      .join("");
    if (leadingNarration && outputText.startsWith(leadingNarration)) {
      narrated = narrationSegments.slice(0, -1);
      conclusion = outputText.slice(leadingNarration.length);
    } else {
      narrated = [];
    }
  }
  return { narratedKeys: new Set(narrated.map((sg) => sg.key)), conclusion };
}

/** 一轮的用时（毫秒）：留痕最后一段的结束减第一段的开始；未结束的段算到 nowTick。
    不能用 rounds 里的结束时间——那是下一轮开始的时间，会把等待人的时间算进去。
    算不出（无留痕、只有起点）返回 null。 */
export function roundDurationMs(trace: OrchestrationTraceEntry[] | null | undefined, nowTick?: number): number | null {
  const segments = pairTraceSegments(trace ?? []);
  if (!segments.length) return null;
  const start = Math.min(...segments.map((sg) => sg.startMs));
  let end = start;
  for (const sg of segments) {
    const segEnd = sg.ms != null ? sg.startMs + sg.ms : (nowTick ?? sg.startMs);
    if (segEnd > end) end = segEnd;
  }
  return end > start ? end - start : null;
}

/** 过程流里的一项：单个段，或相邻同类工具调用合成的一组。 */
export type TraceItem = { type: "single"; seg: TraceSeg } | { type: "group"; key: string; segs: TraceSeg[] };

/** 相邻且同名的工具调用归并成一组（之间隔着叙述/思考就断开）。单次的保持单项，
    叙述与思考不参与归并。组内顺序不变，供「动作 × N → 每一次 → 原始明细」两层展开。 */
export function groupTraceItems(segments: TraceSeg[]): TraceItem[] {
  const items: TraceItem[] = [];
  let pending: TraceSeg[] = [];
  const flush = () => {
    if (!pending.length) return;
    if (pending.length === 1) items.push({ type: "single", seg: pending[0] });
    else items.push({ type: "group", key: pending.map((sg) => sg.key).join("|"), segs: pending });
    pending = [];
  };
  for (const sg of segments) {
    if (sg.kind === "tool" && pending.length && pending[0].startName === sg.startName) {
      pending.push(sg);
      continue;
    }
    flush();
    if (sg.kind === "tool") pending = [sg];
    else items.push({ type: "single", seg: sg });
  }
  flush();
  return items;
}

/** 本轮气泡底部正文（结论）：去掉已显示在动作旁的过程叙述。 */
export function roundConclusionBody(
  trace: OrchestrationTraceEntry[] | null | undefined,
  roundOutput: string | null | undefined,
  isCurrent: boolean
): string {
  return narrationPlan(pairTraceSegments(trace ?? []), isCurrent, roundOutput).conclusion;
}

/** read_attachment 工具行显示的附件文件名；取不到返回 null。

    工具调用的参数没有记进留痕（只有 file_id，且网关没把参数带到 Plane），
    文件名只能从 read_attachment 工具自己的结果 / 错误原文里取——两处都是
    services/platform-tools-mcp/tools/read-attachment.ts 与 Plane 内部取件接口
    定好的 `《文件名》` 形态（改一处必须同步另一处）：
    - 成功：结果正文以 `《文件名》` 开头。留痕里的结果有长度上限，长附件的
      JSON 信封会被截断成非法 JSON，所以按《》定位，不解析信封；
    - 失败：存储读不到 / 格式解析不了的提示是 `文件《文件名》…`；文件编号
      不存在、内部认证失败等无从得知文件名，返回 null。
    历史记录同样适用（成功与「格式不支持」两类历史行也能显示出文件名）。 */
export function readAttachmentFileName(seg: TraceSeg): string | null {
  if (seg.kind !== "tool" || seg.startName !== "read_attachment") return null;
  const source = seg.failed ? (seg.error ?? "") : (seg.out ?? "");
  const hit = seg.failed ? source.match(/文件《([^《》\n]+)》/) : source.match(/《([^《》\n]+)》/);
  return hit ? hit[1] : null;
}

/** 未成功工具行的轻重——只看确定事实，不推断调用之间是否「重试」。按下述顺序判定：
    1. 本轮终态失败 → 醒目（失败轮里的未成功行都是排障线索）；
    2. 进行中（running / retrying，或未提供轮次状态但正在展示进行态）→ 尚未定，弱；
    3. 该行之后同名工具成功过 → 弱（不惊扰）；
    4. 其余（本轮已定且之后没有再成功，含工具故障被跳过）→ 醒目。
    未提供轮次状态且非进行中：保守按醒目（任何失败必须被看见）。 */
export function failureIsWeak(segments: TraceSeg[], index: number, roundStatus?: string, isCurrent = false): boolean {
  if (roundStatus === "failed") return false;
  const inProgress =
    roundStatus === "running" || roundStatus === "retrying" || (roundStatus === undefined && isCurrent);
  if (inProgress) return true;
  const name = segments[index]?.startName ?? "";
  return segments.slice(index + 1).some((sg) => sg.kind === "tool" && sg.ended && !sg.failed && sg.startName === name);
}

/* ---------------------------------------------------------------- 一轮动作的归纳（收起行用）

面向读的人，不堆技术细节（12-29 定案）：
- 「查看补充资料」几乎每轮开头都有，是噪音——除非它是唯一动作，否则不进归纳；
- 同类合并计数：读 3 个附件 = 读取 3 个文件；只有一个且文件名可考就写文件名；
- 业务工具说名字，多次标 ×N；执行命令合并计数；提问也是一个动作（向你提问）；
- 最多三条，超出以「等 N 个动作」收尾；没有工具动作返回空（收起行只显示耗时）。
归纳只由留痕生成，不截模型的句子。 */
export type RoundActionItem = {
  kind: "read_files" | "read_supplements" | "ask" | "upload_files" | "bash" | "tool" | "more";
  count: number;
  name: string | null;
};

function uploadFileName(seg: TraceSeg): string | null {
  try {
    const parsed = JSON.parse(seg.out || "{}");
    const inner = JSON.parse(String(parsed?.content?.[0]?.text || "null"));
    return inner?.filename ? String(inner.filename) : null;
  } catch {
    return null;
  }
}

function isSupplementTool(name: string): boolean {
  return name === "read_supplements" || name === "request_supplements";
}

export function actionSummaryItems(segments: TraceSeg[]): RoundActionItem[] {
  const tools = segments.filter((sg) => sg.kind === "tool");
  if (!tools.length) return [];
  const noisy = isSupplementTool;
  const substantial = tools.some((sg) => !noisy(sg.startName));
  const items: RoundActionItem[] = [];
  const groupIndex = new Map<string, number>();
  const push = (key: string, item: RoundActionItem) => {
    const at = groupIndex.get(key);
    if (at !== undefined) {
      items[at].count += item.count;
      return;
    }
    groupIndex.set(key, items.length);
    items.push(item);
  };
  for (const sg of tools) {
    const name = sg.startName;
    const lower = name.toLowerCase();
    if (noisy(lower)) {
      if (!substantial) push("read_supplements", { kind: "read_supplements", count: 1, name: null });
    } else if (lower === "read_attachment") {
      push("read_files", { kind: "read_files", count: 1, name: readAttachmentFileName(sg) });
    } else if (lower.startsWith("request_human_input")) {
      push("ask", { kind: "ask", count: 1, name: null });
    } else if (lower.startsWith("upload_file")) {
      push("upload_files", { kind: "upload_files", count: 1, name: uploadFileName(sg) });
    } else if (lower === "bash" || lower === "shell" || lower === "run_command") {
      push("bash", { kind: "bash", count: 1, name: null });
    } else {
      push(`tool:${name}`, { kind: "tool", count: 1, name });
    }
  }
  // 单次的读取/上传且文件名可考：名字替换计数，更有信息量（由调用方按 count===1 选用 name）。
  if (items.length <= 3) return items;
  const total = items.reduce((sum, item) => sum + item.count, 0);
  return [...items.slice(0, 2), { kind: "more", count: total, name: null }];
}
