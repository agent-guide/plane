/**
 * request_human_input — in-turn 请求人工输入（11-25 终态设计 §二；
 * 2026-12-10 defer 正式化）。
 *
 * 对标 Claude Agent SDK 官方 defer 契约（user-input 文档：等待可能超过
 * 进程存活时间时，不在连接层挂起等待，而是登记后收口、答复后从持久化
 * 状态恢复）。agent 调用后本工具立即登记求助并返回哨兵，本轮就此结束；
 * 用户在求助卡答复后，平台带答复重跑同一节点（humanAnswer + 上一轮进度
 * 注入 prompt）。不做阻塞等待——MCP 请求有请求级超时（SDK 默认 60s），
 * 挂起等待会被误判成调用失败。求助登记/答复语义（幂等、7 天上限）不变。
 */
import type { McpTool } from "../tool.ts";
import { EXECUTION_ENDED_MESSAGE, executionEnded } from "./ended-turn.ts";

const PLANE_BASE = (process.env.PLANE_INTERNAL_BASE ?? "http://127.0.0.1:8001").replace(/\/$/, "");
const TOKEN = process.env.ORCHESTRATION_INTERNAL_TOKEN ?? "";

export const ask: McpTool = {
  name: "request_human_input",
  description:
    "缺少完成任务所必需的数据，或遇到必须用户拍板的矛盾（不确认就会做错）时调用。" +
    "调用后立即返回并结束本轮；用户答复后平台会带着答复和你的进度重新启动任务。" +
    "不要对已经回答过的问题重复调用。",
  inputSchema: {
    type: "object",
    properties: {
      question: { type: "string", description: "要问用户的问题，用业务语言说清楚缺什么/需要确认什么" },
      options: { type: "array", items: { type: "string" }, description: "可选：候选答案（用户点选或参考）" },
      ticket: { type: "string", description: "任务指令中给出的平台票据" },
    },
    required: ["question", "ticket"],
  },
  async run(args) {
    const ticket = String(args.ticket ?? "").trim();
    const question = String(args.question ?? "").trim();
    if (!ticket) throw new Error("ticket required");
    if (!question) throw new Error("question required");
    const options = Array.isArray(args.options) ? args.options.map(String).filter(Boolean) : undefined;
    // 登记求助（幂等）→ waiting_human 求助卡。同节点已有待答复问题时
    // 返回 duplicate + 已有问题，让模型不要重复问。
    const reg = await fetch(`${PLANE_BASE}/api/internal/platform-tools/ask/`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Orchestration-Token": TOKEN },
      body: JSON.stringify({ ticket, question, options }),
    });
    if (reg.status === 403) throw new Error("票据无效或已过期，请按任务指令中的当前票据调用");
    if (reg.status === 401) throw new Error("平台工具服务未授权（联系管理员）");
    // 执行已被取消/结束：不是失败，是叫停——说「失败」模型会再试一次（12-28 生产实证）
    if (await executionEnded(reg)) throw new Error(EXECUTION_ENDED_MESSAGE);
    if (!reg.ok) throw new Error(`求助登记失败（${reg.status}）`);
    const data = (await reg.json()) as { approvalRegistered?: boolean; duplicate?: boolean; existingQuestion?: string };
    const dupNote = data.duplicate
      ? `注意：已有一个待答复的问题（${data.existingQuestion ?? "见求助卡"}），用户答复后一并处理，不要重复提问。`
      : "";
    // 哨兵（defer 收口）：worker 在留痕里识别本工具的成功调用并按
    // 「求助已发出」收口本轮（不 finish 节点）；文本同时约束模型停轮。
    return {
      content: [
        {
          type: "text",
          text:
            `[ASK_REGISTERED:${ticket}] 求助已登记，等待用户答复。本轮到此为止：` +
            "不要再调用任何工具、不要提问、不要输出最终结果，直接结束回复。" +
            "用户答复后平台会带着答复和你此前的进度重新启动任务，已完成的工作不会丢。" +
            dupNote,
        },
      ],
    };
  },
};
