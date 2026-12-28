import test from "node:test";
import assert from "node:assert/strict";

import { readAttachment } from "../tools/read-attachment.ts";

test("read_attachment schema requires file_id only", () => {
  assert.deepEqual(readAttachment.inputSchema.required, ["file_id"]);
  assert.deepEqual(Object.keys(readAttachment.inputSchema.properties), ["file_id", "offset"]);
  assert.equal("ticket" in readAttachment.inputSchema.properties, false);
});

test("read_attachment posts JSON without ticket or query parameters", async () => {
  const originalFetch = globalThis.fetch;
  let request: { url: URL; init?: RequestInit } | undefined;
  globalThis.fetch = async (input, init) => {
    request = { url: new URL(String(input)), init };
    return new Response(
      JSON.stringify({
        file_id: "file-1",
        filename: "说明.txt",
        mime: "text/plain",
        size: 6,
        total_chars: 3,
        offset: 50,
        text: "后半段",
        truncated: false,
        next_offset: null,
      }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  };

  try {
    const result = await readAttachment.run({ file_id: " file-1 ", offset: 50 });
    assert.ok(request);
    assert.equal(request.url.pathname, "/api/internal/platform-tools/attachments/read/");
    assert.equal(request.url.search, "");
    const init = request.init;
    assert.ok(init);
    assert.equal(init.method, "POST");
    assert.deepEqual(JSON.parse(String(init.body)), { file_id: "file-1", offset: 50 });
    assert.equal((init.headers as Record<string, string>)["Content-Type"], "application/json");
    assert.equal("ticket" in JSON.parse(String(init.body)), false);
    const content = (result as { content: Array<{ text: string }> }).content;
    assert.match(content[0].text, /续读，自第 50 字符/);
    assert.match(content[0].text, /后半段/);
    assert.match(content[0].text, /文本已完整/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("read_attachment exposes unavailable and internal-auth errors without ticket wording", async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => new Response("{}", { status: 404 });
    await assert.rejects(readAttachment.run({ file_id: "missing" }), /文件编号不存在或文件不可用/);

    globalThis.fetch = async () => new Response("{}", { status: 401 });
    await assert.rejects(readAttachment.run({ file_id: "missing" }), (error: Error) => {
      assert.match(error.message, /工具服务内部认证失败/);
      assert.doesNotMatch(error.message, /票据/);
      return true;
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("read_attachment surfaces the server message (with the file name) on 5xx", async () => {
  const originalFetch = globalThis.fetch;
  try {
    // 存储读不到 / 解析不了：服务端提示带《文件名》，过程流工具行靠它显示是哪个文件
    const message =
      "文件《EBOI2025000023-客服部.xls》读取失败（存储异常）。可向用户求助或标注缺件继续，不要凭空补数据。";
    globalThis.fetch = async () => new Response(JSON.stringify({ error: "storage_error", message }), { status: 500 });
    await assert.rejects(readAttachment.run({ file_id: "file-1" }), (error: Error) => {
      assert.equal(error.message, message);
      return true;
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("read_attachment falls back to a neutral message when a 5xx has no server body", async () => {
  const originalFetch = globalThis.fetch;
  try {
    // 网关/代理直接返回的错误页：没有服务端提示，兜底文案不臆断原因（不说「存储异常」）
    globalThis.fetch = async () => new Response("<html>bad gateway</html>", { status: 502 });
    await assert.rejects(readAttachment.run({ file_id: "file-1" }), (error: Error) => {
      assert.match(error.message, /平台服务异常/);
      assert.doesNotMatch(error.message, /存储异常/);
      return true;
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});
