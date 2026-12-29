import test from "node:test";
import assert from "node:assert/strict";

import { handleMessage } from "../dispatch.ts";
import { EXECUTION_ENDED_MESSAGE } from "../tools/ended-turn.ts";
import { uploadFile } from "../tools/upload-file.ts";

type Sent = { url: string; init?: RequestInit };

/** 替换 fetch：记录请求并按状态码/响应体回包 */
function stubFetch(status: number, body: unknown = {}): { sent: () => Sent[]; calls: () => number } {
  const originalFetch = globalThis.fetch;
  const all: Sent[] = [];
  globalThis.fetch = async (input, init) => {
    all.push({ url: String(input), init });
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  };
  test.after(() => {
    globalThis.fetch = originalFetch;
  });
  return { sent: () => all, calls: () => all.length };
}

function header(init: RequestInit | undefined, name: string): string {
  const headers = init?.headers as Record<string, string> | undefined;
  assert.ok(headers, "请求未带请求头");
  return String(headers[name]);
}

/** 工具实际发给平台的内容：请求体就是文件明文本身，不做任何编码 */
function sentContent(init: RequestInit | undefined): string {
  const body = init?.body;
  assert.equal(typeof body, "string", "请求体应是明文字符串");
  return body;
}

/** 请求头里的文件名（还原百分号编码） */
function sentFilename(init: RequestInit | undefined): string {
  return decodeURIComponent(header(init, "X-Orchestration-Filename"));
}

const OK_BODY = { filename: "a.csv", size: 10, file_id: "f1", download_path: "/x" };
const okStub = () => stubFetch(200, OK_BODY);
const CALL = { filename: "对账单.csv", ticket: "tk-1" };

test("upload_file 入参是明文 content，不再有 content_base64", () => {
  assert.deepEqual(uploadFile.inputSchema.required, ["content", "filename", "ticket"]);
  assert.equal("content_base64" in uploadFile.inputSchema.properties, false);
  assert.match(uploadFile.description, /明文/);
  assert.match(uploadFile.description, /二进制文件暂不支持/);
});

test("tools/list 对外暴露的也是明文入参", async () => {
  const outcome = (await handleMessage({
    jsonrpc: "2.0",
    id: 1,
    method: "tools/list",
    params: {},
  })) as {
    body: {
      result: {
        tools: Array<{ name: string; inputSchema: { required: string[]; properties: Record<string, unknown> } }>;
      };
    };
  };
  const tool = outcome.body.result.tools.find((t) => t.name === "upload_file");
  assert.ok(tool);
  assert.deepEqual(tool.inputSchema.required, ["content", "filename", "ticket"]);
  assert.deepEqual(Object.keys(tool.inputSchema.properties).toSorted(), ["content", "filename", "format", "ticket"]);
});

test("中文明文原样作为请求体发给平台，逐字一致", async () => {
  const stub = okStub();
  const text = "运单号,品名,金额\nYH001,棉布,1250.5\nYH002,化纤,98";
  const result = await uploadFile.run({ content: text, ...CALL, filename: "对账单.txt" });
  const sent = stub.sent();
  assert.equal(sent.length, 1);
  const init = sent[0].init;
  assert.ok(init);
  assert.equal(sentContent(init), text);
  assert.equal(header(init, "Content-Type"), "text/plain; charset=utf-8");
  // 文件名与票据走请求头，不进请求体；文件名是百分号编码（请求头只允许 ASCII）
  assert.equal(sentFilename(init), "对账单.txt");
  assert.equal(header(init, "X-Orchestration-Ticket"), "tk-1");
  assert.ok(!header(init, "X-Orchestration-Filename").match(/[^\x21-\x7e]/));
  assert.ok(sent[0].url.endsWith("/api/internal/platform-tools/uploads/"));
  const inner = JSON.parse(String((result as { content: Array<{ text: string }> }).content[0].text));
  assert.equal(inner.filename, "a.csv");
});

test("format=xlsx：声明要 Excel，发送格式头，content 保持 CSV 原样", async () => {
  const stub = okStub();
  const csvText = "运单号,金额\n00123,1250.5\n";
  await uploadFile.run({ content: csvText, filename: "报关要素核对表.xlsx", ticket: "tk-1", format: "xlsx" });
  assert.equal(stub.calls(), 1);
  const init = stub.sent()[0].init;
  assert.equal(header(init, "X-Orchestration-Format"), "xlsx");
  assert.equal(sentFilename(init), "报关要素核对表.xlsx");
  assert.equal(sentContent(init), csvText); // xlsx 路径不补 BOM（转换在服务端）

  // format=xlsx 但文件名不是 .xlsx：不发请求
  await assert.rejects(uploadFile.run({ content: csvText, ...CALL, format: "xlsx" }), /\.xlsx 结尾/);
  assert.equal(stub.calls(), 1);
  // 未知的 format：不发请求
  await Promise.all(
    ["pdf", "docx", "XLS"].map((bad) =>
      assert.rejects(uploadFile.run({ content: "a", ...CALL, format: bad }), /format 只支持 xlsx/, bad)
    )
  );
  assert.equal(stub.calls(), 1);
});

test("Excel 服务端拒绝原因映射成可行动的说法", async () => {
  stubFetch(400, { error: "too many rows" });
  await assert.rejects(
    uploadFile.run({ content: "a,b", ...CALL, filename: "大表.xlsx", format: "xlsx" }),
    (error: Error) => /1,048,576/.test(error.message) && /拆分/.test(error.message)
  );
  stubFetch(400, { error: "invalid csv content" });
  await assert.rejects(
    uploadFile.run({ content: "a,b", ...CALL, filename: "坏表.xlsx", format: "xlsx" }),
    /无法解析为 CSV/
  );
  stubFetch(400, { error: "cell exceeds excel limit" });
  await assert.rejects(
    uploadFile.run({ content: "a,b", ...CALL, filename: "长文.xlsx", format: "xlsx" }),
    (error: Error) => /32,767/.test(error.message) && /改存 txt/.test(error.message)
  );
});

test("csv 自动补 UTF-8 BOM，已有 BOM 不重复；其他类型不补", async () => {
  const stub = okStub();
  const cases: Array<[string, string]> = [
    ["对账单.csv", "\uFEFF编号,金额\n1,2"],
    ["报表.CSV", "\uFEFF编号,金额\n1,2"],
    ["说明.txt", "编号,金额\n1,2"],
    ["数据.json", "编号,金额\n1,2"],
    ["a.xml", "编号,金额\n1,2"],
    ["a.html", "编号,金额\n1,2"],
    // 与读取侧文本类型同一口径：模型写报告最常用的 md 也要能传
    ["执行报告.md", "编号,金额\n1,2"],
    ["备注.markdown", "编号,金额\n1,2"],
    ["a.htm", "编号,金额\n1,2"],
    ["运行.log", "编号,金额\n1,2"],
    ["配置.yaml", "编号,金额\n1,2"],
    ["配置.yml", "编号,金额\n1,2"],
  ];
  await Promise.all(cases.map(([filename]) => uploadFile.run({ content: "编号,金额\n1,2", ...CALL, filename })));
  const received = Object.fromEntries(stub.sent().map((s) => [sentFilename(s.init), sentContent(s.init)]));
  assert.deepEqual(Object.fromEntries(cases.map(([f]) => [f, received[f]])), Object.fromEntries(cases));

  // 内容里已带 BOM：不重复补
  await uploadFile.run({ content: "\uFEFF编号,金额\n1,2", ...CALL });
  assert.equal(sentContent(stub.sent().at(-1)?.init), "\uFEFF编号,金额\n1,2");
});

test("换行、表情、引号、制表符原样到达平台", async () => {
  const stub = okStub();
  const text = '备注,内容\r\n1,"含,逗号与""引号"""\t😀 Café\n2,结束';
  await uploadFile.run({ content: text, ...CALL, filename: "a.txt" });
  assert.equal(sentContent(stub.sent()[0].init), text);
});

test("二进制文件类型被拒并给出改存文本的指引，不发起请求", async () => {
  const stub = okStub();
  // assert.rejects：没被拒绝或拒绝原因不符时，以该文件名报错
  await Promise.all(
    ["报关单.xlsx", "合同.docx", "单据.pdf", "图.png", "无扩展名", "a.exe"].map((filename) =>
      assert.rejects(
        uploadFile.run({ content: "x", ...CALL, filename }),
        (error: Error) => /文本类文件/.test(error.message) && /改存为 txt 或 csv/.test(error.message),
        filename
      )
    )
  );
  assert.equal(stub.calls(), 0);
});

test("内容缺失在发起请求前拒绝，并说明要传明文", async () => {
  const stub = okStub();
  await assert.rejects(uploadFile.run({ filename: "a.csv", ticket: "t" }), /content 必填.*明文/);
  await assert.rejects(uploadFile.run({ content: " \n\t", filename: "a.csv", ticket: "t" }), /content 必填.*明文/);
  await assert.rejects(uploadFile.run({ content: "a,b", ticket: "t" }), /filename \/ ticket 必填/);
  assert.equal(stub.calls(), 0);
});

test("大小上限按 UTF-8 字节数判定（中文一字三字节）", async () => {
  const stub = okStub();
  // 200 万个汉字 = 600 万字节 > 5MB；同样字符数的英文远小于 5MB
  await assert.rejects(uploadFile.run({ content: "汉".repeat(2_000_000), ...CALL }), /超过 5MB/);
  assert.equal(stub.calls(), 0);
  await uploadFile.run({ content: "a".repeat(2_000_000), ...CALL });
  assert.equal(stub.calls(), 1);
});

test("标称的 5MB 上限真实可达：恰好 5MB 发得出去，多 1 字节不发", async () => {
  const stub = okStub();
  await uploadFile.run({ content: "a".repeat(5 * 1024 * 1024), ...CALL, filename: "满额.txt" });
  assert.equal(stub.calls(), 1);
  assert.equal(Buffer.byteLength(sentContent(stub.sent()[0].init), "utf8"), 5 * 1024 * 1024);

  await assert.rejects(
    uploadFile.run({ content: "a".repeat(5 * 1024 * 1024 + 1), ...CALL, filename: "超限.txt" }),
    /超过 5MB/
  );
  assert.equal(stub.calls(), 1);
});

test("平台请求体上限先生效时（413），说明是超过平台大小上限", async () => {
  stubFetch(413, {
    error: "REQUEST_BODY_TOO_LARGE",
    detail: "The size of the request body exceeds the maximum allowed size.",
  });
  await assert.rejects(
    uploadFile.run({ content: "a,b", ...CALL }),
    (error: Error) => /超过平台大小上限（5MB）/.test(error.message) && /以文本形式直接输出/.test(error.message)
  );
});

test("票据含非 ASCII 字符时不发请求（票据进请求头）", async () => {
  const stub = okStub();
  await Promise.all(
    ["票 据", "tk\u0085", "tk\u4e2d"].map((ticket) =>
      assert.rejects(uploadFile.run({ content: "a,b", ...CALL, ticket }), /ticket 无效/, ticket)
    )
  );
  await assert.rejects(uploadFile.run({ content: "a,b", ...CALL, ticket: "" }), /必填/);
  assert.equal(stub.calls(), 0);
  // 首尾空白照旧去掉后可用
  await uploadFile.run({ content: "a,b", ...CALL, ticket: " tk-1 " });
  assert.equal(stub.calls(), 1);
});

test("平台拒绝时把服务端原因带给数字员工", async () => {
  stubFetch(400, { error: "file too large" });
  await assert.rejects(
    uploadFile.run({ content: "a,b", ...CALL }),
    (error: Error) => /文件超过 5MB 限制/.test(error.message) && /以文本形式直接输出/.test(error.message)
  );

  stubFetch(400, { error: "content is not utf-8 text" });
  await assert.rejects(uploadFile.run({ content: "a,b", ...CALL }), /不是有效的 UTF-8 文本/);

  // 未登记的原因：原样透出，不只报状态码
  stubFetch(400, { error: "some new reason" });
  await assert.rejects(uploadFile.run({ content: "a,b", ...CALL }), /平台拒绝：some new reason/);

  // 响应体不是 JSON（网关/代理错误页）：回退状态码
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => new Response("<html>bad gateway</html>", { status: 502 });
    await assert.rejects(uploadFile.run({ content: "a,b", ...CALL }), /文件上传失败（平台拒绝：HTTP 502）/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("认证与票据拒绝、平台不可达各自有明确说法", async () => {
  stubFetch(401, { error: "unauthorized" });
  await assert.rejects(uploadFile.run({ content: "a,b", ...CALL }), /内部认证失败/);

  stubFetch(403, { error: "invalid or expired ticket" });
  await assert.rejects(uploadFile.run({ content: "a,b", ...CALL }), /票据无效或已过期/);

  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => {
      throw new TypeError("fetch failed");
    };
    await assert.rejects(uploadFile.run({ content: "a,b", ...CALL }), /平台服务不可达.*以文本形式直接输出/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("执行已结束：先于降级提示，要求立即结束本轮", async () => {
  stubFetch(409, { code: "execution_already_terminal", error: "ended" });
  await assert.rejects(
    uploadFile.run({ content: "a,b", ...CALL }),
    (error: Error) => error.message === EXECUTION_ENDED_MESSAGE
  );
});

test("经 tools/call 调用：成功回结果信封，失败回 isError 与原因", async () => {
  const stub = okStub();
  const ok = (await handleMessage({
    jsonrpc: "2.0",
    id: 7,
    method: "tools/call",
    params: { name: "upload_file", arguments: { content: "a,b\n1,2", ...CALL } },
  })) as { body: { result: { isError: boolean; content: Array<{ text: string }> } } };
  assert.equal(ok.body.result.isError, false);
  assert.match(sentContent(stub.sent()[0].init), /^\uFEFFa,b/);

  const failed = (await handleMessage({
    jsonrpc: "2.0",
    id: 8,
    method: "tools/call",
    params: { name: "upload_file", arguments: { content: "a,b", ...CALL, filename: "报表.xlsx" } },
  })) as { body: { result: { isError: boolean; content: Array<{ text: string }> } } };
  assert.equal(failed.body.result.isError, true);
  assert.match(failed.body.result.content[0].text, /改存为 txt 或 csv/);
});
