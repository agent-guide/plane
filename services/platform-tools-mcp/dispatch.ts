/**
 * platform-tools-mcp 协议层（MCP JSON-RPC 分发，传输无关）——HTTP（server.ts）
 * 与 stdio（stdio.ts，Stdio MCP Bundle 用）共用。工具注册表在此。
 */
import type { McpTool } from "./tool.ts";
import { ask } from "./tools/ask.ts";
import { readAttachment } from "./tools/read-attachment.ts";
import { supplements } from "./tools/supplements.ts";
import { uploadFile } from "./tools/upload-file.ts";

export const PROTOCOL_VERSION = "2025-06-18";

/** 工具注册表：新增工具在此登记（模块在 tools/ 下实现） */
export const TOOLS: McpTool[] = [ask, readAttachment, supplements, uploadFile];

export type JsonRpcId = string | number | null;
export const rpcResult = (id: JsonRpcId, result: unknown) => ({ jsonrpc: "2.0", id, result });
export const rpcError = (id: JsonRpcId, code: number, message: string) => ({
  jsonrpc: "2.0",
  id,
  error: { code, message },
});

export interface RpcOutcome {
  status: number;
  body: unknown | null;
}

export async function handleMessage(msg: any): Promise<RpcOutcome> {
  const { id, method, params } = msg ?? {};
  if (method === undefined || method.startsWith("notifications/")) return { status: 202, body: null };

  switch (method) {
    case "initialize":
      return {
        status: 200,
        body: rpcResult(id, {
          protocolVersion: params?.protocolVersion ?? PROTOCOL_VERSION,
          capabilities: { tools: { listChanged: false } },
          serverInfo: { name: "platform-tools-mcp", version: "0.1.0" },
        }),
      };
    case "ping":
      return { status: 200, body: rpcResult(id, {}) };
    case "tools/list":
      return {
        status: 200,
        body: rpcResult(id, {
          tools: TOOLS.map((t) => ({ name: t.name, description: t.description, inputSchema: t.inputSchema })),
        }),
      };
    case "tools/call": {
      const name = String(params?.name ?? "");
      const args = (params?.arguments ?? {}) as Record<string, unknown>;
      const tool = TOOLS.find((t) => t.name === name);
      const started = Date.now();
      try {
        if (!tool) throw new Error(`未知工具：${name}`);
        const data = await tool.run(args);
        console.error(`[platform-tools-mcp] ${name} ok ${Date.now() - started}ms`);
        return {
          status: 200,
          body: rpcResult(id, { content: [{ type: "text", text: JSON.stringify(data, null, 2) }], isError: false }),
        };
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        console.error(`[platform-tools-mcp] ${name} error: ${message}`);
        return { status: 200, body: rpcResult(id, { content: [{ type: "text", text: message }], isError: true }) };
      }
    }
    case "resources/list":
      return { status: 200, body: rpcResult(id, { resources: [] }) };
    case "prompts/list":
      return { status: 200, body: rpcResult(id, { prompts: [] }) };
    default:
      return { status: 200, body: rpcError(id, -32601, `method not found: ${String(method)}`) };
  }
}
