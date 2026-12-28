/**
 * read_attachment — 平台附件/节点产物取件（attachment v2 §2.3）。
 *
 * agent 凭 file_id 读取附件与节点产物的解析文本：plane 侧只校验工具服务的
 * 内部密钥，不做附件资源级归属鉴权（2026-12-23 定案）。minio 取流 →
 * document-parsing 解析 → 分段返回。
 * agent 不接触任何 URL/签名——取件在平台内网完成，key 由 FileAsset 记录
 * 现取（与登录态下载同源）。
 *
 * ACI 划界（§2.4）：仅用于平台附件/产物（file_id）——外部网址请用
 * read_url（doc-parser），两者不要混用。
 */
import type { McpTool } from "../tool.ts";

const PLANE_BASE = (process.env.PLANE_INTERNAL_BASE ?? "http://127.0.0.1:8001").replace(/\/$/, "");
const TOKEN = process.env.ORCHESTRATION_INTERNAL_TOKEN ?? "";

export const readAttachment: McpTool = {
  name: "read_attachment",
  description:
    "读取任务附件与节点产物的内容（解析后的文本）。附件清单/产物清单中的 file_id 即参数，" +
    "原样复制、不要改写；长文件用 offset 分段读取（按返回的 next_offset 循环取完）。" +
    "仅用于平台附件/产物——外部网址请用 read_url。",
  inputSchema: {
    type: "object",
    properties: {
      file_id: { type: "string", description: "附件清单/产物清单中的 file_id（原样复制）" },
      offset: { type: "integer", description: "可选：从第几字符开始读（长文件分段取，首读不传）" },
    },
    required: ["file_id"],
  },
  async run(args) {
    const fileId = String(args.file_id ?? "").trim();
    const offset = Math.max(0, Math.floor(Number(args.offset ?? 0)) || 0);
    if (!fileId) throw new Error("file_id 必填（附件清单/产物清单中的编号，原样复制）");

    let res: Response;
    try {
      res = await fetch(`${PLANE_BASE}/api/internal/platform-tools/attachments/read/`, {
        method: "POST",
        headers: {
          "X-Orchestration-Token": TOKEN,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ file_id: fileId, offset }),
      });
    } catch {
      throw new Error(
        "附件读取失败（平台服务不可达）。可选择向用户求助（request_human_input）或标注缺件继续，不要凭空补数据。"
      );
    }
    if (res.status === 400) throw new Error("附件读取参数不完整，请带上附件清单里的 file_id");
    if (res.status === 401 || res.status === 403) throw new Error("附件读取被拒绝（工具服务内部认证失败）");
    if (res.status === 404) {
      throw new Error(
        "文件编号不存在或文件不可用。请从附件清单/产物清单原样复制 file_id 后重试；确认无此文件时按缺件处理并告知用户。"
      );
    }
    if (res.status === 415) {
      const data = await res.json().catch(() => null);
      throw new Error(data?.message ?? "文件是暂不支持解析的格式，无法提供正文。请标注缺件并告知用户。");
    }
    if (!res.ok) {
      // 服务端提示带文件名（「文件《名》读取失败（存储异常）…」）——过程流的
      // 工具行「读取了文件《名》· 失败」从错误原文里取名，必须原样透出；
      // 取不到（网关/代理直接返回的错误页）才用兜底文案
      const data = await res.json().catch(() => null);
      throw new Error(
        data?.message ?? `附件读取失败（${res.status}，平台服务异常）。可向用户求助或标注缺件继续，不要凭空补数据。`
      );
    }
    const data = await res.json();
    const header = `《${data.filename}》${data.offset > 0 ? `（续读，自第 ${data.offset} 字符）` : ""}`;
    const tail = data.truncated
      ? `\n\n[文本未完：已返回至第 ${data.offset + String(data.text).length} 字符 / 共 ${data.total_chars} 字符，用 offset=${data.next_offset} 续读]`
      : "\n\n[文本已完整]";
    return {
      content: [{ type: "text", text: `${header}\n${data.text}${tail}` }],
    };
  },
};
