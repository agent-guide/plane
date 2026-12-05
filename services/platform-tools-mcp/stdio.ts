/**
 * platform-tools-mcp stdio 传输入口（Stdio MCP Bundle 用，2026-12 工具本地化）。
 *
 * 协议层复用 dispatch.ts（与 HTTP 传输零漂移）；stdio 语义：stdin 逐行
 * JSON-RPC（notifications 无响应），stdout 单行 JSON 回包。日志走 stderr
 * （stdout 是协议通道，禁止污染——bundle launcher 的 HOME 重定向下同样成立）。
 */
import readline from "node:readline";
import { handleMessage } from "./dispatch.ts";

const rl = readline.createInterface({ input: process.stdin });

rl.on("line", (line: string) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let msg: unknown;
  try {
    msg = JSON.parse(trimmed);
  } catch {
    process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } }) + "\n");
    return;
  }
  void (async () => {
    try {
      const outcome = await handleMessage(msg);
      if (outcome.body !== null && outcome.body !== undefined) {
        process.stdout.write(JSON.stringify(outcome.body) + "\n");
      }
      // notifications/广播（status 202 无 body）：不回包
    } catch (err) {
      const id = (msg as { id?: string | number | null })?.id ?? null;
      process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, error: { code: -32603, message: err instanceof Error ? err.message : String(err) } }) + "\n");
    }
  })();
});

rl.on("close", () => {
  process.exit(0);
});

process.stderr.write("[platform-tools-mcp stdio] ready (tools from dispatch registry)\n");
