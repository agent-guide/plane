/**
 * upload_file — agent 产出文件上传（attachment-url-pipeline §三）。
 *
 * 产出文件（报表/单据/数据文件）经本工具上传：plane 侧凭票据落 minio
 * `agent-output/` 前缀并建 FileAsset——用户在卡片附件区下载（登录态链接，
 * 永不过期，非 presigned URL）。票据即归属（绑执行+节点），同其他平台工具。
 *
 * 数字员工只传**明文**（content），不让模型手写 base64（MCP 规范与官方
 * filesystem server 同一做法：模型传明文，编码由代码完成）。12-28 生产实证：
 * 模型没有编码器，手写 base64 错一个字符即 400，或拼成合法编码但内容错字
 * （「具核结论」「上海9港」）——静默产出坏文件。
 *
 * 工具到平台同样传明文：请求体就是文件的 UTF-8 字节（text/plain），文件名与
 * 票据走请求头。不做 base64——base64 膨胀约 1/3，会被平台请求体上限
 * （FILE_SIZE_LIMIT，默认 5MB）先拦下，标称 5MB 的文件实际传不上去
 * （12-29 实证：3MB 可传、4.9MB 被拒 413）。原样传字节，文件上限即 5MB。
 *
 * 文本类文件原样上传（与读取侧的文本类型同一口径）。需要 Excel（.xlsx）时传
 * format="xlsx"、content 传 CSV 文本（每次一张表）——真正的 Excel 是压缩包，
 * 模型产不出字节，由平台用 openpyxl 把表格内容转成标准 xlsx（业界同法：
 * 内容由模型给、文件由程序生成）。CSV 自动补 UTF-8 BOM——Windows Excel 遇到
 * 不带 BOM 的 UTF-8 CSV 按 GBK 解析，中文乱码。
 *
 * 前置校验与服务端同规则（§6.2）：≤5MB（UTF-8 字节数）、扩展名白名单。
 * 失败可见（§6.3）：平台拒绝原因原样带给数字员工，并引导以文本输出内容。
 */
import type { McpTool } from "../tool.ts";
import { EXECUTION_ENDED_MESSAGE, executionEnded } from "./ended-turn.ts";

const PLANE_BASE = (process.env.PLANE_INTERNAL_BASE ?? "http://127.0.0.1:8001").replace(/\/$/, "");
const TOKEN = process.env.ORCHESTRATION_INTERNAL_TOKEN ?? "";

const MAX_BYTES = 5 * 1024 * 1024;
// 与 document_parsing 按文本读取的扩展名一致（上传与读取同一份类型口径）
const EXT_WHITELIST = new Set(["csv", "txt", "md", "markdown", "json", "xml", "html", "htm", "log", "yaml", "yml"]);
const UTF8_BOM = "\uFEFF";

/** 服务端拒绝原因 → 数字员工可据以行动的说法；未列出的原因原样透出 */
const SERVER_REASONS: Record<string, string> = {
  "file too large": "文件超过 5MB 限制，请精简后重试",
  REQUEST_BODY_TOO_LARGE: "文件超过平台大小上限（5MB），请精简后重试",
  "content is not utf-8 text": "文件内容不是有效的 UTF-8 文本",
  "unsupported file type": "平台不支持该文件类型",
  "empty file": "文件内容为空",
  "filename required": "文件名缺失",
  "too many rows": "表格行数超出 Excel 上限（1,048,576 行），请拆分成多个文件",
  "too many columns": "表格列数超出 Excel 上限（16,384 列）",
  "cell exceeds excel limit": "单个单元格超过 Excel 上限（32,767 字符），请精简该列或改存 txt",
  "invalid csv content": "表格内容无法解析为 CSV，请检查逗号与引号是否配对",
};

export const uploadFile: McpTool = {
  name: "upload_file",
  description:
    "上传你生成的文件供用户下载。文本类文件（csv/txt/md/json/xml/html 等）：content 直接传文件的明文内容" +
    '（原样文本，不要做 base64 等任何编码），filename 含扩展名。需要 Excel（.xlsx）时传 format="xlsx"、' +
    "content 传表格的 CSV 文本（每次一张表），平台生成真正的 Excel 文件。docx/pdf 等其他二进制文件暂不支持，" +
    "请改存为 txt 或 csv。上传成功后在回复中提及文件名即可，用户可在卡片附件区下载。上传失败时不要丢弃产出，" +
    "改为把文件内容以文本形式直接输出在回复中。",
  inputSchema: {
    type: "object",
    properties: {
      content: { type: "string", description: "文件内容：文本文件传明文；format=xlsx 时传表格的 CSV 文本" },
      filename: { type: "string", description: "文件名（含扩展名，如 报关单.csv、报关单.xlsx）" },
      ticket: { type: "string", description: "任务指令中给出的平台票据" },
      format: {
        type: "string",
        description: "可选：xlsx 表示把 content 的 CSV 转成 Excel 文件；默认按文本文件原样上传",
      },
    },
    required: ["content", "filename", "ticket"],
  },
  async run(args) {
    const filename = String(args.filename ?? "").trim();
    const ticket = String(args.ticket ?? "").trim();
    const raw = String(args.content ?? "");
    const format = String(args.format ?? "")
      .trim()
      .toLowerCase();
    if (!filename || !ticket) throw new Error("filename / ticket 必填");
    if (!raw.trim()) throw new Error("content 必填（文件的明文内容，直接传文本，不要做任何编码）");
    if (format && format !== "xlsx")
      throw new Error("format 只支持 xlsx（把 content 的 CSV 转成 Excel）；不传则按文本文件原样上传");
    const isXlsx = format === "xlsx";
    // 票据进请求头：只接受可见 ASCII（票据由平台签发，本就是十六进制串）
    if (![...ticket].every((c) => c >= "!" && c <= "~"))
      throw new Error("ticket 无效，请原样使用任务指令中给出的平台票据");
    const ext = filename.includes(".") ? filename.split(".").pop()!.toLowerCase() : "";
    if (isXlsx) {
      if (ext !== "xlsx")
        throw new Error("format=xlsx 时 filename 必须以 .xlsx 结尾（content 传表格的 CSV 文本，平台负责生成 Excel）");
    } else if (!EXT_WHITELIST.has(ext))
      throw new Error(
        '不支持该文件类型：文本类文件直接上传（csv/txt/md/json/xml/html 等）；需要 Excel 时传 format="xlsx"、' +
          "content 传 CSV 文本；docx/pdf 等其他二进制文件暂无法上传，请改存为 txt 或 csv 后重试，并在回复中说明。"
      );
    // CSV 补 BOM（已有则不重复）：Excel 才能按 UTF-8 识别中文
    const content = ext === "csv" && !raw.startsWith(UTF8_BOM) ? UTF8_BOM + raw : raw;
    if (Buffer.byteLength(content, "utf8") > MAX_BYTES) throw new Error("文件超过 5MB 限制，请精简后重试");

    let res: Response;
    try {
      res = await fetch(`${PLANE_BASE}/api/internal/platform-tools/uploads/`, {
        method: "POST",
        headers: {
          "Content-Type": "text/plain; charset=utf-8",
          "X-Orchestration-Token": TOKEN,
          "X-Orchestration-Ticket": ticket,
          "X-Orchestration-Filename": encodeURIComponent(filename),
          "X-Orchestration-Format": isXlsx ? "xlsx" : "text",
        },
        body: content,
      });
    } catch {
      throw new Error("文件上传失败（平台服务不可达）。请将文件内容以文本形式直接输出在回复中，不要丢弃产出。");
    }
    if (res.status === 401) throw new Error("上传被拒绝（工具服务内部认证失败）");
    if (res.status === 403) throw new Error("上传被拒绝（票据无效或已过期）");
    // 执行已被取消/结束：必须先于下面的降级提示——已取消的执行不该再把产出写成文本
    if (await executionEnded(res)) throw new Error(EXECUTION_ENDED_MESSAGE);
    if (!res.ok) {
      // 服务端拒绝原因必须带给数字员工（只报状态码它无法据以修正）
      const data = (await res.json().catch(() => null)) as { error?: unknown } | null;
      const reason = typeof data?.error === "string" && data.error ? data.error : `HTTP ${res.status}`;
      throw new Error(
        `文件上传失败（${SERVER_REASONS[reason] ?? `平台拒绝：${reason}`}）。` +
          "请将文件内容以文本形式直接输出在回复中，不要丢弃产出。"
      );
    }
    const data = await res.json();
    return { content: [{ type: "text", text: JSON.stringify(data) }] };
  },
};
