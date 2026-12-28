/**
 * upload_file — agent 产出文件上传（attachment-url-pipeline §三）。
 *
 * 产出文件（报表/单据/数据文件）经本工具上传：plane 侧凭票据落 minio
 * `agent-output/` 前缀并建 FileAsset——用户在卡片附件区下载（登录态链接，
 * 永不过期，非 presigned URL）。票据即归属（绑执行+节点），同其他平台工具。
 *
 * 前置校验与服务端同规则（§6.3）：≤5MB（base64 解码后）、扩展名白名单。
 * 失败降级（§6.4）：plane 不可达时返回 isError，引导 agent 以文本输出内容。
 */
import type { McpTool } from "../tool.ts";
import { EXECUTION_ENDED_MESSAGE, executionEnded } from "./ended-turn.ts";

const PLANE_BASE = (process.env.PLANE_INTERNAL_BASE ?? "http://127.0.0.1:8001").replace(/\/$/, "");
const TOKEN = process.env.ORCHESTRATION_INTERNAL_TOKEN ?? "";

const MAX_BYTES = 5 * 1024 * 1024;
const EXT_WHITELIST = new Set(["xlsx", "docx", "pdf", "csv", "txt", "png", "jpg", "json", "xml", "html"]);

export const uploadFile: McpTool = {
  name: "upload_file",
  description:
    "上传生成的文件（如报表/单据/数据文件）供用户下载。当你产出文件时，用本工具上传，" +
    "上传成功后在回复中提及文件名即可，用户可在卡片附件区下载。上传失败时不要丢弃产出，" +
    "改为把文件内容以文本形式直接输出在回复中。",
  inputSchema: {
    type: "object",
    properties: {
      content_base64: { type: "string", description: "文件内容（base64 编码）" },
      filename: { type: "string", description: "文件名（含扩展名，如 报关单.xlsx）" },
      ticket: { type: "string", description: "任务指令中给出的平台票据" },
    },
    required: ["content_base64", "filename", "ticket"],
  },
  async run(args) {
    const filename = String(args.filename ?? "").trim();
    const ticket = String(args.ticket ?? "").trim();
    const content = String(args.content_base64 ?? "");
    if (!filename || !ticket || !content) throw new Error("filename / ticket / content_base64 均必填");
    const ext = filename.includes(".") ? filename.split(".").pop()!.toLowerCase() : "";
    if (!EXT_WHITELIST.has(ext))
      throw new Error("不支持的文件类型（支持：xlsx/docx/pdf/csv/txt/png/jpg/json/xml/html）");
    const approxBytes = Math.floor((content.length * 3) / 4);
    if (approxBytes > MAX_BYTES) throw new Error("文件超过 5MB 限制，请精简后重试");

    let res: Response;
    try {
      res = await fetch(`${PLANE_BASE}/api/internal/platform-tools/uploads/`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Orchestration-Token": TOKEN },
        body: JSON.stringify({ content_base64: content, filename, ticket }),
      });
    } catch {
      throw new Error("文件上传失败（平台服务不可达）。请将文件内容以文本形式直接输出在回复中，不要丢弃产出。");
    }
    if (res.status === 401 || res.status === 403) throw new Error("上传被拒绝（票据无效或已过期）");
    // 执行已被取消/结束：必须先于下面的降级提示——已取消的执行不该再把产出写成文本
    if (await executionEnded(res)) throw new Error(EXECUTION_ENDED_MESSAGE);
    if (!res.ok)
      throw new Error(`文件上传失败（${res.status}）。请将文件内容以文本形式直接输出在回复中，不要丢弃产出。`);
    const data = await res.json();
    return { content: [{ type: "text", text: JSON.stringify(data) }] };
  },
};
